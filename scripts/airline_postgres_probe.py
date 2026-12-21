#!/usr/bin/env python3
"""A11 test-only isolated PostgreSQL probe. No download or provider calls.

Uses project-local extracted PG16 programs and the copied psycopg 3.2.13
client. Creates a private Unix-socket-only cluster, runs actual PG contracts,
restarts that cluster, and removes its own state. This is not a deployment CLI.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'tools/airline-a11-postgres16'
BIN = TOOLS / 'root/usr/lib/postgresql/16/bin'
DRIVER = TOOLS / 'python'


def configure_driver():
    for value in (str(ROOT / 'src'), str(DRIVER)):
        if value not in sys.path:
            sys.path.insert(0, value)


def private_json(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
        json.dump(data, handle)


def snapshot_sources(output):
    files = [ROOT / 'src/support_workbench/airline_postgres.py', Path(__file__),
             ROOT / 'src/support_workbench/airline_queue.py',
             ROOT / 'src/support_workbench/airline_queue_runtime.py',
             ROOT / 'tests/test_airline_business.py', ROOT / 'tests/test_airline_agent_runtime.py',
             ROOT / 'requirements/airline-agent.lock']
    files += sorted((ROOT / 'src/support_workbench/airline').glob('*.py'))
    files += sorted((ROOT / 'integration/airline_postgres').glob('*.py'))
    hashes = {}
    for source in files:
        relative = source.relative_to(ROOT)
        destination = output / 'executed-source' / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        hashes[str(relative)] = hashlib.sha256(source.read_bytes()).hexdigest()
    (output / 'source-snapshot.json').write_text(json.dumps(hashes, indent=2) + '\n')
    return hashes


def environment():
    # Do not pass provider credentials or another deployment's settings.
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
            'PYTHONPATH': os.pathsep.join([str(ROOT / 'src'), str(DRIVER), str(ROOT / 'tests')]),
            'PYTHONDONTWRITEBYTECODE': '1',
            'LD_LIBRARY_PATH': str(TOOLS / 'root/usr/lib/x86_64-linux-gnu')}


def run_owned_group(command, *, env, timeout):
    process = subprocess.Popen(command, cwd=ROOT, env=env, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        raise RuntimeError('owned_test_process_group_timeout') from None
    finally:
        # All suite-spawned workers inherit this newly owned process group.
        # Clean the group even if its leader exits before a child, or times out.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate(timeout=5)


class LocalPostgres:
    def __init__(self):
        # Unix-domain socket names have a 107-byte pathname limit on Linux.
        # mkdir(exist_ok=False) still refuses any collision; no state is reused.
        self.state = ROOT / 'runtime' / ('airline-a11-' + uuid4().hex[:12])
        self.env = environment()
        self.started = False
        self.owns_state = False
        self.stop_confirmed = False
        self.cleaned = False
        self.samples = []
        self.stopped = threading.Event()

    def command(self, name, *args, timeout=25):
        result = subprocess.run([str(BIN / name), *map(str, args)], cwd=ROOT,
                                env=self.env, capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            # Raw initdb/pg_ctl output may contain paths and private settings.
            raise RuntimeError('local_postgres_' + name + '_failed')
        return result.stdout.strip()

    def start(self):
        configure_driver()
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        self.state.mkdir(mode=0o700)
        self.owns_state = True
        socket = self.state / 'socket'
        socket.mkdir(mode=0o700)
        bootstrap_password = secrets.token_urlsafe(32)
        password_file = self.state / 'bootstrap-password'
        with os.fdopen(os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
            handle.write(bootstrap_password + '\n')
        self.command('initdb', '-D', self.state / 'data', '-U', 'airline_bootstrap',
                     '--encoding=UTF8', '--locale=C.UTF-8', '--auth-local=scram-sha-256',
                     '--auth-host=reject', '--pwfile=' + str(password_file))
        password_file.unlink()
        with (self.state / 'data/postgresql.conf').open('a') as handle:
            handle.write("\nlisten_addresses = ''\nport = 18211\n"
                         "unix_socket_directories = '" + str(socket) + "'\n"
                         "unix_socket_permissions = 0700\nmax_connections = 16\n"
                         "shared_buffers = '32MB'\nwork_mem = '2MB'\n"
                         "maintenance_work_mem = '16MB'\nmax_wal_size = '64MB'\n"
                         "min_wal_size = '32MB'\njit = off\nfsync = on\n"
                         "synchronous_commit = on\nlog_statement = 'none'\n")
        self.command('pg_ctl', '-D', self.state / 'data', '-l', self.state / 'postgres.log', '-w', 'start')
        self.started = True
        self.admin_dsn = make_conninfo(host=str(socket), port=18211, user='airline_bootstrap',
                                      password=bootstrap_password, dbname='postgres', connect_timeout=3)
        app_password = secrets.token_urlsafe(32)
        with psycopg.connect(self.admin_dsn, autocommit=True) as connection:
            connection.execute(sql.SQL('CREATE ROLE airline_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                                       'NOREPLICATION PASSWORD {}').format(sql.Literal(app_password)))
            connection.execute('CREATE DATABASE airline_a11 OWNER airline_app')
            connection.execute('REVOKE CONNECT ON DATABASE postgres FROM PUBLIC')
        self.dsn = make_conninfo(host=str(socket), port=18211, user='airline_app',
                                password=app_password, dbname='airline_a11', connect_timeout=3)
        with psycopg.connect(self.dsn) as connection:
            connection.execute('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        self.config = self.state / 'probe.json'
        private_json(self.config, {'dsn': self.dsn, 'business_schema': 'airline_a11_business',
                                  'queue_schema': 'airline_q_a11_queue'})
        self.env['AIRLINE_A11_CONFIG'] = str(self.config)
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()

    def _monitor(self):
        # Linux RSS sum includes shared pages in multiple processes; not PSS.
        while not self.stopped.wait(.1):
            try:
                parent = int((self.state / 'data/postmaster.pid').read_text().splitlines()[0])
                total = count = 0
                for directory in Path('/proc').iterdir():
                    if not directory.name.isdigit():
                        continue
                    try:
                        status = (directory / 'status').read_text()
                        values = dict(line.split(':', 1) for line in status.splitlines() if ':' in line)
                        if int(directory.name) == parent or int(values.get('PPid', '-1')) == parent:
                            total += int(values.get('VmRSS', '0 kB').split()[0]) * 1024
                            count += 1
                    except (OSError, ValueError):
                        continue
                self.samples.append({'rss_sum_bytes': total, 'processes': count})
            except (OSError, ValueError):
                continue

    def restart(self):
        # A restarted postmaster must not inherit capture_output pipes. Without
        # -l, pg_ctl can exit while its server keeps communicate() waiting.
        self.command('pg_ctl', '-D', self.state / 'data', '-l', self.state / 'postgres.log',
                     '-m', 'fast', '-w', 'restart')

    def close(self, *, retain=False):
        self.stopped.set()
        if not self.owns_state:
            # A name collision/failed mkdir never grants cleanup authority over
            # an existing directory, even if it resembles a PostgreSQL cluster.
            self.stop_confirmed = True
            self.cleaned = True
            return
        if hasattr(self, 'monitor'):
            self.monitor.join(timeout=3)
        if (self.state / 'data/PG_VERSION').is_file():
            # pg_ctl start can fail after it created a postmaster. Inspect only
            # this new cluster before deleting anything, even on partial setup.
            status = subprocess.run([str(BIN / 'pg_ctl'), '-D', str(self.state / 'data'), 'status'],
                                    cwd=ROOT, env=self.env, capture_output=True, timeout=5)
            if status.returncode == 0:
                self.started = True
                self.command('pg_ctl', '-D', self.state / 'data', '-m', 'fast', '-w', 'stop')
            elif status.returncode not in (3, 4):
                raise RuntimeError('owned_cluster_status_unavailable')
            self.started = False
        self.stop_confirmed = True
        if not retain and self.state.exists():
            shutil.rmtree(self.state)
        self.cleaned = not self.state.exists()


def run_suite(cluster, output, name):
    result = run_owned_group([sys.executable, '-m', 'unittest', 'discover', '-s',
                             str(ROOT / 'integration/airline_postgres'), '-p', name, '-v'],
                             env=cluster.env, timeout=240)
    log = result.stdout + result.stderr
    # Configuration and passwords are not artifacts, including on a failure.
    from psycopg.conninfo import conninfo_to_dict
    for secret in (cluster.dsn, cluster.admin_dsn,
                   conninfo_to_dict(cluster.dsn)['password'],
                   conninfo_to_dict(cluster.admin_dsn)['password']):
        log = log.replace(secret, '[private]')
    (output / (name + '.log')).write_text(log)
    if result.returncode:
        raise RuntimeError('postgres_contract_suite_failed_' + name)
    return parse_suite(log, name)


def parse_suite(log, name):
    import re
    match = re.search(r'Ran (\d+) tests? in ([\d.]+)s', log)
    if match is None or int(match[1]) < 1 or 'skipped=' in log:
        raise RuntimeError('postgres_contract_suite_incomplete')
    return {'file_pattern': name, 'tests': int(match[1]), 'seconds': float(match[2]), 'skipped': 0}


def restart_contract(cluster):
    from support_workbench.airline_postgres import PostgresQueueStore
    scope = ('airline-a11-restart', 'traveler')
    store = PostgresQueueStore(cluster.dsn, 'airline_q_a11_restart', create=True)
    queued = store.start(*scope, 'queued', 1, 'queued-start')
    pending = store.start(*scope, 'pending', 1, 'pending-start')
    # Claim the first job as well, then leave a real reserved dispatch in second.
    first = store.claim(scope[0], 'before-restart', lease_seconds=1)
    assert first['run_id'] == queued['run_id']
    second = store.claim(scope[0], 'before-restart-two', lease_seconds=1)
    with store.bound(second):
        store.reserve(*scope, pending['run_id'], 'tool')
    cluster.restart()
    reopened = PostgresQueueStore(cluster.dsn, 'airline_q_a11_restart')
    unchanged = reopened.get(*scope, queued['run_id'])
    unknown = reopened.get(*scope, pending['run_id'])
    assert unchanged['deadline_at'] == queued['deadline_at']
    assert unknown['tool_calls'] == 1 and unknown['dispatches'][0]['state'] == 'reserved_unknown'
    began = time.monotonic()
    while time.time() <= max(first['lease_until'], second['lease_until']) + .03:
        time.sleep(.02)
    result = reopened.reap(scope[0])
    assert result['requeued'] == 1 and result['unknown'] == 1
    claim = reopened.claim(scope[0], 'after-restart')
    assert claim['run_id'] == queued['run_id'] and claim['generation'] == 2
    assert reopened.get(*scope, pending['run_id'])['state'] == 'unknown'
    return {'server_restarted': True, 'run_and_deadline_preserved': True,
            'reserved_tool_preserved_without_replay': True,
            'zero_dispatch_only_reclaimed': True, 'wait_after_restart_seconds': round(time.monotonic() - began, 3)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output.absolute()
    if output.parent != ROOT / 'evidence' or output.exists() or output.is_symlink():
        parser.error('new_direct_project_evidence_directory_required')
    output.mkdir()
    report = {'stage': 'A11', 'real_postgres': True, 'provider_calls': 0,
              'fixture_only': True, 'multi_machine_verified': False, 'suites': []}
    source_hashes = snapshot_sources(output)
    cluster = LocalPostgres()
    began = time.monotonic()
    try:
        report['postgres_version'] = cluster.command('postgres', '--version')
        cluster.start()
        report['isolation'] = {'new_cluster': True, 'unix_socket_only': True, 'tcp_listener': False,
                               'system_installation': False, 'non_superuser_application_role': True,
                               'socket_port_identifier': 18211, 'container_or_os_resource_sandbox': False}
        for pattern in ('test_business.py', 'test_queue.py'):
            report['suites'].append(run_suite(cluster, output, pattern))
        report['restart'] = restart_contract(cluster)
        report['status'] = 'passed'
    except Exception as error:
        report['status'] = 'failed'
        # Safe classification only, never raw subprocess/driver exception text.
        report['error_type'] = type(error).__name__
    finally:
        try:
            cluster.close()
        except Exception:
            report['cleanup_error'] = 'owned_cluster_stop_failed'
            report['status'] = 'failed'
        report['cleanup'] = {'cluster_stopped': cluster.stop_confirmed, 'private_state_removed': cluster.cleaned}
        report['local_database_cost'] = {'samples': len(cluster.samples),
            'max_sampled_rss_sum_bytes': max((x['rss_sum_bytes'] for x in cluster.samples), default=0),
            'rss_measurement': '100ms Linux parent/direct-child RSS sum; shared pages can be counted multiple times',
            'max_sampled_processes': max((x['processes'] for x in cluster.samples), default=0)}
        report['sources_unchanged_during_execution'] = all(
            hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest
            for path, digest in source_hashes.items())
        if not report['sources_unchanged_during_execution']:
            report['status'] = 'failed'
        report['seconds'] = round(time.monotonic() - began, 3)
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'provider_calls': 0, 'report': str(output / 'report.json')}))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
