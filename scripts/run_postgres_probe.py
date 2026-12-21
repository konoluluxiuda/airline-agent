"""Run real PostgreSQL contracts in a new bounded container, then remove it.

No ports, image pulls, existing volumes, provider keys, or external model calls.
The database survives one container restart; all probe data is removed afterward.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
IMAGE = 'sha256:31ba9c94a03ada9988f2bb493a22a75eef3a185884533e5cdbcd498ea835b08f'


def command(*args, timeout=30):
    return subprocess.run(args, capture_output=True, text=True, check=True, timeout=timeout).stdout.strip()


def private_json(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        json.dump(value, f)


def remove_private_state(state, name):
    socket = state / 'socket'
    if socket.exists() and any(socket.iterdir()):
        # A killed PostgreSQL can leave sticky-directory socket files owned by
        # UID 999. Only this probe's socket mount is exposed to the cleanup tool.
        command('docker', 'run', '--rm', '--pull=never', '--name', name + '-cleanup',
                '--label', 'support-workbench.pg-contract=' + name,
                '--network=none', '--memory=32m', '--cpus=0.25', '--pids-limit=16',
                '--read-only', '--cap-drop=ALL', '--cap-add=CHOWN',
                '--security-opt=no-new-privileges', '--user=0',
                '--mount', f'type=bind,src={socket},dst=/cleanup', '--entrypoint=chown',
                IMAGE, '-R', f'{os.getuid()}:{os.getgid()}', '/cleanup')
    shutil.rmtree(state)


def ready(name):
    deadline = time.monotonic() + 30
    while True:
        try:
            command('docker', 'exec', name, 'pg_isready', '-h', '127.0.0.1', '-U', 'support_bootstrap', timeout=5)
            return
        except subprocess.CalledProcessError:
            if time.monotonic() > deadline:
                raise TimeoutError('database_readiness_timeout') from None
            time.sleep(0.25)


def restart_check(config_file, container, output, *, queue_enabled=False, imports_enabled=False):
    from support_workbench.postgres import PostgresDatabase, PostgresWorkflow
    from support_workbench.knowledge import Principal
    database = PostgresDatabase(config_file)
    database.migrate()
    workflow = PostgresWorkflow(database)
    editor, support, reviewer = map(Principal, ['editor', 'support', 'reviewer'])
    for principal, role in [(editor, 'editor'), (support, 'reader'), (reviewer, 'reader')]:
        workflow.knowledge.provision(principal.user_id, 'alpha', role)
    workflow.provision_role(support, 'support'); workflow.provision_role(reviewer, 'reviewer')
    for record in json.loads((ROOT / 'data/corpus-v1.json').read_text())['records']:
        workflow.knowledge.ingest(editor, **record)
    request = workflow.create(support, 'Persistence fixture', '0.123.2')['id']
    attempt = workflow.start(support, request, 1)
    found = workflow.access(support, attempt['run_id']).search(query='TestClient lifespan', version='0.123.2')
    state = workflow.publish(support, attempt['run_id'], {'action': 'draft', 'text': 'Persistence fixture only',
                                                        'citations': [found['hits'][0]['evidence_id']]})
    d = state['draft']
    ticket = workflow.confirm(reviewer, request, 1, d['number'], d['digest'], 'restart-confirmation')
    other = workflow.create(support, 'Unknown provider receipt fixture', '0.123.2')['id']
    unknown = workflow.start(support, other, 1)
    workflow.ledger.reserve(unknown['run_id'], 'alpha', 'unknown', 'models')
    queued = None
    if queue_enabled:
        from support_workbench.tasks import TaskQueue
        queued = TaskQueue(database).create_and_enqueue(support, 'Durable queued fixture', '0.123.2')
    imported = None
    if imports_enabled:
        from support_workbench.imports import Imports, run_once
        from support_workbench.objects import LocalObjects
        imports = Imports(database, LocalObjects(config_file.parent / 'restart-objects'))
        imported = imports.submit(editor, content=b'Restart original fixture', filename='restart.txt',
            source_key='restart-original', version='1', title='Restart', idempotency_key='restart-original')
    command('docker', 'restart', container)
    ready(container)
    reopened = PostgresWorkflow(PostgresDatabase(config_file))
    recovered = reopened.get(reviewer, request)
    pending = reopened.get(support, other)
    assert recovered['ticket']['id'] == ticket['ticket_id']
    assert recovered['draft']['digest'] == d['digest']
    assert recovered['tools'] == 1 and len(recovered['runs']) == 1
    assert pending['models'] == 1 and len(pending['runs']) == 1
    with reopened.ledger.transaction() as db:
        assert db.execute('SELECT status FROM dispatch WHERE id=?', ('unknown',)).fetchone()[0] == 'reserved_unknown'
    if queued:
        queue = TaskQueue(PostgresDatabase(config_file))
        assert queue.get(support, queued['task_id'])['state'] == 'queued'
        claimed = queue.claim('post-restart-worker')
        assert claimed['task_id'] == queued['task_id']
    if imported:
        imports = Imports(PostgresDatabase(config_file), LocalObjects(config_file.parent / 'restart-objects'))
        assert imports.get(editor, imported['id'])['state'] == 'queued'
        assert run_once(imports, 'post-restart-import')['state'] == 'succeeded'
        assert imports.download(support, imported['id']) == b'Restart original fixture'
    (output / 'restart.json').write_text(json.dumps({'fixture_only': True, 'real_model_calls': 0,
        'ticket_and_draft_survived': True, 'unknown_dispatch_counted_without_replay': True,
        'queued_task_survived_and_claimed': bool(queued),
        'import_and_original_survived_then_parsed': bool(imported),
        'confirmed': recovered, 'pending': pending}, ensure_ascii=False, indent=2) + '\n')


def main():
    import psycopg
    from psycopg import sql
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('--suite', choices=('storage', 'queue', 'observation', 'imports', 'evaluation', 'retrieval', 'version_data', 'all'), default='storage')
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / 'evidence'):
        raise ValueError('new_project_evidence_directory_required')
    available = int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:')))
    if available < 4 * 1024 ** 2:
        raise RuntimeError('insufficient_memory_headroom')
    output.mkdir(parents=True, exist_ok=False)
    name = 'support-pg-contract-' + uuid4().hex[:12]
    label = 'support-workbench.pg-contract=' + name
    volume = name + '-data'
    state = ROOT / 'runtime' / name
    state.mkdir(mode=0o700)
    socket = state / 'socket'; socket.mkdir(mode=0o777); socket.chmod(0o777)
    bootstrap_password, app_password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    env_file = state / 'bootstrap.env'
    with os.fdopen(os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        f.write('POSTGRES_USER=support_bootstrap\nPOSTGRES_DB=support_bootstrap\nPOSTGRES_PASSWORD=' + bootstrap_password +
                '\nPOSTGRES_INITDB_ARGS=--auth-local=scram-sha-256 --auth-host=scram-sha-256\n')
    config_file = state / 'postgres.json'
    private_json(config_file, {'host': str(socket), 'port': 5432, 'dbname': 'support_workbench',
                 'user': 'support_app', 'password': app_password, 'schema': 'support_restart'})
    report = {'image_id': IMAGE, 'container': name, 'real_model_calls': 0,
              'network_mode': 'none', 'ports_published': False, 'existing_state_used': False}
    failure = None
    try:
        command('docker', 'image', 'inspect', IMAGE, '--format', '{{.Id}}')
        command('docker', 'volume', 'create', '--label', label, volume)
        command('docker', 'run', '-d', '--pull=never', '--name', name, '--label', label,
                '--network=none', '--memory=512m', '--memory-swap=512m', '--cpus=1', '--pids-limit=128',
                '--read-only', '--security-opt=no-new-privileges',
                '--mount', f'type=volume,src={volume},dst=/var/lib/postgresql/data',
                '--mount', f'type=bind,src={socket},dst=/var/run/postgresql',
                '--tmpfs', '/tmp:rw,nosuid,nodev,size=16m', '--env-file', str(env_file), IMAGE,
                '-c', 'listen_addresses=127.0.0.1', '-c', 'max_connections=32')
        ready(name)
        with psycopg.connect(host=str(socket), port=5432, user='support_bootstrap',
                             dbname='support_bootstrap', password=bootstrap_password, autocommit=True) as admin:
            admin.execute(sql.SQL('CREATE ROLE support_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}').format(sql.Literal(app_password)))
            admin.execute('CREATE DATABASE support_workbench OWNER support_app')
            report['server_version'] = admin.execute('SHOW server_version').fetchone()[0]
        test_env = {'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1', 'ONYX_AIRGAPPED': 'true',
                    'LOG_TO_FILE': 'false', 'LITELLM_LOCAL_MODEL_COST_MAP': 'True',
                    'TIKTOKEN_CACHE_DIR': str(ROOT / 'runtime/tokenizer-cache'), 'PROBE_OUTPUT': str(output),
                    'SUPPORT_TEST_POSTGRES_CONFIG': str(config_file),
                    'PYTHONPATH': str(ROOT / 'reference/onyx/backend') + ':' + str(ROOT / 'src')}
        suites = ['storage', 'queue', 'observation', 'imports'] if args.suite == 'all' else [args.suite]
        report['suites'] = {}
        for suite in suites:
            directory = {'storage':'integration/postgres_probe', 'queue':'integration/queue_probe',
                         'observation':'integration/observation_probe', 'imports':'integration/import_probe',
                         'evaluation':'integration/evaluation_probe', 'retrieval':'integration/retrieval_probe',
                         'version_data':'integration/version_evidence_probe'}[suite]
            filename = 'tests.log' if suite == 'storage' else suite + '-tests.log'
            with (output / filename).open('x') as log:
                tested = subprocess.run(['unshare', '--user', '--map-root-user', '--net', 'prlimit',
                    '--as=4294967296', '--cpu=120', 'timeout', '120', str(ROOT / '.venv-onyx/bin/python'),
                    '-m', 'unittest', 'discover', '-s', directory, '-v'],
                    cwd=ROOT, env=test_env, stdout=log, stderr=subprocess.STDOUT, timeout=130)
            report['suites'][suite] = tested.returncode
            report['test_exit_code'] = tested.returncode
            if tested.returncode:
                raise RuntimeError('postgres_contracts_failed_see_tests_log')
        if args.suite not in {'evaluation', 'retrieval', 'version_data'}:
            restart_check(config_file, name, output, queue_enabled=args.suite != 'storage', imports_enabled='imports' in suites)
            report['restart_verified'] = True
        else:
            report['restart_verified'] = False  # Retrieval/review preparation only.
        report['sampled_stats'] = json.loads(command('docker', 'stats', '--no-stream', '--format', '{{json .}}', name))
        report['checks_passed'] = True
    except Exception as exc:
        failure = exc
        report['checks_passed'] = False
        report['failure_class'] = type(exc).__name__
    finally:
        try:
            if command('docker', 'ps', '-aq', '--filter', 'label=' + label):
                command('docker', 'stop', '--time', '10', name)
                command('docker', 'rm', '-f', '-v', name)
            if command('docker', 'volume', 'ls', '-q', '--filter', 'label=' + label):
                command('docker', 'volume', 'rm', volume)
            report['container_removed'] = not command('docker', 'ps', '-aq', '--filter', 'label=' + label)
            report['volume_removed'] = not command('docker', 'volume', 'ls', '-q', '--filter', 'label=' + label)
            remove_private_state(state, name)
            report['private_state_removed'] = not state.exists()
            report['passed'] = bool(report.get('checks_passed') and report['container_removed']
                                    and report['volume_removed'] and report['private_state_removed'])
        except Exception:
            report['passed'] = False
            report['cleanup_failed'] = True
            raise
        finally:
            (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failure:
        raise RuntimeError('probe_failed; inspect new evidence directory') from None


if __name__ == '__main__':
    main()
