"""Private, instance-wide provider-attempt and conservative cost bookkeeping.

No provider, network, secret, prompt or response body is handled here. A reserve
is charged BEFORE a possible physical request; a crash before sending can thus
overcount, never grant another request. Unknown outcomes keep the full bound and
are never automatically retried, refunded or reconciled from a late response.

Costs are integer microUSD, rounded upward per attempt. This is a peak-rate
estimate under the explicit fixed-model/token/rate assumptions, NOT a provider
invoice or authorization to spend. The independent Agent ledger still controls
per-run/request model and tool budgets.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from uuid import uuid4


MODEL = "deepseek-flash"
CONTEXT_INPUT_TOKEN_LIMIT = 1_048_576
DEFAULT_MAX_OUTPUT_TOKENS = 1024
_INPUT_RATE = Decimal("0.30")
_CACHED_RATE = Decimal("0.006")
_OUTPUT_RATE = Decimal("1.20")
PRICING = {
    "snapshot_date": "2026-11-15", "currency": "USD",
    "unit": "USD per 1000000 tokens",
    "input_cache_miss": "0.30", "input_cache_hit": "0.006", "output": "1.20",
    "estimate_kind": "peak_unit_rate_estimate_not_provider_invoice",
}
_ASSUMPTIONS = [
    "Only the exact configured deepseek-flash model and fixed peak rates apply.",
    "Each physical request has at most 1048576 input tokens and the configured output-token cap.",
    "No other charge, tax, foreign-exchange fee or provider price change is included.",
    "Every possible physical attempt must reserve first; no automatic retry or refund is allowed.",
    "Reservations may count a crash before actual HTTP dispatch; counters are a conservative authorization bound.",
    "Usage is trusted normalized provider metadata; this estimate is not a provider invoice.",
]

_META_SQL = """CREATE TABLE airline_provider_schema (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL,
 schema_sha256 TEXT NOT NULL, workspace TEXT NOT NULL, configuration_json TEXT NOT NULL
)"""
_ATTEMPT_SQL = """CREATE TABLE airline_provider_attempts (
 sequence INTEGER PRIMARY KEY,
 attempt_id TEXT NOT NULL UNIQUE, actor_id TEXT NOT NULL, request_id TEXT NOT NULL,
 run_id TEXT NOT NULL, dispatch_id TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL CHECK(state IN ('reserved_unknown','unknown','settled')),
 reserved_microusd INTEGER NOT NULL CHECK(reserved_microusd>0),
 charged_microusd INTEGER NOT NULL CHECK(charged_microusd>=0 AND charged_microusd<=reserved_microusd),
 input_tokens INTEGER, output_tokens INTEGER, cached_input_tokens INTEGER,
 provider_request_id TEXT, response_model TEXT,
 outcome TEXT, reason TEXT, completion_sha256 TEXT,
 reserved_at_ns INTEGER NOT NULL, finished_at_ns INTEGER
)"""
_INDEX_SQL = "CREATE INDEX airline_provider_run ON airline_provider_attempts(actor_id,run_id,sequence)"
_STATEMENTS = (_META_SQL, _ATTEMPT_SQL, _INDEX_SQL)
_SCHEMA_SHA = hashlib.sha256(";\n".join(_STATEMENTS).encode()).hexdigest()


def _normal_sql(value):
    return re.sub(r"\s+", " ", value.strip().rstrip(";").strip())


_EXPECTED_SQL = {re.search(r"(?:TABLE|INDEX) ([a-z_]+)", sql).group(1): _normal_sql(sql)
                 for sql in _STATEMENTS}


class ProviderBudgetError(RuntimeError):
    """Safe stable codes only, without paths, SQL or untrusted provider text."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _require(condition, code="invalid_argument"):
    if not condition:
        raise ProviderBudgetError(code)


def _id(value):
    _require(type(value) is str and 1 <= len(value) <= 128 and value == value.strip()
             and not any(ord(char) < 32 or ord(char) == 127 for char in value))
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ProviderBudgetError("invalid_argument") from None
    return value


def _code(value):
    _require(type(value) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) is not None)
    return value


