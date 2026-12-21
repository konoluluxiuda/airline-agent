CREATE TABLE members (
    user_id TEXT PRIMARY KEY, workspace TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('reader','editor')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
);
CREATE TABLE evidence (
    rowid BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id TEXT UNIQUE NOT NULL, workspace TEXT NOT NULL, source_key TEXT NOT NULL,
    version TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
    digest TEXT NOT NULL, provenance TEXT NOT NULL,
    search_terms TSVECTOR GENERATED ALWAYS AS
        (to_tsvector('simple'::regconfig, title || ' ' || body)) STORED,
    UNIQUE (workspace,source_key,version,id)
);
CREATE INDEX evidence_search ON evidence USING GIN(search_terms);
CREATE TABLE visible (
    workspace TEXT NOT NULL, source_key TEXT NOT NULL, version TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    PRIMARY KEY(workspace,source_key,version),
    FOREIGN KEY(workspace,source_key,version,evidence_id)
        REFERENCES evidence(workspace,source_key,version,id)
);
CREATE TABLE request (
    id TEXT PRIMARY KEY, workspace TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
    models INTEGER NOT NULL DEFAULT 0 CHECK(models BETWEEN 0 AND 12),
    tools INTEGER NOT NULL DEFAULT 0 CHECK(tools BETWEEN 0 AND 18)
);
CREATE INDEX request_workspace ON request(workspace);
CREATE TABLE run (
    id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES request(id),
    revision INTEGER NOT NULL CHECK(revision > 0), state TEXT NOT NULL,
    models INTEGER NOT NULL DEFAULT 0 CHECK(models BETWEEN 0 AND 4),
    tools INTEGER NOT NULL DEFAULT 0 CHECK(tools BETWEEN 0 AND 6), deadline DOUBLE PRECISION NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE
);
CREATE UNIQUE INDEX one_running_attempt ON run(request_id) WHERE state='running';
CREATE TABLE dispatch (
    run_id TEXT NOT NULL REFERENCES run(id), id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('models','tools')),
    status TEXT NOT NULL CHECK(status IN ('reserved_unknown','completed')), result TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    PRIMARY KEY(run_id,id)
);
CREATE TABLE workflow_role (
    user_id TEXT NOT NULL REFERENCES members(user_id), workspace TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('support','reviewer')), PRIMARY KEY(user_id,workspace)
);
CREATE TABLE support_request (
    id TEXT PRIMARY KEY REFERENCES request(id), version TEXT NOT NULL, state TEXT NOT NULL,
    current_run TEXT REFERENCES run(id), current_draft INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE support_message (
    seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES request(id), revision INTEGER NOT NULL,
    author TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL
);
CREATE INDEX support_message_request ON support_message(request_id,seq);
CREATE TABLE run_context (
    run_id TEXT PRIMARY KEY REFERENCES run(id), user_id TEXT NOT NULL REFERENCES members(user_id),
    version TEXT NOT NULL, context TEXT NOT NULL
);
CREATE TABLE draft (
    request_id TEXT NOT NULL REFERENCES request(id), number INTEGER NOT NULL,
    revision INTEGER NOT NULL, run_id TEXT NOT NULL REFERENCES run(id),
    author TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY(request_id,number)
);
CREATE TABLE ticket (
    id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
    draft_number INTEGER NOT NULL, digest TEXT NOT NULL,
    body TEXT NOT NULL, reviewer TEXT NOT NULL REFERENCES members(user_id),
    created DOUBLE PRECISION NOT NULL,
    FOREIGN KEY(request_id,draft_number) REFERENCES draft(request_id,number)
);
CREATE TABLE confirmation (
    workspace TEXT NOT NULL, idempotency_key TEXT NOT NULL, payload TEXT NOT NULL,
    ticket_id TEXT NOT NULL REFERENCES ticket(id), PRIMARY KEY(workspace,idempotency_key)
);
CREATE TABLE workflow_event (
    seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES request(id), revision INTEGER NOT NULL,
    run_id TEXT REFERENCES run(id), kind TEXT NOT NULL, actor TEXT NOT NULL,
    created DOUBLE PRECISION NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX workflow_event_request ON workflow_event(request_id,seq);
CREATE TABLE runtime_audit (
    run_id TEXT PRIMARY KEY REFERENCES run(id), native_run_id TEXT NOT NULL,
    idle INTEGER NOT NULL CHECK(idle IN (0,1)), snapshot TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE
);
