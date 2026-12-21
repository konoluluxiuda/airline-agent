"""Fresh, private local airline demo state; no upstream execution or model calls.

Only the captured public tau2-bench DB/policy/license are accepted as seed data.
The DB is a simulated benchmark snapshot, not a live airline reservation system.
The scenario clock is separate from setup time and is not a policy effective date.
SQLite is an explicitly selected reference mode; PostgreSQL needs separate setup
and real-backend verification. This module never reads another project's config.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
from uuid import uuid4

from .contracts import HOST_RULE_VERSION, POLICY_SHA256, POLICY_VERSION
from .repository import MIGRATION, SQLiteRepository
from .service import AirlineService


PROJECT_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_ROOT = PROJECT_ROOT / "runtime"
UPSTREAM_COMMIT = "c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4"
CAPTURE_PATH = "evidence/data-first-audit-20261114/capture-manifest.json"
SOURCE_FILES = {
    "db": {"path": "reference/data-first-audit-20261114/tau/data/tau2/domains/airline/db.json",
           "sha256": "1af9fea6e03ca7ca15a22bb3fcaf3e351393e3fc9070b6777947da8996f7531b",
           "bytes": 7042725},
    "policy": {"path": "reference/data-first-audit-20261114/tau/data/tau2/domains/airline/policy.md",
               "sha256": POLICY_SHA256, "bytes": 7676},
    "license": {"path": "reference/data-first-audit-20261114/tau/LICENSE",
                "sha256": "e67c5aa0074dfcaefd3c3a1aedb94cb539234aecd15d5a972574e3200e6252fe",
                "bytes": 1072},
}
DEMO_ORDERS = {"traveler-charge": "0BMOWC", "traveler-refund": "00GMVN",
               "traveler-basic": "1KUOX2"}
ACCOUNT_ROLES = {**{alias: "traveler" for alias in DEMO_ORDERS},
                 "operator": "operator", "viewer": "viewer"}
STATE_FILE = "state.json"
CREDENTIALS_FILE = "credentials.json"
DATABASE_FILE = "airline.sqlite3"
LICENSE_FILE = "LICENSE.tau2-bench"
RESERVED_PORTS = frozenset({7896, 7934, 3037, 3038, 18180, 18182, 18186, 18189, 18190})


class SetupError(RuntimeError):
    """Safe setup code without raw configuration, DB content or credentials."""


@dataclass(frozen=True)
class LocalState:
    path: Path
    workspace: str
    metadata: dict
    token_hashes: dict


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def state_path(value, *, must_exist=False, create_runtime=False):
    """Accept only a direct, nonsymlink runtime/airline-* child in this project."""
    try:
        proposed = Path(value)
        if not proposed.is_absolute():
            proposed = PROJECT_ROOT / proposed
        # Do not normalize away traversal or symlinks before checking location.
        if proposed.parent != RUNTIME_ROOT or re.fullmatch(r"airline-[A-Za-z0-9][A-Za-z0-9_-]{0,63}", proposed.name) is None:
            raise SetupError("state_must_be_new_airline_child_of_project_runtime")
        try:
            parent_info = RUNTIME_ROOT.lstat()
        except FileNotFoundError:
            if not create_runtime:
                raise SetupError("state_runtime_parent_missing") from None
            try:
                RUNTIME_ROOT.mkdir(mode=0o700, exist_ok=False)
            except FileExistsError:
                # Recheck the created path with lstat instead of following it.
                pass
            parent_info = RUNTIME_ROOT.lstat()
        if (not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != os.getuid()
                or stat.S_IMODE(parent_info.st_mode) & 0o022 or proposed.is_symlink()):
            raise SetupError("state_symlink_or_parent_not_allowed")
        if proposed.resolve(strict=False).parent != RUNTIME_ROOT.resolve(strict=True):
            raise SetupError("state_outside_project_runtime")
        if must_exist:
            info = proposed.stat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise SetupError("state_directory_must_be_private_and_owned")
        return proposed
    except (OSError, TypeError, ValueError):
        raise SetupError("state_path_unavailable") from None


def _private_bytes(path):
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise SetupError("state_file_must_be_private_regular_and_owned")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            return handle.read()
    except OSError:
        raise SetupError("state_file_unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _private_write(path, body):
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        raise SetupError("private_state_write_failed") from None


def validate_sources():
    """Return only source facts and provenance after fixed commit/SHA validation."""
    try:
        captured = json.loads((PROJECT_ROOT / CAPTURE_PATH).read_bytes())
        if captured["upstream_revisions"]["tau2-bench"] != UPSTREAM_COMMIT:
            raise SetupError("source_commit_mismatch")
        raw, provenance = {}, {}
        for key, expected in SOURCE_FILES.items():
            path = PROJECT_ROOT / expected["path"]
            if path.is_symlink() or not path.is_file():
                raise SetupError("fixed_source_missing_or_symlink")
            value = path.read_bytes()
            digest = hashlib.sha256(value).hexdigest()
            matching = [row for row in captured["files"] if row.get("path") == expected["path"]]
            if (len(matching) != 1 or matching[0].get("result") != "captured"
                    or matching[0].get("sha256") != expected["sha256"]
                    or matching[0].get("bytes") != expected["bytes"]
                    or "/" + UPSTREAM_COMMIT + "/" not in matching[0].get("url", "")
                    or digest != expected["sha256"] or len(value) != expected["bytes"]):
                raise SetupError("fixed_source_hash_or_capture_mismatch")
            raw[key] = value
            provenance[key] = {**expected, "url": matching[0]["url"]}
        db = json.loads(raw["db"])
        if ({key: len(db[key]) for key in ("users", "reservations", "flights")}
                != {"users": 500, "reservations": 2000, "flights": 300}
                or sum(len(flight["dates"]) for flight in db["flights"].values()) != 9000):
            raise SetupError("fixed_source_shape_mismatch")
        return db, raw["policy"].decode("utf-8"), raw["license"], provenance
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        raise SetupError("fixed_source_validation_failed") from None


def initialize_state(value):
    """Create a new demo only, refusing any existing state directory.

    A failed partial initialization remains isolated and is never auto-overwritten.
    No raw token is returned or printed. Read this instance's private credentials
    file locally when using the authenticated page.
    """
    # Source validation is read-only and precedes creating a missing runtime.
    db, policy_text, license_bytes, provenance = validate_sources()
    path = state_path(value, create_runtime=True)
    if path.exists():
        raise SetupError("state_already_exists_init_refused")
    instance_id = uuid4().hex
    workspace = "airline-" + instance_id
    accounts, actors, credentials = {}, {}, {}
    for alias, role in ACCOUNT_ROLES.items():
        actor_id = alias + "-" + uuid4().hex
        order_id = DEMO_ORDERS.get(alias)
        owner_id = db["reservations"][order_id]["user_id"] if order_id else None
        accounts[alias] = {"actor_id": actor_id, "role": role, "owner_id": owner_id,
                           "source_reservation_id": order_id}
        actors[actor_id] = {"role": role, "owner_id": owner_id}
        credentials[alias] = {"actor_id": actor_id, "token": secrets.token_urlsafe(32)}
    try:
        path.mkdir(mode=0o700, exist_ok=False)
    except FileExistsError:
        raise SetupError("state_already_exists_init_refused") from None
    except OSError:
        raise SetupError("private_state_directory_create_failed") from None
    repository = SQLiteRepository(path / DATABASE_FILE)
    service = AirlineService(repository, workspace=workspace)
    service.seed_snapshot(db, policy_text, actors)
    metadata = {
        "format_version": 1, "kind": "airline-a1-local", "status": "ready",
        "instance_id": instance_id, "workspace": workspace,
        "storage_mode": "sqlite-reference", "runtime_mode": "deterministic_business_only",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "database_file": DATABASE_FILE, "credentials_file": CREDENTIALS_FILE,
        "license_file": LICENSE_FILE, "accounts": accounts,
        "upstream_commit": UPSTREAM_COMMIT, "sources": provenance,
        "policy_version": POLICY_VERSION, "host_rule_version": HOST_RULE_VERSION,
        "scenario_clock": {"value": "2024-05-15 15:00:00 EST",
                           "kind": "benchmark_scenario_clock_not_effective_date"},
        "effective_from": None, "effective_to": None,
        "data_kind": "public_simulated_benchmark_snapshot_not_live_airline",
        "seed_counts": {"profiles": 500, "reservations": 2000, "flight_instances": 9000,
                        "members": len(accounts), "policies": 1},
        "limitations": ["No autonomous Agent or model provider is configured.",
                        "SQLite serializes writes; this is not PostgreSQL acceptance.",
                        "Source orders are development/demo facts, not unseen evaluation labels.",
                        "No real airline, real money or real-time seat availability is connected."],
    }
    _private_write(path / LICENSE_FILE, license_bytes)
    _private_write(path / CREDENTIALS_FILE, _json_bytes({
        "format_version": 1, "instance_id": instance_id, "workspace": workspace,
        "accounts": credentials,
    }))
    # Write the ready marker last, after both the seed transaction and credentials.
    _private_write(path / STATE_FILE, _json_bytes(metadata))
    return load_state(path)


def load_state(value):
    """Read only this new instance's private files; no DB mutation or service start."""
    path = state_path(value, must_exist=True)
    try:
        metadata = json.loads(_private_bytes(path / STATE_FILE))
        credentials = json.loads(_private_bytes(path / CREDENTIALS_FILE))
        if (metadata.get("format_version") != 1 or metadata.get("kind") != "airline-a1-local"
                or metadata.get("status") != "ready"
                or metadata.get("storage_mode") != "sqlite-reference"
                or metadata.get("runtime_mode") != "deterministic_business_only"
                or metadata.get("database_file") != DATABASE_FILE
                or metadata.get("credentials_file") != CREDENTIALS_FILE
                or metadata.get("license_file") != LICENSE_FILE
                or metadata.get("upstream_commit") != UPSTREAM_COMMIT
                or metadata.get("policy_version") != POLICY_VERSION
                or metadata.get("host_rule_version") != HOST_RULE_VERSION
                or re.fullmatch(r"[a-f0-9]{32}", metadata.get("instance_id", "")) is None
                or metadata.get("workspace") != "airline-" + metadata["instance_id"]
                or credentials.get("format_version") != 1
                or credentials.get("instance_id") != metadata["instance_id"]
                or credentials.get("workspace") != metadata["workspace"]
                or set(metadata["accounts"]) != set(ACCOUNT_ROLES)
                or set(credentials["accounts"]) != set(ACCOUNT_ROLES)):
            raise SetupError("state_marker_or_credentials_mismatch")
        token_hashes = {}
        actor_ids = set()
        for alias, role in ACCOUNT_ROLES.items():
            account = metadata["accounts"][alias]
            credential = credentials["accounts"][alias]
            actor_id = account["actor_id"]
            token = credential["token"]
            if (account["role"] != role or account.get("source_reservation_id") != DEMO_ORDERS.get(alias)
                    or re.fullmatch(re.escape(alias) + r"-[a-f0-9]{32}", actor_id) is None
                    or credential["actor_id"] != actor_id or actor_id in actor_ids
                    or not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None):
                raise SetupError("state_account_or_token_invalid")
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
            if digest in token_hashes:
                raise SetupError("duplicate_state_token")
            actor_ids.add(actor_id)
            token_hashes[digest] = actor_id
        if hashlib.sha256(_private_bytes(path / LICENSE_FILE)).hexdigest() != SOURCE_FILES["license"]["sha256"]:
            raise SetupError("state_license_mismatch")
        source_db, _, _, provenance = validate_sources()
        if metadata["sources"] != provenance:
            raise SetupError("state_source_provenance_mismatch")
        _validate_database_readonly(path, metadata, source_db)
        return LocalState(path, metadata["workspace"], metadata, token_hashes)
    except (ValueError, TypeError, KeyError):
        raise SetupError("state_structure_invalid") from None


