"""Replay harness failure/privacy boundaries without init, ports or processes.

Only owned temporary directories, mocked children and mocked loopback HTTP are
used. These tests do not execute the deployment replay or open any old state.
"""
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
SPEC = importlib.util.spec_from_file_location('airline_queue_replay_boundaries', ROOT / 'scripts/airline_queue_replay.py')
REPLAY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPLAY)


def child_spec(label, *, stop_error=False, stopped=True):
    child = MagicMock()
    child.label = label
    child.process.poll.return_value = 0 if stopped else None
    child.summary.return_value = {'role': label, 'exit_code': 0 if stopped else None}
    if stop_error: child.stop.side_effect = RuntimeError('RAW-TOKEN-MUST-NOT-ESCAPE')
    return child


class AirlineQueueReplayBoundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='airline-a10-harness-boundary-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'runtime').mkdir(mode=0o700)
        (self.root / 'evidence').mkdir(mode=0o700)
        self.patches = [patch.object(REPLAY, 'ROOT', self.root),
                        patch.object(socket, 'socket', side_effect=AssertionError('real_socket_forbidden')),
                        patch.object(socket, 'create_connection', side_effect=AssertionError('network_forbidden')),
                        patch.object(subprocess, 'Popen', side_effect=AssertionError('actual_child_forbidden'))]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def replay(self):
        replay = REPLAY.Replay(self.root / 'evidence/airline-a10-boundary-output', 18212)
        # This is a new, owned temp state; no real project runtime is accessed.
        replay.state.mkdir(mode=0o700)
        (replay.state / 'failure-marker.txt').write_text('retain for diagnosis')
        replay.tokens = {'traveler-charge': 'TOKEN-DECOY-PRIVATE', 'operator': 'OTHER-TOKEN-DECOY'}
        return replay

    def test_cleanup_attempts_all_children_clears_tokens_and_preserves_state_after_stop_error(self):
        replay = self.replay()
        first, broken, last = child_spec('first'), child_spec('broken', stop_error=True), child_spec('last')
        replay.children = [first, broken, last]
        replay.api = first
        probe = MagicMock()
        with patch.object(REPLAY.socket, 'socket', return_value=probe), patch.object(REPLAY.shutil, 'rmtree') as remove:
            with self.assertRaises(REPLAY.ReplayError) as raised:
                replay.cleanup(success=True)
        self.assertEqual(str(raised.exception), 'owned_process_cleanup_incomplete')
        for child in replay.children: child.stop.assert_called_once_with()
        self.assertEqual(replay.tokens, {})
        self.assertEqual(replay.report['cleanup_failed_roles'], ['broken'])
        self.assertTrue(replay.state.exists())
        self.assertFalse(replay.report['new_private_state_removed'])
        remove.assert_not_called()
        probe.bind.assert_called_once_with(('127.0.0.1', 18212))
        probe.close.assert_called_once_with()
        encoded = json.dumps(replay.report)
        for decoy in ('TOKEN-DECOY', 'RAW-TOKEN', 'OTHER-TOKEN'):
            self.assertNotIn(decoy, encoded)

    def test_failed_execution_keeps_own_state_even_when_all_children_stop_successfully(self):
        replay = self.replay()
        replay.children = [child_spec('api'), child_spec('worker')]
        replay.api = replay.children[0]
        with patch.object(REPLAY.socket, 'socket', return_value=MagicMock()), patch.object(REPLAY.shutil, 'rmtree') as remove:
            replay.cleanup(success=False)
        self.assertEqual(replay.tokens, {})
        self.assertTrue(replay.report['all_owned_processes_stopped'])
        self.assertTrue(replay.state.exists())
        remove.assert_not_called()

    def test_child_stop_accepts_natural_exit_between_poll_and_signal_or_terminate(self):
        for operation in ('signal', 'terminate', 'timeout-kill'):
            with self.subTest(operation=operation):
                child = REPLAY.Child.__new__(REPLAY.Child)
                child.process, reader = MagicMock(), MagicMock()
                child.readers = [reader]
                child.process.poll.return_value = None
                if operation == 'signal': child.process.send_signal.side_effect = ProcessLookupError()
                if operation == 'terminate': child.process.terminate.side_effect = ProcessLookupError()
                if operation == 'timeout-kill':
                    child.process.wait.side_effect = [subprocess.TimeoutExpired('owned-child', 5), 0]
                    child.process.kill.side_effect = ProcessLookupError()
                else: child.process.wait.return_value = 0
                child.stop()
                child.process.send_signal.assert_called_once_with(signal.SIGCONT)
                reader.join.assert_called_once_with(timeout=2)
                self.assertEqual(child.process.wait.call_count, 2 if operation == 'timeout-kill' else 1)

    def test_environment_is_exact_whitelist_and_never_inherits_provider_or_proxy_secrets(self):
        environment = {'PATH': '/allowed/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'TZ': 'UTC',
                       'HOME': '/private-home', 'DEEPSEEK_API_KEY': 'DEEPSEEK-DECOY', 'OPENAI_API_KEY': 'OPENAI-DECOY',
                       'ANTHROPIC_API_KEY': 'ANTHROPIC-DECOY', 'LANGCHAIN_API_KEY': 'TRACE-DECOY',
                       'DATABASE_URL': 'DB-DECOY', 'HTTP_PROXY': 'PROXY-DECOY', 'HTTPS_PROXY': 'PROXY-DECOY',
                       'LANGSMITH_TRACING': 'true', 'UNRELATED_TOKEN': 'TOKEN-DECOY'}
        with patch.dict(REPLAY.os.environ, environment, clear=True): values = REPLAY.environment()
        self.assertEqual(set(values), {'PATH', 'LANG', 'LC_ALL', 'TZ', 'PYTHONDONTWRITEBYTECODE',
                                     'PYTHONUNBUFFERED', 'LANGCHAIN_TRACING_V2', 'LANGCHAIN_TRACING', 'LANGSMITH_TRACING'})
        self.assertTrue(all(values[name] == 'false' for name in ('LANGSMITH_TRACING', 'LANGCHAIN_TRACING', 'LANGCHAIN_TRACING_V2')))
        self.assertNotIn('DECOY', json.dumps(values))

    def test_child_summary_exports_fixed_codes_and_counts_without_raw_streams_or_ids(self):
        child = REPLAY.Child.__new__(REPLAY.Child)
        child.label, child.process = 'fixture-worker', MagicMock()
        child.process.poll.return_value = 2
        child.errors = ['raw stderr TOKEN-DECOY actor_private_secret_123\n',
                        'airline queue rejected: unresolved_tool_dispatch\n',
                        'airline queue setup failed: private_actor_token_123\n']
        child.lines = [json.dumps({'status': 'processed', 'actor_id': 'ACTOR-DECOY', 'token': 'TOKEN-DECOY'}),
                       json.dumps({'status': 'rejected', 'code': 'private_actor_token_456'}),
                       json.dumps({'status': 'worker-ready', 'credentials': 'CREDENTIAL-DECOY'}),
                       'not JSON TOKEN-DECOY']
        result = child.summary()
        self.assertEqual(result['processed_jobs'], 1)
        self.assertEqual(result['ready_events'], 1)
        self.assertTrue(result['stderr_present'])
        self.assertIn('unresolved_tool_dispatch', result['safe_error_codes'])
        for decoy in ('TOKEN-DECOY', 'ACTOR-DECOY', 'CREDENTIAL-DECOY', 'private_actor_token', 'raw stderr'):
            self.assertNotIn(decoy, json.dumps(result))
        self.assertEqual(set(result), {'role', 'exit_code', 'ready_events', 'processed_jobs', 'idle_events',
                                      'stderr_present', 'safe_error_codes'})

    def test_http_rejects_absolute_and_double_slash_targets_before_connecting(self):
        replay = self.replay()
        with patch.object(REPLAY.http.client, 'HTTPConnection') as connect:
            for path in ('https://outside.invalid/', '//outside.invalid/path', 'session'):
                with self.subTest(path=path), self.assertRaises(REPLAY.ReplayError): replay.http('GET', path)
        connect.assert_not_called()

    def test_http_uses_fixed_loopback_and_does_not_record_authorization_headers(self):
        replay = self.replay()
        before = deepcopy(replay.report)
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status, response.read.return_value = 200, b'{"ok":true}'
        with patch.object(REPLAY.http.client, 'HTTPConnection', return_value=connection) as connect:
            self.assertEqual(replay.http('POST', '/requests', {'text': 'public simulated request'}), {'ok': True})
        connect.assert_called_once_with('127.0.0.1', 18212, timeout=3)
        headers = connection.request.call_args.kwargs['headers']
        self.assertEqual(headers['Authorization'], 'Bearer TOKEN-DECOY-PRIVATE')
        self.assertEqual(replay.report, before)
        self.assertNotIn('TOKEN-DECOY', json.dumps(replay.report))
        connection.close.assert_called_once_with()

    def test_http_failure_closes_connection_without_recording_headers(self):
        replay = self.replay()
        connection = MagicMock()
        connection.getresponse.return_value.status = 500
        connection.getresponse.return_value.read.return_value = b'{"token":"TOKEN-DECOY"}'
        with patch.object(REPLAY.http.client, 'HTTPConnection', return_value=connection):
            with self.assertRaises(REPLAY.ReplayError) as raised: replay.http('GET', '/session')
        self.assertEqual(str(raised.exception), 'http_status_unexpected')
        connection.close.assert_called_once_with()
        self.assertNotIn('TOKEN-DECOY', json.dumps(replay.report))

    def test_existing_output_directory_or_symlink_is_rejected_before_replay_construction(self):
        output = self.root / 'evidence/airline-a10-existing'
        output.mkdir(mode=0o700)
        link = self.root / 'evidence/airline-a10-linked'
        link.symlink_to(output, target_is_directory=True)
        for path in (output, link):
            with self.subTest(path=path.name), patch.object(REPLAY, 'Replay') as replay:
                with self.assertRaises(REPLAY.ReplayError) as raised:
                    REPLAY.main(['--output', str(path), '--port', '18212', '--agent-fixture', '--fault-injection'])
                self.assertEqual(str(raised.exception), 'new_evidence_directory_required')
                replay.assert_not_called()
        self.assertEqual(list(output.iterdir()), [])

    def test_fault_ready_retries_partial_json_only_while_owned_child_is_alive(self):
        replay = self.replay()
        child = child_spec('blocked-fixture', stopped=False)
        ready = replay.state / 'blocked-fixture-ready.json'
        ready.write_text('')
        marker = {'mode': 'blocked-model', 'run_id': 'a' * 32, 'event': 'model_blocked'}
        chunks = iter(('', '{', json.dumps(marker)))
        original_read = Path.read_text
        def read(path, *args, **kwargs):
            return next(chunks) if path == ready else original_read(path, *args, **kwargs)
        def poll(predicate, **_):
            self.assertFalse(predicate(), 'empty file must not count as readiness')
            self.assertFalse(predicate(), 'partial JSON must not count as readiness')
            self.assertTrue(predicate())
        with patch.object(replay, 'spawn', return_value=child), patch.object(replay, 'wait_for', side_effect=poll), \
             patch.object(Path, 'read_text', read):
            actual_child, actual_marker, release = replay.fault('blocked-model', 'blocked-fixture')
        self.assertIs(actual_child, child)
        self.assertEqual(actual_marker, marker)
        self.assertEqual(release, replay.state / 'blocked-fixture-release')

    def test_fault_ready_cannot_hide_exit_behind_permanently_incomplete_json(self):
        replay = self.replay()
        child = child_spec('hard-exit', stopped=True)
        child.process.poll.return_value = 17
        (replay.state / 'hard-exit-ready.json').write_text('{')
        with patch.object(replay, 'spawn', return_value=child), \
             patch.object(replay, 'wait_for', side_effect=lambda predicate, **_: predicate()):
            with self.assertRaises(REPLAY.ReplayError) as raised: replay.fault('claim-only', 'hard-exit')
        self.assertEqual(str(raised.exception), 'fault_ready_incomplete_after_exit')


if __name__ == '__main__': unittest.main()
