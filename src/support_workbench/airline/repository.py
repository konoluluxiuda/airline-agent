"""Independent airline storage with one contract for SQLite and PostgreSQL.

SQLite is a file-based reference using BEGIN IMMEDIATE for every mutation, which
serializes the entire file. PostgreSQL serializes writers per workspace with an
advisory transaction lock and additionally locks rows read by a write transaction.
Neither implementation claims fine-grained throughput or supplies authorization:
the service checks trusted membership/ownership inside the transaction.

Both adapters require explicit initialize(), preserve owners on CAS updates, and
roll back propagated exceptions. No model/network work belongs inside a database
transaction. PostgreSQL is an optional lazy dependency, using an explicit DSN and
a dedicated airline_* schema; this module never reads existing project config.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4


KINDS = frozenset({"profile", "reservation", "flight", "request", "quote", "confirmation", "receipt", "ledger", "policy"})
MIGRATION = Path(__file__).resolve().parents[3] / "migrations/airline_001.sql"
_MIGRATION_TABLE = """CREATE TABLE IF NOT EXISTS airline_schema_migrations (
    version INTEGER PRIMARY KEY, sha256 TEXT NOT NULL)"""


class StorageError(RuntimeError):
    """Safe, stable code only; backend errors and DSNs never become its text."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class StorageConflict(StorageError):
    pass


class StorageUnavailable(StorageError):
    pass


class StorageInvalid(StorageError):
    pass


def _identifier(value, name, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise StorageInvalid("invalid_" + name)
    return value


def _kind(value):
    if not isinstance(value, str) or value not in KINDS:
        raise StorageInvalid("invalid_entity_kind")
    return value


def _limit(value):
    if type(value) is not int or not 1 <= value <= 1000:
        raise StorageInvalid("invalid_limit")
    return value


def _json_data(value):
    if not isinstance(value, dict):
        raise StorageInvalid("entity_data_must_be_json_object")
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, OverflowError):
        raise StorageInvalid("invalid_json_data") from None


def _decoded(value):
    try:
        result = json.loads(value)
    except (ValueError, TypeError):
        raise StorageUnavailable("corrupt_stored_json") from None
    if not isinstance(result, dict):
        raise StorageUnavailable("corrupt_stored_json")
    return result


def _record(row):
    if row is None:
        return None
    return {"id": row["entity_id"], "kind": row["kind"], "owner_id": row["owner_id"],
            "version": row["version"], "data": _decoded(row["data_json"])}


def _sqlite_error(exc):
    if isinstance(exc, sqlite3.IntegrityError):
        return StorageConflict("storage_integrity_conflict")
    code = getattr(exc, "sqlite_errorcode", 0) or 0
    if code & 255 in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
        return StorageConflict("storage_busy_no_automatic_retry")
    return StorageUnavailable("storage_unavailable_outcome_may_be_unknown")


def _pg_error(exc, driver):
    if isinstance(exc, (driver.errors.LockNotAvailable, driver.errors.QueryCanceled,
                        driver.errors.DeadlockDetected, driver.errors.SerializationFailure)):
        return StorageConflict("storage_busy_no_automatic_retry")
    if isinstance(exc, driver.IntegrityError):
        return StorageConflict("storage_integrity_conflict")
    return StorageUnavailable("storage_unavailable_outcome_may_be_unknown")


def _workspace_key(schema, workspace):
    data = json.dumps(["airline-a1", schema, workspace], separators=(",", ":")).encode("utf-8")
    return int.from_bytes(hashlib.sha256(data).digest()[:8], "big", signed=True)


