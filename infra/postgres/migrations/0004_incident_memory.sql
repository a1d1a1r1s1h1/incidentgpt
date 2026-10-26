-- Incident memory (ADR-011): every concluded remediation attempt becomes a case, and a rollup per recurring
-- pattern answers "seen N times, this fix worked M of N" with one key lookup instead of a scan.
--
-- Additive: nothing existing is altered, so ignoring these tables is a complete rollback. The vector type
-- comes from pgvector (the cluster runs the pgvector/pgvector:pg16 image, ADR-003).
CREATE EXTENSION IF NOT EXISTS vector;

-- One row per concluding attempt: an approval that failed or was verified, or a rejection. An incident that
-- fails and is later fixed has two cases. case_id is '<incident_id>:<source_event_id>', so writing a case is
-- idempotent.
CREATE TABLE incident_cases (
    case_id TEXT PRIMARY KEY,
    incident_id UUID NOT NULL REFERENCES incidents (incident_id),
    source_event_id BIGINT NOT NULL REFERENCES incident_events (event_id),
    namespace TEXT NOT NULL,
    workload TEXT NOT NULL,
    -- The effective category at conclusion (the AI's, or the rules' after a fallback); null when nobody named one.
    diagnosed_as TEXT,
    diagnosis_source TEXT NOT NULL CHECK (diagnosis_source IN ('rules', 'ai')),
    model TEXT,
    -- Not 'resolved': nothing in the pipeline verifies that an old incident was fixed.
    outcome TEXT NOT NULL CHECK (outcome IN ('verified', 'verification_failed', 'remediation_failed', 'rejected')),
    action TEXT,
    detected_at TIMESTAMPTZ NOT NULL,
    concluded_at TIMESTAMPTZ NOT NULL,
    time_to_first_diagnosis_s DOUBLE PRECISION,
    time_to_resolution_s DOUBLE PRECISION,
    -- Feature values only. No raw logs, environment variables or tokens ever go in a case.
    evidence_digest JSONB NOT NULL,
    timeline JSONB NOT NULL,
    summary TEXT NOT NULL,
    embedding vector(256) NOT NULL,
    embedder TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    -- The review columns: the only ones that may change, and only through the review command (which logs
    -- who did it as an incident_events row).
    confirmed_as TEXT,
    confirmation TEXT NOT NULL DEFAULT 'unconfirmed' CHECK (confirmation IN ('unconfirmed', 'ground_truth', 'human')),
    reviewed BOOLEAN NOT NULL DEFAULT false,
    lesson TEXT,
    disputed BOOLEAN NOT NULL DEFAULT false,
    dispute_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (incident_id, source_event_id)
);

-- Recall narrows by pattern and time in SQL, then ranks a short list by vector. No vector index yet: the
-- candidate list is bounded (50), so add one when a pre-filter can return tens of thousands.
CREATE INDEX idx_incident_cases_pattern
    ON incident_cases (namespace, workload, diagnosed_as, concluded_at DESC);
CREATE INDEX idx_incident_cases_category
    ON incident_cases (diagnosed_as, concluded_at DESC);

-- Reconcile asks "which concluding events have no case?" on every enrichment pass. A partial index keeps that a
-- short scan of just those events, however many other events (every tick, every shadow result) accumulate.
CREATE INDEX idx_incident_events_concluding
    ON incident_events (event_id)
    WHERE event_type IN ('rejected', 'verified', 'remediation_executed');

-- The rollup, updated as each case is written. `occurrences` counts incidents; the per-action counters count
-- attempts. Category 'undiagnosed' stands for a case nobody named a cause for.
CREATE TABLE incident_patterns (
    namespace TEXT NOT NULL,
    workload TEXT NOT NULL,
    category TEXT NOT NULL,
    occurrences INTEGER NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL,
    last_seen TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (namespace, workload, category)
);

CREATE TABLE incident_pattern_actions (
    namespace TEXT NOT NULL,
    workload TEXT NOT NULL,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    verified INTEGER NOT NULL DEFAULT 0,
    not_verified INTEGER NOT NULL DEFAULT 0,
    resolve_seconds_sum DOUBLE PRECISION NOT NULL DEFAULT 0,
    PRIMARY KEY (namespace, workload, category, action)
);

-- Facts are immutable. An UPDATE may change the review columns and nothing else; a DELETE or TRUNCATE is
-- refused. A wrong or suspect case is marked disputed, never removed: it stays visible and counted.
-- (Someone who owns the database can still drop this trigger; it stops the application, configuration and
-- casual statements, and is not tamper-proofing.)
CREATE FUNCTION incident_cases_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    review_columns text[] := ARRAY['confirmed_as', 'confirmation', 'reviewed', 'lesson', 'disputed', 'dispute_reason'];
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (to_jsonb(NEW) - review_columns) IS DISTINCT FROM (to_jsonb(OLD) - review_columns) THEN
            RAISE EXCEPTION 'incident_cases: only review columns may change (case %)', OLD.case_id
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'incident_cases: cases are never deleted (% refused)', TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

CREATE TRIGGER incident_cases_guard_rows
    BEFORE UPDATE OR DELETE ON incident_cases
    FOR EACH ROW EXECUTE FUNCTION incident_cases_guard();

CREATE TRIGGER incident_cases_guard_truncate
    BEFORE TRUNCATE ON incident_cases
    FOR EACH STATEMENT EXECUTE FUNCTION incident_cases_guard();
