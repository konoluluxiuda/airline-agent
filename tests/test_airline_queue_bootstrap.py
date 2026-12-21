"""A9 CLI isolation/preparation tests with lightweight disposable state only.

Bootstrap/source seeding, application, service, graph and server are mocked.
Queue ledgers are real small temporary SQLite files. No previous runtime,
credentials, provider key, full benchmark DB or network is accessed.
"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))

from support_workbench.airline import bootstrap
from support_workbench.airline.policy_index import PolicyIndex
from support_workbench.airline_queue import QueueStore


class AirlineQueueBootstrapTests(unittest.TestCase):
    FLAGS = ('--sqlite-reference', '--agent-fixture', '--policy-index')

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            'airline_queue_bootstrap_test_cli', PROJECT / 'scripts/airline_queue_web.py')
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='airline-a9-bootstrap-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'isolated-project'
        self.root.mkdir(mode=0o700)
        self.runtime = self.root / 'runtime'
        self.path = self.runtime / 'airline-a9-test'
        self.state = SimpleNamespace(path=self.path, workspace='synthetic-a9-workspace',
                                     metadata={'instance_id': 'a' * 32}, token_hashes={})
        self.index = Mock()
        self.index.metadata.return_value = {'retriever': 'synthetic-test-index', 'source_sha256': 'b' * 64}
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        for target, attribute, value in (
            (self.cli, 'ROOT', self.root), (bootstrap, 'PROJECT_ROOT', self.root),
            (bootstrap, 'RUNTIME_ROOT', self.runtime),
        ):
            self.contexts.enter_context(patch.object(target, attribute, value))
        self.contexts.enter_context(patch('importlib.metadata.version', side_effect=lambda name: {
            'langchain': '1.3.14', 'langgraph': '1.2.10'}[name]))
        self.contexts.enter_context(patch.object(PolicyIndex, 'load', return_value=self.index))
        self.initialize = self.contexts.enter_context(patch.object(
            self.cli, 'initialize_state', side_effect=self.synthetic_initialize))
        self.load = self.contexts.enter_context(patch.object(self.cli, 'load_state', return_value=self.state))

    def synthetic_initialize(self, value):
        # Exercise the actual lexical/symlink guard, without source reads/seed.
        path = bootstrap.state_path(value, create_runtime=True)
        if path.exists():
            raise bootstrap.SetupError('state_already_exists_init_refused')
        path.mkdir(mode=0o700)
        self.assertEqual(path, self.state.path)
        return self.state

    def invoke(self, command, *extra, flags=None, path=None, job=None):
        argv = [command, '--state', str(path or self.path),
                *(self.FLAGS if flags is None else flags), *extra]
        output, error = io.StringIO(), io.StringIO()
        with ExitStack() as stack:
            # These imports resolve only installed local application modules.
            # All operational boundaries are replaced before main is entered.
            repository = stack.enter_context(patch(
                'support_workbench.airline.repository.SQLiteRepository'))
            service = stack.enter_context(patch(
                'support_workbench.airline.service.AirlineService',
                return_value=SimpleNamespace(workspace=self.state.workspace)))
            controller = stack.enter_context(patch(
                'support_workbench.airline_queue_runtime.QueuedAgentController'))
            worker = stack.enter_context(patch(
                'support_workbench.airline_queue_runtime.run_once', return_value=job))
            server = stack.enter_context(patch('uvicorn.Server'))
            application = stack.enter_context(patch('support_workbench.airline.api.create_app'))
            listener = Mock()
            bind = stack.enter_context(patch.object(self.cli, 'bind_listener', return_value=listener))
            store = stack.enter_context(patch('support_workbench.airline_queue.QueueStore', wraps=QueueStore))
            recover = stack.enter_context(patch.object(
                QueueStore, 'recover', side_effect=AssertionError('global recovery forbidden')))
            stack.enter_context(patch('socket.socket', side_effect=AssertionError('network forbidden')))
            stack.enter_context(patch('socket.create_connection', side_effect=AssertionError('network forbidden')))
            self.boundaries = SimpleNamespace(repository=repository, service=service,
                controller=controller, worker=worker, server=server, application=application,
                bind=bind, store=store, recover=recover, listener=listener)
            with redirect_stdout(output), redirect_stderr(error):
                try:
                    result = self.cli.main(argv)
                finally:
                    self.stdout, self.stderr = output.getvalue(), error.getvalue()
        return result

    def expect_exit(self, command, text, *extra, **kwargs):
        with self.assertRaises(SystemExit) as error:
            self.invoke(command, *extra, **kwargs)
        self.assertEqual(error.exception.code, 2)
        self.assertIn(text, self.stderr)

    def prepare(self):
        self.assertEqual(self.invoke('init'), 0)
        self.assertEqual(json.loads(self.stdout)['status'], 'initialized')

    def snapshot(self):
        return {p.name: (p.stat().st_mode & 0o777, p.stat().st_mtime_ns,
                         hashlib.sha256(p.read_bytes()).hexdigest())
                for p in self.path.iterdir() if p.is_file()}

    def test_all_three_explicit_fixture_storage_index_flags_are_required(self):
        for flags in ((), self.FLAGS[:2], self.FLAGS[1:], self.FLAGS[::2]):
            with self.subTest(flags=flags):
                self.expect_exit('init', 'arguments invalid', flags=flags)
                self.initialize.assert_not_called()
                self.load.assert_not_called()
                self.boundaries.store.assert_not_called()
                self.assertFalse(self.runtime.exists())

    def test_only_direct_new_a9_state_name_is_accepted_before_state_access(self):
        for path in (self.runtime / 'airline-a3-old', self.runtime / 'airline-a5-old',
                     self.runtime / 'airline-a1-old', self.root / 'airline-a9-outside',
                     self.runtime / 'airline-a9-one' / '..' / 'airline-a9-two'):
            with self.subTest(path=str(path)):
                self.expect_exit('init', 'new_airline_a9_state_required', path=path)
                self.initialize.assert_not_called()
                self.load.assert_not_called()
                self.boundaries.store.assert_not_called()
        self.assertFalse(self.runtime.exists())

    def test_new_init_creates_only_private_marker_and_small_independent_queue(self):
        self.prepare()
        self.assertEqual(set(p.name for p in self.path.iterdir()),
                         {self.cli.MARKER, self.cli.QUEUE_DB})
        for path in self.path.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        marker = json.loads((self.path / self.cli.MARKER).read_text())
        self.assertEqual(marker, self.cli.activation_marker(self.state, self.index))
        self.assertFalse(marker['real_model_configured'])
        self.assertFalse(marker['automatic_lost_work_retry'])
        self.assertEqual(marker['queue_database'], self.cli.QUEUE_DB)
        self.assertLess((self.path / self.cli.QUEUE_DB).stat().st_size, 300_000)
        self.boundaries.service.assert_not_called()
        self.boundaries.worker.assert_not_called()
        self.boundaries.bind.assert_not_called()
        self.boundaries.server.assert_not_called()
        self.assertNotIn('token', self.stdout)

    def test_init_existing_state_refuses_without_overwriting_marker_or_ledger(self):
        self.prepare()
        before = self.snapshot()
        self.expect_exit('init', 'state_already_exists_init_refused')
        self.assertEqual(self.snapshot(), before)
        self.boundaries.store.assert_not_called()

    def test_old_airline_and_medical_ports_rejected_before_state_load(self):
        for port in (18195, 18198, 18201, 18204, 18205, 7896, 3037):
            with self.subTest(port=port):
                self.expect_exit('api', 'port', '--port', str(port))
                self.load.assert_not_called()
                self.boundaries.bind.assert_not_called()
        self.assertFalse(self.runtime.exists())

    def test_normal_start_missing_marker_refuses_before_store_constructor(self):
        self.prepare()
        (self.path / self.cli.MARKER).unlink()
        before = self.snapshot()
        self.expect_exit('api', 'state_file_unavailable', '--port', '18210')
        self.boundaries.store.assert_not_called()
        self.boundaries.repository.assert_not_called()
        self.boundaries.bind.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_missing_ledger_is_not_recreated_or_budget_reset(self):
        self.prepare()
        path = self.path / self.cli.QUEUE_DB
        ledger = QueueStore(path)
        run = ledger.start(self.state.workspace, 'synthetic-actor', 'synthetic-request', 1, 'budget-key')
        claim = ledger.claim(self.state.workspace, 'synthetic-worker')
        with ledger.bound(claim):
            ledger.reserve(self.state.workspace, 'synthetic-actor', run['run_id'], 'model')
        saved = self.path / 'saved-queue-ledger.sqlite3'
        path.rename(saved)
        before = self.snapshot()
        self.expect_exit('worker', 'state_file_unavailable', '--once')
        self.assertFalse(path.exists())
        self.assertEqual(self.snapshot(), before)
        self.boundaries.store.assert_not_called()
        self.boundaries.worker.assert_not_called()
        connection = sqlite3.connect(saved.as_uri() + '?mode=ro', uri=True)
        try:
            self.assertEqual(connection.execute('SELECT models FROM airline_agent_requests').fetchone(), (1,))
        finally:
            connection.close()

    def test_wrong_marker_scope_or_activation_refused_without_mutation(self):
        self.prepare()
        path = self.path / self.cli.MARKER
        marker = json.loads(path.read_text())
        for field, value in (('workspace', 'another-workspace'), ('runtime_mode', 'old-fixture'),
                             ('policy_index', {}), ('queue_database', 'another.sqlite3')):
            with self.subTest(field=field):
                path.write_text(json.dumps(marker | {field: value}))
                before = self.snapshot()
                self.expect_exit('api', 'queue_marker_mismatch', '--port', '18210')
                self.boundaries.store.assert_not_called()
                self.boundaries.bind.assert_not_called()
                self.assertEqual(self.snapshot(), before)

    def test_corrupt_marker_error_never_echoes_marker_contents(self):
        self.prepare()
        marker = self.path / self.cli.MARKER
        marker.write_text('synthetic-private-marker-not-valid-json')
        before = self.snapshot()
        self.expect_exit('worker', 'operation unavailable', '--once')
        self.assertNotIn('synthetic-private-marker', self.stderr)
        self.boundaries.store.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_api_bootstrap_uses_mock_listener_and_never_recovers_or_runs_graph(self):
        self.prepare()
        self.assertEqual(self.invoke('api', '--port', '18210'), 0)
        self.boundaries.bind.assert_called_once_with(18210)
        self.boundaries.server.return_value.run.assert_called_once_with(sockets=[self.boundaries.listener])
        self.boundaries.application.assert_called_once()
        self.boundaries.recover.assert_not_called()
        self.boundaries.worker.assert_not_called()
        self.boundaries.controller.return_value.close.assert_called_once()
        self.assertFalse(json.loads(self.stdout)['api_dispatches_graph'])

    def test_worker_once_has_no_listener_server_or_global_recovery(self):
        self.prepare()
        for job in (None, {'run_id': 'synthetic-run', 'state': 'needs_info',
                           'queue': {'state': 'finished', 'generation': 1, 'attempts': 1, 'lease_until': None}}):
            with self.subTest(has_job=job is not None):
                self.assertEqual(self.invoke('worker', '--once', '--worker-id', 'worker-test', job=job), 0)
                self.boundaries.worker.assert_called_once_with(
                    self.boundaries.controller.return_value, 'worker-test', lease_seconds=10)
                self.boundaries.bind.assert_not_called()
                self.boundaries.server.assert_not_called()
                self.boundaries.application.assert_not_called()
                self.boundaries.recover.assert_not_called()
                self.assertEqual(json.loads(self.stdout), {
                    'status': 'processed' if job else 'idle', 'job': job, 'provider_calls': 0})

    def test_argument_errors_are_safe_and_do_not_read_state(self):
        secret = 'synthetic-private-input-marker'
        cases = [('api', '--port', secret), ('init', '--unexpected-' + secret),
                 ('worker', '--once', '--worker-id', secret + '/bad'), ('worker',)]
        for command, *extra in cases:
            with self.subTest(command=command, extra=extra):
                self.expect_exit(command, 'arguments invalid', *extra)
                self.assertNotIn(secret, self.stderr)
                self.initialize.assert_not_called()
                self.load.assert_not_called()
                self.boundaries.store.assert_not_called()

    def test_symlinked_runtime_parent_refuses_before_any_target_write(self):
        outside = self.root / 'unrelated'
        outside.mkdir(mode=0o700)
        self.runtime.symlink_to(outside, target_is_directory=True)
        self.expect_exit('init', 'state_symlink_or_parent_not_allowed')
        self.assertEqual(list(outside.iterdir()), [])
        self.boundaries.store.assert_not_called()


if __name__ == '__main__':
    unittest.main()