class Transaction:
    """Workspace-bound internal repository operations; no arbitrary SQL API."""

    def __init__(self, execute, workspace, write, *, postgres=False):
        self._execute = execute
        self.workspace = workspace
        self.write = write
        self._postgres = postgres
        self._active = True

    def _check(self, *, write=False):
        if not self._active:
            raise StorageInvalid("transaction_closed")
        if write and not self.write:
            raise StorageInvalid("write_transaction_required")

    def _lock(self):
        return " FOR UPDATE" if self._postgres and self.write else ""

    def member(self, actor_id):
        self._check()
        actor_id = _identifier(actor_id, "actor_id")
        row = self._execute("SELECT role,owner_id,active FROM airline_members WHERE workspace=? AND actor_id=?" + self._lock(),
                            (self.workspace, actor_id)).fetchone()
        return None if row is None else {"role": row["role"], "owner_id": row["owner_id"], "active": bool(row["active"])}

    def put_member(self, actor_id, role, owner_id=None, active=True):
        self._check(write=True)
        actor_id = _identifier(actor_id, "actor_id")
        role = _identifier(role, "role")
        owner_id = _identifier(owner_id, "owner_id", optional=True)
        if type(active) is not bool:
            raise StorageInvalid("invalid_member_active")
        self._execute("""INSERT INTO airline_members(workspace,actor_id,role,owner_id,active) VALUES(?,?,?,?,?)
            ON CONFLICT(workspace,actor_id) DO UPDATE SET role=excluded.role,owner_id=excluded.owner_id,active=excluded.active""",
            (self.workspace, actor_id, role, owner_id, int(active)))

    def get(self, kind, id):
        self._check()
        kind, id = _kind(kind), _identifier(id, "entity_id")
        row = self._execute("SELECT entity_id,kind,owner_id,version,data_json FROM airline_entities WHERE workspace=? AND kind=? AND entity_id=?" + self._lock(),
                            (self.workspace, kind, id)).fetchone()
        return _record(row)

    def list(self, kind, owner_id=None, limit=1000, after_id=None):
        self._check()
        kind, limit = _kind(kind), _limit(limit)
        owner_id = _identifier(owner_id, "owner_id", optional=True)
        after_id = _identifier(after_id, "after_id", optional=True)
        query = "SELECT entity_id,kind,owner_id,version,data_json FROM airline_entities WHERE workspace=? AND kind=?"
        parameters = [self.workspace, kind]
        if owner_id is not None:
            query += " AND owner_id=?"
            parameters.append(owner_id)
        if after_id is not None:
            query += " AND entity_id>?"
            parameters.append(after_id)
        query += " ORDER BY entity_id LIMIT ?"
        parameters.append(limit)
        query += self._lock()
        return [_record(row) for row in self._execute(query, tuple(parameters)).fetchall()]

    def insert(self, kind, id, data, owner_id=None):
        self._check(write=True)
        kind, id = _kind(kind), _identifier(id, "entity_id")
        owner_id = _identifier(owner_id, "owner_id", optional=True)
        body = _json_data(data)
        self._execute("INSERT INTO airline_entities(workspace,kind,entity_id,owner_id,version,data_json) VALUES(?,?,?,?,1,?)",
                      (self.workspace, kind, id, owner_id, body))
        return {"id": id, "kind": kind, "owner_id": owner_id, "version": 1, "data": _decoded(body)}

    def update(self, kind, id, data, expected_version):
        self._check(write=True)
        kind, id = _kind(kind), _identifier(id, "entity_id")
        if type(expected_version) is not int or expected_version < 1:
            raise StorageInvalid("invalid_expected_version")
        body = _json_data(data)
        changed = self._execute("""UPDATE airline_entities SET data_json=?,version=version+1
            WHERE workspace=? AND kind=? AND entity_id=? AND version=?""",
            (body, self.workspace, kind, id, expected_version)).rowcount
        if changed != 1:
            raise StorageConflict("entity_version_conflict")
        return self.get(kind, id)

    def operation(self, key):
        self._check()
        key = _identifier(key, "operation_key")
        row = self._execute("SELECT operation_key,actor_id,quote_id,digest,receipt_id FROM airline_operations WHERE workspace=? AND operation_key=?" + self._lock(),
                            (self.workspace, key)).fetchone()
        if row is None:
            return None
        return {"key": row["operation_key"], "actor_id": row["actor_id"], "quote_id": row["quote_id"],
                "digest": row["digest"], "receipt_id": row["receipt_id"]}

    def add_operation(self, key, actor_id, quote_id, digest, receipt_id):
        self._check(write=True)
        values = tuple(_identifier(value, name) for value, name in ((key, "operation_key"), (actor_id, "actor_id"),
                       (quote_id, "quote_id"), (digest, "digest"), (receipt_id, "receipt_id")))
        self._execute("INSERT INTO airline_operations(workspace,operation_key,actor_id,quote_id,digest,receipt_id) VALUES(?,?,?,?,?,?)",
                      (self.workspace, *values))

    def audit(self, event, data):
        self._check(write=True)
        event = _identifier(event, "audit_event")
        body, event_id, created_at = _json_data(data), uuid4().hex, time.time_ns()
        self._execute("INSERT INTO airline_audit(workspace,event_id,event,data_json,created_at_ns) VALUES(?,?,?,?,?)",
                      (self.workspace, event_id, event, body, created_at))
        return {"id": event_id, "event": event, "data": _decoded(body), "created_at_ns": created_at}

    def events(self, limit=100):
        self._check()
        limit = _limit(limit)
        rows = self._execute("""SELECT event_id,event,data_json,created_at_ns FROM airline_audit
            WHERE workspace=? ORDER BY created_at_ns DESC,event_id ASC LIMIT ?""", (self.workspace, limit)).fetchall()
        return [{"id": row["event_id"], "event": row["event"], "data": _decoded(row["data_json"]),
                 "created_at_ns": row["created_at_ns"]} for row in rows]


def _migrate(execute):
    try:
        body = MIGRATION.read_text(encoding="utf-8")
    except OSError:
        raise StorageUnavailable("airline_migration_unavailable") from None
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    execute(_MIGRATION_TABLE)
    history = execute("SELECT version,sha256 FROM airline_schema_migrations ORDER BY version").fetchall()
    if history:
        if len(history) != 1 or history[0]["version"] != 1 or history[0]["sha256"] != digest:
            raise StorageConflict("airline_migration_history_mismatch")
        return
    # This controlled file contains plain CREATE statements only, no functions
    # or SQL strings containing semicolons. Never interpolate user SQL here.
    for statement in body.split(";"):
        if statement.strip():
            execute(statement)
    execute("INSERT INTO airline_schema_migrations(version,sha256) VALUES(1,?)", (digest,))


