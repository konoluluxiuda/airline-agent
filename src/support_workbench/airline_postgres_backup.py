"""A13 same-host, offline, one-time physical relocation of an A12 fixture.

No database connection, role escalation, model call or automatic recovery. A
complete cleanly stopped PG16 cluster and four private application files form
one snapshot. Restore refuses a source that has advanced, retires its original
paths, and consumes this backup locally before exposing a target PGDATA/marker.
The owning OS user can bypass these fences; this is not cross-host anti-forking,
an authenticated archive, online backup, point-in-time recovery or encryption.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
from uuid import uuid4

from . import airline_postgres_state as state

ROOT = state.PROJECT_ROOT
RUNTIME = state.RUNTIME_ROOT
TOOLS = ROOT / "tools/airline-a11-postgres16"
BIN = TOOLS / "root/usr/lib/postgresql/16/bin"
STATE_FILES = frozenset({state.STATE_FILE, state.CONFIG_FILE, state.CREDENTIALS_FILE, state.LICENSE_FILE})
MAX_FILES = 8192
MAX_BYTES = 384 * 1024**2
MAX_FILE = 128 * 1024**2
KIND = "airline-a13-cold-physical-same-host"


class BackupError(ValueError):
    """Fixed public codes only; never interpolate paths, DSNs or exceptions."""


def _fail(code):
    raise BackupError(code)


def _json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _sync(path):
    descriptor = state._open_directory_chain(Path(path))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _directory(path):
    descriptor = state._open_directory_chain(Path(path))
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            _fail("backup_private_directory_required")
    finally:
        os.close(descriptor)


@contextmanager
def _file(path, *, maximum=MAX_FILE):
    parent = descriptor = None
    try:
        parent = state._open_directory_chain(Path(path).parent)
        # NONBLOCK avoids hanging if an invalid input is a FIFO.
        descriptor = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not 0 <= info.st_size <= maximum):
            _fail("backup_private_regular_file_required")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            yield stream, info
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if parent is not None:
            os.close(parent)


def _body(path, maximum=4 * 1024**2):
    with _file(path, maximum=maximum) as (stream, info):
        body = stream.read(maximum + 1)
        if len(body) != info.st_size or len(body) > maximum:
            _fail("backup_file_changed")
        return body


def _digest(path):
    with _file(path) as (stream, info):
        digest, count = hashlib.sha256(), 0
        while block := stream.read(1024 * 1024):
            count += len(block)
            if count > MAX_FILE:
                _fail("backup_size_limit")
            digest.update(block)
        after = os.fstat(stream.fileno())
        if count != info.st_size or (info.st_ino, info.st_size, info.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            _fail("backup_file_changed")
        return {"bytes": count, "sha256": digest.hexdigest()}


def _write(path, body):
    state._private_write(Path(path), body)


def _claim_restore(path, body):
    # The existing project runtime parent may be 0755. Do not chmod it (old
    # demos share that parent). The new receipt itself is private, exclusive,
    # non-following, and contains only custody paths, never secrets.
    parent = state._open_directory_chain(RUNTIME)
    descriptor = None
    try:
        info = os.fstat(parent)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            _fail("backup_runtime_parent_untrusted")
        descriptor = os.open(Path(path).name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent)
        with os.fdopen(descriptor, "wb") as output:
            descriptor = None
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
        os.fsync(parent)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def _replace(path, body):
    temporary = Path(path).with_name(Path(path).name + ".a13-new")
    _write(temporary, body)
    os.replace(temporary, path)


def _location(value, kind, *, exists=None):
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    pattern = (r"airline-a13-backup-[A-Za-z0-9][A-Za-z0-9_-]{0,45}" if kind == "backup"
               else r"airline-a12-[A-Za-z0-9][A-Za-z0-9_-]{0,50}")
    if path.parent != RUNTIME or ".." in path.parts or re.fullmatch(pattern, path.name) is None:
        _fail("backup_explicit_new_local_path_required")
    descriptor = state._open_directory_chain(RUNTIME)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            _fail("backup_runtime_parent_untrusted")
        present = os.path.lexists(path)
        if exists is False and present:
            _fail("backup_target_must_not_exist")
        if exists is True and not present:
            _fail("backup_source_missing")
        if present:
            _directory(path)
    finally:
        os.close(descriptor)
    return path


def _pgdata(value):
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    if path.name != "data":
        _fail("backup_explicit_pgdata_required")
    _location(path.parent, "state", exists=True)
    _directory(path)
    return path


def _tree(path):
    """Exact directories + regular files; no external tablespaces/WAL links."""
    _directory(path)
    files, directories, total = {}, [], 0
    pending = [Path(path)]
    while pending:
        current = pending.pop()
        for child in sorted(current.iterdir()):
            relative = child.relative_to(path).as_posix()
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode):
                _directory(child)
                directories.append(relative)
                pending.append(child)
            elif stat.S_ISREG(info.st_mode):
                files[relative] = _digest(child)
                total += files[relative]["bytes"]
            else:
                _fail("backup_links_or_special_files_forbidden")
            if len(files) + len(directories) > MAX_FILES or total > MAX_BYTES:
                _fail("backup_size_limit")
    return {"directories": sorted(directories), "files": files, "total_bytes": total}


def _app_tree(path):
    names = {entry.name for entry in path.iterdir()}
    if names - STATE_FILES - {"postgres-api.lock"} or not STATE_FILES <= names:
        _fail("backup_application_file_set_mismatch")
    return {name: _digest(path / name) for name in sorted(STATE_FILES)}


def _identity(path):
    config_body = _body(path / state.CONFIG_FILE, 256 * 1024)
    config = state._parse_config(config_body)
    metadata = json.loads(_body(path / state.STATE_FILE))
    credentials = json.loads(_body(path / state.CREDENTIALS_FILE))
    if (type(metadata) is not dict or type(credentials) is not dict
            or metadata.get("kind") != state.KIND or metadata.get("status") != "ready"
            or metadata.get("real_model_configured") is not False or metadata.get("provider_calls") != 0
            or re.fullmatch(r"[a-f0-9]{32}", str(metadata.get("instance_id"))) is None
            or metadata.get("workspace") != "airline-a12-" + metadata["instance_id"]
            or metadata.get("config_sha256") != hashlib.sha256(config_body).hexdigest()
            or metadata.get("business_schema") != config["business_schema"]
            or metadata.get("queue_schema") != config["queue_schema"]
            or credentials.get("instance_id") != metadata["instance_id"]
            or credentials.get("workspace") != metadata["workspace"]):
        _fail("backup_application_identity_mismatch")
    return config, metadata


def _environment():
    state._no_pg_environment()
    return {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C",
            "LD_LIBRARY_PATH": str(TOOLS / "root/usr/lib/x86_64-linux-gnu")}


def _command(program, *args):
    return subprocess.run([str(BIN / program), *map(str, args)], cwd=ROOT,
                          env=_environment(), capture_output=True, text=True, timeout=15)


def _stopped(path):
    if _body(path / "PG_VERSION", 32).strip() != b"16":
        _fail("backup_pg16_required")
    status = _command("pg_ctl", "-D", path, "status")
    if status.returncode != 3 or os.path.lexists(path / "postmaster.pid"):
        _fail("backup_clean_stopped_source_required")
    control = _command("pg_controldata", path)
    facts = dict(line.split(":", 1) for line in control.stdout.splitlines() if ":" in line)
    if control.returncode or facts.get("Database cluster state", "").strip() != "shut down":
        _fail("backup_clean_shutdown_required")
    return {"system_identifier": facts.get("Database system identifier", "").strip(),
            "control_version": facts.get("pg_control version number", "").strip(),
            "catalog_version": facts.get("Catalog version number", "").strip()}


def _compatibility():
    paths = [ROOT / "requirements/airline-agent.lock", ROOT / "src/support_workbench/airline_postgres.py",
             ROOT / "src/support_workbench/airline_postgres_state.py", Path(__file__),
             ROOT / "src/support_workbench/airline_queue.py", ROOT / "src/support_workbench/airline_queue_runtime.py",
             ROOT / "scripts/airline_postgres_web.py", ROOT / "scripts/airline_postgres_backup.py",
             BIN / "postgres", BIN / "pg_ctl", BIN / "pg_controldata"]
    paths += sorted((ROOT / "src/support_workbench/airline").glob("*.py"))
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


@contextmanager
def _lock(path, *, exclusive_new=False):
    parent = state._open_directory_chain(Path(path).parent)
    descriptor = None
    try:
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        if exclusive_new:
            flags |= os.O_EXCL
        descriptor = os.open(Path(path).name, flags, 0o600, dir_fd=parent)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            _fail("backup_lock_untrusted")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            _fail("backup_source_or_operation_busy")
        yield
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def _copy_file(source, target, entry):
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output, _file(source) as (stream, _):
        digest, count = hashlib.sha256(), 0
        while block := stream.read(1024 * 1024):
            count += len(block)
            if count > entry["bytes"]:
                _fail("backup_file_changed")
            digest.update(block)
            output.write(block)
        output.flush()
        os.fsync(output.fileno())
    if count != entry["bytes"] or digest.hexdigest() != entry["sha256"]:
        _fail("backup_file_changed")


def _copy_tree(source, target, tree):
    target.mkdir(mode=0o700)
    for name in sorted(tree["directories"], key=lambda value: (value.count("/"), value)):
        (target / name).mkdir(mode=0o700)
    for name, entry in tree["files"].items():
        _copy_file(source / name, target / name, entry)
    for directory in sorted(tree["directories"], key=lambda value: value.count("/"), reverse=True):
        _sync(target / directory)
    _sync(target)


def _validate_tree_record(tree):
    if (type(tree) is not dict or set(tree) != {"directories", "files", "total_bytes"}
            or type(tree["directories"]) is not list or type(tree["files"]) is not dict
            or len(tree["directories"]) + len(tree["files"]) > MAX_FILES):
        _fail("backup_manifest_invalid")
    paths = tree["directories"] + list(tree["files"])
    if len(set(paths)) != len(paths):
        _fail("backup_manifest_invalid")
    for name in paths:
        if (not isinstance(name, str) or not name or "\\" in name
                or str(PurePosixPath(name)) != name or PurePosixPath(name).is_absolute()
                or ".." in PurePosixPath(name).parts):
            _fail("backup_manifest_path_invalid")
    total = 0
    for entry in tree["files"].values():
        if (type(entry) is not dict or set(entry) != {"bytes", "sha256"}
                or type(entry["bytes"]) is not int or not 0 <= entry["bytes"] <= MAX_FILE
                or not isinstance(entry["sha256"], str) or re.fullmatch(r"[a-f0-9]{64}", entry["sha256"]) is None):
            _fail("backup_manifest_invalid")
        total += entry["bytes"]
    if total != tree["total_bytes"] or total > MAX_BYTES:
        _fail("backup_manifest_invalid")


def _verify(path):
    path = _location(path, "backup", exists=True)
    if {entry.name for entry in path.iterdir()} != {"pgdata", "state", "backup.json"}:
        _fail("backup_file_set_mismatch")
    manifest = json.loads(_body(path / "backup.json"))
    if (type(manifest) is not dict or set(manifest) != {"format_version", "kind", "backup_id", "source_pgdata", "source_state",
            "instance_id", "workspace", "pg_control", "compatibility", "pgdata", "state"}
            or manifest["format_version"] != 1 or manifest["kind"] != KIND
            or re.fullmatch(r"[a-f0-9]{32}", str(manifest["backup_id"])) is None
            or manifest["compatibility"] != _compatibility()):
        _fail("backup_manifest_or_compatibility_invalid")
    _validate_tree_record(manifest["pgdata"])
    if {entry.name for entry in (path / "state").iterdir()} != STATE_FILES:
        _fail("backup_application_file_set_mismatch")
    if _tree(path / "pgdata") != manifest["pgdata"] or _app_tree(path / "state") != manifest["state"]:
        _fail("backup_integrity_mismatch")
    config, metadata = _identity(path / "state")
    if (metadata["instance_id"] != manifest["instance_id"] or metadata["workspace"] != manifest["workspace"]
            or _stopped(path / "pgdata") != manifest["pg_control"]):
        _fail("backup_identity_or_control_mismatch")
    return manifest


def _safe(operation):
    try:
        return operation()
    except BackupError:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, state.SetupError, subprocess.SubprocessError):
        raise BackupError("backup_operation_rejected") from None


def verify_backup(path):
    """Validate an archive offline, without touching its source or activating it."""
    return _safe(lambda: _verify(path))


def cold_backup(pgdata, application_state, destination):
    def operation():
        source, app = _pgdata(pgdata), _location(application_state, "state", exists=True)
        target = _location(destination, "backup", exists=False)
        if source.parent == app:
            _fail("backup_source_paths_must_be_distinct")
        with _lock(RUNTIME / ".airline-a13-backup.lock"), _lock(app / "postgres-api.lock"):
            config, metadata = _identity(app)
            endpoint = state.validate_dsn(config["dsn"])
            if Path(endpoint["host"]) != source.parent / "socket":
                _fail("backup_state_cluster_endpoint_mismatch")
            control = _stopped(source)
            tree, app_files = _tree(source), _app_tree(app)
            target.mkdir(mode=0o700)
            _copy_tree(source, target / "pgdata", tree)
            (target / "state").mkdir(mode=0o700)
            for name, entry in app_files.items():
                _copy_file(app / name, target / "state" / name, entry)
            if _tree(source) != tree or _app_tree(app) != app_files or _stopped(source) != control:
                _fail("backup_source_changed")
            manifest = {"format_version": 1, "kind": KIND, "backup_id": uuid4().hex,
                "source_pgdata": str(source), "source_state": str(app),
                "instance_id": metadata["instance_id"], "workspace": metadata["workspace"],
                "pg_control": control, "compatibility": _compatibility(), "pgdata": tree, "state": app_files}
            _sync(target / "state")
            _write(target / "backup.json", _json(manifest))
            _sync(target)
            _sync(target.parent)
            _verify(target)
            return {"status": "cold_backup_verified", "backup_id": manifest["backup_id"],
                "pgdata_bytes": tree["total_bytes"], "pgdata_files": len(tree["files"]),
                "private_state_files": len(app_files), "source_stopped": True, "provider_calls": 0}
    return _safe(operation)


def _postgres_config(socket, port):
    return ("# A13 restored offline; local physical cluster, no external includes.\n"
        "listen_addresses = ''\nport = " + str(port) + "\nunix_socket_directories = '" + str(socket) + "'\n"
        "unix_socket_permissions = 0700\nmax_connections = 20\nshared_buffers = '32MB'\n"
        "work_mem = '2MB'\nmaintenance_work_mem = '16MB'\nmax_wal_size = '64MB'\nmin_wal_size = '32MB'\n"
        "jit = off\nfsync = on\nsynchronous_commit = on\nlog_statement = 'none'\n").encode()


def restore_backup(backup_path, database_target, state_target, port):
    """One-time relocation; returns with target DB stopped, runtime unstarted.

    Failures after the durable claim leave partial targets/retired source for
    inspection. There is deliberately no retry/rollback/reseed path. Keep the
    receipt and tombstones. Source/target must belong to this same local project.
    """
    def operation():
        backup = _location(backup_path, "backup", exists=True)
        target = _location(database_target, "state", exists=False)
        app = _location(state_target, "state", exists=False)
        if target == app:
            _fail("backup_target_paths_must_be_distinct")
        if (type(port) is not int or not 1024 <= port <= 65535 or port in state.RESERVED_AIRLINE_PORTS):
            _fail("backup_independent_port_required")
        if len(str(target / "socket" / (".s.PGSQL." + str(port))).encode()) > 107:
            _fail("backup_socket_path_too_long")
        with _lock(RUNTIME / ".airline-a13-backup.lock"):
            manifest = _verify(backup)
            source, source_app = _pgdata(manifest["source_pgdata"]), _location(manifest["source_state"], "state", exists=True)
            if len({source.parent, source_app, target, app}) != 4:
                _fail("backup_source_target_paths_must_be_distinct")
            receipt = RUNTIME / (".airline-a13-restore-" + manifest["backup_id"] + ".json")
            if os.path.lexists(receipt):
                _fail("backup_restore_already_claimed")
            with _lock(source_app / "postgres-api.lock"):
                if (_stopped(source) != manifest["pg_control"] or _tree(source) != manifest["pgdata"]
                        or _app_tree(source_app) != manifest["state"]):
                    _fail("backup_source_advanced_restore_refused")
                retired_db = source.with_name("data.retired-" + manifest["backup_id"])
                retired_app = source_app.with_name(source_app.name + ".retired-" + manifest["backup_id"])
                if os.path.lexists(retired_db) or os.path.lexists(retired_app):
                    _fail("backup_retired_path_already_exists")
                # Claim is outside the archive, so copying the archive cannot
                # create a second normal restore. It is never removed on error.
                record = {"backup_id": manifest["backup_id"], "status": "claimed_no_automatic_retry",
                    "database_target": str(target), "state_target": str(app),
                    "retired_pgdata": str(retired_db), "retired_state": str(retired_app)}
                _claim_restore(receipt, _json(record))
                _sync(RUNTIME)
                target.mkdir(mode=0o700)
                (target / "socket").mkdir(mode=0o700)
                _copy_tree(backup / "pgdata", target / "data.pending", manifest["pgdata"])
                app.mkdir(mode=0o700)
                for name, entry in manifest["state"].items():
                    if name != state.STATE_FILE:
                        _copy_file(backup / "state" / name, app / name, entry)
                config, metadata = _identity(backup / "state")
                endpoint = state.validate_dsn(config["dsn"])
                endpoint.update(host=str(target / "socket"), port=str(port))
                config["dsn"] = state._canonical_dsn(endpoint)
                config_body = state._json_bytes(config)
                metadata["config_sha256"] = hashlib.sha256(config_body).hexdigest()
                _replace(app / state.CONFIG_FILE, config_body)
                _replace(target / "data.pending/postgresql.conf", _postgres_config(target / "socket", port))
                _replace(target / "data.pending/postgresql.auto.conf", b"# A13 no restored automatic overrides.\n")
                _replace(target / "data.pending/pg_hba.conf", b"# A13 private Unix socket only.\nlocal all all scram-sha-256\n")
                _replace(target / "data.pending/pg_ident.conf", b"# A13 no identity maps.\n")
                _sync(target / "data.pending")
                _sync(app)
                # Recheck immediately before retiring. Any source advancement
                # refuses activation instead of restoring an older budget.
                if (_stopped(source) != manifest["pg_control"] or _tree(source) != manifest["pgdata"]
                        or _app_tree(source_app) != manifest["state"]):
                    _fail("backup_source_advanced_restore_refused")
                source.rename(retired_db)
                _sync(source.parent)
                source_app.rename(retired_app)
                _sync(RUNTIME)
                source.mkdir(mode=0o700)
                source_app.mkdir(mode=0o700)
                tombstone = _json({"kind": "airline-a13-retired-source", **record})
                for path in (source, source_app):
                    _write(path / "A13-RETIRED.json", tombstone)
                    _sync(path)
                _sync(source.parent)
                _sync(RUNTIME)
                (target / "data.pending").rename(target / "data")
                _write(app / state.STATE_FILE, state._json_bytes(metadata))
                _write(target / "restore-receipt.json", _json({**record, "status": "restored_offline"}))
                _sync(target)
                _sync(app)
                _sync(RUNTIME)
                return {"status": "restored_offline", "backup_id": manifest["backup_id"],
                    "source_retired": True, "same_identity": True, "catalog_rebound": False,
                    "runtime_validation_pending": True, "provider_calls": 0}
    return _safe(operation)