def _snapshot_signature(path):
    """Refuse uncheckpointed WAL instead of silently ignoring it as immutable.

    SQLite mode=ro alone can create WAL/SHM sidecars. The immutable reader below
    does not write them, but is safe here only for a stable, checkpointed file.
    Any pending WAL/journal or changing signature requires an idle-state retry.
    """
    signature = []
    for suffix in ("", "-wal", "-shm", "-journal"):
        item = path / (DATABASE_FILE + suffix)
        try:
            info = item.lstat()
        except FileNotFoundError:
            if not suffix:
                raise SetupError("state_database_missing") from None
            signature.append((suffix, None))
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise SetupError("state_file_must_be_private_regular_and_owned")
        if suffix in {"-wal", "-journal"} and info.st_size:
            raise SetupError("storage_state_busy")
        signature.append((suffix, info.st_dev, info.st_ino, info.st_size,
                          info.st_mtime_ns, info.st_ctime_ns))
    return tuple(signature)


def _validate_database_readonly(path, metadata, source_db):
    """Verify only an existing DB, without initialize(), migration or SQL writes."""
    before = _snapshot_signature(path)
    required = {
        "airline_entities": {"workspace", "kind", "entity_id", "owner_id", "version", "data_json"},
        "airline_members": {"workspace", "actor_id", "role", "owner_id", "active"},
        "airline_operations": {"workspace", "operation_key", "actor_id", "quote_id", "digest", "receipt_id"},
        "airline_audit": {"workspace", "event_id", "event", "data_json", "created_at_ns"},
        "airline_schema_migrations": {"version", "sha256"},
    }
    connection = None
    try:
        # Path.as_uri quotes URI-significant characters. immutable avoids even
        # sidecar creation; nonempty WAL was explicitly refused above.
        connection = sqlite3.connect((path / DATABASE_FILE).as_uri() + "?mode=ro&immutable=1",
                                     uri=True, timeout=2, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        integrity = [tuple(row) for row in connection.execute("PRAGMA integrity_check")]
        if integrity != [("ok",)]:
            raise SetupError("state_database_integrity_failed")
        tables = {row["name"] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        for table, columns in required.items():
            if table not in tables:
                raise SetupError("state_database_schema_mismatch")
            # table is a compile-time whitelist entry, never caller SQL.
            actual = {row["name"] for row in connection.execute("PRAGMA table_info(" + table + ")")}
            if not columns.issubset(actual):
                raise SetupError("state_database_schema_mismatch")
        history = [tuple(row) for row in connection.execute("SELECT version,sha256 FROM airline_schema_migrations ORDER BY version")]
        if history != [(1, hashlib.sha256(MIGRATION.read_bytes()).hexdigest())]:
            raise SetupError("state_database_migration_mismatch")
        workspace = metadata["workspace"]
        row = connection.execute("SELECT version,data_json FROM airline_entities WHERE workspace=? AND kind='policy' AND entity_id='active'", (workspace,)).fetchone()
        if row is None or row["version"] < 1:
            raise SetupError("state_database_policy_mismatch")
        policy = json.loads(row["data_json"])
        if (not isinstance(policy, dict) or policy.get("active") is not True
                or policy.get("policy_version") != POLICY_VERSION
                or policy.get("sha256") != POLICY_SHA256
                or not isinstance(policy.get("text"), str)
                or hashlib.sha256(policy["text"].encode("utf-8")).hexdigest() != POLICY_SHA256):
            raise SetupError("state_database_policy_mismatch")
        for alias, expected_role in ACCOUNT_ROLES.items():
            account = metadata["accounts"][alias]
            order_id = DEMO_ORDERS.get(alias)
            expected_owner = source_db["reservations"][order_id]["user_id"] if order_id else None
            row = connection.execute("SELECT role,owner_id,active FROM airline_members WHERE workspace=? AND actor_id=?", (workspace, account["actor_id"])).fetchone()
            if (account.get("owner_id") != expected_owner or row is None
                    or row["role"] != expected_role or row["owner_id"] != expected_owner
                    or row["active"] != 1):
                raise SetupError("state_database_membership_mismatch")
            if order_id:
                row = connection.execute("SELECT owner_id,data_json FROM airline_entities WHERE workspace=? AND kind='reservation' AND entity_id=?", (workspace, order_id)).fetchone()
                if row is None or row["owner_id"] != expected_owner:
                    raise SetupError("state_database_demo_owner_mismatch")
                reservation = json.loads(row["data_json"])
                if (not isinstance(reservation, dict) or reservation.get("reservation_id") != order_id
                        or reservation.get("user_id") != expected_owner):
                    raise SetupError("state_database_demo_owner_mismatch")
        # Do not compare current bookings, balances or seats with their seed
        # values: legitimate committed business updates must remain loadable.
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError):
        raise SetupError("state_database_invalid_or_unavailable") from None
    finally:
        if connection is not None:
            connection.close()
    if _snapshot_signature(path) != before:
        raise SetupError("storage_state_busy")


def validate_port(port):
    if type(port) is not int or not 1024 <= port <= 65535 or port in RESERVED_PORTS:
        raise SetupError("explicit_independent_unprivileged_port_required")
    return port


def bind_listener(port):
    """Reserve a checked loopback socket; pass it to uvicorn to avoid a bind race."""
    port = validate_port(port)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Permit immediate restart after our own closed connections enter
        # TIME_WAIT; SO_REUSEPORT is deliberately not enabled.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(128)
        listener.set_inheritable(True)
        return listener
    except OSError:
        listener.close()
        raise SetupError("independent_loopback_port_unavailable") from None
