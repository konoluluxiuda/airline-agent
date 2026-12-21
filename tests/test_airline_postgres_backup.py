"""A13 offline archive boundaries with real private temporary filesystem data.

Only the PostgreSQL executable and installed-binary compatibility boundaries are
replaced. These tests make no database, network or provider connection. Physical
database acceptance belongs to the separate real PostgreSQL recovery replay.
"""
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import shutil
import stat
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from support_workbench import airline_postgres_backup as backup
from support_workbench import airline_postgres_state as state

SPEC = importlib.util.spec_from_file_location("airline_a13_backup_cli_test", PROJECT / "scripts/airline_postgres_backup.py")
CLI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLI)

BAIT = "synthetic_private_value_never_echo_this"
CONTROL = ("Database cluster state: shut down\n"
           "Database system identifier: 1234567890123456789\n"
           "pg_control version number: 1300\n"
           "Catalog version number: 202307071\n")


class AirlinePostgresBackupBoundaries(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="a13b-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "p"
        self.root.mkdir(mode=0o700)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir(mode=0o700)
        self.cluster = self.runtime / "airline-a12-db"
        self.cluster.mkdir(mode=0o700)
        (self.cluster / "socket").mkdir(mode=0o700)
        self.pgdata = self.cluster / "data"
        self.pgdata.mkdir(mode=0o700)
        (self.pgdata / "global").mkdir(mode=0o700)
        (self.pgdata / "base").mkdir(mode=0o700)
        (self.pgdata / "base/16384").mkdir(mode=0o700)
        self.app = self.runtime / "airline-a12-app"
        self.app.mkdir(mode=0o700)
        self.archive = self.runtime / "airline-a13-backup-test"
        self.target = self.runtime / "airline-a12-newdb"
        self.target_app = self.runtime / "airline-a12-newapp"
        self.config = {"format_version": 1,
                       "dsn": "host=" + str(self.cluster / "socket") + " port=18214 dbname=airline user=airline_app password=" + BAIT,
                       "business_schema": "airline_a12_boundary",
                       "queue_schema": "airline_q_a12_boundary"}
        config_body = state._json_bytes(self.config)
        self.metadata = {"format_version": 1, "kind": state.KIND, "status": "ready",
                         "instance_id": "a" * 32, "workspace": "airline-a12-" + "a" * 32,
                         "real_model_configured": False, "provider_calls": 0,
                         "config_sha256": hashlib.sha256(config_body).hexdigest(),
                         "business_schema": self.config["business_schema"],
                         "queue_schema": self.config["queue_schema"],
                         "business_catalog_sha256": "b" * 64,
                         "queue_catalog_sha256": "c" * 64,
                         "catalog_oids": {"business": 16384, "queue": 16385},
                         "policy_sha256": "d" * 64}
        credentials = {"instance_id": self.metadata["instance_id"], "workspace": self.metadata["workspace"],
                       "tokens": {"operator": BAIT}}
        for name, body in {state.CONFIG_FILE: config_body,
                           state.STATE_FILE: state._json_bytes(self.metadata),
                           state.CREDENTIALS_FILE: state._json_bytes(credentials),
                           state.LICENSE_FILE: b"synthetic public fixture license\n"}.items():
            self.write(self.app / name, body)
        for name, body in {"PG_VERSION": b"16\n", "global/pg_control": b"physical control bytes\x00",
                           "base/16384/16385": b"budget=4;dispatch=unknown;revision=2;deadline=original\x00",
                           "postgresql.conf": b"# original source config\n",
                           "postgresql.auto.conf": b"# original automatic config\n",
                           "pg_hba.conf": b"local all all scram-sha-256\n",
                           "pg_ident.conf": b"# original identity config\n"}.items():
            self.write(self.pgdata / name, body)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for module, key, value in ((backup, "ROOT", self.root), (backup, "RUNTIME", self.runtime),
                                   (backup, "TOOLS", self.root / "tools"),
                                   (backup, "BIN", self.root / "tools/bin"),
                                   (state, "PROJECT_ROOT", self.root), (state, "RUNTIME_ROOT", self.runtime)):
            self.stack.enter_context(patch.object(module, key, value))
        self.stack.enter_context(patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True))
        self.stack.enter_context(patch.object(backup, "_compatibility", return_value={"synthetic-local-binaries": "e" * 64}))
        self.command = self.stack.enter_context(patch.object(backup, "_command", side_effect=self.pg_command))

    @staticmethod
    def write(path, body):
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(body)

    @staticmethod
    def pg_command(program, *_args):
        if program == "pg_ctl":
            return SimpleNamespace(returncode=3, stdout="", stderr="")
        if program == "pg_controldata":
            return SimpleNamespace(returncode=0, stdout=CONTROL, stderr="")
        raise AssertionError("unexpected executable")

    @staticmethod
    def snapshot(path):
        return {p.relative_to(path).as_posix(): (stat.S_IMODE(p.lstat().st_mode),
                p.read_bytes() if p.is_file() else None) for p in sorted(path.rglob("*"))}

    def rejected(self, operation, code=None):
        with self.assertRaises(backup.BackupError) as raised:
            operation()
        self.assertNotIn(BAIT, str(raised.exception))
        self.assertNotIn(str(self.root), str(raised.exception))
        if code is not None:
            self.assertEqual(str(raised.exception), code)
        return str(raised.exception)

    def create(self):
        return backup.cold_backup(self.pgdata, self.app, self.archive)

    def restore(self, **kwargs):
        return backup.restore_backup(self.archive, kwargs.get("database_target", self.target),
                                     kwargs.get("state_target", self.target_app), kwargs.get("port", 18216))

    def manifest(self):
        return json.loads((self.archive / "backup.json").read_bytes())

    def edit_manifest(self, update):
        path = self.archive / "backup.json"
        value = self.manifest()
        update(value)
        path.write_bytes(state._json_bytes(value))

    @contextmanager
    def bounded(self):
        def timeout(_signum, _frame):
            raise AssertionError("special-file read blocked")
        old = signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, 2)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old)

    def test_cold_backup_is_verified_private_and_preserves_source_bytes(self):
        before_db, before_app = self.snapshot(self.pgdata), self.snapshot(self.app)
        result = self.create()
        self.assertEqual(result["status"], "cold_backup_verified")
        self.assertEqual(result["provider_calls"], 0)
        self.assertEqual(self.snapshot(self.pgdata), before_db)
        self.assertEqual({k: v for k, v in self.snapshot(self.app).items() if k != "postgres-api.lock"}, before_app)
        manifest = backup.verify_backup(self.archive)
        self.assertEqual(manifest["instance_id"], self.metadata["instance_id"])
        self.assertEqual(manifest["workspace"], self.metadata["workspace"])
        for path in [self.archive, *self.archive.rglob("*")]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)

    def test_restore_rebinds_only_endpoint_and_config_digest_preserving_identity_and_catalog(self):
        self.create()
        old_credentials = (self.app / state.CREDENTIALS_FILE).read_bytes()
        old_relation = (self.pgdata / "base/16384/16385").read_bytes()
        old_control = (self.pgdata / "global/pg_control").read_bytes()
        result = self.restore()
        self.assertEqual(result["status"], "restored_offline")
        self.assertTrue(result["runtime_validation_pending"])
        self.assertFalse(result["catalog_rebound"])
        marker = json.loads((self.target_app / state.STATE_FILE).read_bytes())
        self.assertEqual({key: value for key, value in marker.items() if key != "config_sha256"},
                         {key: value for key, value in self.metadata.items() if key != "config_sha256"})
        body = (self.target_app / state.CONFIG_FILE).read_bytes()
        config = json.loads(body)
        old_endpoint = state.validate_dsn(self.config["dsn"])
        endpoint = state.validate_dsn(config["dsn"])
        self.assertEqual(endpoint, {**old_endpoint, "host": str(self.target / "socket"), "port": "18216"})
        self.assertEqual(config["business_schema"], self.config["business_schema"])
        self.assertEqual(config["queue_schema"], self.config["queue_schema"])
        self.assertEqual(marker["config_sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual((self.target_app / state.CREDENTIALS_FILE).read_bytes(), old_credentials)
        self.assertEqual((self.target / "data/base/16384/16385").read_bytes(), old_relation)
        self.assertEqual((self.target / "data/global/pg_control").read_bytes(), old_control)
        self.assertFalse((self.target / "data.pending").exists())
        self.assertFalse((self.target / "data/postmaster.pid").exists())
        self.assertEqual({p.name for p in self.pgdata.iterdir()}, {"A13-RETIRED.json"})
        self.assertEqual({p.name for p in self.app.iterdir()}, {"A13-RETIRED.json"})
        self.assertEqual(backup.verify_backup(self.archive)["backup_id"], result["backup_id"])
        self.assertTrue(all(call.args[0] in {"pg_ctl", "pg_controldata"} for call in self.command.call_args_list))

    def test_owner_controlled_runtime_0755_supports_private_restore_without_changing_legacy_files(self):
        self.runtime.chmod(0o755)
        legacy = self.runtime / "unrelated-existing-demo"
        legacy.mkdir(mode=0o700)
        self.write(legacy / "keep", b"existing demo remains untouched")
        before = self.snapshot(legacy)
        self.create()
        self.restore()
        self.assertEqual(stat.S_IMODE(self.runtime.stat().st_mode), 0o755)
        self.assertEqual(self.snapshot(legacy), before)
        receipt, = self.runtime.glob(".airline-a13-restore-*.json")
        self.assertEqual(stat.S_IMODE(receipt.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.target_app.stat().st_mode), 0o700)

    def test_backup_requires_new_destination_and_never_overwrites_collision(self):
        self.archive.mkdir(mode=0o700)
        self.write(self.archive / "keep", b"do not overwrite")
        before = self.snapshot(self.archive)
        self.rejected(self.create, "backup_target_must_not_exist")
        self.assertEqual(self.snapshot(self.archive), before)

    def test_restore_refuses_existing_database_or_state_target_without_mutation(self):
        self.create()
        for target in (self.target, self.target_app):
            with self.subTest(target=target.name):
                target.mkdir(mode=0o700)
                self.write(target / "keep", b"unrelated owned file")
                before = self.snapshot(target)
                self.rejected(self.restore, "backup_target_must_not_exist")
                self.assertEqual(self.snapshot(target), before)
                (target / "keep").unlink()
                target.rmdir()
        self.assertFalse(list(self.runtime.glob(".airline-a13-restore-*.json")))

    def test_output_paths_reject_escape_traversal_and_wrong_stage(self):
        invalid = (self.root / "airline-a13-backup-out", self.runtime / ".." / "runtime/airline-a13-backup-out",
                   self.runtime / "airline-a12-wrong", self.runtime / "airline-a13-backup-", self.runtime / "airline-a13-backup-bad.name")
        for path in invalid:
            with self.subTest(path=str(path)):
                self.rejected(lambda: backup.cold_backup(self.pgdata, self.app, path))
        self.assertFalse(self.archive.exists())

    def test_pgdata_requires_explicit_data_child_and_distinct_application_state(self):
        self.rejected(lambda: backup.cold_backup(self.cluster, self.app, self.archive), "backup_explicit_pgdata_required")
        self.rejected(lambda: backup.cold_backup(self.pgdata, self.cluster, self.archive), "backup_source_paths_must_be_distinct")

    def test_symlinked_destination_and_source_directory_are_rejected(self):
        self.archive.symlink_to(self.app, target_is_directory=True)
        self.rejected(self.create)
        self.archive.unlink()
        real = self.pgdata.with_name("real-data")
        self.pgdata.rename(real)
        self.pgdata.symlink_to(real, target_is_directory=True)
        self.rejected(self.create)
        self.assertFalse(self.archive.exists())

    def test_parent_symlink_does_not_make_private_path_acceptable(self):
        real_runtime = self.runtime.with_name("real-runtime")
        self.runtime.rename(real_runtime)
        self.runtime.symlink_to(real_runtime, target_is_directory=True)
        self.rejected(self.create)
        self.assertFalse(self.archive.exists())

    def test_pgdata_rejects_symlink_or_hardlink_without_exposing_target(self):
        external = self.root / "external-secret"
        self.write(external, BAIT.encode())
        link = self.pgdata / "linked"
        for kind in ("symlink", "hardlink"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    link.symlink_to(external)
                else:
                    os.link(external, link)
                self.rejected(self.create)
                self.assertEqual(external.read_bytes(), BAIT.encode())
                self.assertFalse(self.archive.exists())
                link.unlink()

    def test_application_file_hardlink_and_symlink_are_rejected(self):
        path = self.app / state.CREDENTIALS_FILE
        original = path.read_bytes()
        for kind in ("symlink", "hardlink"):
            with self.subTest(kind=kind):
                path.unlink()
                outside = self.root / ("private-" + kind)
                self.write(outside, original)
                if kind == "symlink":
                    path.symlink_to(outside)
                else:
                    os.link(outside, path)
                self.rejected(self.create)
                path.unlink()
                self.write(path, original)
                self.assertFalse(self.archive.exists())

    def test_fifos_in_pgdata_and_application_files_are_rejected_without_hang(self):
        paths = (self.pgdata / "fifo", self.app / state.CREDENTIALS_FILE)
        for path in paths:
            with self.subTest(path=path.name):
                original = path.read_bytes() if path.exists() else None
                if original is not None:
                    path.unlink()
                os.mkfifo(path, 0o600)
                started = time.monotonic()
                with self.bounded():
                    self.rejected(self.create)
                self.assertLess(time.monotonic() - started, 1)
                path.unlink()
                if original is not None:
                    self.write(path, original)

    def test_private_file_and_directory_modes_are_required(self):
        for path, bad_mode, good_mode in ((self.app, 0o750, 0o700),
                                           (self.pgdata / "global", 0o755, 0o700),
                                           (self.app / state.CREDENTIALS_FILE, 0o640, 0o600),
                                           (self.pgdata / "global/pg_control", 0o644, 0o600)):
            with self.subTest(path=path.name):
                path.chmod(bad_mode)
                self.rejected(self.create)
                path.chmod(good_mode)
                self.assertFalse(self.archive.exists())

    def test_missing_or_extra_application_files_are_rejected(self):
        credentials = self.app / state.CREDENTIALS_FILE
        content = credentials.read_bytes()
        credentials.unlink()
        self.rejected(self.create, "backup_operation_rejected")
        self.write(credentials, content)
        extra = self.app / "unapproved.key"
        self.write(extra, BAIT.encode())
        self.rejected(self.create, "backup_application_file_set_mismatch")

    def test_config_cluster_endpoint_mismatch_is_rejected(self):
        path = self.app / state.CONFIG_FILE
        config = {**self.config, "dsn": self.config["dsn"].replace("airline-a12-db/socket", "airline-a12-other/socket")}
        body = state._json_bytes(config)
        path.write_bytes(body)
        marker = {**self.metadata, "config_sha256": hashlib.sha256(body).hexdigest()}
        (self.app / state.STATE_FILE).write_bytes(state._json_bytes(marker))
        self.rejected(self.create, "backup_state_cluster_endpoint_mismatch")

    def test_identity_mismatch_real_model_or_provider_activity_cannot_be_backed_up(self):
        path = self.app / state.STATE_FILE
        for changes in ({"instance_id": "b" * 32}, {"workspace": "foreign"},
                        {"config_sha256": "0" * 64}, {"real_model_configured": True}, {"provider_calls": 1}):
            with self.subTest(changes=changes):
                path.write_bytes(state._json_bytes({**self.metadata, **changes}))
                self.rejected(self.create, "backup_application_identity_mismatch")
                self.assertFalse(self.archive.exists())

    def test_metadata_and_credentials_require_objects_and_safe_json(self):
        for name in (state.STATE_FILE, state.CREDENTIALS_FILE):
            path = self.app / name
            original = path.read_bytes()
            for body in (b"[]", b"null", b"42", json.dumps(BAIT).encode(), b"{"):
                with self.subTest(file=name, body=body):
                    path.write_bytes(body)
                    self.rejected(self.create)
                    self.assertFalse(self.archive.exists())
                    path.write_bytes(original)

    def test_deeply_nested_json_rejects_safely_before_copy(self):
        path = self.app / state.STATE_FILE
        path.write_bytes(b"[" * 20000 + b"null" + b"]" * 20000)
        self.rejected(self.create, "backup_operation_rejected")
        self.assertFalse(self.archive.exists())

    def test_api_lock_prevents_snapshot_of_active_application(self):
        lock = self.app / "postgres-api.lock"
        self.write(lock, b"")
        with lock.open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.rejected(self.create, "backup_source_or_operation_busy")
        self.assertFalse(self.archive.exists())

    def test_unknown_or_active_pg_status_never_counts_as_clean_stop(self):
        for code in (0, 1, 2, 4, -9):
            with self.subTest(status=code):
                def command(program, *args):
                    if program == "pg_ctl":
                        return SimpleNamespace(returncode=code, stdout=BAIT, stderr=BAIT)
                    return self.pg_command(program, *args)
                self.command.side_effect = command
                self.rejected(self.create, "backup_clean_stopped_source_required")
                self.assertFalse(self.archive.exists())

    def test_pid_file_refuses_backup_even_when_pg_ctl_reports_stopped(self):
        self.write(self.pgdata / "postmaster.pid", b"999999\n")
        self.rejected(self.create, "backup_clean_stopped_source_required")

    def test_unclean_or_unavailable_control_output_is_rejected(self):
        for control, code in ((CONTROL.replace("shut down", "in production"), 0),
                              (CONTROL.replace("shut down", "shut down in recovery"), 0),
                              ("private garbage " + BAIT, 0), (CONTROL, 1)):
            with self.subTest(control=control, code=code):
                self.command.side_effect = lambda program, *args: (self.pg_command(program, *args)
                    if program == "pg_ctl" else SimpleNamespace(returncode=code, stdout=control, stderr=BAIT))
                self.rejected(self.create, "backup_clean_shutdown_required")
                self.assertFalse(self.archive.exists())

    def test_pg_version_mismatch_is_rejected_before_executing_binary(self):
        (self.pgdata / "PG_VERSION").write_bytes(b"17\n")
        self.rejected(self.create, "backup_pg16_required")
        self.command.assert_not_called()

    def test_verify_refuses_extra_missing_corrupted_or_linked_archive_members(self):
        self.create()
        member = self.archive / "pgdata/global/pg_control"
        body = member.read_bytes()
        actions = ("extra", "missing", "corrupt", "symlink", "hardlink", "fifo")
        for action in actions:
            with self.subTest(action=action):
                if action == "extra":
                    extra = self.archive / "unexpected"
                    self.write(extra, b"extra")
                else:
                    member.unlink()
                    if action == "corrupt":
                        self.write(member, b"incorrect physical control")
                    elif action == "symlink":
                        member.symlink_to(self.pgdata / "global/pg_control")
                    elif action == "hardlink":
                        os.link(self.pgdata / "global/pg_control", member)
                    elif action == "fifo":
                        os.mkfifo(member, 0o600)
                with self.bounded():
                    self.rejected(lambda: backup.verify_backup(self.archive))
                self.assertFalse(self.target.exists())
                if action == "extra":
                    extra.unlink()
                else:
                    if os.path.lexists(member):
                        member.unlink()
                    self.write(member, body)
        backup.verify_backup(self.archive)

    def test_manifest_paths_never_escape_archive(self):
        self.create()
        original = (self.archive / "backup.json").read_bytes()
        for name in ("../escape", "/absolute", "a/../../escape", "./global/pg_control", "global//pg_control", "bad\\path", ""):
            with self.subTest(name=name):
                def change(manifest):
                    entry = manifest["pgdata"]["files"].pop("global/pg_control")
                    manifest["pgdata"]["files"][name] = entry
                self.edit_manifest(change)
                self.rejected(lambda: backup.verify_backup(self.archive), "backup_manifest_path_invalid")
                (self.archive / "backup.json").write_bytes(original)
        self.assertFalse((self.runtime / "escape").exists())

    def test_archive_application_tree_forbids_even_live_api_lock_name(self):
        self.create()
        lock = self.archive / "state/postgres-api.lock"
        for kind in ("regular", "symlink", "hardlink", "fifo"):
            with self.subTest(kind=kind):
                if kind == "regular":
                    self.write(lock, b"")
                elif kind == "symlink":
                    lock.symlink_to(self.app / state.CREDENTIALS_FILE)
                elif kind == "hardlink":
                    os.link(self.app / state.CREDENTIALS_FILE, lock)
                else:
                    os.mkfifo(lock, 0o600)
                with self.bounded():
                    self.rejected(lambda: backup.verify_backup(self.archive), "backup_application_file_set_mismatch")
                lock.unlink()
        backup.verify_backup(self.archive)

    def test_digest_consistent_but_deep_archive_json_still_rejects_safely(self):
        self.create()
        path = self.archive / "state" / state.CREDENTIALS_FILE
        body = b"[" * 20000 + b"null" + b"]" * 20000
        path.write_bytes(body)
        self.edit_manifest(lambda manifest: manifest["state"].update({state.CREDENTIALS_FILE: {
            "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}}))
        self.rejected(lambda: backup.verify_backup(self.archive), "backup_operation_rejected")
        self.assertFalse(self.target.exists())

    def test_mixed_identity_compatibility_and_bad_json_are_rejected(self):
        self.create()
        path = self.archive / "backup.json"
        original = path.read_bytes()
        for changes in ({"instance_id": "f" * 32}, {"workspace": "foreign"},
                        {"compatibility": {}}, {"kind": "other"}, {"format_version": 99}):
            with self.subTest(changes=changes):
                self.edit_manifest(lambda value: value.update(changes))
                self.rejected(lambda: backup.verify_backup(self.archive))
                path.write_bytes(original)
        path.write_bytes(("{\"dsn\":\"" + BAIT).encode())
        self.rejected(lambda: backup.verify_backup(self.archive), "backup_operation_rejected")

    def test_source_business_or_private_state_advancement_prevents_restore_without_claim(self):
        self.create()
        for path in (self.pgdata / "base/16384/16385", self.app / state.CREDENTIALS_FILE):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b"new authoritative activity")
                self.rejected(self.restore, "backup_source_advanced_restore_refused")
                self.assertFalse(self.target.exists())
                self.assertFalse(self.target_app.exists())
                self.assertFalse(list(self.runtime.glob(".airline-a13-restore-*.json")))
                path.write_bytes(original)

    def test_locked_source_application_refuses_restore_without_claim(self):
        self.create()
        with (self.app / "postgres-api.lock").open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.rejected(self.restore, "backup_source_or_operation_busy")
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.runtime.glob(".airline-a13-restore-*.json")))

    def test_restore_port_or_alias_collision_is_refused_before_claim(self):
        self.create()
        for value in (True, "18216", 1023, 65536, *sorted(state.RESERVED_AIRLINE_PORTS)):
            with self.subTest(port=value):
                self.rejected(lambda: self.restore(port=value), "backup_independent_port_required")
        self.rejected(lambda: self.restore(state_target=self.target), "backup_target_paths_must_be_distinct")
        self.assertFalse(list(self.runtime.glob(".airline-a13-restore-*.json")))

    def test_durable_claim_blocks_second_restore_even_after_partial_copy_failure(self):
        self.create()
        victim = self.archive / "pgdata/global/pg_control"
        body = victim.read_bytes()
        calls = 0

        def fail_after_verification(program, *args):
            nonlocal calls
            calls += 1
            # Archive verified by calls 1/2; source checked by 3/4. Lose a
            # backup file immediately before copy, after integrity validation.
            if calls == 4:
                victim.unlink()
            return self.pg_command(program, *args)

        self.command.side_effect = fail_after_verification
        self.rejected(self.restore)
        receipts = list(self.runtime.glob(".airline-a13-restore-*.json"))
        self.assertEqual(len(receipts), 1)
        receipt = receipts[0].read_bytes()
        self.assertEqual(json.loads(receipt)["status"], "claimed_no_automatic_retry")
        self.assertTrue((self.target / "data.pending").exists())
        self.assertFalse((self.target / "data").exists())
        self.assertFalse((self.target_app / state.STATE_FILE).exists())
        self.assertTrue((self.pgdata / "PG_VERSION").exists())
        self.assertTrue((self.app / state.STATE_FILE).exists())
        self.write(victim, body)
        self.command.side_effect = self.pg_command
        self.rejected(lambda: self.restore(database_target=self.runtime / "airline-a12-otherdb",
                      state_target=self.runtime / "airline-a12-otherapp"), "backup_restore_already_claimed")
        self.assertEqual(receipts[0].read_bytes(), receipt)
        self.assertFalse((self.runtime / "airline-a12-otherdb").exists())

    def test_source_advancement_during_copy_never_publishes_target_ready_marker(self):
        self.create()
        calls = 0

        def advance_before_retirement(program, *args):
            nonlocal calls
            calls += 1
            if calls == 5:
                with (self.pgdata / "base/16384/16385").open("ab") as output:
                    output.write(b"concurrent authoritative update")
            return self.pg_command(program, *args)

        self.command.side_effect = advance_before_retirement
        self.rejected(self.restore, "backup_source_advanced_restore_refused")
        self.assertTrue((self.target / "data.pending").is_dir())
        self.assertFalse((self.target / "data").exists())
        self.assertFalse((self.target_app / state.STATE_FILE).exists())
        self.assertTrue((self.pgdata / "PG_VERSION").exists())
        self.assertEqual(len(list(self.runtime.glob(".airline-a13-restore-*.json"))), 1)

    def test_preexisting_restore_receipt_is_never_overwritten_or_retried(self):
        self.create()
        manifest = self.manifest()
        receipt = self.runtime / (".airline-a13-restore-" + manifest["backup_id"] + ".json")
        self.write(receipt, b"previous partial attempt\n")
        before = receipt.read_bytes()
        self.rejected(self.restore, "backup_restore_already_claimed")
        self.assertEqual(receipt.read_bytes(), before)
        self.assertFalse(self.target.exists())

    def test_copying_consumed_archive_cannot_create_second_running_identity(self):
        self.create()
        self.restore()
        clone = self.runtime / "airline-a13-backup-copy"
        shutil.copytree(self.archive, clone)
        before = self.snapshot(self.target)
        target = self.runtime / "airline-a12-copydb"
        app = self.runtime / "airline-a12-copyapp"
        self.rejected(lambda: backup.restore_backup(clone, target, app, 18218), "backup_restore_already_claimed")
        self.assertFalse(target.exists())
        self.assertFalse(app.exists())
        self.assertEqual(self.snapshot(self.target), before)

    def test_manifest_source_traversal_is_refused_before_target_or_claim(self):
        self.create()
        self.edit_manifest(lambda value: value.update({"source_pgdata": str(self.runtime / ".." / "unrelated/data")}))
        self.rejected(self.restore, "backup_explicit_new_local_path_required")
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.runtime.glob(".airline-a13-restore-*.json")))

    def test_cli_unknown_argument_does_not_echo_private_values(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            CLI.main(["verify", "--backup", str(self.archive), "--" + BAIT])
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(BAIT, err.getvalue())
        self.assertNotIn(str(self.root), err.getvalue())
        self.assertIn("arguments invalid", err.getvalue())

    def test_cli_backup_error_value_is_redacted_even_if_it_contains_decoy_secret(self):
        # CLI public error mapping is an independent trust boundary: never
        # assume every future library error will retain today's finite codes.
        out, err = io.StringIO(), io.StringIO()
        with patch.object(CLI, "verify_backup", side_effect=backup.BackupError(BAIT + " " + str(self.root))), \
                redirect_stdout(out), redirect_stderr(err):
            result = CLI.main(["verify", "--backup", str(self.archive)])
        self.assertEqual(result, 2)
        self.assertEqual(json.loads(out.getvalue()), {"status": "rejected", "code": "offline_backup_rejected"})
        self.assertEqual(err.getvalue(), "")
        self.assertNotIn(BAIT, out.getvalue())
        self.assertNotIn(str(self.root), out.getvalue())


if __name__ == "__main__":
    unittest.main()
