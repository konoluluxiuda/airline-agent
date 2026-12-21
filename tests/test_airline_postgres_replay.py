"""A12 replay failure/privacy boundaries, without PG, services or old state.

Use new temporary directories, synthetic process facts and mock loopback HTTP.
Actual PostgreSQL deployment execution remains separate evidence.
"""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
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
SPEC = importlib.util.spec_from_file_location('airline_a12_replay_boundaries',
    ROOT / 'scripts/airline_postgres_replay.py')
REPLAY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPLAY)


def child(label, *, error=False, running=False):
    value = MagicMock()
    value.label = label
    value.process.poll.return_value = None if running else 0
    value.summary.return_value = {'role': label, 'exit_code': None if running else 0}
    if error:
        value.stop.side_effect = RuntimeError('PRIVATE-FAILURE-DECOY')
    return value


class PostgresReplayBoundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='airline-a12-replay-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ('runtime', 'evidence'):
            (self.root / name).mkdir(mode=0o700)
        self.patches = [patch.object(REPLAY, 'ROOT', self.root),
                        patch.object(REPLAY.local, 'ROOT', self.root),
                        patch.object(REPLAY.probe, 'ROOT', self.root),
                        patch.object(socket, 'socket', side_effect=AssertionError('actual_socket_forbidden')),
                        patch.object(socket, 'create_connection', side_effect=AssertionError('actual_network_forbidden')),
                        patch.object(subprocess, 'Popen', side_effect=AssertionError('actual_process_forbidden'))]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def replay(self, *, owned=True):
        replay = REPLAY.Replay(self.root / 'evidence/airline-a12-test-output', 18213)
        replay.state.mkdir(mode=0o700)
        (replay.state / 'original.txt').write_text('synthetic existing data')
        replay.state_owned = owned
        replay.tokens = {'traveler-charge': 'TOKEN-DECOY-PRIVATE'}
        replay.cluster = MagicMock()
        replay.cluster.stop_confirmed = replay.cluster.cleaned = True
        replay.cluster.samples = []
        return replay

    def listener(self):
        result = MagicMock()
        result.__enter__.return_value = result
        return result

    def test_cleanup_stop_failure_still_attempts_every_child_and_database(self):
        replay = self.replay()
        replay.children = [child('first'), child('broken', error=True, running=True), child('last')]
        with patch.object(REPLAY.socket, 'socket', return_value=self.listener()), \
             patch.object(REPLAY.shutil, 'rmtree') as remove:
            with self.assertRaises(Exception):
                replay.cleanup(True)
        for process in replay.children:
            process.stop.assert_called_once_with()
        replay.cluster.close.assert_called_once_with()
        remove.assert_not_called()
        self.assertEqual(replay.tokens, {})
        self.assertTrue(replay.state.exists())
        self.assertNotIn('PRIVATE-FAILURE', json.dumps(replay.report))

    def test_cleanup_failed_state_removal_still_stops_database_and_reports_safe_failure(self):
        replay = self.replay()
        replay.children = [child('api')]
        with patch.object(REPLAY.socket, 'socket', return_value=self.listener()), \
             patch.object(REPLAY.shutil, 'rmtree', side_effect=OSError('PRIVATE-FILESYSTEM-DECOY')):
            with self.assertRaises(Exception):
                replay.cleanup(True)
        replay.children[0].stop.assert_called_once_with()
        replay.cluster.close.assert_called_once_with()
        self.assertTrue(replay.state.exists())
        self.assertNotIn('PRIVATE-FILESYSTEM', json.dumps(replay.report))

    def test_cleanup_never_removes_a_colliding_directory_it_did_not_create(self):
        replay = self.replay(owned=False)
        original = replay.state / 'original.txt'
        before = (original.read_bytes(), original.stat().st_mtime_ns)
        with patch.object(REPLAY.socket, 'socket', return_value=self.listener()), \
             patch.object(REPLAY.shutil, 'rmtree') as remove:
            try:
                replay.cleanup(False)
            except REPLAY.local.ReplayError:
                pass  # A preserved collision may correctly fail cleanup checks.
        remove.assert_not_called()
        replay.cluster.close.assert_called_once_with()
        self.assertEqual((original.read_bytes(), original.stat().st_mtime_ns), before)

    def test_cleanup_confirmed_success_removes_only_owned_state_and_clears_tokens(self):
        replay = self.replay()
        replay.children = [child('api'), child('worker')]
        probe = self.listener()
        with patch.object(REPLAY.socket, 'socket', return_value=probe):
            replay.cleanup(True)
        self.assertFalse(replay.state.exists())
        self.assertEqual(replay.tokens, {})
        replay.cluster.close.assert_called_once_with()
        self.assertTrue(all(replay.report['cleanup'].values()))
        probe.bind.assert_called_once_with(('127.0.0.1', 18213))

    def test_child_stop_attempts_owned_process_group_even_when_parent_stop_fails(self):
        process = REPLAY.Child.__new__(REPLAY.Child)
        process.process = MagicMock()
        process.process.pid = 123456
        with patch.object(REPLAY.local.Child, 'stop', side_effect=RuntimeError('PRIVATE-STOP-DECOY')), \
             patch.object(REPLAY.os, 'killpg') as kill:
            with self.assertRaises(RuntimeError):
                process.stop()
        kill.assert_called_once_with(123456, signal.SIGKILL)

    def test_child_summary_drops_unrecognized_error_words_and_raw_stream_values(self):
        process = REPLAY.Child.__new__(REPLAY.Child)
        process.label, process.process = 'worker', MagicMock()
        process.process.poll.return_value = 2
        process.errors = ['airline postgres rejected: private_sensitive_value\n',
                          'raw DSN-DECOY token TOKEN-DECOY\n']
        process.lines = [json.dumps({'status': 'worker-ready', 'token': 'TOKEN-DECOY'}),
                         json.dumps({'status': 'rejected', 'code': 'private_sensitive_value'})]
        value = process.summary()
        self.assertEqual(value['ready_events'], 1)
        self.assertTrue(value['stderr_present'])
        for forbidden in ('private_sensitive_value', 'DSN-DECOY', 'TOKEN-DECOY', 'raw DSN'):
            self.assertNotIn(forbidden, json.dumps(value))

    def test_environment_is_fixed_whitelist_without_ambient_database_provider_or_proxy(self):
        synthetic = {'PATH': '/synthetic/bin', 'HOME': '/private-home',
            'PGPASSWORD': 'DATABASE-DECOY', 'PGSERVICE': 'SERVICE-DECOY',
            'DEEPSEEK_API_KEY': 'MODEL-DECOY', 'LANGCHAIN_API_KEY': 'TRACE-DECOY',
            'DATABASE_URL': 'DATABASE-DECOY', 'HTTP_PROXY': 'PROXY-DECOY',
            'LANGSMITH_TRACING': 'true'}
        with patch.object(REPLAY.os, 'environ', synthetic):
            value = REPLAY.environment()
        self.assertEqual(set(value), {'PATH', 'LANG', 'LC_ALL', 'PYTHONPATH',
            'PYTHONDONTWRITEBYTECODE', 'LD_LIBRARY_PATH', 'PYTHONUNBUFFERED',
            'LANGCHAIN_TRACING_V2', 'LANGCHAIN_TRACING', 'LANGSMITH_TRACING'})
        self.assertNotIn('DECOY', json.dumps(value))
        self.assertEqual(value['PATH'], '/usr/bin:/bin')
        for name in ('LANGCHAIN_TRACING_V2', 'LANGCHAIN_TRACING', 'LANGSMITH_TRACING'):
            self.assertEqual(value[name], 'false')

    def test_http_rejects_external_targets_and_closes_bounded_fixed_loopback_requests(self):
        replay = self.replay()
        with patch.object(REPLAY.local.http.client, 'HTTPConnection') as connect:
            for target in ('https://outside.invalid/', '//outside.invalid/', 'session'):
                with self.subTest(target=target), self.assertRaises(REPLAY.local.ReplayError):
                    replay.http('GET', target)
        connect.assert_not_called()
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status, response.read.return_value = 200, b'{"ok":true}'
        before = deepcopy(replay.report)
        with patch.object(REPLAY.local.http.client, 'HTTPConnection', return_value=connection) as connect:
            self.assertEqual(replay.http('GET', '/session'), {'ok': True})
        connect.assert_called_once_with('127.0.0.1', 18213, timeout=3)
        response.read.assert_called_once_with(1_000_001)
        connection.close.assert_called_once_with()
        self.assertEqual(replay.report, before)
        self.assertNotIn('TOKEN-DECOY', json.dumps(replay.report))

    def test_oversized_or_wrong_status_http_response_is_not_retained(self):
        replay = self.replay()
        for status, body, code in ((500, b'{"token":"TOKEN-DECOY"}', 'http_status_unexpected'),
                (200, b'x' * 1_000_001, 'http_response_too_large')):
            with self.subTest(status=status, length=len(body)):
                connection = MagicMock()
                connection.getresponse.return_value.status = status
                connection.getresponse.return_value.read.return_value = body
                with patch.object(REPLAY.local.http.client, 'HTTPConnection', return_value=connection):
                    with self.assertRaises(REPLAY.local.ReplayError) as raised:
                        replay.http('GET', '/session')
                self.assertEqual(str(raised.exception), code)
                connection.close.assert_called_once_with()
                self.assertNotIn('TOKEN-DECOY', json.dumps(replay.report))

    def test_existing_output_and_symlink_are_rejected_before_network_or_replay(self):
        existing = self.root / 'evidence/airline-a12-existing'
        existing.mkdir(mode=0o700)
        sentinel = existing / 'original.txt'
        sentinel.write_text('do not overwrite')
        linked = self.root / 'evidence/airline-a12-link'
        linked.symlink_to(existing, target_is_directory=True)
        dangling = self.root / 'evidence/airline-a12-dangling'
        dangling.symlink_to(self.root / 'absent', target_is_directory=True)
        for target in (existing, linked, dangling):
            with self.subTest(target=target.name), redirect_stderr(io.StringIO()), \
                 patch.object(REPLAY, 'Replay') as construct, patch.object(REPLAY, 'snapshot') as snapshot:
                with self.assertRaises((SystemExit, REPLAY.local.ReplayError)):
                    REPLAY.main(['--output', str(target), '--port', '18213'])
                construct.assert_not_called()
                snapshot.assert_not_called()
        self.assertEqual(sentinel.read_text(), 'do not overwrite')
        self.assertFalse((self.root / 'absent').exists())

    def test_snapshot_archives_exact_known_source_bytes_without_reading_runtime(self):
        script_names = ['airline_postgres_replay.py', 'airline_postgres_web.py',
                        'airline_postgres_fault_worker.py', 'airline_postgres_probe.py',
                        'airline_queue_replay.py']
        sources = {f'scripts/{name}': f'synthetic source {name}\n'.encode() for name in script_names}
        sources |= {f'src/support_workbench/{name}.py': f'# {name}\n'.encode() for name in
                    ('airline_postgres_state', 'airline_postgres', 'airline_queue', 'airline_queue_runtime')}
        sources |= {'requirements/airline-agent.lock': b'synthetic lock\n',
                    'src/support_workbench/airline/__init__.py': b'# synthetic package\n'}
        for relative, body in sources.items():
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(body)
        output = self.root / 'evidence/airline-a12-snapshot'
        output.mkdir()
        original_read = Path.read_bytes
        def read(path):
            if self.root / 'runtime' in path.parents:
                raise AssertionError('runtime read forbidden')
            return original_read(path)
        with patch.object(REPLAY, '__file__', str(self.root / 'scripts/airline_postgres_replay.py')), \
             patch.object(REPLAY, 'CLI', self.root / 'scripts/airline_postgres_web.py'), \
             patch.object(REPLAY, 'FAULT', self.root / 'scripts/airline_postgres_fault_worker.py'), \
             patch.object(Path, 'read_bytes', read):
            hashes = REPLAY.snapshot(output)
        expected = {relative: hashlib.sha256(body).hexdigest() for relative, body in sources.items()}
        self.assertEqual(hashes, expected)
        self.assertEqual(json.loads((output / 'source-snapshot.json').read_text()), expected)
        for relative, body in sources.items():
            self.assertEqual((output / 'executed-source' / relative).read_bytes(), body)
        self.assertEqual(list((self.root / 'runtime').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
