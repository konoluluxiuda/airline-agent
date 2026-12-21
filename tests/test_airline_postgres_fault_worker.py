"""A12 fault helper boundaries; temporary files and mocks, no PG or provider.

Real process/PG/graph execution belongs to the independent deployment replay.
These tests exercise signal files and the callback gate, without pretending
mocked claims prove durable database behavior.
"""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
SPEC = importlib.util.spec_from_file_location('airline_a12_fault_worker_tests',
    ROOT / 'scripts/airline_postgres_fault_worker.py')
WORKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WORKER)


class PostgresFaultWorkerBoundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='airline-a12-fault-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        self.state_path = self.runtime / 'airline-a12-owned-test'
        self.state_path.mkdir(mode=0o700)
        self.ready = self.state_path / 'fault-ready.json'
        self.release = self.state_path / 'fault-release.json'
        self.store = MagicMock()
        self.claim = {'run_id': 'b' * 32, 'actor_id': 'ACTOR-SECRET-DECOY',
                      'workspace': 'owned-workspace', 'token': 'LEASE-TOKEN-SECRET-DECOY',
                      'worker_id': 'fault-worker', 'generation': 1, 'lease_until': 1_800_000_002.0}
        self.store.claim.return_value = self.claim
        self.store.bound.side_effect = lambda _claim: nullcontext()
        self.store.current_claim.return_value = self.claim
        self.run = {'run_id': self.claim['run_id'], 'queue': {'lease_until': 1_800_000_003.0},
                    'dispatches': [{'kind': 'model', 'state': 'reserved_unknown'},
                                   {'kind': 'tool', 'state': 'completed'}]}
        self.store.get.return_value = self.run
        self.local = SimpleNamespace(path=self.state_path, workspace='owned-workspace',
            repository=object(), store=self.store,
            config={'dsn': 'DSN-SECRET-DECOY', 'provision': 'PROVISION-SECRET-DECOY'},
            token_hashes={'APP-TOKEN-SECRET-DECOY': 'ACTOR-SECRET-DECOY'})
        self.index = object()
        self.patches = [patch.object(WORKER, 'ROOT', self.root),
                        patch.object(WORKER, '_instance', return_value=(self.local, self.index)),
                        patch.object(socket, 'socket', side_effect=AssertionError('network_forbidden')),
                        patch.object(socket, 'create_connection', side_effect=AssertionError('network_forbidden')),
                        patch.object(WORKER.os, 'environ', {})]
        self.active = [item.start() for item in self.patches]
        for item in self.patches:
            self.addCleanup(item.stop)

    def args(self, mode='claim-crash', **overrides):
        values = {'state': self.state_path, 'mode': mode,
                  'ready-file': self.ready, 'lease-seconds': '2'} | overrides
        return [part for key, value in values.items() for part in ('--' + key, str(value))] + [
            '--agent-fixture', '--fault-injection']

    def invoke(self, args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = WORKER.main(args)
            except SystemExit as error:
                code = error.code
        return code, output.getvalue(), errors.getvalue()

    def reject_early(self, args):
        self.active[1].reset_mock()
        code, output, errors = self.invoke(args)
        self.assertEqual(code, 2)
        self.active[1].assert_not_called()
        self.assertNotIn('SECRET-DECOY', output + errors)
        return output + errors

    def test_both_explicit_fault_flags_are_required_before_state_loading(self):
        for missing in ('--agent-fixture', '--fault-injection'):
            with self.subTest(missing=missing):
                self.reject_early([arg for arg in self.args() if arg != missing])

    def test_only_new_application_prefix_and_direct_runtime_child_are_allowed(self):
        for name in ('airline-a11-existing', 'airline-a9-existing', 'airline-a5-existing',
                     'airline-a12-db-newcluster', 'airline-a12-', 'airline-a12-bad.name'):
            with self.subTest(name=name):
                self.reject_early(self.args(state=self.runtime / name))
        self.reject_early(self.args(state=self.state_path / '..' / self.state_path.name))
        self.reject_early(self.args(state=self.root / self.state_path.name))

    def test_signal_escape_reserved_config_and_overlapping_paths_are_rejected(self):
        for value in (self.root / 'outside.json', self.state_path / '..' / 'outside.json',
                      self.state_path / 'runtime-config.json', self.state_path / 'credentials.json',
                      self.state_path / 'postgres-agent-state.json', self.state_path / 'deepseek.key'):
            with self.subTest(path=value):
                self.reject_early(self.args(**{'ready-file': value}))
        self.reject_early(self.args('entered-fixture'))
        self.reject_early(self.args('entered-fixture', **{'release-file': self.ready}))
        self.reject_early(self.args(**{'release-file': self.release}))

    def test_preexisting_or_symlink_signals_are_never_overwritten(self):
        for name in ('ready-file', 'release-file'):
            with self.subTest(name=name):
                target = self.ready if name == 'ready-file' else self.release
                target.write_text('original synthetic signal')
                target.chmod(0o600)
                before = (target.read_bytes(), target.stat().st_mtime_ns)
                self.reject_early(self.args('entered-fixture', **{'release-file': self.release}))
                self.assertEqual((target.read_bytes(), target.stat().st_mtime_ns), before)
                target.unlink()
                target.symlink_to(self.state_path / 'absent-target')
                self.reject_early(self.args('entered-fixture', **{'release-file': self.release}))
                target.unlink()

    def test_parser_and_numeric_rejections_never_echo_unknown_values(self):
        for args in (self.args(mode='SECRET-DECOY'), self.args() + ['--dsn', 'DSN-SECRET-DECOY'],
                     self.args(**{'lease-seconds': 'SECRET-DECOY'})):
            with self.subTest(args=args):
                text = self.reject_early(args)
                self.assertNotIn(str(self.state_path), text)
        for number in ('nan', 'inf', '-inf', '0', '31'):
            with self.subTest(number=number):
                self.reject_early(self.args(**{'lease-seconds': number}))

    def test_crash_modes_write_only_safe_private_facts_after_claim_or_reserve(self):
        for mode, kind in (('claim-crash', None), ('reserved-model-crash', 'model'),
                           ('reserved-tool-crash', 'tool')):
            with self.subTest(mode=mode):
                self.store.reset_mock()
                path = self.state_path / (mode + '.json')
                order = []
                self.store.claim.side_effect = lambda *_a, **_k: order.append('claim') or self.claim
                self.store.reserve.side_effect = lambda *_a, **_k: order.append('reserve') or 'dispatch'
                actual_ready = WORKER._ready
                def ready(*args, **kwargs):
                    order.append('ready')
                    actual_ready(*args, **kwargs)
                with patch.object(WORKER, '_ready', side_effect=ready), \
                     patch.object(WORKER.os, '_exit', side_effect=SystemExit(17)) as hard_exit:
                    code, output, errors = self.invoke(self.args(mode, **{'ready-file': path}))
                self.assertEqual(code, 17)
                hard_exit.assert_called_once_with(17)
                self.assertEqual(output + errors, '')
                self.assertEqual(order, ['claim', 'ready'] if kind is None else ['claim', 'reserve', 'ready'])
                record = json.loads(path.read_text())
                self.assertEqual(set(record), {'mode', 'event', 'run_id', 'generation',
                                               'lease_until', 'dispatch_kind', 'provider_calls'})
                self.assertEqual(record['event'], WORKER._EVENTS[mode])
                self.assertEqual(record['dispatch_kind'], kind)
                self.assertEqual(record['provider_calls'], 0)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertNotIn('SECRET-DECOY', path.read_text())
                if kind is None:
                    self.store.reserve.assert_not_called()
                else:
                    self.store.reserve.assert_called_once_with('owned-workspace',
                        self.claim['actor_id'], self.claim['run_id'], kind)

    def test_empty_queue_creates_no_ready_and_does_not_exit_process(self):
        self.store.claim.return_value = None
        with patch.object(WORKER.os, '_exit') as hard_exit:
            code, output, _ = self.invoke(self.args())
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output)['code'], 'no_queued_run')
        self.assertFalse(self.ready.exists())
        self.store.reserve.assert_not_called()
        hard_exit.assert_not_called()

    def test_ready_exclusive_open_and_private_directory_block_late_signal_replacement(self):
        self.ready.write_text('original')
        with self.assertRaises(FileExistsError):
            WORKER._ready(self.ready, 'claim-crash', self.claim)
        self.assertEqual(self.ready.read_text(), 'original')
        self.ready.unlink()
        self.ready.symlink_to(self.state_path / 'must-not-create')
        with self.assertRaises(FileExistsError):
            WORKER._ready(self.ready, 'claim-crash', self.claim)
        self.assertFalse((self.state_path / 'must-not-create').exists())
        self.ready.unlink()
        self.state_path.chmod(0o755)
        with self.assertRaises(WORKER.FaultWorkerError):
            WORKER._ready(self.ready, 'claim-crash', self.claim)
        self.assertFalse(self.ready.exists())

    def test_ready_rejects_malformed_projection_without_serializing_unknown_data(self):
        for changes in ({'run_id': 'SECRET-DECOY'}, {'generation': True},
                        {'generation': 4}, {'lease_until': float('nan')},
                        {'lease_until': 'DSN-SECRET-DECOY'}):
            with self.subTest(changes=changes), self.assertRaises(WORKER.FaultWorkerError):
                WORKER._ready(self.ready, 'claim-crash', self.claim | changes)
            self.assertFalse(self.ready.exists())

    def test_release_checks_private_single_link_regular_file_without_reading_body(self):
        self.release.write_text('RELEASE-BODY-SECRET-DECOY')
        self.release.chmod(0o600)
        with patch.object(WORKER.os, 'read', side_effect=AssertionError('signal body forbidden')):
            WORKER._wait_release(self.release)
        for mode in (0o644, 0o400):
            self.release.chmod(mode)
            with self.assertRaises(WORKER.FaultWorkerError):
                WORKER._wait_release(self.release)
        self.release.chmod(0o600)
        link = self.state_path / 'release-hardlink.json'
        os.link(self.release, link)
        with self.assertRaises(WORKER.FaultWorkerError):
            WORKER._wait_release(self.release)
        link.unlink()
        link.symlink_to(self.release)
        with self.assertRaises(WORKER.FaultWorkerError):
            WORKER._wait_release(link)
        fifo = self.state_path / 'release-fifo.json'
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(WORKER.FaultWorkerError):
            WORKER._wait_release(fifo)

    def test_release_can_arrive_later_and_missing_signal_times_out_safely(self):
        errors = []
        def publish():
            try:
                with os.fdopen(os.open(self.release, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
                    handle.write('synthetic host release')
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=publish)
        thread.start()
        try:
            WORKER._wait_release(self.release)
        finally:
            thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.release.unlink()
        with patch.object(WORKER.time, 'monotonic', side_effect=[0, 21]), \
             self.assertRaises(WORKER.FaultWorkerError) as context:
            WORKER._wait_release(self.release)
        self.assertEqual(context.exception.code, 'release_timeout')

    def callback_harness(self, *, prepared=True):
        if not prepared:
            self.store.get.return_value = self.run | {'dispatches': [{'kind': 'model', 'state': 'completed'}]}
        controller = SimpleNamespace(close=MagicMock())
        def construct(service, store, *, policy_index, model_factory):
            self.assertIs(service.repository, self.local.repository)
            self.assertIs(store, self.store)
            self.assertIs(policy_index, self.index)
            controller.fixture = model_factory()
            return controller
        def execute(actual_controller, _worker, **_kwargs):
            self.assertIs(actual_controller, controller)
            actual_controller.fixture([], [])
            actual_controller.fixture([], [])
            return {'state': 'proposal_ready', 'run_id': self.claim['run_id']}
        return controller, construct, execute

    def test_entered_fixture_checks_pending_model_and_preparation_before_wait_then_delegates(self):
        controller, construct, execute = self.callback_harness()
        with patch('support_workbench.airline_postgres.PostgresQueuedAgentController', side_effect=construct), \
             patch('support_workbench.airline_queue_runtime.run_once', side_effect=execute), \
             patch('support_workbench.airline.agent_runtime.RagFeedbackFixture.__call__', return_value={'type': 'answer'}) as model, \
             patch.object(WORKER, '_wait_release') as wait:
            code, output, errors = self.invoke(self.args('entered-fixture', **{'release-file': self.release}))
        self.assertEqual(code, 0)
        self.assertEqual(errors, '')
        self.assertEqual(json.loads(output), {'status': 'finished', 'state': 'proposal_ready',
                                             'run_id': self.claim['run_id'], 'provider_calls': 0})
        wait.assert_called_once_with(self.release)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(json.loads(self.ready.read_text())['lease_until'], self.run['queue']['lease_until'])
        self.assertEqual(json.loads(self.ready.read_text())['event'], 'fixture_entered')
        controller.close.assert_called_once_with(wait=True)
        self.assertNotIn('SECRET-DECOY', output + errors + self.ready.read_text())

    def test_entered_fixture_rejects_missing_preparation_without_ready_or_fixture_delegation(self):
        controller, construct, execute = self.callback_harness(prepared=False)
        with patch('support_workbench.airline_postgres.PostgresQueuedAgentController', side_effect=construct), \
             patch('support_workbench.airline_queue_runtime.run_once', side_effect=execute), \
             patch('support_workbench.airline.agent_runtime.RagFeedbackFixture.__call__') as model, \
             patch.object(WORKER, '_wait_release') as wait:
            code, output, _ = self.invoke(self.args('entered-fixture', **{'release-file': self.release}))
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output)['code'], 'model_dispatch_not_prepared')
        self.assertFalse(self.ready.exists())
        model.assert_not_called()
        wait.assert_not_called()
        controller.close.assert_called_once_with(wait=True)

    def test_instance_loads_only_runtime_state_and_reuses_returned_repository_and_store(self):
        loader = MagicMock(return_value=self.local)
        fake_state_module = SimpleNamespace(load_state=loader)
        # Temporarily restore the real helper, replacing only its declared state
        # loader and local index. No private configuration is read by this test.
        self.patches[1].stop()
        with patch.object(WORKER, 'version', side_effect=lambda name: {'langchain': '1.3.14', 'langgraph': '1.2.10'}[name]), \
             patch('support_workbench.airline.policy_index.PolicyIndex.load', return_value=self.index), \
             patch.dict(sys.modules, {'support_workbench.airline_postgres_state': fake_state_module}):
            state, index = WORKER._instance(self.state_path)
        self.assertIs(state, self.local)
        self.assertIs(index, self.index)
        loader.assert_called_once_with(self.state_path, index=self.index)

    def test_framework_failure_precedes_state_loading(self):
        self.patches[1].stop()
        loader = MagicMock()
        with patch.object(WORKER, 'version', return_value='wrong'), \
             patch.dict(sys.modules, {'support_workbench.airline_postgres_state': SimpleNamespace(load_state=loader)}):
            with self.assertRaises(WORKER.FaultWorkerError) as context:
                WORKER._instance(self.state_path)
        self.assertEqual(context.exception.code, 'fixed_framework_required')
        loader.assert_not_called()

    def test_unknown_exception_and_error_codes_never_echo_database_or_identity_values(self):
        for error in (RuntimeError('DSN-SECRET-DECOY'), WORKER.FaultWorkerError('TOKEN-SECRET-DECOY')):
            with self.subTest(error=type(error).__name__), patch.object(WORKER, '_instance', side_effect=error):
                code, output, errors = self.invoke(self.args())
                self.assertEqual(code, 2)
                self.assertEqual(json.loads(output), {'status': 'rejected',
                    'code': 'fault_worker_unavailable', 'provider_calls': 0})
                self.assertNotIn('SECRET-DECOY', output + errors)

    def test_relative_signal_names_resolve_inside_only_the_named_application_state(self):
        args = SimpleNamespace(state=Path('runtime') / self.state_path.name, mode='entered-fixture',
                               ready_file=Path('fault-ready.json'), release_file=Path('fault-release.json'))
        self.assertEqual(WORKER._paths(args), (self.state_path, self.ready, self.release))


if __name__ == '__main__':
    unittest.main()
