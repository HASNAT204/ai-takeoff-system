import json
import re
import uuid
from datetime import datetime

import anthropic
from rich.console import Console

from config import ANTHROPIC_API_KEY, CLAUDE_MODEL
from database.connection import get_db
from pipeline.file_processor import process_project, get_vision_batches, ProcessedProject
from pipeline.ingestion import get_project
from prompts.extraction_prompt import SYSTEM_PROMPT, USER_PROMPT_TEMPLATE, VISION_PROMPT_TEMPLATE
from utils.fuzzy import similarity
from utils.rate_limiter import with_retry


def extract_project(project_id: str, console: Console, force: bool = False) -> str | None:
    project = get_project(project_id)
    if not project:
        console.print(f"[red]Project {project_id} not found in DB. Run 'ingest' first.[/red]")
        return None

    # Check for existing completed run
    if not force:
        with get_db() as conn:
            existing = conn.execute(
                "SELECT run_id FROM ai_runs WHERE project_id = ? AND status = 'completed' ORDER BY created_at DESC LIMIT 1",
                (project_id,),
            ).fetchone()
            if existing:
                console.print(f"[yellow]{project_id}: Already extracted (run {existing['run_id']}). Use --force to re-run.[/yellow]")
                return existing["run_id"]

    if not ANTHROPIC_API_KEY:
        console.print("[red]ANTHROPIC_API_KEY not set. Please add it to your .env file.[/red]")
        return None

    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    run_id = str(uuid.uuid4())
    trade_scope = project.get("trade_scope") or "general construction"

    console.print(f"[cyan]{project_id}: Processing files...[/cyan]")
    processed = process_project(project_id)

    if not processed.text_chunks and not processed.visual_pages:
        console.print(f"[yellow]{project_id}: No processable content found.[/yellow]")
        return None

    # Create ai_run record
    with get_db() as conn:
        conn.execute(
            """INSERT INTO ai_runs (run_id, project_id, model_used, status, started_at)
               VALUES (?, ?, ?, 'running', ?)""",
            (run_id, project_id, CLAUDE_MODEL, datetime.utcnow().isoformat()),
        )

    all_results: list[dict] = []
    total_input_tokens = 0
    total_output_tokens = 0
    file_list_str = ", ".join(processed.file_manifest[:20])
    if len(processed.file_manifest) > 20:
        file_list_str += f" ... (+{len(processed.file_manifest)-20} more)"

    total_chunks = len(processed.text_chunks)
    vision_batches = get_vision_batches(processed.visual_pages)
    total_batches = len(vision_batches)
    grand_total = total_chunks + total_batches

    console.print(
        f"[cyan]{project_id}: {total_chunks} text chunks + {total_batches} vision batches "
        f"({len(processed.visual_pages)} images) = {grand_total} API calls[/cyan]"
    )

    # Text chunks
    for i, chunk in enumerate(processed.text_chunks):
        console.print(f"  [dim]Text chunk {i+1}/{total_chunks}...[/dim]")
        prompt = USER_PROMPT_TEMPLATE.format(
            project_id=project_id,
            trade_scope=trade_scope,
            file_list=file_list_str,
            chunk_index=i + 1,
            chunk_total=total_chunks if total_chunks > 0 else 1,
            scope_context=processed.scope_context or "Not provided.",
            content=chunk,
        )
        result, inp_tok, out_tok = _call_claude_text(client, prompt)
        all_results.append(result)
        total_input_tokens += inp_tok
        total_output_tokens += out_tok

        # Infer trade scope from first chunk if not set
        if not project.get("trade_scope") and result.get("trade_scope_inferred"):
            trade_scope = result["trade_scope_inferred"]
            with get_db() as conn:
                conn.execute(
                    "UPDATE projects SET trade_scope = ? WHERE project_id = ?",
                    (trade_scope, project_id),
                )

    # Vision batches
    for i, batch in enumerate(vision_batches):
        console.print(f"  [dim]Vision batch {i+1}/{total_batches} ({len(batch)} images)...[/dim]")
        page_descs = "; ".join(
            f"{p.filename} p{p.page_num+1}" for p in batch
        )
        prompt_text = VISION_PROMPT_TEMPLATE.format(
            project_id=project_id,
            trade_scope=trade_scope,
            file_list=file_list_str,
            batch_index=i + 1,
            batch_total=total_batches if total_batches > 0 else 1,
            page_descriptions=page_descs,
            scope_context=processed.scope_context or "Not provided.",
        )
        result, inp_tok, out_tok = _call_claude_vision(client, batch, prompt_text)
        all_results.append(result)
        total_input_tokens += inp_tok
        total_output_tokens += out_tok

    # Merge all results
    merged_items, all_assumptions, all_warnings = _merge_results(all_results)
    all_warnings.extend(processed.warnings)

    # Store line items
    with get_db() as conn:
        for item in merged_items:
            conn.execute(
                """INSERT INTO line_items
                   (run_id, project_id, source, description, quantity, unit,
                    confidence, source_reference)
                   VALUES (?, ?, 'ai', ?, ?, ?, ?, ?)""",
                (
                    run_id, project_id,
                    item.get("description", ""),
                    item.get("quantity"),
                    item.get("unit", ""),
                    item.get("confidence", 0.5),
                    item.get("source_reference", ""),
                ),
            )

        conn.execute(
            """UPDATE ai_runs SET status='completed', assumptions=?, warnings=?,
               token_input=?, token_output=?, finished_at=?
               WHERE run_id=?""",
            (
                json.dumps(all_assumptions),
                json.dumps(all_warnings),
                total_input_tokens,
                total_output_tokens,
                datetime.utcnow().isoformat(),
                run_id,
            ),
        )
        conn.execute(
            "UPDATE projects SET status='extracted', updated_at=? WHERE project_id=?",
            (datetime.utcnow().isoformat(), project_id),
        )

    console.print(
        f"[green]{project_id}: Extracted {len(merged_items)} line items "
        f"({total_input_tokens} in / {total_output_tokens} out tokens)[/green]"
    )
    return run_id


