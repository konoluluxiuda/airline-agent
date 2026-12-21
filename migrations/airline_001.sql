-- Independent airline A1 storage shared by SQLite and PostgreSQL adapters.
-- Business invariants inside JSON are checked by the service in one transaction.
CREATE TABLE IF NOT EXISTS airline_entities (
    workspace TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('profile','reservation','flight','request','quote','confirmation','receipt','ledger','policy')),
    entity_id TEXT NOT NULL,
    owner_id TEXT,
    version INTEGER NOT NULL CHECK (version >= 1),
    data_json TEXT NOT NULL,
    PRIMARY KEY (workspace, kind, entity_id)
);
CREATE INDEX IF NOT EXISTS airline_entities_owner_idx
    ON airline_entities(workspace, kind, owner_id, entity_id);
CREATE TABLE IF NOT EXISTS airline_members (
    workspace TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    role TEXT NOT NULL,
    owner_id TEXT,
    active INTEGER NOT NULL CHECK (active IN (0,1)),
    PRIMARY KEY (workspace, actor_id)
);
CREATE TABLE IF NOT EXISTS airline_operations (
    workspace TEXT NOT NULL,
    operation_key TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    quote_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    receipt_id TEXT NOT NULL,
    PRIMARY KEY (workspace, operation_key)
);
CREATE TABLE IF NOT EXISTS airline_audit (
    workspace TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event TEXT NOT NULL,
    data_json TEXT NOT NULL,
    created_at_ns BIGINT NOT NULL,
    PRIMARY KEY (workspace, event_id)
);
CREATE INDEX IF NOT EXISTS airline_audit_time_idx
    ON airline_audit(workspace, created_at_ns, event_id);
