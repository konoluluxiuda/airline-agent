"""A11 opt-in PostgreSQL queue ledger; the frozen SQLite state machine is reused.

Every ledger transaction takes one schema-wide advisory lock. This deliberately
serializes short bookkeeping operations; it is not a SKIP LOCKED/high-throughput
queue. Lease/deadline time comes from PostgreSQL after that lock is obtained.
Queue writes (including run creation, budgets and events) share one transaction.
The inherited effect_guard still surrounds a SEPARATE business transaction:
PostgreSQL does not turn those two connections into an atomic transaction.

Only explicit create=True may create a new, dedicated schema. Reopening or
runtime access never repairs missing objects or recreates a counter ledger.
The catalog fingerprint detects accidental DDL drift, including drop/recreate;
it is not protection against a database owner who rewrites both data and hashes.
No driver is loaded and no database is accessed merely by importing this module.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import re
import threading

from .airline.agent_store import AgentStoreError, _SCHEMA_SHA, _reject
from .airline_queue import QueueStore, _QUEUE_SHA
from .airline_queue_runtime import QueuedAgentController


_SCHEMA_NAME = re.compile(r"airline_q_[a-z0-9_]{1,40}\Z")
_PG_VERSION = 1
_OPTIONS = ("-c search_path= -c statement_timeout=5000 -c lock_timeout=2000 "
            "-c idle_in_transaction_session_timeout=5000")

# Independent PG DDL, preserving the inherited state machine's checks/keys.
# The two legacy hashes below record the source state-machine schema versions,
# not a claim that SQLite DDL can run in PostgreSQL.
_PG_DDL = """
CREATE TABLE airline_agent_schema(version INTEGER PRIMARY KEY,sha256 TEXT NOT NULL);
CREATE TABLE airline_queue_schema(version INTEGER PRIMARY KEY,sha256 TEXT NOT NULL);
CREATE TABLE airline_pg_queue_schema(
 version INTEGER PRIMARY KEY,ddl_sha256 TEXT NOT NULL,catalog_sha256 TEXT NOT NULL
);
CREATE TABLE airline_agent_requests (
 workspace TEXT NOT NULL, request_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 revision BIGINT NOT NULL CHECK(revision>=1),
 models INTEGER NOT NULL DEFAULT 0 CHECK(models BETWEEN 0 AND 12),
 tools INTEGER NOT NULL DEFAULT 0 CHECK(tools BETWEEN 0 AND 18),
 PRIMARY KEY(workspace,request_id)
);
CREATE TABLE airline_agent_runs (
 sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 workspace TEXT NOT NULL, run_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 request_id TEXT NOT NULL, revision BIGINT NOT NULL, start_key TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('running','proposal_ready','needs_info','completed','failed','limit','cancelled','unknown')),
 started_at DOUBLE PRECISION NOT NULL, deadline_at DOUBLE PRECISION NOT NULL,
 finished_at DOUBLE PRECISION, reason TEXT NOT NULL DEFAULT '',
 models INTEGER NOT NULL DEFAULT 0 CHECK(models BETWEEN 0 AND 4),
 tools INTEGER NOT NULL DEFAULT 0 CHECK(tools BETWEEN 0 AND 6),
 action_json TEXT, transcript_json TEXT,
 UNIQUE(workspace,run_id), UNIQUE(workspace,actor_id,start_key),
 FOREIGN KEY(workspace,request_id) REFERENCES airline_agent_requests(workspace,request_id)
);
CREATE UNIQUE INDEX airline_agent_one_running
 ON airline_agent_runs(workspace,request_id) WHERE state='running';
CREATE INDEX airline_agent_request_runs
 ON airline_agent_runs(workspace,request_id,revision,sequence);