def get_latest_run_id(project_id: str) -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT run_id FROM ai_runs WHERE project_id=? AND status='completed' ORDER BY created_at DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        return row["run_id"] if row else None


# ─── Claude API calls ─────────────────────────────────────────────────────────

def _call_claude_text(client: anthropic.Anthropic, prompt: str) -> tuple[dict, int, int]:
    def _do_call():
        return client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )

    try:
        resp = with_retry(_do_call)
        raw = resp.content[0].text
        parsed = _parse_json_response(raw)
        return parsed, resp.usage.input_tokens, resp.usage.output_tokens
    except Exception as e:
        return {"line_items": [], "assumptions": [], "warnings": [f"Text call failed: {e}"]}, 0, 0


def _call_claude_vision(
    client: anthropic.Anthropic,
    pages,
    prompt_text: str,
) -> tuple[dict, int, int]:
    content = []
    for page in pages:
        content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": page.image_media_type,
                "data": page.image_b64,
            },
        })
    content.append({"type": "text", "text": prompt_text})

    def _do_call():
        return client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=4096,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": content}],
        )

    try:
        resp = with_retry(_do_call)
        raw = resp.content[0].text
        parsed = _parse_json_response(raw)
        return parsed, resp.usage.input_tokens, resp.usage.output_tokens
    except Exception as e:
        return {"line_items": [], "assumptions": [], "warnings": [f"Vision call failed: {e}"]}, 0, 0


def _parse_json_response(raw: str) -> dict:
    # Try direct parse
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Strip markdown code fences
    cleaned = re.sub(r"```(?:json)?\s*", "", raw).strip().rstrip("`").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Extract first JSON object
    m = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass

    return {"line_items": [], "assumptions": [], "warnings": [f"Could not parse JSON from response: {raw[:200]}"]}


# ─── Merge & deduplicate ──────────────────────────────────────────────────────

def _merge_results(results: list[dict]) -> tuple[list[dict], list[str], list[str]]:
    all_items: list[dict] = []
    all_assumptions: list[str] = []
    all_warnings: list[str] = []

    for r in results:
        all_items.extend(r.get("line_items") or [])
        all_assumptions.extend(r.get("assumptions") or [])
        all_warnings.extend(r.get("warnings") or [])

    # Deduplicate items with fuzzy similarity >= 0.95
    deduped: list[dict] = []
    for item in all_items:
        desc = item.get("description", "")
        if not desc:
            continue
        duplicate = False
        for existing in deduped:
            if similarity(desc, existing.get("description", "")) >= 0.95:
                # Keep the one with higher confidence; merge source_references
                if (item.get("confidence") or 0) > (existing.get("confidence") or 0):
                    existing.update(item)
                    if item.get("source_reference") and item["source_reference"] not in existing.get("source_reference", ""):
                        existing["source_reference"] = (
                            (existing.get("source_reference") or "") + " | " + item["source_reference"]
                        ).strip(" |")
                duplicate = True
                break
        if not duplicate:
            deduped.append(dict(item))

    # Deduplicate assumption/warning strings
    all_assumptions = list(dict.fromkeys(all_assumptions))
    all_warnings = list(dict.fromkeys(all_warnings))

    return deduped, all_assumptions, all_warnings
