"""A10 fault-worker entry validation using only owned temporary bootstrap facts.

No real demo, credential, provider, network or complete source DB is opened.
Real-process/real-seed integration is owned by the separate A10 harness.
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
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
SPEC = importlib.util.spec_from_file_location('airline_fault_worker_entry_test', ROOT / 'scripts/airline_queue_fault_worker.py')
WORKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WORKER)


class AirlineQueueFaultWorker(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='airline-a10-entry-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        self.state = self.runtime / ('airline-a9-a10-' + 'a' * 32)
        self.state.mkdir(mode=0o700)
        self.ledger = self.state / 'airline-queue.sqlite3'
        self.ledger.write_bytes(b'SQLite format 3\x00' + b'unit header only')
        self.ledger.chmod(0o600)
        self.ready, self.release = self.state / 'ready.json', self.state / 'release.json'
        local = SimpleNamespace(path=self.state, workspace='owned-temp-workspace',
                                metadata={'credential_decoy': 'CREDENTIAL-DECOY-NOT-FOR-OUTPUT'})
        self.module = SimpleNamespace(MARKER='queue-agent-state.json', QUEUE_DB='airline-queue.sqlite3',
            state_path=MagicMock(return_value=self.state), load_state=MagicMock(return_value=local),
            _private_bytes=MagicMock(return_value=b'{"format_version":1}'),
            activation_marker=MagicMock(return_value={'format_version': 1}))
        self.store = MagicMock()
        self.claim = {'run_id': 'b' * 32, 'actor_id': 'ACTOR-DECOY', 'workspace': local.workspace,
                      'token': 'CLAIM-TOKEN-DECOY', 'generation': 1}
        self.store.claim.return_value = self.claim
        self.store.bound.return_value = nullcontext()
        self.store.reserve.return_value = 'dispatch-decoy'
        self.patches = [patch.object(WORKER, 'ROOT', self.root),
                        patch.object(WORKER, '_launcher', return_value=self.module),
                        patch.object(WORKER, 'version', side_effect=lambda name: {'langchain': '1.3.14', 'langgraph': '1.2.10'}[name]),
                        patch('support_workbench.airline.policy_index.PolicyIndex.load', return_value=object()),
                        patch('support_workbench.airline_queue.QueueStore', return_value=self.store),
                        patch.object(socket, 'socket', side_effect=AssertionError('network_forbidden')),
                        patch.object(socket, 'create_connection', side_effect=AssertionError('network_forbidden')),
                        patch.dict(os.environ, {}, clear=False)]
        self.active = [item.start() for item in self.patches]
        for item in self.patches: self.addCleanup(item.stop)

    def args(self, mode='claim-only', **overrides):
        values = {'state': self.state, 'mode': mode, 'ready-file': self.ready, 'lease-seconds': '2'} | overrides
        return [part for key, value in values.items() for part in ('--' + key, str(value))] + ['--agent-fixture', '--fault-injection']

    def invoke(self, args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try: code = WORKER.main(args)
            except SystemExit as error: code = error.code
        return code, output.getvalue(), errors.getvalue()

    def reject_before_bootstrap(self, args):
        with patch.object(WORKER, '_instance', side_effect=AssertionError('must reject before bootstrap')) as instance:
            code, output, _ = self.invoke(args)
        self.assertEqual(code, 2)
        self.assertFalse(instance.called)
        self.assertNotIn('CREDENTIAL-DECOY', output)

    def test_explicit_both_fault_switches_are_required_before_any_state_read(self):
        for missing in ('--agent-fixture', '--fault-injection'):
            with self.subTest(missing=missing):
                self.reject_before_bootstrap([arg for arg in self.args() if arg != missing])

    def test_old_prefix_traversal_and_non_uuid_state_are_rejected_early(self):
        for name in ('airline-a5-deepseek-20261115', 'airline-a9-previous', 'airline-a9-a10-not-a-uuid'):
            with self.subTest(name=name): self.reject_before_bootstrap(self.args(state=self.runtime / name))
        self.reject_before_bootstrap(self.args(state=self.state / '..' / self.state.name))

    def test_ready_escape_reserved_names_existing_and_symlink_are_rejected_early(self):
        for ready in (self.root / 'outside.json', self.state / '..' / 'outside.json', self.state / 'credentials.json',
                      self.state / 'airline-queue.sqlite3', self.state / 'deepseek.key'):
            with self.subTest(ready=ready.name): self.reject_before_bootstrap(self.args(**{'ready-file': ready}))
        self.ready.write_text('must remain unchanged')
        self.reject_before_bootstrap(self.args())
        self.assertEqual(self.ready.read_text(), 'must remain unchanged')
        self.ready.unlink()
        self.ready.symlink_to(self.state / 'absent-signal')
        self.reject_before_bootstrap(self.args())

    def test_blocked_mode_requires_distinct_same_state_release_path(self):
        self.reject_before_bootstrap(self.args('blocked-model'))
        for release in (self.ready, self.root / 'outside.release', self.state / 'credentials.json'):
            with self.subTest(release=release.name):
                self.reject_before_bootstrap(self.args('blocked-model', **{'release-file': release}))

    def test_parser_never_echoes_invalid_mode_or_credential_argument(self):
        for args in (self.args(mode='CREDENTIAL-DECOY'), self.args() + ['--api-key', 'CREDENTIAL-DECOY']):
            with self.subTest(args=args):
                code, output, errors = self.invoke(args)
                self.assertEqual(code, 2)
                self.assertNotIn('CREDENTIAL-DECOY', output + errors)
                self.assertNotIn(str(self.state), output + errors)

    def test_invalid_nonfinite_lease_is_rejected_without_bootstrap(self):
        for value in ('nan', 'inf', '0', '31'):
            with self.subTest(value=value): self.reject_before_bootstrap(self.args(**{'lease-seconds': value}))

    def test_framework_and_marker_mismatch_do_not_construct_or_claim_store(self):
        with patch.object(WORKER, 'version', return_value='wrong'):
            self.assertEqual(self.invoke(self.args())[0], 2)
        self.assertFalse(self.module.load_state.called)
        self.module._private_bytes.return_value = b'{"format_version":2}'
        self.assertEqual(self.invoke(self.args())[0], 2)
        self.assertFalse(self.active[4].called)
        self.assertFalse(self.store.claim.called)

    def test_missing_public_or_nonprivate_queue_file_is_not_created_or_opened_as_new_store(self):
        self.ledger.unlink()
        self.assertEqual(self.invoke(self.args())[0], 2)
        self.assertFalse(self.ledger.exists())
        self.assertFalse(self.active[4].called)
        self.ledger.write_bytes(b'SQLite format 3\x00')
        self.ledger.chmod(0o644)
        self.assertEqual(self.invoke(self.args())[0], 2)
        self.ledger.chmod(0o600)
        self.ledger.write_bytes(b'not SQLite')
        self.assertEqual(self.invoke(self.args())[0], 2)
        self.assertFalse(self.active[4].called)

    def test_queue_symlink_or_hardlink_is_rejected_without_reading_target(self):
        target = self.state / 'other.bin'
        self.ledger.rename(target)
        self.ledger.symlink_to(target)
        self.assertEqual(self.invoke(self.args())[0], 2)
        self.ledger.unlink()
        os.link(target, self.ledger)
        self.assertEqual(self.invoke(self.args())[0], 2)
        self.assertFalse(self.active[4].called)

    def test_claim_reserve_modes_prepare_private_minimal_ready_then_hard_exit(self):
        for mode, event, kind in (('claim-only', 'claimed', None), ('reserve-model', 'model_reserved', 'model'),
                                  ('reserve-tool', 'tool_reserved', 'tool')):
            with self.subTest(mode=mode):
                ready = self.state / (mode + '.json')
                self.store.reset_mock()
                self.store.bound.return_value = nullcontext()
                with patch.object(WORKER.os, '_exit', side_effect=SystemExit(17)) as exit_process:
                    code, output, errors = self.invoke(self.args(mode, **{'ready-file': ready}))
                self.assertEqual(code, 17)
                exit_process.assert_called_once_with(17)
                self.assertEqual(output + errors, '')
                self.assertEqual(json.loads(ready.read_text()), {'mode': mode, 'run_id': 'b' * 32, 'event': event})
                self.assertEqual(stat.S_IMODE(ready.stat().st_mode), 0o600)
                self.assertNotIn('TOKEN', ready.read_text())
                self.assertNotIn('ACTOR', ready.read_text())
                self.assertNotIn('CREDENTIAL', ready.read_text())
                if kind is None: self.store.reserve.assert_not_called()
                else: self.assertEqual(self.store.reserve.call_args.args[-1], kind)
        self.assertEqual(os.environ['LANGSMITH_TRACING'], 'false')

    def test_empty_queue_exits_safely_without_ready_or_hard_exit(self):
        self.store.claim.return_value = None
        with patch.object(WORKER.os, '_exit') as exit_process:
            code, output, _ = self.invoke(self.args())
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output), {'status': 'rejected', 'code': 'no_queued_run'})
        self.assertFalse(self.ready.exists())
        exit_process.assert_not_called()

    def test_bootstrap_or_untrusted_error_text_is_never_echoed(self):
        for error in (RuntimeError('CREDENTIAL-DECOY-NOT-FOR-OUTPUT'), WORKER.FaultWorkerError('CREDENTIAL-DECOY')):
            with self.subTest(error_type=type(error).__name__), patch.object(WORKER, '_instance', side_effect=error):
                code, output, errors = self.invoke(self.args())
                self.assertEqual(code, 2)
                self.assertEqual(json.loads(output), {'status': 'rejected', 'code': 'fault_worker_unavailable'})
                self.assertNotIn('CREDENTIAL', output + errors)

    def test_release_signal_requires_private_regular_single_link_and_does_not_read_body(self):
        self.release.write_text('CREDENTIAL-DECOY-IN-SIGNAL')
        self.release.chmod(0o644)
        with self.assertRaises(WORKER.FaultWorkerError): WORKER._wait_release(self.release)
        self.release.chmod(0o600)
        with patch.object(WORKER.os, 'read', side_effect=AssertionError('signal body must not be read')):
            WORKER._wait_release(self.release)
        link = self.state / 'release-link.json'
        link.symlink_to(self.release)
        with self.assertRaises(WORKER.FaultWorkerError): WORKER._wait_release(link)

    def test_relative_signal_names_are_resolved_only_inside_named_state(self):
        args = SimpleNamespace(state=Path('runtime') / self.state.name, mode='blocked-model',
                               ready_file=Path('ready.json'), release_file=Path('release.json'))
        self.assertEqual(WORKER._paths(args), (self.state, self.ready, self.release))


if __name__ == '__main__': unittest.main()
