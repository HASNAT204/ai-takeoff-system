# Architecture Note — AI Construction Takeoff System

## 1. AI-Visible Inputs vs Reference/Gold Outputs

The system enforces a strict separation at the database level:

- Every file is registered with a `file_role` column: `'input'` or `'gold'`
- Files inside `Expected Manual Output/` directories → `file_role='gold'`
- All other files → `file_role='input'`
- The `extractor.py` module contains a hard assertion: gold files never enter the AI extraction pipeline
- Gold files are **only** read by `gold_parser.py` during the `evaluate` step

Challenge projects have no gold files — their `evaluation_when_gold_available` block in the output is explicitly marked as unavailable.

## 2. Data Model

### SQLite Tables

```
projects          — one row per project (TAKEOFF-28 etc.)
project_files     — one row per file, with file_role and sha256
ai_runs           — one row per extraction run (uuid, tokens, status)
line_items        — one row per item (source: ai | gold | corrected)
evaluations       — one row per comparison run (scores, match lists as JSON)
corrections       — audit trail of human edits
```

### Key design decisions
- `sha256` on `project_files` deduplicates identical files across the two assessment folder versions
- `is_active=0` soft-deletes items corrected by reviewers (preserves audit trail)
- `source='corrected'` on line_items distinguishes human-corrected from raw AI output
- All `INSERT OR IGNORE` on unique constraints → idempotent re-ingestion

## 3. Pipeline Steps

```
File Scan (ingestion.py)
  ↓
  Read manifest CSV → resolve folder paths in both dataset roots
  Walk folder tree → register files with file_role + sha256
  Extract ZIP archives inline (TAKEOFF-45)
  ↓
File Processing (file_processor.py)
  ↓
  TXT files → scope_context (prepended to all prompts for that project)
  DOCX files → text extraction (relevance filter drops non-construction docs)
  PDF files → pdfplumber text extraction per page
    ├─ Pages with ≥50 chars → text path
    └─ Pages with <50 chars → fitz renders to PNG → vision path
  Image files (JPEG/PNG/TIF) → Pillow converts to PNG → vision path
  Large projects (>100 PDFs) → capped at 25, sorted by relevance
  ↓
AI Extraction (extractor.py)
  ↓
  Text chunks (60k chars each) → Claude text API calls
  Vision batches (5 images each) → Claude vision API calls
  Parse JSON from each response (with regex fallback)
  Merge + deduplicate items across all responses (fuzzy ≥ 0.95)
  Store as line_items (source='ai')
  ↓
Gold Parsing (gold_parser.py) — sample projects only
  ↓
  openpyxl reads XLSX → header row 9, data from row 13
  "QUANTITY WITH WASTAGE" column used as canonical quantity
  Skip: division headers, totals, blank rows
  Store as line_items (source='gold')
  ↓
Evaluation (evaluator.py) — deterministic, no AI
  ↓
  Build N×M fuzzy similarity matrix (ai_items × gold_items)
  Greedy matching above threshold 0.70
  Classify: matched / missing (gold only) / extra (AI only)
  Compute qty_pct_diff for matched pairs; flag if >10%
  score = matched / (matched + missing + extra) × 100
  ↓
Human Correction (corrector.py)
  ↓
  Generate correction_template.json listing all AI items
  Reviewer edits: action=keep/edit/delete, plus additions array
  Apply: update line_items, write corrections audit rows
  Regenerate output + re-evaluate if sample project
  ↓
Report Generation (reporter.py)
  ↓
  takeoff_output.json (matches 03_Output_Template.json schema)
  evaluation_report.md (sample projects: scored comparison tables)
```

## 4. Model / Tooling Strategy

**Claude Sonnet 4.6** was chosen for:
- Vision capability: reads construction drawings as images
- Strong instruction following: reliable JSON output
- Context window: handles large specification documents
- Cost/performance balance vs Opus

**Two-path PDF processing** (text vs vision):
- Text path is fast and cheap for specifications, scopes, amendments
- Vision path is used only for drawing pages (low text density)
- This minimizes token usage while ensuring drawing content is captured

**Rate limiting**: Token bucket at 40 calls/minute with exponential backoff. Large projects (e.g., 81 JPEG images in TAKEOFF-39) require ~17 API calls and take 3-4 minutes.

## 5. Deterministic Code vs AI Reasoning

| Component | Type | Rationale |
|---|---|---|
| File ingestion | Deterministic | Rule-based: path → role, extension → type |
| SHA-256 dedup | Deterministic | Cryptographic hash comparison |
| PDF text/vision routing | Deterministic | Char count threshold (≥50) |
| ZIP extraction | Deterministic | Standard library |
| DOCX relevance filter | Deterministic | Keyword matching |
| Gold XLSX parsing | Deterministic | Exact row/column positions |
| Quantity extraction | AI | Requires understanding drawing dimensions |
| Line item descriptions | AI | Requires domain knowledge |
| Trade scope inference | AI | Requires reading doc context |
| Fuzzy match scoring | Deterministic | Mathematical string similarity |
| Score calculation | Deterministic | matched / total formula |
| Correction application | Deterministic | Direct DB updates |

## 6. Human Correction → Improvement Loop

The corrections table creates an **audit trail** of every reviewer edit. This enables:

1. **Immediate improvement**: Corrected items replace AI items in the output
2. **Re-scoring**: After correction, evaluation score updates to reflect human-verified items
3. **Future improvement path**: Corrections become labeled training examples
   - `old_value` = what AI produced (wrong)
   - `new_value` = what the reviewer corrected it to (right)
   - These pairs can be formatted as few-shot examples in future prompts
   - With enough corrections, fine-tuning becomes possible

The system is designed so corrections can be **fed back into prompts** as examples:
```
"In a previous takeoff, AI said: '{old_description}'. The correct answer was: '{new_description}'."
```

## 7. Scaling to All 25 Challenge Projects

The system already processes all 25 challenge projects in `run-all`. To scale further:

- **Parallelism**: Replace sequential `for` loop in `run-all` with `concurrent.futures.ThreadPoolExecutor(max_workers=3)` — safe given rate limiter is thread-safe
- **Incremental runs**: `INSERT OR IGNORE` on all tables + `--force` flag means re-runs only process new/changed files
- **Large PDFs**: Increase `MAX_PAGES_PER_VISION_CALL` as API limits allow
- **Production**: Move SQLite to PostgreSQL; add a job queue (Celery/RQ) for async extraction

## 8. Risks and Assumptions

| Risk | Mitigation |
|---|---|
| Claude returns non-JSON | Regex fallback; raw response stored in DB for debugging |
| XLSX layout varies | Heuristic header scan falls back to keyword search across all rows |
| Scanned drawings have no readable text | pdfplumber returns empty → automatically routes to vision |
| API key rate limits | Token bucket + exponential backoff; conservative 40 calls/min |
| Large PDFs exhaust tokens | Chunking by MAX_TEXT_CHARS_PER_CALL; vision capped at 30 pages/PDF |
| TIF files rejected by Claude | Pillow converts to PNG before base64 encoding |
| Duplicate files across assessment folders | SHA-256 ensures each unique file processed once |