class SQLiteRepository:
    """File-based local reference; each transaction opens its own connection."""

    def __init__(self, path):
        if str(path) == ":memory:":
            raise StorageInvalid("file_based_sqlite_required")
        try:
            self.path = Path(path).absolute()
        except (TypeError, ValueError):
            raise StorageInvalid("invalid_sqlite_path") from None
        self._initialized = False

    def _connect(self):
        if self.path.is_symlink():
            raise StorageInvalid("sqlite_symlink_not_allowed")
        raw = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute("PRAGMA busy_timeout=2000")
        return raw

    @staticmethod
    def _executor(raw):
        def execute(query, parameters=()):
            try:
                return raw.execute(query, parameters)
            except sqlite3.Error as exc:
                raise _sqlite_error(exc) from None
        return execute

    def initialize(self):
        raw = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.path.is_symlink():
                raise StorageInvalid("sqlite_symlink_not_allowed")
            try:
                descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(descriptor)
            raw = self._connect()
            raw.execute("PRAGMA journal_mode=WAL")
            raw.execute("BEGIN IMMEDIATE")
            try:
                _migrate(self._executor(raw))
                raw.commit()
            except BaseException:
                raw.rollback()
                raise
            self._initialized = True
        except sqlite3.Error as exc:
            raise _sqlite_error(exc) from None
        except OSError:
            raise StorageUnavailable("sqlite_state_unavailable") from None
        finally:
            if raw is not None:
                raw.close()

    @contextmanager
    def transaction(self, workspace, write=False):
        workspace = _identifier(workspace, "workspace")
        if type(write) is not bool:
            raise StorageInvalid("invalid_write_flag")
        if not self._initialized:
            raise StorageInvalid("repository_not_initialized")
        raw, tx = None, None
        try:
            raw = self._connect()
            if not write:
                raw.execute("PRAGMA query_only=ON")
            raw.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            tx = Transaction(self._executor(raw), workspace, write)
            try:
                yield tx
                raw.commit()
            except BaseException:
                raw.rollback()
                raise
        except sqlite3.Error as exc:
            raise _sqlite_error(exc) from None
        finally:
            if tx is not None:
                tx._active = False
            if raw is not None:
                raw.close()


class PostgresRepository:
    """Explicit-DSN adapter targeting an independent, restricted schema name.

    Real PostgreSQL contract validation must be run separately. Availability of
    this adapter is not evidence that a server was started or tests passed.
    """

    def __init__(self, dsn, schema):
        if not isinstance(dsn, str) or not dsn.strip():
            raise StorageInvalid("explicit_postgres_dsn_required")
        if not isinstance(schema, str) or not re.fullmatch(r"airline_[a-z0-9_]{1,48}", schema):
            raise StorageInvalid("invalid_airline_schema")
        self._dsn = dsn
        self.schema = schema
        self._initialized = False

    @contextmanager
    def _connection(self):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError:
            raise StorageUnavailable("postgres_driver_unavailable") from None
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row, connect_timeout=3,
                options="-c search_path= -c statement_timeout=5000 -c lock_timeout=2000 -c idle_in_transaction_session_timeout=5000") as raw:
                yield raw, psycopg
        except psycopg.Error as exc:
            raise _pg_error(exc, psycopg) from None

    @staticmethod
    def _executor(raw, driver):
        def execute(query, parameters=()):
            try:
                return raw.execute(query.replace("?", "%s"), parameters or None)
            except driver.Error as exc:
                raise _pg_error(exc, driver) from None
        return execute

    def initialize(self):
        with self._connection() as (raw, driver):
            from psycopg import sql
            execute = self._executor(raw, driver)
            execute("SELECT pg_advisory_xact_lock(?)", (_workspace_key(self.schema, "__schema_migration__"),))
            raw.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
            raw.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(sql.Identifier(self.schema)))
            _migrate(execute)
        self._initialized = True

    @contextmanager
    def transaction(self, workspace, write=False):
        workspace = _identifier(workspace, "workspace")
        if type(write) is not bool:
            raise StorageInvalid("invalid_write_flag")
        if not self._initialized:
            raise StorageInvalid("repository_not_initialized")
        with self._connection() as (raw, driver):
            from psycopg import sql
            execute = self._executor(raw, driver)
            if not write:
                execute("SET TRANSACTION READ ONLY")
            raw.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(sql.Identifier(self.schema)))
            if write:
                execute("SELECT pg_advisory_xact_lock(?)", (_workspace_key(self.schema, workspace),))
            tx = Transaction(execute, workspace, write, postgres=True)
            try:
                yield tx
            finally:
                tx._active = False
