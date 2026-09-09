CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE incidents (
    incident_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    status TEXT NOT NULL DEFAULT 'open',
    detected_at TIMESTAMPTZ NOT NULL,
    fingerprint TEXT NOT NULL,
    scope JSONB,
    evidence_pointers JSONB,
    correlation_result JSONB,
    diagnosis JSONB,
    remediation_plan JSONB,
    remediation_outcome JSONB,
    evidence_snapshot_id TEXT,
    snapshot_hash TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_incidents_fingerprint_status ON incidents (fingerprint, status);

-- Append-only audit trail, one row per pipeline-stage transition
-- (detected/context_built/correlated/diagnosed/recommended/approved/
-- rejected/remediated/verified). Added now (not deferred to the
-- Remediation phase) since the design calls for logging starting at
-- `detected`, and the Incident Detector is what creates that first row.
CREATE TABLE incident_events (
    event_id BIGSERIAL PRIMARY KEY,
    incident_id UUID NOT NULL REFERENCES incidents (incident_id),
    event_type TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor_type TEXT NOT NULL,
    actor_id TEXT,
    payload JSONB
);

CREATE INDEX idx_incident_events_incident_id ON incident_events (incident_id);
