import re
from pathlib import Path

import openpyxl

from database.connection import get_db
from pipeline.ingestion import get_project_files


# Based on direct inspection of all 3 XLSX files:
# Row 9 = column headers, data starts at row 13
HEADER_ROW = 9
DATA_START_ROW = 13

SKIP_DESCRIPTIONS = {
    "total", "subtotal", "grand total", "base bid", "division",
    "overhead", "profit", "insurance", "contingency", "bond",
    "markup", "tax", "fee", "allowance", "total cost",
}


def load_gold_for_project(project_id: str, run_id: str) -> list[dict]:
    """Parse all gold XLSX files for a project and insert into line_items. Returns list of items."""
    gold_files = [f for f in get_project_files(project_id, role="gold") if f["file_type"] == "xlsx"]

    if not gold_files:
        return []

    all_items: list[dict] = []
    for f in gold_files:
        items = parse_gold_xlsx(Path(f["abs_path"]))
        all_items.extend(items)

    with get_db() as conn:
        # Remove any existing gold items for this project (idempotent)
        conn.execute(
            "DELETE FROM line_items WHERE project_id=? AND source='gold'", (project_id,)
        )
        for item in all_items:
            conn.execute(
                """INSERT INTO line_items
                   (run_id, project_id, source, description, quantity, unit,
                    confidence, source_reference)
                   VALUES (?, ?, 'gold', ?, ?, ?, 1.0, 'Expected Manual Output')""",
                (run_id, project_id, item["description"], item["quantity"], item["unit"]),
            )

    return all_items


def parse_gold_xlsx(path: Path) -> list[dict]:
    """Return list of {description, quantity, unit} from the estimate XLSX."""
    try:
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    except Exception as e:
        return []

    items = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        col_desc, col_qty, col_unit = _find_columns(ws)
        if col_desc is None:
            continue

        for row_num, row in enumerate(ws.iter_rows(min_row=DATA_START_ROW, values_only=True), start=DATA_START_ROW):
            if col_desc >= len(row):
                continue
            raw_desc = row[col_desc]
            if raw_desc is None:
                continue
            desc = str(raw_desc).strip()
            if not desc:
                continue
            # Skip total/header rows
            if _should_skip(desc):
                continue

            qty = None
            if col_qty is not None and col_qty < len(row):
                qty = _clean_quantity(row[col_qty])

            unit = ""
            if col_unit is not None and col_unit < len(row):
                raw_unit = row[col_unit]
                unit = str(raw_unit).strip() if raw_unit is not None else ""

            items.append({"description": desc, "quantity": qty, "unit": unit})

    wb.close()
    return items


def _find_columns(ws) -> tuple[int | None, int | None, int | None]:
    """Scan HEADER_ROW for description, quantity-with-wastage, and unit column indices."""
    try:
        header_row = list(ws.iter_rows(min_row=HEADER_ROW, max_row=HEADER_ROW, values_only=True))[0]
    except (IndexError, StopIteration):
        return None, None, None

    col_desc = None
    col_qty = None
    col_unit = None

    for i, cell in enumerate(header_row):
        if cell is None:
            continue
        val = str(cell).upper().strip()

        if col_desc is None and "DESCRIPTION" in val:
            col_desc = i

        # "QUANTITY WITH WASTAGE" takes priority over plain "QUANTITY"
        if "WASTAGE" in val and "QUANTITY" in val:
            col_qty = i
        elif col_qty is None and val in ("QUANTITY", "QTY", "QUANTITY WITH WASTAGE"):
            col_qty = i

        if col_unit is None and val == "UNIT":
            col_unit = i

    return col_desc, col_qty, col_unit


def _should_skip(desc: str) -> bool:
    desc_lower = desc.lower().strip()
    # Skip if description matches known skip keywords
    if any(skip in desc_lower for skip in SKIP_DESCRIPTIONS):
        return True
    # Skip if it looks like a division header (e.g. "DIVISION 09 - FINISHES")
    if re.match(r"^division\s+\d", desc_lower):
        return True
    # Skip very short descriptions that are likely labels
    if len(desc) <= 2:
        return True
    return False


def _clean_quantity(raw) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if raw != 0 else None
    s = str(raw).strip()
    if not s or s == "-":
        return None
    # Remove currency symbols and commas
    s = re.sub(r"[$,]", "", s)
    # Handle fractions like "1/2"
    frac_match = re.match(r"^(\d+)/(\d+)$", s)
    if frac_match:
        return float(frac_match.group(1)) / float(frac_match.group(2))
    try:
        val = float(s)
        return val if val != 0 else None
    except ValueError:
        return None