CREATE TABLE airline_agent_dispatches (
 sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 workspace TEXT NOT NULL, run_id TEXT NOT NULL, dispatch_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('model','tool')),
 state TEXT NOT NULL CHECK(state IN ('reserved_unknown','completed')),
 reserved_at DOUBLE PRECISION NOT NULL, completed_at DOUBLE PRECISION,
 result_json TEXT, result_sha256 TEXT, result_bytes INTEGER,
 discarded_at DOUBLE PRECISION, discard_reason TEXT,
 discard_count INTEGER NOT NULL DEFAULT 0,
 UNIQUE(workspace,dispatch_id),
 FOREIGN KEY(workspace,run_id) REFERENCES airline_agent_runs(workspace,run_id)
);
CREATE UNIQUE INDEX airline_agent_one_pending
 ON airline_agent_dispatches(workspace,run_id) WHERE state='reserved_unknown';
CREATE TABLE airline_agent_events (
 sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 event_id TEXT NOT NULL UNIQUE, workspace TEXT NOT NULL, run_id TEXT NOT NULL,
 event TEXT NOT NULL, at DOUBLE PRECISION NOT NULL, data_json TEXT NOT NULL,
 FOREIGN KEY(workspace,run_id) REFERENCES airline_agent_runs(workspace,run_id)
);
CREATE TABLE airline_queue_jobs (
 sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 workspace TEXT NOT NULL, run_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 request_id TEXT NOT NULL, revision BIGINT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','leased','finished','cancelled','unknown','failed')),
 generation BIGINT NOT NULL DEFAULT 0 CHECK(generation>=0),
 attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
 worker_id TEXT, token TEXT, lease_until DOUBLE PRECISION,
 UNIQUE(workspace,run_id),
 FOREIGN KEY(workspace,run_id) REFERENCES airline_agent_runs(workspace,run_id)
);
CREATE INDEX airline_queue_ready ON airline_queue_jobs(workspace,state,sequence)
"""
_PG_DDL_SHA = hashlib.sha256(_PG_DDL.encode("utf-8")).hexdigest()


def _load_driver():
    try:
        import psycopg
    except ImportError:
        raise AgentStoreError("postgres_driver_unavailable") from None
    return psycopg


def _pg_error(error):
    # Never include DSN, diagnostics, server messages, parameters or paths.
    code = getattr(error, "sqlstate", None)
    return AgentStoreError("store_busy" if code in {
        "40001", "40P01", "55P03", "57014",
    } else "store_unavailable")


class _PGRow:
    """SQLite Row semantics used by the frozen state machine, not dict iteration.

    tuple(row) yields values; dict(row) obtains names through keys().
    """

    def __init__(self, names, values):
        self._names = tuple(names)
        self._values = tuple(values)
        if len(self._names) != len(self._values):
            raise ValueError("row_shape_mismatch")
        self._positions = {name: index for index, name in enumerate(self._names)}

    def keys(self):
        return self._names

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._values[self._positions[key]]
        return self._values[key]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def get(self, key, default=None):
        return self[key] if key in self._positions else default


class _PGCursor:
    def __init__(self, raw):
        self._raw = raw
        self._names = tuple(getattr(column, "name", None) or column[0]
                            for column in (raw.description or ()))

    @property
    def rowcount(self):
        return self._raw.rowcount

    def _row(self, value):
        return None if value is None else _PGRow(self._names, value)

    def fetchone(self):
        return self._row(self._raw.fetchone())

    def fetchall(self):
        return [self._row(value) for value in self._raw.fetchall()]

    def __iter__(self):
        for value in self._raw:
            yield self._row(value)


class _PGConnection:
    """Translate only trusted internal SQLite-style SQL templates/tuple rows."""

    def __init__(self, raw):
        self._raw = raw

    def execute(self, query, parameters=()):
        return _PGCursor(self._raw.execute(query.replace("?", "%s"), parameters or None))

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()


def _lock_key(schema):
    # MUST differ from the business Repository's [airline-a1,schema,workspace].
    # effect_guard uses an outer connection while quote_change uses another.
    value = json.dumps(["airline-a11-queue-ledger", schema], separators=(",", ":"))
    return int.from_bytes(hashlib.sha256(value.encode()).digest()[:8], "big", signed=True)


class PostgresQueueStore(QueueStore):
    """Explicit dedicated PG schema; no path, implicit migration or retry.

    All cooperative ledger writers serialize across workspaces in this schema.
    Model/tool network work stays outside these short ledger transactions.
    The constructor connects once to create or validate the dedicated schema.
    """

    def __init__(self, dsn, schema, *, create=False):
        if (not isinstance(dsn, str) or not dsn.strip() or len(dsn) > 16384
                or "\x00" in dsn):
            _reject("explicit_postgres_dsn_required")
        if not isinstance(schema, str) or _SCHEMA_NAME.fullmatch(schema) is None:
            _reject("invalid_airline_queue_schema")
        if type(create) is not bool:
            _reject("invalid_create_flag")
        self._dsn, self.schema = dsn, schema
        self._claims, self._pg_local = threading.local(), threading.local()
        self._initialized = False
        self._catalog_sha256 = None
        # Compatibility for inherited controller code using store.clock().
        # This is DB time, never a host clock or a caller-supplied test clock.
        self.clock = self._server_clock
        self._initialize_postgres(create)

    @contextmanager
    def _connection(self):
        driver = _load_driver()
        raw = None
        try:
            raw = driver.connect(self._dsn, connect_timeout=3,
                                 application_name="airline-a11-queue",
                                 options=_OPTIONS, autocommit=False)
            yield _PGConnection(raw)
        except AgentStoreError:
            raise
        except driver.Error as error:
            raise _pg_error(error) from None
        except OSError:
            raise AgentStoreError("store_unavailable") from None
        finally:
            if raw is not None:
                try:
                    raw.close()
                except (driver.Error, OSError):
                    pass

    def _lock(self, raw):
        raw.execute("SELECT pg_catalog.pg_advisory_xact_lock(?)", (_lock_key(self.schema),))

    def _search_path(self, raw):
        # Identifier is restricted before driver loading. Values elsewhere use
        # parameters; no SQL identifiers originate in user/model input.
        raw.execute('SET LOCAL search_path TO "' + self.schema + '", pg_catalog')

    def _catalog(self, raw):
        """Canonical live structure, not mutable row/sequence-state contents.

        OIDs detect same-shaped drop/recreate. No relfilenode/statistics/last_value
        is included, so normal writes, restart and VACUUM do not invalidate it.
        Schema owner/ACL, relation options/RLS, column defaults/identity, actual
        constraints/indexes/triggers/rules/functions/types/sequence settings are
        included; unexpected schema objects also change the digest.
        """
        queries = {
            "schema": """SELECT oid::bigint,nspname,nspowner::bigint,nspacl::text
                FROM pg_catalog.pg_namespace WHERE nspname=? ORDER BY oid""",
            "relations": """SELECT c.oid::bigint,c.relname,c.relkind::text,
                c.relpersistence::text,c.relowner::bigint,c.relacl::text,
                c.relrowsecurity,c.relforcerowsecurity,c.reloptions::text,
                c.relispartition
                FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=? ORDER BY c.relname,c.oid""",
            "columns": """SELECT c.relname,a.attnum,a.attname,a.atttypid::bigint,
                a.atttypmod,a.attnotnull,a.attidentity::text,a.attgenerated::text,
                a.attcollation::bigint,a.attisdropped,
                pg_catalog.pg_get_expr(d.adbin,d.adrelid,true)
                FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
                WHERE n.nspname=? AND a.attnum>0 ORDER BY c.relname,a.attnum""",
            "constraints": """SELECT c.oid::bigint,r.relname,c.conname,c.contype::text,
                c.convalidated,c.condeferrable,c.condeferred,
                pg_catalog.pg_get_constraintdef(c.oid,true)
                FROM pg_catalog.pg_constraint c JOIN pg_catalog.pg_namespace n ON n.oid=c.connamespace
                LEFT JOIN pg_catalog.pg_class r ON r.oid=c.conrelid
                WHERE n.nspname=? ORDER BY r.relname,c.conname,c.oid""",
            "indexes": """SELECT i.indexrelid::bigint,r.relname,i.indisvalid,
                i.indisready,i.indislive,i.indisunique,i.indisprimary,
                pg_catalog.pg_get_indexdef(i.indexrelid,0,true)
                FROM pg_catalog.pg_index i JOIN pg_catalog.pg_class r ON r.oid=i.indexrelid
                JOIN pg_catalog.pg_namespace n ON n.oid=r.relnamespace
                WHERE n.nspname=? ORDER BY r.relname""",
            "triggers": """SELECT t.oid::bigint,c.relname,t.tgname,t.tgenabled::text,
                t.tgisinternal,pg_catalog.pg_get_triggerdef(t.oid,true)
                FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=? ORDER BY c.relname,t.tgname""",
            "rules": """SELECT r.oid::bigint,c.relname,r.rulename,
                pg_catalog.pg_get_ruledef(r.oid,true)
                FROM pg_catalog.pg_rewrite r JOIN pg_catalog.pg_class c ON c.oid=r.ev_class
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=? ORDER BY c.relname,r.rulename""",
            "functions": """SELECT p.oid::bigint,p.proname,p.prokind::text,
                p.proowner::bigint,p.proacl::text,p.prosrc,p.probin,p.proconfig::text,
                p.provolatile::text,p.prosecdef,p.proleakproof,p.prorettype::bigint,
                p.proargtypes::text
                FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                WHERE n.nspname=? ORDER BY p.proname,p.oid""",
            "types": """SELECT t.oid::bigint,t.typname,t.typtype::text,t.typowner::bigint,
                t.typrelid::bigint,t.typelem::bigint,t.typbasetype::bigint,t.typnotnull,
                t.typdefault,t.typacl::text
                FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace
                WHERE n.nspname=? ORDER BY t.typname,t.oid""",
            "sequences": """SELECT c.relname,s.seqtypid::bigint,s.seqstart,s.seqincrement,
                s.seqmax,s.seqmin,s.seqcache,s.seqcycle
                FROM pg_catalog.pg_sequence s JOIN pg_catalog.pg_class c ON c.oid=s.seqrelid
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=? ORDER BY c.relname""",
            "policies": """SELECT p.oid::bigint,c.relname,p.polname,p.polcmd::text,
                p.polpermissive,p.polroles::text,
                pg_catalog.pg_get_expr(p.polqual,p.polrelid,true),
                pg_catalog.pg_get_expr(p.polwithcheck,p.polrelid,true)
                FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid=p.polrelid
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=? ORDER BY c.relname,p.polname""",
        }
        facts = {name: [list(row) for row in raw.execute(query, (self.schema,)).fetchall()]
                 for name, query in queries.items()}
        if len(facts["schema"]) != 1:
            _reject("store_schema_missing")
        encoded = json.dumps(facts, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False).encode()
        return hashlib.sha256(encoded).hexdigest()

    def _validate_schema(self, raw):
        # These metadata tables must already exist; no runtime CREATE or repair.
        exists = raw.execute("SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname=?",
                             (self.schema,)).fetchone()
        if exists is None:
            _reject("store_schema_missing")
        for table in ("airline_agent_schema", "airline_queue_schema", "airline_pg_queue_schema"):
            found = raw.execute("SELECT c.relkind FROM pg_catalog.pg_class c "
                                "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
                                "WHERE n.nspname=? AND c.relname=?", (self.schema, table)).fetchone()
            if found is None or found[0] != "r":
                _reject("store_schema_mismatch")
        if ([tuple(row) for row in raw.execute("SELECT version,sha256 FROM airline_agent_schema ORDER BY version")]
                != [(1, _SCHEMA_SHA)] or
                [tuple(row) for row in raw.execute("SELECT version,sha256 FROM airline_queue_schema ORDER BY version")]
                != [(1, _QUEUE_SHA)]):
            _reject("store_schema_mismatch")
        history = raw.execute("SELECT version,ddl_sha256,catalog_sha256 FROM airline_pg_queue_schema ORDER BY version").fetchall()
        if (len(history) != 1 or history[0][0] != _PG_VERSION
                or history[0][1] != _PG_DDL_SHA):
            _reject("store_schema_mismatch")
        actual = self._catalog(raw)
        if (history[0][2] != actual or
                (self._catalog_sha256 is not None and self._catalog_sha256 != actual)):
            _reject("store_schema_mismatch")
        return actual

    def _initialize_postgres(self, create):
        with self._connection() as raw:
            try:
                self._lock(raw)
                exists = raw.execute("SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname=?",
                                     (self.schema,)).fetchone() is not None
                if create:
                    if exists:
                        _reject("store_schema_exists")
                    raw.execute('CREATE SCHEMA "' + self.schema + '"')
                    raw.execute('REVOKE ALL ON SCHEMA "' + self.schema + '" FROM PUBLIC')
                    self._search_path(raw)
                    for statement in _PG_DDL.split(";"):
                        if statement.strip():
                            raw.execute(statement)
                    raw.execute("INSERT INTO airline_agent_schema VALUES(1,?)", (_SCHEMA_SHA,))
                    raw.execute("INSERT INTO airline_queue_schema VALUES(1,?)", (_QUEUE_SHA,))
                    catalog = self._catalog(raw)
                    raw.execute("INSERT INTO airline_pg_queue_schema VALUES(?,?,?)",
                                (_PG_VERSION, _PG_DDL_SHA, catalog))
                else:
                    if not exists:
                        _reject("store_schema_missing")
                    self._search_path(raw)
                self._catalog_sha256 = self._validate_schema(raw)
                raw.commit()
            except BaseException:
                raw.rollback()
                raise
        self._initialized = True

    @contextmanager
    def _transaction(self):
        if not self._initialized:
            _reject("store_unavailable")
        if getattr(self._pg_local, "raw", None) is not None:
            _reject("nested_store_transaction")
        with self._connection() as raw:
            try:
                self._lock(raw)
                self._search_path(raw)
                self._validate_schema(raw)
                self._pg_local.raw = raw
                try:
                    yield raw
                    raw.commit()
                except AgentStoreError as error:
                    # Preserve deadline/late-response fencing committed by the
                    # frozen state machine, even while rejecting the caller.
                    raw.commit() if error._persist_rejection else raw.rollback()
                    raise
                except BaseException:
                    raw.rollback()
                    raise
            except BaseException:
                # Rollback is harmless after a successful persisted rejection.
                raw.rollback()
                raise
            finally:
                self._pg_local.raw = None

    def _now(self):
        raw = getattr(self._pg_local, "raw", None)
        if raw is None:
            return self._server_clock()
        # clock_timestamp is evaluated AFTER acquiring the ledger lock; now()
        # would instead return a transaction-start time preceding lock waits.
        row = raw.execute("SELECT extract(epoch FROM pg_catalog.clock_timestamp())").fetchone()
        try:
            value = float(row[0])
        except (TypeError, ValueError, OverflowError, IndexError):
            _reject("clock_unavailable")
        if not math.isfinite(value) or value < 0:
            _reject("clock_unavailable")
        return value

    def _server_clock(self):
        if getattr(self._pg_local, "raw", None) is not None:
            return self._now()
        with self._transaction():
            return self._now()


class PostgresQueuedAgentController(QueuedAgentController):
    """Same fixture graph/host gates, with explicit PG capability boundaries."""

    def __init__(self, service, store, **kwargs):
        if not isinstance(store, PostgresQueueStore):
            _reject("postgres_queue_store_required")
        super().__init__(service, store, **kwargs)

    def capabilities(self):
        result = super().capabilities()
        result.update(
            queue_backend="postgresql-schema-advisory-lock",
            execution_mode="durable-queue-postgresql",
            ledger_concurrency="schema-wide serial short transactions",
            lease_clock="postgresql-clock_timestamp-after-ledger-lock",
            business_queue_atomic=False,
            automatic_lost_work_retry=False,
            distributed_acceptance="shared PostgreSQL adapter; deployment acceptance is a separate test",
        )
        return result
