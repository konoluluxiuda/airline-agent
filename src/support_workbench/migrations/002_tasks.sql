CREATE TABLE task (
    id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES request(id),
    revision INTEGER NOT NULL, workspace TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES members(user_id),
    state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed','cancelled')),
    owner TEXT, owner_version INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    run_id TEXT REFERENCES run(id), lease_until DOUBLE PRECISION,
    created DOUBLE PRECISION NOT NULL, reason TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX task_one_active_request ON task(request_id) WHERE state IN ('queued','running');
CREATE INDEX task_pick ON task(state,created,id);
CREATE TABLE task_attempt (
    task_id TEXT NOT NULL REFERENCES task(id), owner_version INTEGER NOT NULL,
    run_id TEXT UNIQUE NOT NULL REFERENCES run(id), worker_id TEXT NOT NULL,
    state TEXT NOT NULL, started DOUBLE PRECISION NOT NULL, finished DOUBLE PRECISION,
    PRIMARY KEY(task_id,owner_version)
);
CREATE TABLE task_event (
    seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task(id), owner_version INTEGER NOT NULL,
    run_id TEXT REFERENCES run(id), kind TEXT NOT NULL, reason TEXT NOT NULL,
    created DOUBLE PRECISION NOT NULL
);
