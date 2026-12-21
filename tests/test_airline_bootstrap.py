"""Isolated bootstrap/read-only health regressions; no app server or model.

All mutable state lives under a temporary project root. Public source facts are
validated once from their fixed local capture and injected into trusted setup.
Tokens never appear in assertions or output. Socket checks use a short-lived
dummy loopback listener only, with no HTTP service or existing project port.
"""

from contextlib import redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from support_workbench.airline import bootstrap
from support_workbench.airline.contracts import Actor


class AirlineBootstrap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = bootstrap.validate_sources()
        spec = importlib.util.spec_from_file_location("airline_bootstrap_cli_test", PROJECT / "scripts/airline_web.py")
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="airline-bootstrap-test-")
        self.addCleanup(self.temporary.cleanup)
        # URI metacharacters exercise Path.as_uri() in the immutable RO reader.
        self.project = Path(self.temporary.name) / "Support Workbench ?"
        self.project.mkdir(mode=0o700)
        self.runtime = self.project / "runtime"
        for name, value in (("PROJECT_ROOT", self.project), ("RUNTIME_ROOT", self.runtime)):
            context = patch.object(bootstrap, name, value)
            context.start()
            self.addCleanup(context.stop)
        context = patch.object(bootstrap, "validate_sources", return_value=self.source)
        context.start()
        self.addCleanup(context.stop)
        self.path = self.runtime / "airline-isolated-test"

    def create(self):
        self.state = bootstrap.initialize_state(self.path)
        return self.state

    def snapshot(self):
        return {str(item.relative_to(self.path)): (item.stat().st_mode & 0o777,
                hashlib.sha256(item.read_bytes()).hexdigest())
                for item in self.path.iterdir() if item.is_file()}

    def expect_error(self, code, operation):
        with self.assertRaises(bootstrap.SetupError) as raised:
            operation()
        self.assertEqual(str(raised.exception), code)

    def write_database(self, sql, parameters=()):
        connection = sqlite3.connect(self.path / bootstrap.DATABASE_FILE)
        try:
            connection.execute(sql, parameters)
            connection.commit()
        finally:
            connection.close()

    def test_fresh_runtime_created_privately_with_independent_accounts(self):
        self.assertFalse(self.runtime.exists())
        state = self.create()
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o700)
        self.assertEqual(len(state.token_hashes), 5)
        for item in self.path.iterdir():
            self.assertEqual(item.stat().st_mode & 0o777, 0o600)
        self.assertEqual(state.metadata["seed_counts"], {
            "profiles": 500, "reservations": 2000, "flight_instances": 9000,
            "members": 5, "policies": 1})
        source_db = self.source[0]
        for alias, order_id in bootstrap.DEMO_ORDERS.items():
            self.assertEqual(state.metadata["accounts"][alias]["owner_id"],
                             source_db["reservations"][order_id]["user_id"])

    def test_repeated_init_refuses_without_replacing_credentials_or_database(self):
        self.create()
        before = self.snapshot()
        self.expect_error("state_already_exists_init_refused", lambda: bootstrap.initialize_state(self.path))
        self.assertTrue(before == self.snapshot(), "refused initialization changed files")

    def test_cli_check_preserves_all_file_bytes_and_file_set(self):
        self.create()
        before = self.snapshot()
        output = io.StringIO()
        with redirect_stdout(output):
            result = self.cli.main(["--sqlite-reference", "--state", str(self.path), "--check"])
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "checked")
        self.assertTrue(before == self.snapshot(), "read-only check changed file bytes or file set")
        self.assertEqual(set(self.snapshot()), {bootstrap.STATE_FILE, bootstrap.CREDENTIALS_FILE,
                                             bootstrap.DATABASE_FILE, bootstrap.LICENSE_FILE})

    def test_check_missing_runtime_does_not_create_directory(self):
        self.expect_error("state_runtime_parent_missing", lambda: bootstrap.load_state(self.path))
        self.assertFalse(self.runtime.exists())

    def test_runtime_symlink_refused_without_writing_target(self):
        target = self.project / "unrelated"
        target.mkdir(mode=0o700)
        self.runtime.symlink_to(target, target_is_directory=True)
        self.expect_error("state_symlink_or_parent_not_allowed", lambda: bootstrap.initialize_state(self.path))
        self.assertEqual(list(target.iterdir()), [])

    def test_non_sqlite_database_rejected_without_repair_or_migration(self):
        self.create()
        (self.path / bootstrap.DATABASE_FILE).write_bytes(b"this is not a SQLite database")
        before = self.snapshot()
        self.expect_error("state_database_invalid_or_unavailable", lambda: bootstrap.load_state(self.path))
        self.assertTrue(before == self.snapshot(), "invalid DB was modified by health check")

    def test_missing_database_is_not_created(self):
        self.create()
        database = self.path / bootstrap.DATABASE_FILE
        database.unlink()
        self.expect_error("state_database_missing", lambda: bootstrap.load_state(self.path))
        self.assertFalse(database.exists())

    def test_missing_required_table_and_wrong_migration_are_rejected(self):
        self.create()
        self.write_database("UPDATE airline_schema_migrations SET sha256=?", ("0" * 64,))
        self.expect_error("state_database_migration_mismatch", lambda: bootstrap.load_state(self.path))
        expected = hashlib.sha256(bootstrap.MIGRATION.read_bytes()).hexdigest()
        self.write_database("UPDATE airline_schema_migrations SET sha256=?", (expected,))
        self.write_database("DROP TABLE airline_operations")
        self.expect_error("state_database_schema_mismatch", lambda: bootstrap.load_state(self.path))

    def test_member_role_owner_and_active_must_match_fixed_source(self):
        state = self.create()
        account = state.metadata["accounts"]["traveler-charge"]
        update = "UPDATE airline_members SET role=?,owner_id=?,active=? WHERE workspace=? AND actor_id=?"
        for role, owner, active in (("operator", account["owner_id"], 1),
                                    ("traveler", None, 1),
                                    ("traveler", account["owner_id"], 0)):
            with self.subTest(kind="membership_mismatch"):
                self.write_database(update, (role, owner, active, state.workspace, account["actor_id"]))
                self.expect_error("state_database_membership_mismatch", lambda: bootstrap.load_state(self.path))
        self.write_database(update, ("traveler", account["owner_id"], 1, state.workspace, account["actor_id"]))
        self.assertEqual(bootstrap.load_state(self.path).workspace, state.workspace)

    def test_active_workspace_policy_must_match_version_hash_and_original_text(self):
        state = self.create()
        original = {"active": True, "policy_version": bootstrap.POLICY_VERSION,
                    "sha256": bootstrap.POLICY_SHA256, "text": self.source[1]}
        update = "UPDATE airline_entities SET data_json=? WHERE workspace=? AND kind='policy' AND entity_id='active'"
        for field, value in (("active", False), ("policy_version", "other-policy"),
                             ("sha256", "0" * 64), ("text", self.source[1] + "\n")):
            with self.subTest(field=field):
                self.write_database(update, (json.dumps(original | {field: value}), state.workspace))
                self.expect_error("state_database_policy_mismatch", lambda: bootstrap.load_state(self.path))
        self.write_database(update, (json.dumps(original), state.workspace))
        self.assertEqual(bootstrap.load_state(self.path).workspace, state.workspace)

    def test_wrong_workspace_is_not_accepted_by_matching_metadata_and_credentials(self):
        self.create()
        instance = uuid4().hex
        for filename in (bootstrap.STATE_FILE, bootstrap.CREDENTIALS_FILE):
            path = self.path / filename
            value = json.loads(path.read_text())
            value.update(instance_id=instance, workspace="airline-" + instance)
            path.write_text(json.dumps(value))
        self.expect_error("state_database_policy_mismatch", lambda: bootstrap.load_state(self.path))

    def test_nonempty_wal_is_busy_not_ignored_or_reported_as_corruption(self):
        self.create()
        wal = self.path / (bootstrap.DATABASE_FILE + "-wal")
        descriptor = os.open(wal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(b"uncheckpointed WAL must not be ignored")
        before = self.snapshot()
        self.expect_error("storage_state_busy", lambda: bootstrap.load_state(self.path))
        self.assertTrue(before == self.snapshot(), "busy check changed DB or WAL")

    def test_legitimate_committed_business_changes_remain_loadable(self):
        state = self.create()
        repository = bootstrap.SQLiteRepository(self.path / bootstrap.DATABASE_FILE)
        repository.initialize()
        service = bootstrap.AirlineService(repository, workspace=state.workspace)
        traveler = Actor(state.metadata["accounts"]["traveler-charge"]["actor_id"])
        operator = Actor(state.metadata["accounts"]["operator"]["actor_id"])
        request = service.create_request(traveler, "0BMOWC", "change date")
        quote = service.quote_change(traveler, request["request_id"], request["revision"],
                                     "HAT008", "2024-05-16", "economy", "gift_card_1617909")
        service.confirm(traveler, quote["quote_id"], quote["digest"])
        service.submit(operator, quote["quote_id"], quote["digest"], "bootstrap-isolated-commit")
        before = self.snapshot()
        loaded = bootstrap.load_state(self.path)
        self.assertEqual(loaded.workspace, state.workspace)
        self.assertTrue(before == self.snapshot(), "check changed legitimate committed state")

    def test_live_listener_refused_and_closed_listener_port_reusable(self):
        dummy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        replacement = None
        try:
            dummy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            dummy.bind(("127.0.0.1", 0))
            dummy.listen(1)
            port = dummy.getsockname()[1]
            self.expect_error("independent_loopback_port_unavailable", lambda: bootstrap.bind_listener(port))
            dummy.close()
            replacement = bootstrap.bind_listener(port)
            self.assertEqual(replacement.getsockname(), ("127.0.0.1", port))
        finally:
            dummy.close()
            if replacement is not None:
                replacement.close()


if __name__ == "__main__":
    unittest.main()
