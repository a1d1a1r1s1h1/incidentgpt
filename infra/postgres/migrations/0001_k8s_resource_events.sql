CREATE TABLE k8s_resource_events (
    id BIGSERIAL PRIMARY KEY,
    "timestamp" TIMESTAMPTZ NOT NULL,
    resource_kind TEXT NOT NULL,
    namespace TEXT NOT NULL,
    resource_name TEXT NOT NULL,
    resource_uid TEXT NOT NULL,
    event_type TEXT NOT NULL,
    reason TEXT,
    observed_state JSONB NOT NULL,
    resource_version TEXT
);

CREATE INDEX idx_k8s_resource_events_namespace_time
    ON k8s_resource_events (namespace, "timestamp");
CREATE INDEX idx_k8s_resource_events_resource
    ON k8s_resource_events (resource_kind, resource_uid);
