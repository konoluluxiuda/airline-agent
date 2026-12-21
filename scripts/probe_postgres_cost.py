"""Bounded, ephemeral local PostgreSQL probe; never pulls or mounts host data."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
IMAGE = 'sha256:31ba9c94a03ada9988f2bb493a22a75eef3a185884533e5cdbcd498ea835b08f'


def command(*args, stdin=None, timeout=30):
    return subprocess.run(args, input=stdin, text=True, capture_output=True,
                          timeout=timeout, check=True).stdout.strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / 'evidence'):
        raise ValueError('output must be inside this project evidence directory')
    output.mkdir(parents=True, exist_ok=False)
    name = 'support-m0-pg-' + uuid.uuid4().hex[:12]
    label = 'support-workbench.probe=' + name
    report = {'scope': 'isolated PostgreSQL smoke and sampled cost only',
              'image_id': IMAGE, 'name': name, 'model_calls': 0,
              'application_migration_tested': False, 'cleanup_verified': False}
    started = time.monotonic()
    failure = None
    try:
        command('docker', 'image', 'inspect', IMAGE, '--format', '{{.Id}}')
        command('docker', 'run', '-d', '--pull=never', '--name', name, '--label', label,
                '--network=none', '--memory=512m', '--memory-swap=512m', '--cpus=1',
                '--pids-limit=128', '--read-only', '--security-opt=no-new-privileges',
                '--tmpfs', '/var/lib/postgresql/data:rw,nosuid,nodev,size=256m',
                '--tmpfs', '/var/run/postgresql:rw,nosuid,nodev,size=16m',
                '--tmpfs', '/tmp:rw,nosuid,nodev,size=16m',
                '-e', 'POSTGRES_USER=support_probe', '-e', 'POSTGRES_DB=support_probe',
                '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', IMAGE)
        deadline = time.monotonic() + 30
        while True:
            try:
                command('docker', 'exec', name, 'pg_isready', '-U', 'support_probe', timeout=5)
                break
            except subprocess.CalledProcessError:
                if time.monotonic() > deadline:
                    raise TimeoutError('readiness deadline')
                time.sleep(0.5)
        # Initialization uses a temporary server; wait for the final server explicitly.
        sql_args = ('docker', 'exec', '-i', name, 'psql', '-h', '127.0.0.1',
                    '-U', 'support_probe', '-d', 'support_probe', '-v', 'ON_ERROR_STOP=1', '-At')
        while True:
            try:
                version = command(*sql_args, stdin='SELECT version();')
                break
            except subprocess.CalledProcessError:
                if time.monotonic() > deadline:
                    raise TimeoutError('final server deadline')
                time.sleep(0.5)
        report['ready_seconds'] = round(time.monotonic() - started, 3)
        report['server_version'] = version
        sql = """
CREATE TABLE cost_probe (id bigint PRIMARY KEY, payload jsonb NOT NULL);
BEGIN;
INSERT INTO cost_probe SELECT n, jsonb_build_object('note', repeat('x', 1024))
FROM generate_series(1, 5000) n;
COMMIT;
BEGIN;
INSERT INTO cost_probe VALUES (5001, '{"rollback":true}');
ROLLBACK;
SELECT json_build_object('rows', count(*), 'max_id', max(id),
  'database_bytes', pg_database_size(current_database())) FROM cost_probe;
"""
        transaction_started = time.monotonic()
        raw = command(*sql_args, stdin=sql)
        (output / 'sql.log').write_text(raw + '\n')
        observed = json.loads(raw.splitlines()[-1])
        assert observed['rows'] == 5000 and observed['max_id'] == 5000
        report['small_transaction_seconds'] = round(time.monotonic() - transaction_started, 3)
        report['database'] = observed
        report['sampled_stats'] = json.loads(command(
            'docker', 'stats', '--no-stream', '--format', '{{json .}}', name))
        config = json.loads(command('docker', 'inspect', name))[0]
        host = config['HostConfig']
        report['limits'] = {k: host[k] for k in ('NetworkMode', 'Memory', 'MemorySwap',
                            'NanoCpus', 'PidsLimit', 'ReadonlyRootfs', 'PortBindings', 'Binds', 'Tmpfs')}
        assert host['NetworkMode'] == 'none' and not host['PortBindings'] and not host['Binds']
        assert host['Memory'] == 512 * 1024 ** 2 and host['ReadonlyRootfs']
        assert all(m['Type'] == 'tmpfs' for m in config['Mounts'])
        report['checks_passed'] = True
    except Exception as exc:
        report['checks_passed'] = False
        report['failure'] = str(exc)
        failure = exc
    finally:
        # Only remove the named container if its unique ownership label matches.
        found = command('docker', 'ps', '-aq', '--filter', 'label=' + label)
        if found:
            command('docker', 'rm', '-f', '-v', name)
        report['cleanup_verified'] = not command('docker', 'ps', '-aq', '--filter', 'label=' + label)
        report['elapsed_seconds'] = round(time.monotonic() - started, 3)
        (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    if failure:
        raise failure
    assert report['cleanup_verified']
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
