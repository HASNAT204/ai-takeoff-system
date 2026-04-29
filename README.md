# AI Construction Takeoff System

A backend prototype that ingests construction project files, uses Claude AI (vision + text) to extract structured takeoff line items, evaluates predictions against human gold outputs, and provides a human correction loop.

## Quick Start

### 1. Install dependencies

```bash
cd takeoff_system
pip3 install -r requirements.txt
```

### 2. Set your API key

```bash
cp .env.example .env
# Edit .env and set your Anthropic API key:
# ANTHROPIC_API_KEY=sk-ant-...
```

### 3. Run the full pipeline

```bash
# Full pipeline (ingest → extract → evaluate → report)
python3 main.py run-all

# OR step by step:
python3 main.py ingest                          # scan all project folders → DB
python3 main.py extract --project TAKEOFF-28   # single project
python3 main.py extract --all                   # all 28 projects
python3 main.py evaluate --project TAKEOFF-28  # sample projects only (has gold)
python3 main.py report --project TAKEOFF-28    # generate JSON + MD output
python3 main.py report --all                   # all projects
python3 main.py status                         # project status table
```

### 4. Human correction loop

```bash
# Generate correction template
python3 main.py correct --project TAKEOFF-28

# Edit outputs/TAKEOFF-28/correction_template.json
# Set action='edit' to fix items, action='delete' to remove, add items in 'additions'

# Apply corrections + regenerate output
python3 main.py correct --project TAKEOFF-28 --apply
```

## Output Files

After running `report`, each project gets:

```
outputs/
└── TAKEOFF-28/
    ├── takeoff_output.json        # Structured takeoff (matches template schema)
    ├── evaluation_report.md       # Sample projects only — scored vs gold
    └── correction_template.json   # Editable human review template
```

## Tools and Models Used

| Component | Tool/Model |
|---|---|
| AI extraction | Claude Sonnet 4.6 (claude-sonnet-4-6) via Anthropic API |
| PDF text extraction | pdfplumber |
| PDF → image rendering | PyMuPDF (fitz) |
| Image conversion | Pillow |
| DOCX reading | python-docx |
| XLSX gold parsing | openpyxl |
| Fuzzy string matching | thefuzz |
| CLI | Typer + Rich |
| Database | SQLite |

## What is AI vs Deterministic

**AI (Claude):**
- Reading PDF text and extracting line items with descriptions, quantities, units
- Interpreting construction drawings via vision
- Inferring trade scope when not specified
- Generating assumptions and warnings

**Deterministic (code):**
- File ingestion, SHA-256 deduplication
- PDF routing (text vs vision path based on char count)
- Gold XLSX parsing (exact row/column layout)
- Fuzzy match scoring algorithm
- Quantity difference calculation
- Correction template generation and application

## Assumptions

1. All project files are located in the two assessment folders on the local machine
2. Gold XLSX files follow the consistent format observed: header row 9, data from row 13
3. TXT scope summary files are treated as authoritative — their quantities are used directly
4. Projects with >100 PDFs are capped at 25 files (sorted by relevance)
5. TAKEOFF-45 ZIP file is extracted before processing

## Known Limitations

- Vision extraction is limited to 30 visual pages per PDF (very large drawing sets may be partially processed)
- Quantity extraction from scanned drawings relies on Claude's ability to read dimensions from images — accuracy varies
- Gold XLSX parsing uses heuristic header detection; unusual layouts may need manual review
- The fuzzy match threshold (0.70) may need tuning per trade/project type
- Rate limiting is set conservatively (40 calls/min); large projects take several minutes

## Project Structure

```
takeoff_system/
├── main.py              # CLI entry point
├── config.py            # Configuration and constants
├── database/            # SQLite schema and connection
├── models/              # Pydantic output models
├── pipeline/            # Core pipeline modules
│   ├── ingestion.py     # File scanner and DB populator
│   ├── file_processor.py  # PDF/image/DOCX/TXT processing
│   ├── extractor.py     # Claude API orchestration
│   ├── gold_parser.py   # XLSX gold output parser
│   ├── evaluator.py     # Deterministic scoring
│   ├── corrector.py     # Human correction loop
│   └── reporter.py      # Output generation
├── prompts/             # Claude prompt templates
└── utils/               # Fuzzy matching, rate limiting, file utils
```
