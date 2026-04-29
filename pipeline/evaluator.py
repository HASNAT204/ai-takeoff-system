import json
from datetime import datetime

from rich.console import Console
from rich.table import Table

from config import FUZZY_MATCH_THRESHOLD, QTY_MISMATCH_PCT_THRESHOLD
from database.connection import get_db
from pipeline.gold_parser import load_gold_for_project
from pipeline.extractor import get_latest_run_id
from utils.fuzzy import similarity


def evaluate_project(project_id: str, console: Console) -> dict | None:
    with get_db() as conn:
        project = conn.execute(
            "SELECT * FROM projects WHERE project_id=?", (project_id,)
        ).fetchone()

    if not project:
        console.print(f"[red]{project_id}: Not found in DB.[/red]")
        return None

    if not project["has_gold"]:
        console.print(f"[yellow]{project_id}: No gold output available (challenge project).[/yellow]")
        return None

    run_id = get_latest_run_id(project_id)
    if not run_id:
        console.print(f"[red]{project_id}: No completed extraction found. Run 'extract' first.[/red]")
        return None

    # Load / reload gold items
    console.print(f"[cyan]{project_id}: Loading gold items from XLSX...[/cyan]")
    gold_items = load_gold_for_project(project_id, run_id)
    if not gold_items:
        console.print(f"[red]{project_id}: Could not parse gold XLSX.[/red]")
        return None

    # Load AI items
    with get_db() as conn:
        ai_rows = conn.execute(
            "SELECT * FROM line_items WHERE run_id=? AND source='ai' AND is_active=1",
            (run_id,),
        ).fetchall()
    ai_items = [dict(r) for r in ai_rows]

    console.print(f"[cyan]{project_id}: {len(ai_items)} AI items vs {len(gold_items)} gold items[/cyan]")

    result = _match_items(ai_items, gold_items)

    score = 0.0
    denom = result["matched_count"] + result["missing_count"] + result["extra_count"]
    if denom > 0:
        score = result["matched_count"] / denom * 100

    overall_notes = (
        f"Score: {score:.1f}%. "
        f"Matched: {result['matched_count']}, "
        f"Missing: {result['missing_count']}, "
        f"Extra: {result['extra_count']}, "
        f"Qty mismatches: {result['qty_mismatch_count']}."
    )

    with get_db() as conn:
        # Remove previous evaluation for this run
        conn.execute("DELETE FROM evaluations WHERE project_id=? AND run_id=?", (project_id, run_id))
        conn.execute(
            """INSERT INTO evaluations
               (project_id, run_id, matched_count, missing_count, extra_count,
                qty_mismatch_count, matched_items, missing_items, extra_items,
                quantity_differences, overall_notes, score_pct)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                project_id, run_id,
                result["matched_count"], result["missing_count"], result["extra_count"],
                result["qty_mismatch_count"],
                json.dumps(result["matched_items"]),
                json.dumps(result["missing_items"]),
                json.dumps(result["extra_items"]),
                json.dumps(result["qty_diffs"]),
                overall_notes,
                round(score, 2),
            ),
        )
        conn.execute(
            "UPDATE projects SET status='evaluated', updated_at=? WHERE project_id=?",
            (datetime.utcnow().isoformat(), project_id),
        )

    _print_evaluation_table(console, project_id, result, score)
    return result


def _match_items(ai_items: list[dict], gold_items: list[dict]) -> dict:
    # Build N×M similarity matrix
    matrix: dict[tuple[int, int], float] = {}
    for i, ai in enumerate(ai_items):
        for j, gold in enumerate(gold_items):
            matrix[(i, j)] = similarity(
                ai.get("description", ""), gold.get("description", "")
            )

    matched: list[dict] = []
    used_ai: set[int] = set()
    used_gold: set[int] = set()

    # Greedy: repeatedly pick highest-scoring pair above threshold
    while True:
        best_score = FUZZY_MATCH_THRESHOLD
        best_pair: tuple[int, int] | None = None
        for (i, j), score in matrix.items():
            if i in used_ai or j in used_gold:
                continue
            if score > best_score:
                best_score = score
                best_pair = (i, j)
        if best_pair is None:
            break
        i, j = best_pair
        matched.append({
            "ai_description": ai_items[i].get("description"),
            "gold_description": gold_items[j].get("description"),
            "similarity": round(best_score, 3),
            "ai_quantity": ai_items[i].get("quantity"),
            "gold_quantity": gold_items[j].get("quantity"),
            "ai_unit": ai_items[i].get("unit"),
            "gold_unit": gold_items[j].get("unit"),
        })
        used_ai.add(i)
        used_gold.add(j)

    extra = [
        {"description": ai_items[i].get("description"),
         "quantity": ai_items[i].get("quantity"),
         "unit": ai_items[i].get("unit")}
        for i in range(len(ai_items)) if i not in used_ai
    ]
    missing = [
        {"description": gold_items[j].get("description"),
         "quantity": gold_items[j].get("quantity"),
         "unit": gold_items[j].get("unit")}
        for j in range(len(gold_items)) if j not in used_gold
    ]

    qty_diffs: list[dict] = []
    for m in matched:
        ai_qty = m.get("ai_quantity") or 0
        gold_qty = m.get("gold_quantity") or 0
        if gold_qty and gold_qty != 0:
            pct = abs(ai_qty - gold_qty) / abs(gold_qty) * 100
            if pct > QTY_MISMATCH_PCT_THRESHOLD:
                qty_diffs.append({
                    "ai_description": m["ai_description"],
                    "gold_description": m["gold_description"],
                    "ai_qty": ai_qty,
                    "gold_qty": gold_qty,
                    "unit": m.get("gold_unit", ""),
                    "pct_difference": round(pct, 1),
                })

    return {
        "matched_count": len(matched),
        "missing_count": len(missing),
        "extra_count": len(extra),
        "qty_mismatch_count": len(qty_diffs),
        "matched_items": matched,
        "missing_items": missing,
        "extra_items": extra,
        "qty_diffs": qty_diffs,
    }


def _print_evaluation_table(console: Console, project_id: str, result: dict, score: float) -> None:
    console.print(f"\n[bold]{project_id} Evaluation Results[/bold]")

    summary = Table(show_header=False, box=None)
    summary.add_row("[green]Matched[/green]", str(result["matched_count"]))
    summary.add_row("[red]Missing[/red]", str(result["missing_count"]))
    summary.add_row("[yellow]Extra[/yellow]", str(result["extra_count"]))
    summary.add_row("[orange3]Qty Mismatches[/orange3]", str(result["qty_mismatch_count"]))
    summary.add_row("[bold cyan]Score[/bold cyan]", f"[bold cyan]{score:.1f}%[/bold cyan]")
    console.print(summary)

    if result["missing_items"]:
        console.print("\n[red]Missing (in gold, not in AI):[/red]")
        for item in result["missing_items"][:10]:
            console.print(f"  - {item['description']} ({item.get('quantity')} {item.get('unit','')})")
        if len(result["missing_items"]) > 10:
            console.print(f"  ... and {len(result['missing_items'])-10} more")


def get_evaluation(project_id: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM evaluations WHERE project_id=? ORDER BY created_at DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        for field in ("matched_items", "missing_items", "extra_items", "quantity_differences"):
            if d.get(field):
                try:
                    d[field] = json.loads(d[field])
                except Exception:
                    d[field] = []
        return d
