"""A11 local-cluster harness cleanup and private-config boundaries; no server."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('airline_a11_probe_contracts', ROOT / 'scripts/airline_postgres_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


# Use a separate Linux subreaper only for this tiny process-tree test. It reaps
# the killed grandchild, so the test neither leaves zombies for container PID 1
# nor changes the unittest process's own child-management behavior.
GROUP_PROBE = r'''
import ctypes, importlib.util, json, os, signal, subprocess, sys, time
from pathlib import Path

source, directory, mode = sys.argv[1:]
libc = ctypes.CDLL(None, use_errno=True)
if libc.prctl(36, 1, 0, 0, 0) != 0:
    raise RuntimeError('isolated_test_subreaper_unavailable')
spec = importlib.util.spec_from_file_location('isolated_group_probe', source)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
ready = Path(directory) / 'owned-pids.json'
leader_code = r"""
import json, os, subprocess, sys, time
mode, ready = sys.argv[1:]
output = {} if mode == 'timeout' else {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], **output)
with open(ready, 'x') as handle:
    json.dump({'leader': os.getpid(), 'child': child.pid, 'group': os.getpgrp()}, handle)
if mode == 'timeout':
    time.sleep(30)
"""
real_popen, leaders = probe.subprocess.Popen, []
def ready_popen(*args, **kwargs):
    process = real_popen(*args, **kwargs)
    leaders.append(process)
    deadline = time.monotonic() + 5
    while True:
        try:
            values = json.loads(ready.read_text())
            if set(values) == {'leader', 'child', 'group'}:
                break
        except (OSError, ValueError):
            pass
        if time.monotonic() >= deadline or process.poll() is not None:
            raise RuntimeError('owned_child_did_not_signal_ready')
        time.sleep(.01)
    return process
probe.subprocess.Popen = ready_popen
outcome, fallback, child_status = None, False, None
try:
    try:
        result = probe.run_owned_group(
            [sys.executable, '-c', leader_code, mode, str(ready)],
            env={'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=.15)
        outcome = 'completed-' + str(result.returncode)
    except RuntimeError as error:
        outcome = str(error)
finally:
    probe.subprocess.Popen = real_popen
    for process in leaders:
        if process.poll() is None:
            fallback = True
            process.kill()
            process.communicate(timeout=3)
    values = json.loads(ready.read_text())
    child_pid = values['child']
    deadline = time.monotonic() + 3
    while True:
        pid, status = os.waitpid(child_pid, os.WNOHANG)
        if pid == child_pid:
            child_status = status
            break
        if time.monotonic() >= deadline:
            fallback = True
            os.kill(child_pid, signal.SIGKILL)
            _, child_status = os.waitpid(child_pid, 0)
            break
        time.sleep(.01)
print(json.dumps({'outcome': outcome, 'group_is_leader': values['group'] == values['leader'],
    'leader_returncode': leaders[0].returncode, 'fallback_cleanup_needed': fallback,
    'grandchild_killed': os.WIFSIGNALED(child_status) and os.WTERMSIG(child_status) == signal.SIGKILL}))
'''


class PostgresProbeBoundaries(unittest.TestCase):
    def process_tree(self, mode):
        with tempfile.TemporaryDirectory(prefix='airline-a11-owned-group-') as directory:
            result = subprocess.run([sys.executable, '-c', GROUP_PROBE,
                str(ROOT / 'scripts/airline_postgres_probe.py'), directory, mode],
                env={'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1'},
                capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertTrue(value['group_is_leader'])
        self.assertTrue(value['grandchild_killed'])
        self.assertFalse(value['fallback_cleanup_needed'])
        return value

    def test_real_owned_group_timeout_kills_and_reaps_leader_and_grandchild(self):
        value = self.process_tree('timeout')
        self.assertEqual(value['outcome'], 'owned_test_process_group_timeout')
        self.assertEqual(value['leader_returncode'], -9)

    def test_real_owned_group_cleans_grandchild_even_after_successful_leader_exit(self):
        value = self.process_tree('leader-exited')
        self.assertEqual(value['outcome'], 'completed-0')
        self.assertEqual(value['leader_returncode'], 0)

    def test_zero_missing_and_skipped_test_runs_cannot_pass_acceptance(self):
        for log in ('Ran 0 tests in 0.000s\nOK', 'OK',
                    'Ran 2 tests in 0.004s\nOK (skipped=1)'):
            with self.subTest(log=log), self.assertRaises(RuntimeError):
                probe.parse_suite(log, 'test_contract.py')
        self.assertEqual(probe.parse_suite('Ran 2 tests in 0.004s\nOK', 'test_contract.py')['tests'], 2)

    def test_child_environment_omits_inherited_provider_and_database_settings(self):
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'synthetic-secret',
                                    'PGPASSWORD': 'synthetic-secret',
                                    'DATABASE_URL': 'synthetic-secret',
                                    'LANGCHAIN_TRACING_V2': 'true'}):
            environment = probe.environment()
        self.assertNotIn('synthetic-secret', json.dumps(environment))
        self.assertNotIn('LANGCHAIN_TRACING_V2', environment)
        self.assertEqual(set(environment), {'PATH','LANG','LC_ALL','PYTHONPATH',
                                          'PYTHONDONTWRITEBYTECODE','LD_LIBRARY_PATH'})

    def test_private_config_is_exclusive_and_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'probe.json'
            probe.private_json(path, {'value': 'first'})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                probe.private_json(path, {'value': 'overwritten'})
            self.assertEqual(json.loads(path.read_text()), {'value': 'first'})

    def test_cleanup_stops_partial_start_even_if_ready_flag_was_never_set(self):
        cluster = probe.LocalPostgres()
        with tempfile.TemporaryDirectory() as directory:
            cluster.state = Path(directory) / 'owned-cluster'
            (cluster.state / 'data').mkdir(parents=True)
            cluster.owns_state = True
            (cluster.state / 'data/PG_VERSION').write_text('16')
            self.assertFalse(cluster.started)
            status = subprocess.CompletedProcess([], 0)
            with patch.object(probe.subprocess, 'run', return_value=status), patch.object(cluster, 'command') as command:
                cluster.close()
            command.assert_called_once_with('pg_ctl', '-D', cluster.state / 'data', '-m', 'fast', '-w', 'stop')
            self.assertTrue(cluster.cleaned)
            self.assertTrue(cluster.stop_confirmed)
            self.assertFalse(cluster.state.exists())

    def test_failed_stop_or_unknown_status_preserves_owned_data(self):
        for status in (0, 1):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                cluster = probe.LocalPostgres()
                cluster.state = Path(directory) / 'owned-cluster'
                (cluster.state / 'data').mkdir(parents=True)
                cluster.owns_state = True
                (cluster.state / 'data/PG_VERSION').write_text('16')
                with patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], status)), \
                        patch.object(cluster, 'command', side_effect=RuntimeError('stop_failed')), \
                        patch.object(probe.shutil, 'rmtree') as remove:
                    with self.assertRaises(RuntimeError):
                        cluster.close()
                    remove.assert_not_called()
                self.assertTrue(cluster.state.exists())
                self.assertFalse(cluster.cleaned)
                self.assertFalse(cluster.stop_confirmed)

    def test_real_existing_state_collision_preserves_files_without_cleanup_access(self):
        cluster = probe.LocalPostgres()
        with tempfile.TemporaryDirectory(prefix='airline-a11-collision-') as directory:
            cluster.state = Path(directory) / 'preexisting'
            (cluster.state / 'data').mkdir(parents=True)
            sentinel = cluster.state / 'original.txt'
            version = cluster.state / 'data/PG_VERSION'
            sentinel.write_text('preexisting synthetic data must survive')
            version.write_text('16')
            before = {path: (path.read_bytes(), path.stat().st_mtime_ns)
                      for path in (sentinel, version)}
            driver = SimpleNamespace(sql=SimpleNamespace(), connect=unittest.mock.Mock())
            conninfo = SimpleNamespace(make_conninfo=unittest.mock.Mock())
            with (patch.object(probe, 'configure_driver'),
                  patch.dict(sys.modules, {'psycopg': driver, 'psycopg.conninfo': conninfo})):
                with self.assertRaises(FileExistsError):
                    cluster.start()
            self.assertFalse(cluster.owns_state)
            driver.connect.assert_not_called()
            conninfo.make_conninfo.assert_not_called()
            with (patch.object(probe.subprocess, 'run', side_effect=AssertionError('unowned subprocess access')),
                  patch.object(probe.shutil, 'rmtree', side_effect=AssertionError('unowned delete')),
                  patch.object(Path, 'is_file', side_effect=AssertionError('unowned state inspection'))):
                cluster.close()
            self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns)
                              for path in (sentinel, version)}, before)


if __name__ == '__main__':
    unittest.main()
