"""Persistent, bounded local Agent dispatch facts, independent of A1 storage.

The host supplies trusted scope and checks live business authorization/revision.
This store never invokes a model, a tool or a graph. SQLite BEGIN IMMEDIATE
serializes short bookkeeping transactions across instances. Reserved calls stay
charged; cancellation/deadline/recovery fence late responses without redispatch.
The separate business service remains the authority for booking and confirmation.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from uuid import uuid4


RUN_MODELS = 4
RUN_TOOLS = 6
REQUEST_MODELS = 12
REQUEST_TOOLS = 18
DEADLINE_SECONDS = 60
RESULT_BYTES = 100 * 1024
TRANSCRIPT_BYTES = 120 * 1024
TERMINAL_STATES = frozenset({"proposal_ready", "needs_info", "completed", "failed", "limit", "cancelled", "unknown"})
SUCCESS_STATES = frozenset({"proposal_ready", "needs_info", "completed"})
LIMITS = {"run_models": RUN_MODELS, "run_tools": RUN_TOOLS,
          "request_models": REQUEST_MODELS, "request_tools": REQUEST_TOOLS,
          "deadline_seconds": DEADLINE_SECONDS}

_SCHEMA = """
CREATE TABLE airline_agent_requests (
 workspace TEXT NOT NULL, request_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 revision INTEGER NOT NULL CHECK(revision>=1),
 models INTEGER NOT NULL DEFAULT 0 CHECK(models BETWEEN 0 AND 12),
 tools INTEGER NOT NULL DEFAULT 0 CHECK(tools BETWEEN 0 AND 18),
 PRIMARY KEY(workspace,request_id)
);
CREATE TABLE airline_agent_runs (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT,
 workspace TEXT NOT NULL, run_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 request_id TEXT NOT NULL, revision INTEGER NOT NULL, start_key TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('running','proposal_ready','needs_info','completed','failed','limit','cancelled','unknown')),
 started_at REAL NOT NULL, deadline_at REAL NOT NULL, finished_at REAL,
 reason TEXT NOT NULL DEFAULT '',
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
 sequence INTEGER PRIMARY KEY AUTOINCREMENT,
 workspace TEXT NOT NULL, run_id TEXT NOT NULL, dispatch_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('model','tool')),
 state TEXT NOT NULL CHECK(state IN ('reserved_unknown','completed')),
 reserved_at REAL NOT NULL, completed_at REAL,
 result_json TEXT, result_sha256 TEXT, result_bytes INTEGER,
 discarded_at REAL, discard_reason TEXT, discard_count INTEGER NOT NULL DEFAULT 0,
 UNIQUE(workspace,dispatch_id),
 FOREIGN KEY(workspace,run_id) REFERENCES airline_agent_runs(workspace,run_id)
);
CREATE UNIQUE INDEX airline_agent_one_pending
 ON airline_agent_dispatches(workspace,run_id) WHERE state='reserved_unknown';
