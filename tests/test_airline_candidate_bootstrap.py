"""A17 explicit activation boundaries using new temporary private instances."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from support_workbench.airline import bootstrap

SPEC = importlib.util.spec_from_file_location("airline_a17_candidate_cli_test", PROJECT / "scripts/airline_candidate_web.py")
CLI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLI)


class CandidateBootstrapBoundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Fixed public source only, never a prior runtime or provider file.
        cls.source = bootstrap.validate_sources()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="a17b-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project"
        self.root.mkdir(mode=0o700)
        self.runtime = self.root / "runtime"
        self.state = self.runtime / "airline-a17-test"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for module, key, value in ((bootstrap, "PROJECT_ROOT", self.root),
                                   (bootstrap, "RUNTIME_ROOT", self.runtime), (CLI, "ROOT", self.root)):
            self.stack.enter_context(patch.object(module, key, value))
        self.stack.enter_context(patch.object(bootstrap, "validate_sources", return_value=self.source))
        self.stack.enter_context(patch.object(socket, "socket", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch.object(subprocess, "Popen", side_effect=AssertionError("process forbidden")))
        self.flags = ["--sqlite-reference", "--agent-fixture", "--policy-index", "--query-profile",
                      "bilingual_glossary_v0", "--state", str(self.state)]

    @staticmethod
    def call(flags):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = CLI.main(flags)
            except SystemExit as error:
                code = error.code
        return code, out.getvalue(), err.getvalue()

    def initialize(self):
        code, out, err = self.call(self.flags + ["--init"])
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def snapshot(self):
        return {path.name: (path.stat().st_mode & 0o777, hashlib.sha256(path.read_bytes()).hexdigest())
                for path in self.state.iterdir() if path.is_file()}

    def test_all_activation_flags_profile_and_operation_are_explicit_before_state_creation(self):
        invalid = [[value for value in self.flags if value != flag] + ["--init"]
                   for flag in ("--sqlite-reference", "--agent-fixture", "--policy-index")]
        invalid.extend((self.flags[:-4] + self.flags[-2:] + ["--init"],
                        ["--query-profile", "automatic", "--state", str(self.state), "--init"],
                        self.flags, self.flags + ["--init", "--port", "18240"]))
        with patch.object(CLI, "initialize_state", side_effect=AssertionError("invalid flags initialized state")) as initialize:
            for flags in invalid:
                with self.subTest(flags=flags):
                    self.assertEqual(self.call(flags)[0], 2)
                    self.assertFalse(self.runtime.exists())
        initialize.assert_not_called()

    def test_old_state_paths_and_reserved_ports_are_not_opened_or_modified(self):
        self.runtime.mkdir(mode=0o700)
        old = self.runtime / "airline-a3-existing"
        old.mkdir(mode=0o700)
        sentinel = old / "keep"
        sentinel.write_bytes(b"existing demonstration remains frozen")
        before = sentinel.read_bytes()
        with patch.object(CLI, "load_state", side_effect=AssertionError("old state read")) as load:
            for name in ("airline-a3-existing", "airline-a12-existing", "unrelated", "airline-a17-"):
                flags = self.flags[:-1] + [str(self.runtime / name), "--init"]
                with self.subTest(name=name):
                    self.assertEqual(self.call(flags)[0], 2)
            for port in (18195, 18198, 18201):
                with self.subTest(port=port):
                    self.assertEqual(self.call(self.flags + ["--port", str(port)])[0], 2)
        load.assert_not_called()
        self.assertEqual(sentinel.read_bytes(), before)
        self.assertEqual({path.name for path in self.runtime.iterdir()}, {old.name})

    def test_new_profile_instance_has_private_marker_and_ledger_and_read_only_check(self):
        response = self.initialize()
        from support_workbench.airline.candidate_policy import CandidatePolicyIndex
        marker = json.loads((self.state / CLI.MARKER).read_bytes())
        self.assertEqual(response["query_profile"], "bilingual_glossary_v0")
        self.assertEqual(response["model_provider_calls"], 0)
        self.assertEqual(marker["policy_index"], CandidatePolicyIndex.load(profile="bilingual_glossary_v0").metadata())
        self.assertTrue(marker["profile_change_requires_new_state"])
        self.assertFalse(marker["real_model_configured"])
        self.assertTrue((self.state / CLI.AGENT_DB).read_bytes().startswith(b"SQLite format 3\x00"))
        self.assertFalse((self.state / "agent-state.json").exists())
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        self.assertTrue(all(path.stat().st_mode & 0o777 == 0o600 for path in self.state.iterdir()))
        before = self.snapshot()
        code, out, err = self.call(self.flags + ["--check"])
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(json.loads(out)["read_only"])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.state / "agent-host.lock").exists())

    def test_initialization_collision_preserves_accounts_marker_and_ledger(self):
        self.initialize()
        before = self.snapshot()
        self.assertEqual(self.call(self.flags + ["--init"])[0], 2)
        self.assertEqual(self.snapshot(), before)

    def test_switching_profile_requires_new_state_and_fails_before_listener(self):
        self.initialize()
        before = self.snapshot()
        changed = ["raw_bm25" if value == "bilingual_glossary_v0" else value for value in self.flags]
        with patch.object(CLI, "bind_listener", side_effect=AssertionError("profile mismatch bound listener")) as bind:
            for operation in (["--check"], ["--port", "18240"]):
                with self.subTest(operation=operation):
                    self.assertEqual(self.call(changed + operation)[0], 2)
        bind.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_marker_drift_and_missing_ledger_refuse_without_repair_or_listener(self):
        self.initialize()
        marker_path = self.state / CLI.MARKER
        original = marker_path.read_bytes()
        marker = json.loads(original)
        marker["policy_index"]["index_version"] = "changed-index"
        marker_path.write_bytes(json.dumps(marker).encode())
        with patch.object(CLI, "bind_listener", side_effect=AssertionError("invalid state bound listener")) as bind:
            before = self.snapshot()
            self.assertEqual(self.call(self.flags + ["--port", "18240"])[0], 2)
            self.assertEqual(self.snapshot(), before)
            marker_path.write_bytes(original)
            (self.state / CLI.AGENT_DB).unlink()
            before = self.snapshot()
            self.assertEqual(self.call(self.flags + ["--port", "18240"])[0], 2)
            self.assertEqual(self.snapshot(), before)
            self.assertFalse((self.state / CLI.AGENT_DB).exists())
        bind.assert_not_called()

    def test_held_host_lock_rejects_startup_without_listener_or_ledger_recovery(self):
        self.initialize()
        lock = self.state / "agent-host.lock"
        descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            before = self.snapshot()
            from support_workbench.airline.agent_store import AgentStore
            with patch.object(CLI, "bind_listener", side_effect=AssertionError("locked state bound listener")) as bind, \
                    patch.object(AgentStore, "recover", side_effect=AssertionError("locked state recovered ledger")) as recover:
                self.assertEqual(self.call(self.flags + ["--port", "18240"])[0], 2)
            bind.assert_not_called()
            recover.assert_not_called()
            self.assertEqual(self.snapshot(), before)
        finally:
            os.close(descriptor)


if __name__ == "__main__":
    unittest.main()
