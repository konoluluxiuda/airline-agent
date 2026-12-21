CREATE TABLE import_document (
    workspace TEXT NOT NULL, source_key TEXT NOT NULL, version TEXT NOT NULL,
    generation INTEGER NOT NULL, desired_job TEXT, current_job TEXT,
    PRIMARY KEY(workspace,source_key,version)
);
CREATE TABLE import_job (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES members(user_id),
    source_key TEXT NOT NULL, version TEXT NOT NULL, title TEXT NOT NULL, filename TEXT NOT NULL,
    generation INTEGER NOT NULL, fingerprint TEXT NOT NULL, object_key TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL, size INTEGER NOT NULL CHECK(size BETWEEN 1 AND 256000),
    parser_config TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed','cancelled')),
    reason TEXT NOT NULL DEFAULT '', released INTEGER NOT NULL DEFAULT 0 CHECK(released IN (0,1)),
    owner TEXT, owner_version INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    lease_until DOUBLE PRECISION, not_before DOUBLE PRECISION NOT NULL,
    evidence_id TEXT REFERENCES evidence(id), created DOUBLE PRECISION NOT NULL
);
CREATE INDEX import_pick ON import_job(state,not_before,created);
CREATE INDEX import_objects ON import_job(object_key,released);
CREATE TABLE import_submission (
    workspace TEXT NOT NULL, key_hash TEXT NOT NULL, fingerprint TEXT NOT NULL,
    job_id TEXT NOT NULL REFERENCES import_job(id), PRIMARY KEY(workspace,key_hash)
);
CREATE TABLE import_attempt (
    job_id TEXT NOT NULL REFERENCES import_job(id), owner_version INTEGER NOT NULL,
    state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
    started DOUBLE PRECISION NOT NULL, finished DOUBLE PRECISION,
    PRIMARY KEY(job_id,owner_version)
);
