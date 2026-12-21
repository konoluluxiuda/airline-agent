"""A3 activation must not reuse old state, silently repair, or enable a provider."""
from contextlib import redirect_stderr, redirect_stdout
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.airline import bootstrap
from support_workbench.airline.policy_index import PolicyIndex


class AirlineRagBootstrap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = bootstrap.validate_sources()
        spec = importlib.util.spec_from_file_location('airline_rag_cli_test', ROOT / 'scripts/airline_rag_web.py')
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='airline-a3-bootstrap-')
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name)
        self.runtime = self.project / 'runtime'
        for module, name, value in ((bootstrap, 'PROJECT_ROOT', self.project),
                                     (bootstrap, 'RUNTIME_ROOT', self.runtime),
                                     (self.cli, 'ROOT', self.project)):
            context = patch.object(module, name, value)
            context.start()
            self.addCleanup(context.stop)
        context = patch.object(bootstrap, 'validate_sources', return_value=self.source)
        context.start()
        self.addCleanup(context.stop)
        self.state = self.runtime / 'airline-a3-test'
        self.flags = ['--sqlite-reference', '--agent-fixture', '--policy-index', '--state', str(self.state)]

    def call(self, flags):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = self.cli.main(flags)
            except SystemExit as error:
                return error.code, out.getvalue(), err.getvalue()
        return code, out.getvalue(), err.getvalue()

    def initialize(self):
        code, out, err = self.call(self.flags + ['--init'])
        self.assertEqual((code, err), (0, ''))
        return json.loads(out)

    def snapshot(self):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.state.iterdir() if p.is_file()}

    def test_fresh_activation_has_index_fingerprint_and_private_independent_ledger(self):
        response = self.initialize()
        marker = json.loads((self.state / self.cli.MARKER).read_text())
        self.assertEqual(response['model_provider_calls'], 0)
        self.assertTrue(marker['runtime_policy_index_active'])
        self.assertFalse(marker['real_model_configured'])
        self.assertEqual(marker['policy_index'], PolicyIndex.load().metadata())
        self.assertEqual(marker['runtime_mode'], 'langchain-langgraph-rag-fixture')
        self.assertTrue((self.state / self.cli.AGENT_DB).read_bytes().startswith(b'SQLite format 3\x00'))
        self.assertFalse((self.state / 'agent-state.json').exists())
        for item in self.state.iterdir():
            self.assertEqual(item.stat().st_mode & 0o777, 0o600)

    def test_every_activation_flag_is_explicit(self):
        for flag in ('--sqlite-reference', '--agent-fixture', '--policy-index'):
            code, _out, err = self.call([item for item in self.flags if item != flag] + ['--init'])
            self.assertEqual(code, 2)
            self.assertIn('are required', err)
            self.assertFalse(self.runtime.exists())

    def test_a1_a2_or_unrelated_paths_are_rejected_without_read_or_mutation(self):
        for name in ('airline-a1-demo', 'airline-a2-demo', 'old-support'):
            flags = self.flags[:-1] + [str(self.runtime / name), '--init']
            code, _out, err = self.call(flags)
            self.assertEqual(code, 2)
            self.assertIn('new_airline_a3_state_required', err)
            self.assertFalse(self.runtime.exists())

    def test_repeat_initialization_never_replaces_accounts_or_ledger(self):
        self.initialize()
        before = self.snapshot()
        code, _out, err = self.call(self.flags + ['--init'])
        self.assertEqual(code, 2)
        self.assertIn('state_already_exists_init_refused', err)
        self.assertEqual(before, self.snapshot())

    def test_changed_activation_fingerprint_refuses_before_listener_or_recovery(self):
        self.initialize()
        marker_path = self.state / self.cli.MARKER
        marker = json.loads(marker_path.read_text())
        marker['policy_index']['index_version'] = 'other-index'
        marker_path.write_text(json.dumps(marker))
        before = self.snapshot()
        with patch.object(self.cli, 'bind_listener') as bind:
            code, _out, err = self.call(self.flags + ['--port', '18202'])
        self.assertEqual(code, 2)
        self.assertIn('agent_marker_mismatch', err)
        bind.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_lost_ledger_is_never_recreated_on_normal_start(self):
        self.initialize()
        (self.state / self.cli.AGENT_DB).unlink()
        before = self.snapshot()
        with patch.object(self.cli, 'bind_listener') as bind:
            code, _out, _err = self.call(self.flags + ['--port', '18202'])
        self.assertEqual(code, 2)
        self.assertEqual(before, self.snapshot())
        bind.assert_not_called()

    def test_old_demo_ports_are_refused_without_state_io(self):
        for port in (18195, 18198):
            code, _out, err = self.call(self.flags + ['--port', str(port)])
            self.assertEqual(code, 2)
            self.assertIn('prior_airline_demo_port_reserved', err)
            self.assertFalse(self.runtime.exists())

    def test_second_host_cannot_recover_or_bind_same_state(self):
        self.initialize()
        lock = self.state / 'agent-host.lock'
        descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(self.cli, 'bind_listener') as bind:
                code, _out, err = self.call(self.flags + ['--port', '18202'])
            self.assertEqual(code, 2)
            self.assertIn('agent_instance_already_running', err)
            bind.assert_not_called()
        finally:
            os.close(descriptor)


if __name__ == '__main__':
    unittest.main()