def estimate_microusd(input_tokens, output_tokens, cached_input_tokens=0):
    """Pure integer/Decimal peak estimate, ceil once after summing token costs."""
    _require(all(type(value) is int and value >= 0 for value in (input_tokens, output_tokens, cached_input_tokens))
             and cached_input_tokens <= input_tokens
             and input_tokens <= CONTEXT_INPUT_TOKEN_LIMIT and output_tokens <= DEFAULT_MAX_OUTPUT_TOKENS)
    value = ((input_tokens - cached_input_tokens) * _INPUT_RATE
             + cached_input_tokens * _CACHED_RATE + output_tokens * _OUTPUT_RATE)
    return int(value.to_integral_value(rounding=ROUND_CEILING))


DEFAULT_RESERVATION_MICROUSD = estimate_microusd(CONTEXT_INPUT_TOKEN_LIMIT, DEFAULT_MAX_OUTPUT_TOKENS)


class ProviderBudgetStore:
    def __init__(self, path, *, workspace, max_attempts=8, max_cost_microusd=3_000_000,
                 model=MODEL, max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS):
        self._configure(path, workspace, max_attempts, max_cost_microusd, model, max_output_tokens)
        self._initialize()

    def _configure(self, path, workspace, max_attempts, max_cost_microusd, model, max_output_tokens):
        _require(str(path) != ":memory:", "independent_file_required")
        try:
            self.path = Path(path).absolute()
        except (TypeError, ValueError, OSError):
            raise ProviderBudgetError("invalid_argument") from None
        _require(".." not in self.path.parts, "private_store_required")
        self.workspace = _id(workspace)
        _require(type(max_attempts) is int and 1 <= max_attempts <= 1_000_000)
        _require(type(max_cost_microusd) is int and 1 <= max_cost_microusd <= 9_000_000_000_000_000)
        _require(type(model) is str and model == MODEL, "unsupported_model")
        _require(type(max_output_tokens) is int and 1 <= max_output_tokens <= DEFAULT_MAX_OUTPUT_TOKENS)
        self.max_attempts, self.max_cost_microusd = max_attempts, max_cost_microusd
        self.model, self.max_output_tokens = model, max_output_tokens
        self.reservation_microusd = estimate_microusd(CONTEXT_INPUT_TOKEN_LIMIT, max_output_tokens)
        self._configuration = {
            "model": model, "max_attempts": max_attempts, "max_cost_microusd": max_cost_microusd,
            "input_token_limit": CONTEXT_INPUT_TOKEN_LIMIT, "max_output_tokens": max_output_tokens,
            "reservation_microusd": self.reservation_microusd, "pricing": PRICING,
        }
        self._configuration_json = json.dumps(self._configuration, sort_keys=True, separators=(",", ":"))

    def _no_symlinks(self):
        # Reject every symlink component, including symlinked ancestors. Parents
        # above the private instance directory may be public but not redirected.
        current = self.path
        while current != current.parent:
            _require(not current.is_symlink(), "private_store_required")
            current = current.parent

    def _private(self, *, file_required=True):
        self._no_symlinks()
        parent = self.path.parent.stat()
        _require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == os.getuid()
                 and stat.S_IMODE(parent.st_mode) == 0o700, "private_parent_required")
        if file_required:
            info = self.path.lstat()
            _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                     and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                     "private_store_required")

    def _companions(self, *, reject_present=False):
        # SQLite may open these names on its own. Inspect only their directory
        # entries, never follow/read a companion symlink or another file's body.
        expected = {self.path.name + suffix for suffix in ("-wal", "-shm", "-journal")}
        candidates = set(expected)
        candidates.update(path.name for path in self.path.parent.iterdir()
                          if path.name.startswith(self.path.name + "-mj"))
        for name in sorted(candidates):
            path = self.path.parent / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                     and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                     "private_store_required")
            _require(not reject_present, "provider_store_busy")

    @staticmethod
    def _stat_signature(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _readonly_signature(self):
        self._private()
        self._companions(reject_present=True)
        descriptor = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            initial = os.fstat(descriptor)
            _require(self._stat_signature(initial) == self._stat_signature(self.path.lstat()),
                     "provider_store_changed")
            digest, header = hashlib.sha256(), b""
            while True:
                block = os.read(descriptor, 64 * 1024)
                if not block:
                    break
                if not header:
                    header = block[:100]
                digest.update(block)
            _require(self._stat_signature(initial) == self._stat_signature(os.fstat(descriptor)),
                     "provider_store_changed")
            _require(len(header) >= 100 and header[:16] == b"SQLite format 3\x00", "provider_store_unavailable")
            # Header bytes 18/19 are SQLite's write/read file-format versions:
            # 2 selects WAL. Immutable reads must never ignore a live WAL view.
            _require(header[18:20] == b"\x01\x01", "provider_store_busy")
            self._companions(reject_present=True)
            return self._stat_signature(initial), digest.hexdigest()
        finally:
            os.close(descriptor)

    @staticmethod
    def _database_error(error):
        code = (getattr(error, "sqlite_errorcode", 0) or 0) & 255
        return ProviderBudgetError("provider_store_busy" if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                                   else "provider_store_unavailable")

    def _connect(self, *, readonly=False, immutable=False):
        self._private()
        self._companions(reject_present=immutable)
        suffix = "?mode=ro&immutable=1" if immutable else "?mode=ro" if readonly else "?mode=rw"
        raw = sqlite3.connect(self.path.as_uri() + suffix,
                              uri=True, isolation_level=None, timeout=2)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA busy_timeout=2000")
        if readonly:
            raw.execute("PRAGMA query_only=ON")
        return raw

    def _verify(self, raw):
        actual = {row["name"]: _normal_sql(row["sql"])
                  for row in raw.execute("SELECT name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' AND sql IS NOT NULL")}
        _require(actual == _EXPECTED_SQL, "provider_schema_mismatch")
        metadata = [tuple(row) for row in raw.execute(
            "SELECT singleton,version,schema_sha256,workspace,configuration_json FROM airline_provider_schema")]
        _require(metadata == [(1, 1, _SCHEMA_SHA, self.workspace, self._configuration_json)],
                 "provider_configuration_mismatch")
        _require([tuple(row) for row in raw.execute("PRAGMA quick_check")] == [("ok",)], "provider_store_unavailable")
        attempts = list(raw.execute("SELECT * FROM airline_provider_attempts ORDER BY sequence"))
        _require(len(attempts) <= self.max_attempts, "provider_accounting_mismatch")
        total, request_owners, run_scopes = 0, {}, {}
        for row in attempts:
            _require(row["reserved_microusd"] == self.reservation_microusd, "provider_accounting_mismatch")
            request_owners.setdefault(row["request_id"], row["actor_id"])
            run_scopes.setdefault(row["run_id"], (row["actor_id"], row["request_id"]))
            _require(request_owners[row["request_id"]] == row["actor_id"]
                     and run_scopes[row["run_id"]] == (row["actor_id"], row["request_id"]), "provider_accounting_mismatch")
            if row["state"] == "settled":
                usage = {key: row[key] for key in ("input_tokens", "output_tokens", "cached_input_tokens")}
                _require(self._usage_error(usage) is None and row["response_model"] == self.model,
                         "provider_accounting_mismatch")
                _require(row["charged_microusd"] == estimate_microusd(**usage), "provider_accounting_mismatch")
            else:
                _require(row["charged_microusd"] == self.reservation_microusd, "provider_accounting_mismatch")
            total += row["charged_microusd"]
        _require(total <= self.max_cost_microusd, "provider_accounting_mismatch")

    def _initialize(self):
        raw = None
        try:
            self._no_symlinks()
            self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            self._private(file_required=False)
            created = False
            try:
                descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except FileExistsError:
                pass
            else:
                os.close(descriptor)
                created = True
            raw = self._connect()
            raw.execute("BEGIN IMMEDIATE")
            if created:
                for statement in _STATEMENTS:
                    raw.execute(statement)
                raw.execute("INSERT INTO airline_provider_schema VALUES(1,1,?,?,?)",
                            (_SCHEMA_SHA, self.workspace, self._configuration_json))
            self._verify(raw)
            raw.commit()
            # DELETE journals avoid creating new WAL/SHM companions during a
            # read-only launcher check. Short BEGIN IMMEDIATE transactions are
            # sufficient for the deliberately tiny independent ledger.
        except ProviderBudgetError:
            if raw is not None:
                raw.rollback()
            raise
        except sqlite3.Error as error:
            if raw is not None:
                raw.rollback()
            raise self._database_error(error) from None
        except OSError:
            raise ProviderBudgetError("provider_store_unavailable") from None
        finally:
            if raw is not None:
                raw.close()

    @contextmanager
    def _transaction(self, *, readonly=False):
        raw = None
        try:
            raw = self._connect(readonly=readonly)
            raw.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            self._verify(raw)
            yield raw
            raw.commit()
        except sqlite3.Error as error:
            if raw is not None:
                raw.rollback()
            raise self._database_error(error) from None
        except OSError:
            if raw is not None:
                raw.rollback()
            raise ProviderBudgetError("provider_store_unavailable") from None
        except BaseException:
            if raw is not None:
                raw.rollback()
            raise
        finally:
            if raw is not None:
                raw.close()

    @classmethod
    def check(cls, path, *, workspace, max_attempts=8, max_cost_microusd=3_000_000,
              model=MODEL, max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS):
        """Validate an existing private ledger/configuration without any write."""
        store = cls.__new__(cls)
        store._configure(path, workspace, max_attempts, max_cost_microusd, model, max_output_tokens)
        raw = None
        try:
            before = store._readonly_signature()
            try:
                raw = store._connect(readonly=True, immutable=True)
                raw.execute("BEGIN")
                store._verify(raw)
                result = store._summary(raw)
                raw.commit()
            finally:
                if raw is not None:
                    raw.close()
                # Even an exceptional verification must not hide replacement
                # or a concurrent writer. No SQLite recovery/checkpoint occurs.
                after = store._readonly_signature()
                _require(before == after, "provider_store_changed")
            return result
        except sqlite3.Error as error:
            raise store._database_error(error) from None
        except OSError:
            raise ProviderBudgetError("provider_store_unavailable") from None

    def _summary(self, raw):
        rows = list(raw.execute("SELECT state,charged_microusd FROM airline_provider_attempts"))
        settled = sum(row["charged_microusd"] for row in rows if row["state"] == "settled")
        held = sum(row["charged_microusd"] for row in rows if row["state"] != "settled")
        return {
            "workspace": self.workspace, "model": self.model, "currency_unit": "microUSD",
            "max_attempts": self.max_attempts, "attempts_reserved": len(rows),
            "attempts_remaining": self.max_attempts - len(rows),
            "max_cost_microusd": self.max_cost_microusd, "charged_microusd": settled + held,
            "settled_estimate_microusd": settled, "unresolved_reserved_microusd": held,
            "remaining_microusd": self.max_cost_microusd - settled - held,
            "attempt_reservation_microusd": self.reservation_microusd,
            "pending_attempts": sum(row["state"] == "reserved_unknown" for row in rows),
            "unknown_attempts": sum(row["state"] == "unknown" for row in rows),
            "settled_attempts": sum(row["state"] == "settled" for row in rows),
            "input_token_limit": CONTEXT_INPUT_TOKEN_LIMIT, "max_output_tokens": self.max_output_tokens,
            "pricing": dict(PRICING), "bound_assumptions": list(_ASSUMPTIONS),
            "spending_authorized_by_store": False, "automatic_retry": False,
        }

    def summary(self):
        with self._transaction(readonly=True) as raw:
            return self._summary(raw)

    @staticmethod
    def _projection(row):
        keys = ("attempt_id", "actor_id", "request_id", "run_id", "dispatch_id", "state",
                "reserved_microusd", "charged_microusd", "provider_request_id", "response_model",
                "outcome", "reason", "reserved_at_ns", "finished_at_ns")
        return {key: row[key] for key in keys} | {
            "usage": ({key: row[key] for key in ("input_tokens", "output_tokens", "cached_input_tokens")}
                      if row["state"] == "settled" else None),
            "currency_unit": "microUSD", "estimate_is_provider_invoice": False,
        }

    @staticmethod
    def _attempt(raw, attempt_id):
        row = raw.execute("SELECT * FROM airline_provider_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        _require(row is not None, "attempt_not_found")
        return row

    def reserve(self, actor_id, request_id, run_id, dispatch_id):
        actor_id, request_id, run_id, dispatch_id = map(_id, (actor_id, request_id, run_id, dispatch_id))
        with self._transaction() as raw:
            _require(raw.execute("SELECT 1 FROM airline_provider_attempts WHERE dispatch_id=?", (dispatch_id,)).fetchone() is None,
                     "duplicate_dispatch_do_not_replay")
            owner = raw.execute("SELECT actor_id FROM airline_provider_attempts WHERE request_id=? LIMIT 1", (request_id,)).fetchone()
            _require(owner is None or owner["actor_id"] == actor_id, "access_denied")
            run = raw.execute("SELECT actor_id,request_id FROM airline_provider_attempts WHERE run_id=? LIMIT 1", (run_id,)).fetchone()
            _require(run is None or (run["actor_id"], run["request_id"]) == (actor_id, request_id), "access_denied")
            summary = self._summary(raw)
            _require(summary["attempts_remaining"] > 0, "provider_attempt_budget")
            _require(summary["remaining_microusd"] >= self.reservation_microusd, "provider_cost_budget")
            attempt_id = uuid4().hex
            raw.execute("""INSERT INTO airline_provider_attempts
                (attempt_id,actor_id,request_id,run_id,dispatch_id,state,reserved_microusd,charged_microusd,reserved_at_ns)
                VALUES(?,?,?,?,?,'reserved_unknown',?,?,?)""",
                        (attempt_id, actor_id, request_id, run_id, dispatch_id,
                         self.reservation_microusd, self.reservation_microusd, time.time_ns()))
            return self._projection(self._attempt(raw, attempt_id))

    def _usage_error(self, usage):
        if usage is None:
            return "provider_usage_missing"
        if (type(usage) is not dict or set(usage) != {"input_tokens", "output_tokens", "cached_input_tokens"}
                or not all(type(value) is int and value >= 0 for value in usage.values())
                or usage["cached_input_tokens"] > usage["input_tokens"]
                or usage["input_tokens"] > CONTEXT_INPUT_TOKEN_LIMIT
                or usage["output_tokens"] > self.max_output_tokens):
            return "provider_usage_invalid"
        return None

    def complete(self, attempt_id, *, usage, request_id=None, response_model=None, outcome="received"):
        attempt_id, outcome = _id(attempt_id), _code(outcome)
        # Only a hash of the bounded completion envelope is stored, never raw
        # arbitrary usage fields, provider model strings or response content.
        try:
            envelope = json.dumps({"usage": usage, "request_id": request_id, "response_model": response_model,
                                   "outcome": outcome}, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
            raise ProviderBudgetError("invalid_completion") from None
        _require(len(envelope) <= 8192, "invalid_completion")
        fingerprint = hashlib.sha256(envelope).hexdigest()
        safe_request = (request_id is None or type(request_id) is str
                        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", request_id) is not None)
        reason = ("provider_model_missing" if response_model is None else
                  "provider_model_mismatch" if response_model != self.model else
                  "provider_request_id_invalid" if not safe_request else self._usage_error(usage))
        with self._transaction() as raw:
            row = self._attempt(raw, attempt_id)
            if row["completion_sha256"] is not None:
                _require(row["completion_sha256"] == fingerprint, "completion_conflict")
                return self._projection(row)
            _require(row["state"] == "reserved_unknown", "attempt_unknown_do_not_settle")
            if reason:
                raw.execute("""UPDATE airline_provider_attempts SET state='unknown',outcome=?,reason=?,
                    completion_sha256=?,provider_request_id=?,response_model=?,finished_at_ns=? WHERE attempt_id=?""",
                            (outcome, reason, fingerprint, request_id if safe_request else None,
                             self.model if response_model == self.model else None, time.time_ns(), attempt_id))
            else:
                cost = estimate_microusd(**usage)
                raw.execute("""UPDATE airline_provider_attempts SET state='settled',charged_microusd=?,
                    input_tokens=?,output_tokens=?,cached_input_tokens=?,provider_request_id=?,response_model=?,
                    outcome=?,completion_sha256=?,finished_at_ns=? WHERE attempt_id=?""",
                            (cost, usage["input_tokens"], usage["output_tokens"], usage["cached_input_tokens"],
                             request_id, response_model, outcome, fingerprint, time.time_ns(), attempt_id))
            return self._projection(self._attempt(raw, attempt_id))

    def mark_unknown(self, attempt_id, code):
        attempt_id, code = _id(attempt_id), _code(code)
        with self._transaction() as raw:
            row = self._attempt(raw, attempt_id)
            _require(row["state"] != "settled", "attempt_already_settled")
            if row["state"] == "unknown":
                _require(row["reason"] == code, "completion_conflict")
                return self._projection(row)
            raw.execute("UPDATE airline_provider_attempts SET state='unknown',reason=?,finished_at_ns=? WHERE attempt_id=?",
                        (code, time.time_ns(), attempt_id))
            return self._projection(self._attempt(raw, attempt_id))

    def attempts_for_run(self, actor_id, run_id):
        actor_id, run_id = _id(actor_id), _id(run_id)
        with self._transaction(readonly=True) as raw:
            rows = list(raw.execute("SELECT * FROM airline_provider_attempts WHERE run_id=? ORDER BY sequence", (run_id,)))
            _require(all(row["actor_id"] == actor_id for row in rows), "access_denied")
            return [self._projection(row) for row in rows]
