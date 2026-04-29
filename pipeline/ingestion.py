import csv
import re
from pathlib import Path

from rich.console import Console
from rich.table import Table

from config import DATASET_ROOTS, SAMPLE_SUBDIR, CHALLENGE_SUBDIR, MANIFEST_CSV
from database.connection import get_db
from utils.file_utils import detect_file_type, compute_sha256, get_pdf_page_count, extract_zip, is_hidden


def ingest_all(console: Console) -> None:
    projects = _load_manifest()
    console.print(f"[bold cyan]Ingesting {len(projects)} projects from manifest...[/bold cyan]")

    table = Table(title="Ingestion Summary", show_lines=True)
    table.add_column("Project ID", style="cyan")
    table.add_column("Set", style="magenta")
    table.add_column("Trade Scope")
    table.add_column("Input Files", justify="right")
    table.add_column("Gold Files", justify="right")
    table.add_column("Status")

    for row in projects:
        project_id = row["takeoff_id"]
        project_set = row["set"]
        project_name = row["project_name"]
        trade_scope = row.get("client_services", "").strip() or None
        has_gold = 1 if row.get("expected_output_visible", "").lower() == "yes" else 0

        source_dir = _find_project_dir(project_id, project_set)
        if source_dir is None:
            console.print(f"  [yellow]WARNING: Folder not found for {project_id}[/yellow]")
            table.add_row(project_id, project_set, trade_scope or "unknown", "0", "0", "[yellow]NOT FOUND[/yellow]")
            continue

        with get_db() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO projects
                   (project_id, project_name, project_set, trade_scope, has_gold, source_dir)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (project_id, project_name, project_set, trade_scope, has_gold, str(source_dir)),
            )

        input_count, gold_count = _walk_and_register(project_id, source_dir, console)
        table.add_row(
            project_id, project_set, trade_scope or "[dim]unknown[/dim]",
            str(input_count), str(gold_count), "[green]OK[/green]"
        )

    console.print(table)
    console.print("[bold green]Ingestion complete.[/bold green]")


def _load_manifest() -> list[dict]:
    rows = []
    seen_ids = set()

    with open(MANIFEST_CSV, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            pid = row["takeoff_id"].strip()
            if pid and pid not in seen_ids:
                rows.append({k.strip(): v.strip() for k, v in row.items()})
                seen_ids.add(pid)

    # Add TAKEOFF-48 if not already in manifest (only exists in Assessment 1.0 2)
    if "TAKEOFF-48" not in seen_ids:
        rows.append({
            "set": "challenge",
            "takeoff_id": "TAKEOFF-48",
            "project_name": "MATTRESS FIRM - MERCED MALL",
            "client_services": "",
            "input_file_count": "1",
            "expected_output_visible": "no",
        })

    return rows


def _find_project_dir(project_id: str, project_set: str) -> Path | None:
    num = project_id.replace("TAKEOFF-", "")
    subdir = SAMPLE_SUBDIR if project_set == "sample" else CHALLENGE_SUBDIR

    for root in DATASET_ROOTS:
        search_dir = root / subdir
        if not search_dir.exists():
            continue
        # Match folder starting with TAKEOFF-{num} (with optional space + name)
        pattern = f"TAKEOFF-{num}*"
        matches = sorted(search_dir.glob(pattern))
        if matches:
            return matches[0]

    return None


def _walk_and_register(project_id: str, project_dir: Path, console: Console) -> tuple[int, int]:
    input_count = 0
    gold_count = 0
    seen_sha256: set[str] = set()

    # First pass: extract any ZIPs so their contents get registered too
    zip_files = list(project_dir.rglob("*.zip")) + list(project_dir.rglob("*.ZIP"))
    for zp in zip_files:
        if is_hidden(zp):
            continue
        dest = zp.parent / "extracted_zip"
        if not dest.exists():
            console.print(f"  [dim]Extracting {zp.name}...[/dim]")
            extract_zip(zp, dest)

    for path in sorted(project_dir.rglob("*")):
        if not path.is_file() or is_hidden(path):
            continue
        # Skip macOS resource forks
        if path.name.startswith("._"):
            continue

        file_role = _determine_role(path)
        file_type = detect_file_type(path)
        size_bytes = path.stat().st_size

        # Skip empty files
        if size_bytes == 0:
            continue

        sha = compute_sha256(path)

        # Dedup: skip if same bytes already registered for this project
        if sha in seen_sha256 and file_role == "input":
            continue
        seen_sha256.add(sha)

        page_count = None
        if file_type == "pdf":
            page_count = get_pdf_page_count(path)

        with get_db() as conn:
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO project_files
                       (project_id, filename, abs_path, file_type, file_role,
                        page_count, size_bytes, sha256)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (project_id, path.name, str(path), file_type, file_role,
                     page_count, size_bytes, sha),
                )
            except Exception as e:
                console.print(f"  [red]DB error for {path.name}: {e}[/red]")
                continue

        if file_role == "input":
            input_count += 1
        else:
            gold_count += 1

    return input_count, gold_count


def _determine_role(path: Path) -> str:
    """Files inside 'Expected Manual Output' directory are gold; everything else is input."""
    parts_lower = [p.lower() for p in path.parts]
    if any("expected manual output" in p for p in parts_lower):
        return "gold"
    return "input"


def get_project(project_id: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE project_id = ?", (project_id,)
        ).fetchone()
        return dict(row) if row else None


def list_projects() -> list[dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY project_set, project_id").fetchall()
        return [dict(r) for r in rows]


def get_project_files(project_id: str, role: str | None = None) -> list[dict]:
    with get_db() as conn:
        if role:
            rows = conn.execute(
                "SELECT * FROM project_files WHERE project_id = ? AND file_role = ? ORDER BY filename",
                (project_id, role),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM project_files WHERE project_id = ? ORDER BY filename",
                (project_id,),
            ).fetchall()
        return [dict(r) for r in rows]