CREATE TABLE airline_agent_events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
 workspace TEXT NOT NULL, run_id TEXT NOT NULL, event TEXT NOT NULL,
 at REAL NOT NULL, data_json TEXT NOT NULL,
 FOREIGN KEY(workspace,run_id) REFERENCES airline_agent_runs(workspace,run_id)
)
"""
_SCHEMA_SHA = hashlib.sha256(_SCHEMA.encode("utf-8")).hexdigest()
_TABLES = {"airline_agent_schema", "airline_agent_requests", "airline_agent_runs",
           "airline_agent_dispatches", "airline_agent_events"}
_META_SQL = "CREATE TABLE airline_agent_schema(version INTEGER PRIMARY KEY,sha256 TEXT NOT NULL)"


def _normalized_sql(value):
    return re.sub(r"\s+", " ", value.strip().rstrip(";").strip())


_EXPECTED_SQL = {"airline_agent_schema": _normalized_sql(_META_SQL)}
for _statement in _SCHEMA.split(";"):
    if _statement.strip():
        _match = re.match(r"CREATE(?: UNIQUE)? (?:TABLE|INDEX) ([a-z_]+)", _statement.strip())
        _EXPECTED_SQL[_match.group(1)] = _normalized_sql(_statement)


class AgentStoreError(RuntimeError):
    """Safe codes only; no raw SQLite errors, provider content or file paths."""

    def __init__(self, code):
        self.code = code
        self._persist_rejection = False
        super().__init__(code)


def _reject(code, *, persist=False):
    error = AgentStoreError(code)
    error._persist_rejection = persist
    raise error


def _id(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 128
            or value != value.strip() or any(ord(char) < 32 for char in value)):
        _reject("invalid_argument")
    try:
        value.encode("utf-8")
    except UnicodeError:
        _reject("invalid_argument")
    return value


def _revision(value):
    if type(value) is not int or not 1 <= value <= 9223372036854775807:
        _reject("invalid_argument")
    return value


def _json(value, maximum, too_large):
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
        body = text.encode("utf-8")
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        _reject("invalid_argument")
    if len(body) > maximum:
        _reject(too_large)
    return text, hashlib.sha256(body).hexdigest(), len(body)


def _decoded(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        _reject("store_unavailable")


class AgentStore:
    def __init__(self, path, *, clock=time.time):
        if str(path) == ":memory:":
            _reject("independent_file_required")
        try:
            self.path = Path(path).absolute()
        except (TypeError, ValueError):
            _reject("invalid_argument")
        if not callable(clock):
            _reject("invalid_argument")
        self.clock = clock
        self._initialize()

    def _now(self):
        try:
            value = self.clock()
            if type(value) not in (int, float):
                _reject("clock_unavailable")
            value = float(value)
        except Exception:
            _reject("clock_unavailable")
        if not math.isfinite(value) or value < 0:
            _reject("clock_unavailable")
        return value

    def _connect(self):
        if self.path.is_symlink():
            _reject("private_store_required")
        # Creation belongs only to the O_EXCL setup path. Runtime operations
        # must not create an empty ledger if a file was removed after startup.
        raw = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                              timeout=2, isolation_level=None)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute("PRAGMA busy_timeout=2000")
        return raw

    @staticmethod
    def _sqlite_error(error):
        code = (getattr(error, "sqlite_errorcode", 0) or 0) & 255
        return AgentStoreError("store_busy" if code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
                               else "store_unavailable")

    def _initialize(self):
        raw = None
        created = False
        try:
            self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            if self.path.parent.is_symlink() or self.path.is_symlink():
                _reject("private_store_required")
            try:
                descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(descriptor)
                created = True
            info = self.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
                _reject("private_store_required")
            raw = self._connect()
            raw.execute("BEGIN IMMEDIATE")
            tables = {row["name"] for row in raw.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if tables and "airline_agent_schema" not in tables:
                _reject("store_database_not_independent")
            if not created:
                # An existing empty/truncated/deleted ledger is not a new one.
                # Rebuilding it would silently reset accumulated call budgets.
                if tables != _TABLES:
                    _reject("store_schema_mismatch")
                history = [tuple(row) for row in raw.execute("SELECT version,sha256 FROM airline_agent_schema ORDER BY version")]
                if history != [(1, _SCHEMA_SHA)]:
                    _reject("store_schema_mismatch")
                actual = {row["name"]: _normalized_sql(row["sql"])
                          for row in raw.execute("SELECT name,sql FROM sqlite_schema WHERE type IN ('table','index') AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL")}
                if actual != _EXPECTED_SQL:
                    _reject("store_schema_mismatch")
                if [tuple(row) for row in raw.execute("PRAGMA quick_check")] != [("ok",)] or raw.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    _reject("store_unavailable")
            else:
                if tables:
                    _reject("store_schema_mismatch")
                raw.execute(_META_SQL)
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        raw.execute(statement)
                raw.execute("INSERT INTO airline_agent_schema(version,sha256) VALUES(1,?)", (_SCHEMA_SHA,))
            raw.commit()
            raw.execute("PRAGMA journal_mode=WAL")
        except AgentStoreError:
            if raw is not None:
                raw.rollback()
            raise
        except sqlite3.Error as error:
            if raw is not None:
                raw.rollback()
            raise self._sqlite_error(error) from None
        except OSError:
            _reject("store_unavailable")
        finally:
            if raw is not None:
                raw.close()

    @contextmanager
    def _transaction(self):
        raw = None
        try:
            raw = self._connect()
            raw.execute("BEGIN IMMEDIATE")
            try:
                yield raw
                raw.commit()
            except AgentStoreError as error:
                # Deadline fences and discarded-response metadata must survive
                # rejection. Ordinary invalid requests roll back all mutation.
                raw.commit() if error._persist_rejection else raw.rollback()
                raise
            except BaseException:
                raw.rollback()
                raise
        except sqlite3.Error as error:
            raise self._sqlite_error(error) from None
        except OSError:
            _reject("store_unavailable")
        finally:
            if raw is not None:
                raw.close()

    def _event(self, raw, run, event, at, data):
        raw.execute("INSERT INTO airline_agent_events(event_id,workspace,run_id,event,at,data_json) VALUES(?,?,?,?,?,?)",
                    (uuid4().hex, run["workspace"], run["run_id"], event, at,
                     json.dumps(data, sort_keys=True, separators=(",", ":"))))

    @staticmethod
    def _request(raw, workspace, actor_id, request_id):
        row = raw.execute("SELECT * FROM airline_agent_requests WHERE workspace=? AND request_id=?", (workspace, request_id)).fetchone()
        if row is not None and row["actor_id"] != actor_id:
            _reject("access_denied")
        return row

    @staticmethod
    def _run(raw, workspace, actor_id, run_id):
        row = raw.execute("SELECT * FROM airline_agent_runs WHERE workspace=? AND actor_id=? AND run_id=?", (workspace, actor_id, run_id)).fetchone()
        if row is None:
            _reject("access_denied")
        return row

    @staticmethod
    def _pending(raw, run):
        return raw.execute("SELECT * FROM airline_agent_dispatches WHERE workspace=? AND run_id=? AND state='reserved_unknown'", (run["workspace"], run["run_id"])).fetchone()

    def _terminate(self, raw, run, state, reason, at, action_json=None, transcript_json=None):
        raw.execute("UPDATE airline_agent_runs SET state=?,reason=?,finished_at=?,action_json=?,transcript_json=? WHERE workspace=? AND run_id=? AND state='running'",
                    (state, reason, at, action_json, transcript_json, run["workspace"], run["run_id"]))
        self._event(raw, run, "run_finished", at, {"state": state, "reason": reason})
        return self._run(raw, run["workspace"], run["actor_id"], run["run_id"])

    def _expire(self, raw, run, at):
        if run["state"] == "running" and at >= run["deadline_at"]:
            run = self._terminate(raw, run, "unknown" if self._pending(raw, run) else "limit", "deadline_exceeded", at)
        return run

    def _active(self, raw, run, at):
        run = self._expire(raw, run, at)
        if run["state"] != "running":
            _reject("run_not_active", persist=True)
        request = self._request(raw, run["workspace"], run["actor_id"], run["request_id"])
        if request is None or request["revision"] != run["revision"]:
            self._terminate(raw, run, "cancelled", "request_revised", at)
            _reject("stale_revision", persist=True)
        return run, request

    def _projection(self, raw, run, *, created=False):
        request = self._request(raw, run["workspace"], run["actor_id"], run["request_id"])
        if request is None:
            _reject("store_unavailable")
        dispatches = raw.execute("SELECT dispatch_id,kind,state,reserved_at,completed_at,result_bytes,discarded_at,discard_reason,discard_count FROM airline_agent_dispatches WHERE workspace=? AND run_id=? ORDER BY sequence", (run["workspace"], run["run_id"])).fetchall()
        events = raw.execute("SELECT event_id,event,at,data_json FROM airline_agent_events WHERE workspace=? AND run_id=? ORDER BY sequence DESC LIMIT 100", (run["workspace"], run["run_id"])).fetchall()
        return {
            "run_id": run["run_id"], "workspace": run["workspace"], "actor_id": run["actor_id"],
            "request_id": run["request_id"], "revision": run["revision"], "state": run["state"],
            "started_at": run["started_at"], "deadline_at": run["deadline_at"],
            "finished_at": run["finished_at"], "reason": run["reason"], "created": created,
            "model_calls": run["models"], "tool_calls": run["tools"],
            "request_model_calls": request["models"], "request_tool_calls": request["tools"],
            "counters": {"models": run["models"], "tools": run["tools"],
                         "total_models": request["models"], "total_tools": request["tools"]},
            "limits": dict(LIMITS), "dispatches": [dict(row) for row in dispatches],
            "events": [{"event_id": row["event_id"], "event": row["event"], "at": row["at"],
                        "data": _decoded(row["data_json"])} for row in reversed(events)],
            "action": _decoded(run["action_json"]) if run["state"] != "running" and run["action_json"] is not None else None,
            "transcript": _decoded(run["transcript_json"]) if run["state"] != "running" and run["transcript_json"] is not None else None,
        }

    def start(self, workspace, actor_id, request_id, revision, start_key):
        workspace, actor_id, request_id, start_key = map(_id, (workspace, actor_id, request_id, start_key))
        revision = _revision(revision)
        with self._transaction() as raw:
            at = self._now()
            request = self._request(raw, workspace, actor_id, request_id)
            old = raw.execute("SELECT * FROM airline_agent_runs WHERE workspace=? AND actor_id=? AND start_key=?", (workspace, actor_id, start_key)).fetchone()
            if old is not None:
                if (old["request_id"], old["revision"]) != (request_id, revision):
                    _reject("idempotency_conflict")
                return self._projection(raw, self._expire(raw, old, at))
            if request is not None and revision < request["revision"]:
                _reject("stale_revision")
            active = raw.execute("SELECT * FROM airline_agent_runs WHERE workspace=? AND request_id=? AND state='running'", (workspace, request_id)).fetchone()
            if active is not None:
                active = self._expire(raw, active, at)
                if active["state"] == "running":
                    if revision > active["revision"]:
                        self._terminate(raw, active, "cancelled", "request_revised", at)
                    else:
                        _reject("run_already_active")
            if request is None:
                raw.execute("INSERT INTO airline_agent_requests(workspace,request_id,actor_id,revision) VALUES(?,?,?,?)", (workspace, request_id, actor_id, revision))
            elif revision > request["revision"]:
                raw.execute("UPDATE airline_agent_requests SET revision=? WHERE workspace=? AND request_id=?", (revision, workspace, request_id))
            run_id = uuid4().hex
            raw.execute("INSERT INTO airline_agent_runs(workspace,run_id,actor_id,request_id,revision,start_key,state,started_at,deadline_at) VALUES(?,?,?,?,?,?,'running',?,?)",
                        (workspace, run_id, actor_id, request_id, revision, start_key, at, at + DEADLINE_SECONDS))
            run = self._run(raw, workspace, actor_id, run_id)
            self._event(raw, run, "run_started", at, {"revision": revision})
            return self._projection(raw, run, created=True)

    def get(self, workspace, actor_id, run_id):
        workspace, actor_id, run_id = map(_id, (workspace, actor_id, run_id))
        with self._transaction() as raw:
            run = self._run(raw, workspace, actor_id, run_id)
            return self._projection(raw, self._expire(raw, run, self._now()))

    def lookup_start(self, workspace, actor_id, request_id, revision, start_key):
        """Resolve a prior idempotent start without allocating work or budget."""
        workspace, actor_id, request_id, start_key = map(_id, (workspace, actor_id, request_id, start_key))
        revision = _revision(revision)
        with self._transaction() as raw:
            self._request(raw, workspace, actor_id, request_id)
            run = raw.execute("SELECT * FROM airline_agent_runs WHERE workspace=? AND actor_id=? AND start_key=?", (workspace, actor_id, start_key)).fetchone()
            if run is None:
                return None
            if (run["request_id"], run["revision"]) != (request_id, revision):
                _reject("idempotency_conflict")
            return self._projection(raw, self._expire(raw, run, self._now()))

    def current(self, workspace, actor_id, request_id, revision):
        workspace, actor_id, request_id = map(_id, (workspace, actor_id, request_id))
        revision = _revision(revision)
        with self._transaction() as raw:
            request = self._request(raw, workspace, actor_id, request_id)
            if request is None:
                return None
            run = raw.execute("SELECT * FROM airline_agent_runs WHERE workspace=? AND actor_id=? AND request_id=? AND revision=? ORDER BY sequence DESC LIMIT 1", (workspace, actor_id, request_id, revision)).fetchone()
            return None if run is None else self._projection(raw, self._expire(raw, run, self._now()))

    def reserve(self, workspace, actor_id, run_id, kind):
        workspace, actor_id, run_id = map(_id, (workspace, actor_id, run_id))
        if not isinstance(kind, str) or kind not in {"model", "tool"}:
            _reject("invalid_argument")
        with self._transaction() as raw:
            at = self._now()
            run, request = self._active(raw, self._run(raw, workspace, actor_id, run_id), at)
            if self._pending(raw, run):
                _reject("dispatch_pending")
            column = "models" if kind == "model" else "tools"
            run_limit = RUN_MODELS if kind == "model" else RUN_TOOLS
            request_limit = REQUEST_MODELS if kind == "model" else REQUEST_TOOLS
            if run[column] >= run_limit or request[column] >= request_limit:
                reason = ("run_" if run[column] >= run_limit else "request_") + kind + "_budget"
                self._terminate(raw, run, "limit", reason, at)
                _reject(reason, persist=True)
            # column is selected from two compile-time constants, never SQL input.
            raw.execute("UPDATE airline_agent_runs SET " + column + "=" + column + "+1 WHERE workspace=? AND run_id=?", (workspace, run_id))
            raw.execute("UPDATE airline_agent_requests SET " + column + "=" + column + "+1 WHERE workspace=? AND request_id=?", (workspace, run["request_id"]))
            dispatch_id = uuid4().hex
            raw.execute("INSERT INTO airline_agent_dispatches(workspace,run_id,dispatch_id,kind,state,reserved_at) VALUES(?,?,?,?,'reserved_unknown',?)", (workspace, run_id, dispatch_id, kind, at))
            self._event(raw, run, "dispatch_reserved", at, {"dispatch_id": dispatch_id, "kind": kind})
            return dispatch_id

    def complete(self, workspace, actor_id, run_id, dispatch_id, result):
        workspace, actor_id, run_id, dispatch_id = map(_id, (workspace, actor_id, run_id, dispatch_id))
        result_json, digest, size = _json(result, RESULT_BYTES, "result_too_large")
        with self._transaction() as raw:
            at = self._now()
            run = self._expire(raw, self._run(raw, workspace, actor_id, run_id), at)
            dispatch = raw.execute("SELECT * FROM airline_agent_dispatches WHERE workspace=? AND run_id=? AND dispatch_id=?", (workspace, run_id, dispatch_id)).fetchone()
            if dispatch is None:
                _reject("dispatch_mismatch", persist=run["state"] != "running")
            if run["state"] != "running":
                raw.execute("UPDATE airline_agent_dispatches SET discarded_at=?,discard_reason=?,discard_count=discard_count+1 WHERE workspace=? AND dispatch_id=?", (at, run["state"], workspace, dispatch_id))
                self._event(raw, run, "response_discarded", at, {"dispatch_id": dispatch_id, "reason": run["state"]})
                _reject("run_not_active", persist=True)
            run, _ = self._active(raw, run, at)
            if dispatch["state"] == "completed":
                if dispatch["result_sha256"] != digest:
                    _reject("dispatch_mismatch")
                return self._projection(raw, run)
            raw.execute("UPDATE airline_agent_dispatches SET state='completed',completed_at=?,result_json=?,result_sha256=?,result_bytes=? WHERE workspace=? AND dispatch_id=? AND state='reserved_unknown'", (at, result_json, digest, size, workspace, dispatch_id))
            self._event(raw, run, "dispatch_completed", at, {"dispatch_id": dispatch_id, "kind": dispatch["kind"], "result_bytes": size})
            return self._projection(raw, run)

    def finish(self, workspace, actor_id, run_id, state, action, transcript):
        workspace, actor_id, run_id = map(_id, (workspace, actor_id, run_id))
        if not isinstance(state, str) or state not in TERMINAL_STATES or (action is not None and not isinstance(action, dict)) or not isinstance(transcript, list):
            _reject("invalid_argument")
        action_json, _, _ = _json(action, RESULT_BYTES, "result_too_large")
        transcript_json, _, _ = _json(transcript, TRANSCRIPT_BYTES, "transcript_too_large")
        with self._transaction() as raw:
            at = self._now()
            run, _ = self._active(raw, self._run(raw, workspace, actor_id, run_id), at)
            if self._pending(raw, run) and state not in {"unknown", "cancelled"}:
                _reject("dispatch_pending")
            if state in SUCCESS_STATES and action is None:
                _reject("invalid_argument")
            run = self._terminate(raw, run, state, "host_finished", at, action_json, transcript_json)
            return self._projection(raw, run)

    def cancel(self, workspace, actor_id, run_id):
        workspace, actor_id, run_id = map(_id, (workspace, actor_id, run_id))
        with self._transaction() as raw:
            at = self._now()
            run = self._expire(raw, self._run(raw, workspace, actor_id, run_id), at)
            if run["state"] == "running":
                run = self._terminate(raw, run, "cancelled", "user_cancelled", at)
            return self._projection(raw, run)

    def recover(self, workspace):
        workspace = _id(workspace)
        with self._transaction() as raw:
            at = self._now()
            result = {"recovered": 0, "unknown": 0, "failed": 0, "run_ids": []}
            runs = raw.execute("SELECT * FROM airline_agent_runs WHERE workspace=? AND state='running' ORDER BY sequence", (workspace,)).fetchall()
            for run in runs:
                state = "unknown" if self._pending(raw, run) else "failed"
                self._terminate(raw, run, state, "startup_recovery", at)
                result["recovered"] += 1
                result[state] += 1
                result["run_ids"].append(run["run_id"])
            return result
