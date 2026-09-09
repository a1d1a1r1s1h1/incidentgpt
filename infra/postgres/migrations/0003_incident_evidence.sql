-- Evidence summary (structured features + evidence_refs) and the
-- incremental-enrichment scheduling state the Context Builder needs.
-- Enrichment state lives in the DB rather than in per-incident
-- threads so ticks survive a Core restart and a single worker can
-- drive them.
ALTER TABLE incidents ADD COLUMN evidence_summary JSONB;
ALTER TABLE incidents ADD COLUMN enrichment_ticks INTEGER NOT NULL DEFAULT 0;
ALTER TABLE incidents ADD COLUMN next_enrichment_at TIMESTAMPTZ;

CREATE INDEX idx_incidents_next_enrichment
    ON incidents (next_enrichment_at)
    WHERE status = 'open';
