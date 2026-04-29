import json
from datetime import datetime
from pathlib import Path

from rich.console import Console

from config import OUTPUTS_DIR
from database.connection import get_db
from pipeline.extractor import get_latest_run_id


def generate_correction_template(project_id: str, console: Console) -> Path | None:
    run_id = get_latest_run_id(project_id)
    if not run_id:
        console.print(f"[red]{project_id}: No completed extraction. Run 'extract' first.[/red]")
        return None

    with get_db() as conn:
        rows = conn.execute(
            """SELECT * FROM line_items
               WHERE run_id=? AND source='ai' AND is_active=1
               ORDER BY id""",
            (run_id,),
        ).fetchall()

    items = [dict(r) for r in rows]

    template = {
        "project_id": project_id,
        "run_id": run_id,
        "instructions": (
            "Review each line item below. "
            "Set action='edit' and change fields to correct them. "
            "Set action='delete' to remove an incorrect item. "
            "Add new items in the 'additions' list. "
            "Leave action='keep' for correct items."
        ),
        "line_items": [
            {
                "line_item_id": item["id"],
                "action": "keep",
                "description": item["description"],
                "quantity": item["quantity"],
                "unit": item["unit"] or "",
                "confidence": item["confidence"],
                "source_reference": item["source_reference"] or "",
                "reviewer_note": "",
            }
            for item in items
        ],
        "additions": [],
    }

    out_dir = OUTPUTS_DIR / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "correction_template.json"
    out_path.write_text(json.dumps(template, indent=2))

    console.print(f"[green]{project_id}: Correction template written to {out_path}[/green]")
    console.print("[dim]Edit the file, then run: python main.py correct --project {project_id} --apply[/dim]")
    return out_path


def apply_corrections(project_id: str, template_path: Path, console: Console) -> int:
    try:
        template = json.loads(template_path.read_text())
    except Exception as e:
        console.print(f"[red]Could not read template: {e}[/red]")
        return 0

    run_id = template.get("run_id")
    if not run_id:
        console.print("[red]Template missing run_id.[/red]")
        return 0

    changes = 0
    now = datetime.utcnow().isoformat()

    with get_db() as conn:
        for item in template.get("line_items", []):
            action = item.get("action", "keep")
            item_id = item.get("line_item_id")

            if action == "keep" or not item_id:
                continue

            if action == "delete":
                conn.execute("UPDATE line_items SET is_active=0 WHERE id=?", (item_id,))
                conn.execute(
                    """INSERT INTO corrections
                       (project_id, run_id, line_item_id, action, reviewer_note, applied, applied_at)
                       VALUES (?, ?, ?, 'delete', ?, 1, ?)""",
                    (project_id, run_id, item_id, item.get("reviewer_note", ""), now),
                )
                changes += 1

            elif action == "edit":
                # Fetch current values
                row = conn.execute("SELECT * FROM line_items WHERE id=?", (item_id,)).fetchone()
                if not row:
                    continue
                old = dict(row)

                fields_to_update = {
                    "description": item.get("description"),
                    "quantity": item.get("quantity"),
                    "unit": item.get("unit"),
                    "source_reference": item.get("source_reference"),
                }
                for field, new_val in fields_to_update.items():
                    if new_val is not None and str(new_val) != str(old.get(field) or ""):
                        conn.execute(
                            f"UPDATE line_items SET {field}=?, source='corrected' WHERE id=?",
                            (new_val, item_id),
                        )
                        conn.execute(
                            """INSERT INTO corrections
                               (project_id, run_id, line_item_id, action, field_changed,
                                old_value, new_value, reviewer_note, applied, applied_at)
                               VALUES (?, ?, ?, 'edit', ?, ?, ?, ?, 1, ?)""",
                            (project_id, run_id, item_id, field,
                             str(old.get(field)), str(new_val),
                             item.get("reviewer_note", ""), now),
                        )
                        changes += 1

        # Handle additions
        for addition in template.get("additions", []):
            desc = addition.get("description", "").strip()
            if not desc:
                continue
            conn.execute(
                """INSERT INTO line_items
                   (run_id, project_id, source, description, quantity, unit,
                    confidence, source_reference)
                   VALUES (?, ?, 'corrected', ?, ?, ?, ?, ?)""",
                (
                    run_id, project_id, desc,
                    addition.get("quantity"),
                    addition.get("unit", ""),
                    addition.get("confidence", 1.0),
                    addition.get("source_reference", "Human correction"),
                ),
            )
            conn.execute(
                """INSERT INTO corrections
                   (project_id, run_id, action, new_value, reviewer_note, applied, applied_at)
                   VALUES (?, ?, 'add', ?, ?, 1, ?)""",
                (project_id, run_id, desc, addition.get("reviewer_note", ""), now),
            )
            changes += 1

        conn.execute(
            "UPDATE projects SET status='corrected', updated_at=? WHERE project_id=?",
            (now, project_id),
        )

    console.print(f"[green]{project_id}: Applied {changes} correction(s).[/green]")
    return changes
