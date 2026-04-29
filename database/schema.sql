PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS projects (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   TEXT NOT NULL UNIQUE,
    project_name TEXT NOT NULL,
    project_set  TEXT NOT NULL CHECK(project_set IN ('sample','challenge')),
    trade_scope  TEXT,
    has_gold     INTEGER NOT NULL DEFAULT 0,
    source_dir   TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'ingested',
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS project_files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  TEXT NOT NULL REFERENCES projects(project_id),
    filename    TEXT NOT NULL,
    abs_path    TEXT NOT NULL UNIQUE,
    file_type   TEXT NOT NULL,
    file_role   TEXT NOT NULL CHECK(file_role IN ('input','gold')),
    page_count  INTEGER,
    size_bytes  INTEGER,
    sha256      TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ai_runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id       TEXT NOT NULL UNIQUE,
    project_id   TEXT NOT NULL REFERENCES projects(project_id),
    model_used   TEXT NOT NULL DEFAULT 'claude-sonnet-4-6',
    status       TEXT NOT NULL DEFAULT 'pending',
    assumptions  TEXT,
    warnings     TEXT,
    raw_response TEXT,
    token_input  INTEGER,
    token_output INTEGER,
    started_at   TEXT,
    finished_at  TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS line_items (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           TEXT NOT NULL REFERENCES ai_runs(run_id),
    project_id       TEXT NOT NULL REFERENCES projects(project_id),
    source           TEXT NOT NULL CHECK(source IN ('ai','gold','corrected')),
    description      TEXT NOT NULL,
    quantity         REAL,
    unit             TEXT,
    confidence       REAL,
    source_reference TEXT,
    is_active        INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS evaluations (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id           TEXT NOT NULL REFERENCES projects(project_id),
    run_id               TEXT NOT NULL REFERENCES ai_runs(run_id),
    matched_count        INTEGER NOT NULL DEFAULT 0,
    missing_count        INTEGER NOT NULL DEFAULT 0,
    extra_count          INTEGER NOT NULL DEFAULT 0,
    qty_mismatch_count   INTEGER NOT NULL DEFAULT 0,
    matched_items        TEXT,
    missing_items        TEXT,
    extra_items          TEXT,
    quantity_differences TEXT,
    overall_notes        TEXT,
    score_pct            REAL,
    created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS corrections (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id    TEXT NOT NULL REFERENCES projects(project_id),
    run_id        TEXT NOT NULL REFERENCES ai_runs(run_id),
    line_item_id  INTEGER REFERENCES line_items(id),
    action        TEXT NOT NULL CHECK(action IN ('edit','delete','add')),
    field_changed TEXT,
    old_value     TEXT,
    new_value     TEXT,
    reviewer_note TEXT,
    applied       INTEGER NOT NULL DEFAULT 0,
    applied_at    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
