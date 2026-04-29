#!/usr/bin/env python3
"""AI Construction Takeoff System — CLI entry point."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

# Ensure takeoff_system is on the path when invoked directly
sys.path.insert(0, str(Path(__file__).parent))

from config import OUTPUTS_DIR
from database.connection import init_db, get_db

app = typer.Typer(
    name="takeoff",
    help="AI Construction Takeoff System",
    add_completion=False,
)
console = Console()


def _ensure_db():
    init_db()


@app.command()
def ingest():
    """Scan all project folders and populate the database."""
    _ensure_db()
    from pipeline.ingestion import ingest_all
    ingest_all(console)


@app.command()
def extract(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="e.g. TAKEOFF-28"),
    all_projects: bool = typer.Option(False, "--all", help="Process all ingested projects"),
    force: bool = typer.Option(False, "--force", "-f", help="Re-run even if already extracted"),
):
    """Run AI extraction for one or all projects."""
    _ensure_db()
    from pipeline.extractor import extract_project

    if all_projects:
        from pipeline.ingestion import list_projects
        projects = list_projects()
        console.print(f"[cyan]Extracting {len(projects)} projects...[/cyan]")
        for p in projects:
            extract_project(p["project_id"], console, force=force)
    elif project:
        extract_project(project, console, force=force)
    else:
        console.print("[red]Specify --project TAKEOFF-XX or --all[/red]")
        raise typer.Exit(1)


@app.command()
def evaluate(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="e.g. TAKEOFF-28"),
    all_projects: bool = typer.Option(False, "--all", help="Evaluate all sample projects"),
):
    """Compare AI output to gold output (sample projects only)."""
    _ensure_db()
    from pipeline.evaluator import evaluate_project

    if all_projects:
        with get_db() as conn:
            rows = conn.execute(
                "SELECT project_id FROM projects WHERE has_gold=1"
            ).fetchall()
        for row in rows:
            evaluate_project(row["project_id"], console)
    elif project:
        evaluate_project(project, console)
    else:
        console.print("[red]Specify --project TAKEOFF-XX or --all[/red]")
        raise typer.Exit(1)


@app.command()
def correct(
    project: str = typer.Option(..., "--project", "-p", help="e.g. TAKEOFF-28"),
    apply: bool = typer.Option(False, "--apply", help="Apply an existing edited correction template"),
):
    """Generate a human correction template, or apply an edited one."""
    _ensure_db()
    from pipeline.corrector import generate_correction_template, apply_corrections
    from pipeline.reporter import generate_json_output, generate_evaluation_report
    from pipeline.evaluator import evaluate_project

    if apply:
        template_path = OUTPUTS_DIR / project / "correction_template.json"
        if not template_path.exists():
            console.print(f"[red]Template not found: {template_path}[/red]")
            raise typer.Exit(1)
        changes = apply_corrections(project, template_path, console)
        if changes > 0:
            generate_json_output(project, console)
            # Re-evaluate if sample project
            with get_db() as conn:
                row = conn.execute(
                    "SELECT has_gold FROM projects WHERE project_id=?", (project,)
                ).fetchone()
            if row and row["has_gold"]:
                evaluate_project(project, console)
                generate_evaluation_report(project, console)
    else:
        generate_correction_template(project, console)


@app.command()
def report(
    project: Optional[str] = typer.Option(None, "--project", "-p", help="e.g. TAKEOFF-28"),
    all_projects: bool = typer.Option(False, "--all", help="Generate reports for all projects"),
):
    """Generate JSON output and evaluation report (sample projects only)."""
    _ensure_db()
    from pipeline.reporter import generate_json_output, generate_evaluation_report
    from pipeline.corrector import generate_correction_template

    def _do_report(pid: str):
        generate_json_output(pid, console)
        generate_evaluation_report(pid, console)
        generate_correction_template(pid, console)

    if all_projects:
        from pipeline.ingestion import list_projects
        for p in list_projects():
            _do_report(p["project_id"])
    elif project:
        _do_report(project)
    else:
        console.print("[red]Specify --project TAKEOFF-XX or --all[/red]")
        raise typer.Exit(1)


@app.command("run-all")
def run_all():
    """Full pipeline: ingest → extract all → evaluate samples → report all."""
    _ensure_db()
    console.print("[bold cyan]═══ Step 1/4: Ingesting all projects ═══[/bold cyan]")
    from pipeline.ingestion import ingest_all, list_projects
    ingest_all(console)

    console.print("\n[bold cyan]═══ Step 2/4: Extracting all projects ═══[/bold cyan]")
    from pipeline.extractor import extract_project
    projects = list_projects()
    for p in projects:
        extract_project(p["project_id"], console, force=False)

    console.print("\n[bold cyan]═══ Step 3/4: Evaluating sample projects ═══[/bold cyan]")
    from pipeline.evaluator import evaluate_project
    with get_db() as conn:
        sample_rows = conn.execute(
            "SELECT project_id FROM projects WHERE has_gold=1"
        ).fetchall()
    for row in sample_rows:
        evaluate_project(row["project_id"], console)

    console.print("\n[bold cyan]═══ Step 4/4: Generating all reports ═══[/bold cyan]")
    from pipeline.reporter import generate_json_output, generate_evaluation_report
    from pipeline.corrector import generate_correction_template
    for p in projects:
        pid = p["project_id"]
        generate_json_output(pid, console)
        generate_evaluation_report(pid, console)
        generate_correction_template(pid, console)

    console.print("\n[bold green]✓ Full pipeline complete.[/bold green]")
    _show_status()


@app.command()
def status():
    """Show status table for all projects."""
    _ensure_db()
    _show_status()


def _show_status():
    with get_db() as conn:
        rows = conn.execute(
            """SELECT p.project_id, p.project_name, p.project_set, p.trade_scope,
                      p.status, p.has_gold,
                      COUNT(DISTINCT CASE WHEN li.source IN ('ai','corrected') AND li.is_active=1 THEN li.id END) as ai_items,
                      COUNT(DISTINCT CASE WHEN li.source='gold' THEN li.id END) as gold_items,
                      e.score_pct
               FROM projects p
               LEFT JOIN line_items li ON li.project_id=p.project_id
               LEFT JOIN evaluations e ON e.project_id=p.project_id
               GROUP BY p.project_id
               ORDER BY p.project_set, p.project_id"""
        ).fetchall()

    table = Table(title="Project Status", show_lines=True)
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Set", style="magenta")
    table.add_column("Trade Scope")
    table.add_column("Status")
    table.add_column("AI Items", justify="right")
    table.add_column("Gold Items", justify="right")
    table.add_column("Score", justify="right")

    for r in rows:
        score_str = f"{r['score_pct']:.1f}%" if r["score_pct"] is not None else "[dim]N/A[/dim]"
        status_color = {
            "ingested": "white", "extracting": "yellow", "extracted": "blue",
            "evaluated": "green", "corrected": "bright_green",
        }.get(r["status"], "white")
        table.add_row(
            r["project_id"],
            r["project_set"],
            (r["trade_scope"] or "unknown")[:30],
            f"[{status_color}]{r['status']}[/{status_color}]",
            str(r["ai_items"] or 0),
            str(r["gold_items"] or 0) if r["has_gold"] else "[dim]-[/dim]",
            score_str,
        )

    console.print(table)


@app.command()
def summary():
    """Print real scores and sample line items for updating CANDIDATE_REVIEW_PACKET.md."""
    _ensure_db()

    with get_db() as conn:
        evals = conn.execute(
            """SELECT p.project_id, p.project_name, p.trade_scope,
                      e.score_pct, e.matched_count, e.missing_count,
                      e.extra_count, e.qty_mismatch_count
               FROM evaluations e
               JOIN projects p ON e.project_id = p.project_id
               ORDER BY p.project_id"""
        ).fetchall()

        challenge_counts = conn.execute(
            """SELECT p.project_id, p.project_name, p.trade_scope,
                      COUNT(li.id) as item_count
               FROM projects p
               LEFT JOIN line_items li ON li.project_id=p.project_id
                   AND li.source IN ('ai','corrected') AND li.is_active=1
               WHERE p.project_set='challenge'
               GROUP BY p.project_id
               ORDER BY p.project_id"""
        ).fetchall()

        sample_items = conn.execute(
            """SELECT li.project_id, li.description, li.quantity, li.unit,
                      li.confidence, li.source_reference
               FROM line_items li
               JOIN projects p ON li.project_id=p.project_id
               WHERE li.source IN ('ai','corrected') AND li.is_active=1
                 AND p.project_set='sample'
               ORDER BY li.project_id, li.confidence DESC
               LIMIT 20"""
        ).fetchall()

        challenge_sample = conn.execute(
            """SELECT li.project_id, li.description, li.quantity, li.unit, li.confidence
               FROM line_items li
               JOIN projects p ON li.project_id=p.project_id
               WHERE li.source IN ('ai','corrected') AND li.is_active=1
                 AND p.project_set='challenge'
               ORDER BY li.project_id, li.confidence DESC
               LIMIT 15"""
        ).fetchall()

    console.print("\n[bold cyan]═══ SUBMISSION SUMMARY ═══[/bold cyan]")
    console.print("[dim]Copy these results into CANDIDATE_REVIEW_PACKET.md sections 4 & 5[/dim]\n")

    if evals:
        console.print("[bold]Sample Project Evaluation Scores[/bold]")
        t = Table(show_lines=True)
        t.add_column("Project ID", style="cyan")
        t.add_column("Project Name")
        t.add_column("Trade Scope")
        t.add_column("Score", justify="right", style="green")
        t.add_column("Matched", justify="right")
        t.add_column("Missing", justify="right")
        t.add_column("Extra", justify="right")
        t.add_column("Qty Mismatches", justify="right")
        for e in evals:
            t.add_row(
                e["project_id"], (e["project_name"] or "")[:35],
                (e["trade_scope"] or "")[:25],
                f"{e['score_pct']:.1f}%" if e["score_pct"] else "N/A",
                str(e["matched_count"]), str(e["missing_count"]),
                str(e["extra_count"]), str(e["qty_mismatch_count"]),
            )
        console.print(t)
    else:
        console.print("[yellow]No evaluation scores yet. Run: python3 main.py evaluate --all[/yellow]")

    if challenge_counts:
        console.print("\n[bold]Challenge Project Output Summary[/bold]")
        t2 = Table(show_lines=True)
        t2.add_column("Project ID", style="cyan")
        t2.add_column("Project Name")
        t2.add_column("Trade Scope")
        t2.add_column("AI Line Items", justify="right")
        for c in challenge_counts:
            t2.add_row(
                c["project_id"], (c["project_name"] or "")[:35],
                (c["trade_scope"] or "unknown")[:25], str(c["item_count"]),
            )
        console.print(t2)

    if sample_items:
        console.print("\n[bold]Sample AI Line Items (top by confidence, sample projects)[/bold]")
        for item in sample_items:
            console.print(
                f"  [{item['project_id']}] {item['description'][:60]} | "
                f"{item['quantity']} {item['unit']} | conf={item['confidence']:.2f}"
            )

    if challenge_sample:
        console.print("\n[bold]Sample AI Line Items (challenge projects)[/bold]")
        for item in challenge_sample:
            console.print(
                f"  [{item['project_id']}] {item['description'][:60]} | "
                f"{item['quantity']} {item['unit']} | conf={item['confidence']:.2f}"
            )

    if not evals and not sample_items:
        console.print("[red]No data yet. Run the full pipeline first: python3 main.py run-all[/red]")


if __name__ == "__main__":
    app()
