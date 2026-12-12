-- Container Control Tower schema (single file, no migrations).
-- Runs automatically on first start of the db container.

CREATE TABLE IF NOT EXISTS vessels (
    id             TEXT PRIMARY KEY,  -- the vessel id used in the EDI files, e.g. 'V004'
    name           TEXT NOT NULL,
    voyage         TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('arrived', 'working', 'departed')),
    arrival_time   TIMESTAMP,
    export_cutoff  TIMESTAMP,
    departure_time TIMESTAMP
);

CREATE TABLE IF NOT EXISTS containers (
    container_no TEXT PRIMARY KEY,
    direction    TEXT NOT NULL CHECK (direction IN ('export', 'import')),
    iso_type     TEXT,
    customer     TEXT,
    vessel_id    TEXT  -- no foreign key: a CODECO can mention a vessel before its COPRAR is loaded
);

CREATE TABLE IF NOT EXISTS events (
    id           SERIAL PRIMARY KEY,
    container_no TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    timestamp    TIMESTAMP NOT NULL,
    location     TEXT,
    source_file  TEXT,
    -- carried over from the Event model; validation (R2, R3) reads them from here
    vessel_id    TEXT,
    weight       INTEGER,
    iso_type     TEXT
);
-- No foreign key on events.container_no on purpose: bad/unknown container numbers
-- in EDI files must still be stored so validation can flag them.
CREATE INDEX IF NOT EXISTS idx_events_container ON events (container_no, timestamp);

CREATE TABLE IF NOT EXISTS yard_occupancy (
    date          DATE PRIMARY KEY,
    occupancy_pct NUMERIC(5, 2) NOT NULL
);

CREATE TABLE IF NOT EXISTS edi_files (
    id           SERIAL PRIMARY KEY,
    filename     TEXT NOT NULL UNIQUE,
    message_type TEXT,
    received_at  TIMESTAMP DEFAULT now(),
    parse_status TEXT NOT NULL DEFAULT 'pending'
);
-- Phase 8: hash of the file's bytes, to tell "same file again" from "same name, new content".
ALTER TABLE edi_files ADD COLUMN IF NOT EXISTS content_sha256 TEXT;

CREATE TABLE IF NOT EXISTS issues (
    id           SERIAL PRIMARY KEY,
    rule_id      TEXT NOT NULL,
    severity     TEXT NOT NULL,
    container_no TEXT,
    message      TEXT NOT NULL,
    source_file  TEXT
);

-- Safety net against duplicate findings (NULL container_no rows, e.g. PARSE issues, are exempt).
CREATE UNIQUE INDEX IF NOT EXISTS idx_issues_unique ON issues (rule_id, container_no, source_file);

CREATE TABLE IF NOT EXISTS risk_scores (
    container_no  TEXT PRIMARY KEY,
    score         DOUBLE PRECISION NOT NULL,
    top_reasons   JSONB,
    model_version TEXT
);

CREATE TABLE IF NOT EXISTS drafts (
    id            SERIAL PRIMARY KEY,
    trigger       TEXT NOT NULL,
    text          TEXT NOT NULL,          -- the ORIGINAL draft; never changed ('' = no draft)
    confidence    DOUBLE PRECISION,
    status        TEXT NOT NULL DEFAULT 'pending',
    reviewer_note TEXT
);
-- Phase 7: the drafts row is the source of truth (a decision works from the row alone).
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS final_text    TEXT;    -- text actually "sent"
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS email_text    TEXT;    -- the customer email (untrusted)
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS intent        TEXT;
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS container_nos JSONB;
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS route_reason  TEXT;    -- why it needs a human
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS state         JSONB;   -- tool results, risk, checks
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS as_of         TIMESTAMP;
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS created_at    TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS updated_at    TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS decided_at    TIMESTAMPTZ;
-- 'processing' = an API run is still working on it (Phase 8). The check is dropped and added
-- again on every run, so an existing database picks up new statuses.
ALTER TABLE drafts DROP CONSTRAINT IF EXISTS drafts_status_check;
ALTER TABLE drafts ADD CONSTRAINT drafts_status_check
    CHECK (status IN ('processing', 'needs_human', 'pending', 'approved', 'edited', 'rejected'));

-- One row per status change of a draft, with a timestamp and the reviewer's note.
CREATE TABLE IF NOT EXISTS draft_events (
    id            SERIAL PRIMARY KEY,
    draft_id      INTEGER NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
    status        TEXT NOT NULL,
    at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    reviewer_note TEXT
);
