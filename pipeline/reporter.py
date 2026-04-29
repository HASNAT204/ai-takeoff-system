import json
from pathlib import Path
from datetime import datetime

from rich.console import Console

from config import OUTPUTS_DIR, CLAUDE_MODEL
from database.connection import get_db
from models.output_models import TakeoffOutput, AIRun, LineItem, EvaluationResult
from pipeline.extractor import get_latest_run_id
from pipeline.evaluator import get_evaluation


def generate_json_output(project_id: str, console: Console) -> Path | None:
    run_id = get_latest_run_id(project_id)
    if not run_id:
        console.print(f"[red]{project_id}: No extraction found.[/red]")
        return None

    with get_db() as conn:
        project = dict(conn.execute(
            "SELECT * FROM projects WHERE project_id=?", (project_id,)
        ).fetchone())
        run = dict(conn.execute(
            "SELECT * FROM ai_runs WHERE run_id=?", (run_id,)
        ).fetchone())
        file_rows = conn.execute(
            "SELECT DISTINCT filename FROM project_files WHERE project_id=? AND file_role='input'",
            (project_id,),
        ).fetchall()
        item_rows = conn.execute(
            "SELECT * FROM line_items WHERE run_id=? AND source IN ('ai','corrected') AND is_active=1 ORDER BY id",
            (run_id,),
        ).fetchall()

    file_manifest = [r["filename"] for r in file_rows]
    line_items = [
        LineItem(
            description=r["description"],
            quantity=r["quantity"],
            unit=r["unit"] or "",
            confidence=r["confidence"] or 0.0,
            source_reference=r["source_reference"] or "",
        )
        for r in item_rows
    ]

    assumptions = _load_json_field(run.get("assumptions"))
    warnings = _load_json_field(run.get("warnings"))

    ai_run = AIRun(
        run_id=run_id,
        tools_or_models_used=[CLAUDE_MODEL, "pdfplumber", "PyMuPDF", "Pillow"],
        assumptions=assumptions,
        warnings=warnings,
    )

    # Evaluation block
    eval_data = get_evaluation(project_id)
    if eval_data and project["has_gold"]:
        evaluation = EvaluationResult(
            matched_items=eval_data.get("matched_count", 0),
            missing_items=eval_data.get("missing_items") or [],
            extra_items=eval_data.get("extra_items") or [],
            quantity_differences=eval_data.get("quantity_differences") or [],
            overall_notes=eval_data.get("overall_notes", ""),
        )
    else:
        evaluation = EvaluationResult(
            overall_notes="No gold output available for this challenge project."
        )

    output = TakeoffOutput(
        project_id=project_id,
        trade_scope=project.get("trade_scope") or "unknown",
        input_files_used=file_manifest,
        ai_run=ai_run,
        line_items=line_items,
        evaluation_when_gold_available=evaluation,
    )

    out_dir = OUTPUTS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "takeoff_output.json"
    out_path.write_text(output.model_dump_json(indent=2))

    console.print(f"[green]{project_id}: JSON output → {out_path} ({len(line_items)} items)[/green]")
    return out_path


def generate_evaluation_report(project_id: str, console: Console) -> Path | None:
    with get_db() as conn:
        project = conn.execute(
            "SELECT * FROM projects WHERE project_id=?", (project_id,)
        ).fetchone()

    if not project or not project["has_gold"]:
        return None

    eval_data = get_evaluation(project_id)
    if not eval_data:
        console.print(f"[yellow]{project_id}: No evaluation data. Run 'evaluate' first.[/yellow]")
        return None

    matched = eval_data.get("matched_items") or []
    missing = eval_data.get("missing_items") or []
    extra = eval_data.get("extra_items") or []
    qty_diffs = eval_data.get("quantity_differences") or []
    score = eval_data.get("score_pct", 0.0)

    lines = [
        f"# Evaluation Report: {project_id} — {dict(project)['project_name']}",
        f"\n**Generated:** {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}",
        f"\n## Summary\n",
        f"| Metric | Value |",
        f"|--------|-------|",
        f"| Score | **{score:.1f}%** |",
        f"| Matched Items | {eval_data.get('matched_count', 0)} |",
        f"| Missing Items (in gold, not in AI) | {eval_data.get('missing_count', 0)} |",
        f"| Extra Items (in AI, not in gold) | {eval_data.get('extra_count', 0)} |",
        f"| Quantity Mismatches (>10%) | {eval_data.get('qty_mismatch_count', 0)} |",
        "",
    ]

    # Matched items table
    if matched:
        lines += [
            "## Matched Items\n",
            "| AI Description | Gold Description | Sim | AI Qty | Gold Qty | Qty Diff % |",
            "|---|---|---|---|---|---|",
        ]
        for m in matched:
            ai_qty = m.get("ai_quantity", "")
            gold_qty = m.get("gold_quantity", "")
            if ai_qty is not None and gold_qty and gold_qty != 0:
                diff = abs((ai_qty or 0) - gold_qty) / abs(gold_qty) * 100
                diff_str = f"{diff:.1f}%"
            else:
                diff_str = "N/A"
            lines.append(
                f"| {_safe(m.get('ai_description'))} | {_safe(m.get('gold_description'))} "
                f"| {m.get('similarity', 0):.2f} | {ai_qty} | {gold_qty} | {diff_str} |"
            )
        lines.append("")

    # Missing items
    if missing:
        lines += [
            "## Missing Items _(in gold, not found by AI)_\n",
            "| Description | Quantity | Unit |",
            "|---|---|---|",
        ]
        for item in missing:
            lines.append(f"| {_safe(item.get('description'))} | {item.get('quantity','')} | {item.get('unit','')} |")
        lines.append("")

    # Extra items
    if extra:
        lines += [
            "## Extra Items _(found by AI, not in gold)_\n",
            "| Description | Quantity | Unit |",
            "|---|---|---|",
        ]
        for item in extra:
            lines.append(f"| {_safe(item.get('description'))} | {item.get('quantity','')} | {item.get('unit','')} |")
        lines.append("")

    # Quantity differences
    if qty_diffs:
        lines += [
            "## Quantity Differences (>10%)\n",
            "| AI Description | Gold Description | AI Qty | Gold Qty | Unit | Diff % |",
            "|---|---|---|---|---|---|",
        ]
        for d in qty_diffs:
            lines.append(
                f"| {_safe(d.get('ai_description'))} | {_safe(d.get('gold_description'))} "
                f"| {d.get('ai_qty','')} | {d.get('gold_qty','')} | {d.get('unit','')} | {d.get('pct_difference','')}% |"
            )
        lines.append("")

    lines.append("---\n_Generated by AI Takeoff System_")

    out_dir = OUTPUTS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "evaluation_report.md"
    out_path.write_text("\n".join(lines))

    console.print(f"[green]{project_id}: Evaluation report → {out_path}[/green]")
    return out_path


def _safe(s) -> str:
    if s is None:
        return ""
    return str(s).replace("|", "\\|").replace("\n", " ").strip()


def _load_json_field(val) -> list:
    if not val:
        return []
    if isinstance(val, list):
        return val
    try:
        return json.loads(val)
    except Exception:
        return []
