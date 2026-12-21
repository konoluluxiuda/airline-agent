"""Local fixture stack. Stop retains private state and the dedicated PG volume.

Only labelled resources and processes whose boot/start identity matches are
touched. No image pulls, inherited provider keys, or first-project resources.
"""
import argparse
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
from uuid import uuid4

from run_postgres_probe import IMAGE, ROOT, command, private_json, ready

LABEL = 'support-workbench.local-stack'
BOOT = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.pidfd_open.argtypes = [ctypes.c_int, ctypes.c_uint]
LIBC.pidfd_open.restype = ctypes.c_int
LIBC.pidfd_send_signal.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
LIBC.pidfd_send_signal.restype = ctypes.c_int


def save(state, manifest):
    temporary = state / 'stack.json.tmp'
    with temporary.open('w') as f:
        os.chmod(temporary, 0o600)
        json.dump(manifest, f)
        f.flush(); os.fsync(f.fileno())
    temporary.replace(state / 'stack.json')


def identity(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        return {'pid': pid, 'boot': BOOT, 'ticks': fields[19]}
    except FileNotFoundError:
        return None


def alive(receipt):
    return bool(receipt and identity(receipt['pid']) == receipt)


def signal_process(receipt, sig):
    if not receipt:
        return
    descriptor = LIBC.pidfd_open(receipt['pid'], 0)
    if descriptor < 0:
        code = ctypes.get_errno()
        if code == errno.ESRCH: return
        raise OSError(code, 'pidfd_open_failed')
    try:
        if alive(receipt):
            if LIBC.pidfd_send_signal(descriptor, sig, None, 0) < 0:
                code = ctypes.get_errno()
                if code != errno.ESRCH: raise OSError(code, 'pidfd_signal_failed')
    finally:
        os.close(descriptor)


def owned(manifest, resource):
    name = manifest[resource]
    kind = 'container' if resource == 'container' else 'volume'
    result = subprocess.run(['docker', kind, 'inspect', name], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError('managed_resource_missing')
    info = json.loads(result.stdout)[0]
    labels = info.get('Config', {}).get('Labels', {}) if kind == 'container' else info.get('Labels', {})
    if (labels or {}).get(LABEL) != manifest['id']:
        raise RuntimeError('resource_ownership_mismatch')
    if kind == 'container' and info['Image'] != IMAGE:
        raise RuntimeError('image_mismatch')
    return info


def stop(state, manifest):
    if manifest.get('backend') == 'containers': raise ValueError('use_container_stack_launcher')
    # API first stops new admissions. Children die with each Worker parent.
    for key in process_keys(manifest):
        receipt = manifest['processes'].get(key)
        signal_process(receipt, signal.SIGTERM)
    deadline = time.monotonic() + 6
    while any(alive(p) for p in manifest['processes'].values()) and time.monotonic() < deadline:
        time.sleep(.05)
    for receipt in manifest['processes'].values():
        signal_process(receipt, signal.SIGKILL)
    deadline = time.monotonic() + 2
    while any(alive(p) for p in manifest['processes'].values()) and time.monotonic() < deadline:
        time.sleep(.05)
    if any(alive(p) for p in manifest['processes'].values()):
        raise RuntimeError('managed_process_did_not_exit')
    # A terminated attempt remains durable; lease recovery never replays dispatch.
    owned(manifest, 'volume')
    if owned(manifest, 'container')['State']['Running']:
        command('docker', 'stop', '--time', '10', manifest['container'])
    manifest['processes'] = {}
    save(state, manifest)


def child_env():
    return {'PATH': '/usr/bin:/bin', 'PYTHONDONTWRITEBYTECODE': '1', 'ONYX_AIRGAPPED': 'true',
            'LOG_TO_FILE': 'false', 'LITELLM_LOCAL_MODEL_COST_MAP': 'True',
            'TIKTOKEN_CACHE_DIR': str(ROOT / 'runtime/tokenizer-cache'),
            'PYTHONPATH': str(ROOT / 'reference/onyx/backend') + ':' + str(ROOT / 'src')}


def initialize(state, port, *, restoring=False):
    import psycopg
    from psycopg import sql
    command('docker', 'image', 'inspect', IMAGE, '--format', '{{.Id}}')
    from support_workbench.parsing import IMAGE as PARSER_IMAGE
    command('docker', 'image', 'inspect', PARSER_IMAGE, '--format', '{{.Id}}')
    state.mkdir(mode=0o700)
    tag = uuid4().hex[:12]
    name = 'support-stack-' + tag
    manifest = {'format': 1, 'id': tag, 'container': name, 'volume': name + '-data',
                'port': port, 'processes': {}, 'initialized': False, 'imports': True}
    save(state, manifest)
    sockets = state / 'socket'; sockets.mkdir(mode=0o777); sockets.chmod(0o777)
    password, app_password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    env_file = state / 'bootstrap.env'
    with os.fdopen(os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        f.write('POSTGRES_USER=support_bootstrap\nPOSTGRES_DB=support_bootstrap\nPOSTGRES_PASSWORD=' + password +
                '\nPOSTGRES_INITDB_ARGS=--auth-local=scram-sha-256 --auth-host=scram-sha-256\n')
    config = state / 'postgres.json'
    private_json(config, {'host': str(sockets), 'port': 5432, 'dbname': 'support_workbench',
                         'user': 'support_app', 'password': app_password, 'schema': 'support_local'})
    private_json(state / 'access.json', {user: secrets.token_urlsafe(32) for user in ('demo-support', 'demo-reviewer', 'demo-editor')})
    label = LABEL + '=' + tag
    command('docker', 'volume', 'create', '--label', label, manifest['volume'])
    command('docker', 'run', '-d', '--pull=never', '--name', name, '--label', label,
            '--network=none', '--memory=512m', '--memory-swap=512m', '--cpus=1', '--pids-limit=128',
            '--read-only', '--security-opt=no-new-privileges',
            '--mount', f'type=volume,src={manifest["volume"]},dst=/var/lib/postgresql/data',
            '--mount', f'type=bind,src={sockets},dst=/var/run/postgresql',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=16m', '--env-file', str(env_file), IMAGE,
            '-c', 'listen_addresses=127.0.0.1', '-c', 'max_connections=32')
    ready(name)
    with psycopg.connect(host=str(sockets), user='support_bootstrap', dbname='support_bootstrap',
                         password=password, autocommit=True, connect_timeout=3) as admin:
        admin.execute(sql.SQL('CREATE ROLE support_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}').format(sql.Literal(app_password)))
        admin.execute('CREATE DATABASE support_workbench OWNER support_app')
    from support_workbench.postgres import PostgresDatabase
    from support_workbench.tasks import TaskQueue
    from support_workbench.knowledge import Principal
    database = PostgresDatabase(config); database.migrate()
    workflow = TaskQueue(database).workflow
    for user, role in [('demo-support', 'support'), ('demo-reviewer', 'reviewer')]:
        workflow.knowledge.provision(user, 'support-demo')
        workflow.provision_role(Principal(user), role)
    workflow.knowledge.provision('demo-editor', 'support-demo', 'editor')
    for record in json.loads((ROOT / 'data/corpus-v1.json').read_text())['records']:
        workflow.knowledge.ingest(Principal('demo-editor'), **record)
    manifest['initialized'] = not restoring; save(state, manifest)
    return manifest


def process_keys(manifest):
    return ('api', 'worker1', 'worker2', 'import_worker') if manifest.get('imports') else ('api', 'worker1', 'worker2')


def start(state, manifest):
    if manifest.get('backend') == 'containers': raise ValueError('use_container_stack_launcher')
    if not manifest['initialized']:
        raise RuntimeError('incomplete_initialization_preserved_for_inspection')
    active = [alive(manifest['processes'].get(key)) for key in process_keys(manifest)]
    owned(manifest, 'volume')
    info = owned(manifest, 'container')
    if all(active) and info['State']['Running']:
        return
    if any(active):
        raise RuntimeError('partial_stack_use_stop_before_restart')
    try:
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind(('127.0.0.1', manifest['port']))
        if not info['State']['Running']:
            command('docker', 'start', manifest['container'])
        ready(manifest['container'])
        from support_workbench.postgres import PostgresDatabase
        PostgresDatabase(state / 'postgres.json').migrate()
        if manifest.get('imports'):
            from support_workbench.imports import Imports
            from support_workbench.objects import LocalObjects
            Imports(PostgresDatabase(state / 'postgres.json'), LocalObjects(state / 'objects'))
        for key in process_keys(manifest):
            argv = [str(ROOT / '.venv-onyx/bin/python'), 'scripts/queued_web.py' if key == 'api' else 'scripts/local_worker.py',
                    '--postgres-config', str(state / 'postgres.json'), '--fixture']
            if key == 'api': argv += ['--port', str(manifest['port'])]
            if key == 'api' and manifest.get('imports'): argv += ['--imports']
            if key == 'import_worker':
                argv = [str(ROOT / '.venv-onyx/bin/python'), 'scripts/local_imports.py', 'worker',
                        '--postgres-config', str(state / 'postgres.json'), '--objects', str(state / 'objects')]
            with (state / (key + '.log')).open('ab') as log:
                os.chmod(log.name, 0o600)
                child = subprocess.Popen(argv, cwd=ROOT, env=child_env(), stdin=subprocess.DEVNULL,
                                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            manifest['processes'][key] = identity(child.pid); save(state, manifest)
        import httpx
        token = json.loads((state / 'access.json').read_text())['demo-support']
        deadline = time.monotonic() + 20
        with httpx.Client(trust_env=False, timeout=1) as client:
            while True:
                if not all(alive(p) for p in manifest['processes'].values()):
                    raise RuntimeError('stack_process_exited_see_private_logs')
                try:
                    response = client.get(f'http://127.0.0.1:{manifest["port"]}/session', headers={'Authorization': 'Bearer ' + token})
                    if response.status_code == 200 and response.json()['execution_mode'] == 'queued':
                        return
                except httpx.TransportError:
                    pass
                if time.monotonic() >= deadline: raise TimeoutError('api_readiness_timeout')
                time.sleep(.1)
    except BaseException:
        stop(state, manifest)
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('start', 'stop', 'status'))
    parser.add_argument('--state', type=Path, default=ROOT / 'runtime/stack-demo')
    parser.add_argument('--port', type=int, default=18182)
    parser.add_argument('--fixture', action='store_true')
    args = parser.parse_args()
    state = args.state.resolve()
    if state.parent != (ROOT / 'runtime').resolve():
        parser.error('Use a dedicated direct child of this project/runtime')
    if args.port in {7896, 7934, 3037, 3038, 18180} or not 1024 <= args.port <= 65535:
        parser.error('Use an independent unprivileged port')
    if args.action == 'start' and not args.fixture:
        parser.error('Only explicit --fixture execution is supported')
    lock = ROOT / 'runtime' / ('.stack-' + hashlib.sha256(str(state).encode()).hexdigest()[:16] + '.lock')
    with os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT, 0o600), 'w') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == 'start':
            available = int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:')))
            if available < 4 * 1024**2: raise RuntimeError('insufficient_memory_headroom')
            with socket.socket() as check:
                check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if not state.exists(): check.bind(('127.0.0.1', args.port))
            if not state.exists():
                try:
                    initialize(state, args.port)
                except BaseException:
                    # Keep credentials/data for inspection; never silently reinitialize.
                    if (state / 'stack.json').exists():
                        partial = json.loads((state / 'stack.json').read_text())
                        try: stop(state, partial)
                        except Exception: pass
                    raise
        if not state.is_dir() or state.stat().st_mode & 0o077:
            raise ValueError('private_managed_state_required')
        manifest_file = state / 'stack.json'
        if manifest_file.stat().st_mode & 0o077: raise ValueError('private_manifest_required')
        manifest = json.loads(manifest_file.read_text())
        if manifest.get('backend') == 'containers': raise ValueError('use_container_stack_launcher')
        if manifest['format'] != 1 or manifest['port'] != args.port:
            raise ValueError('state_format_or_port_mismatch')
        if args.action == 'start': start(state, manifest)
        elif args.action == 'stop': stop(state, manifest)
        info = owned(manifest, 'container')
        print(json.dumps({'url': f'http://127.0.0.1:{manifest["port"]}', 'mode': 'fixture',
                          'database_running': info['State']['Running'],
                          'processes': {key: alive(manifest['processes'].get(key)) for key in process_keys(manifest)},
                          'imports_enabled': bool(manifest.get('imports')),
                          'state_retained': str(state), 'credentials_file': str(state / 'access.json')}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Database/subprocess errors may contain credentials; report class only.
        detail = (' errno=' + str(exc.errno)) if isinstance(exc, OSError) else ''
        print('Stack operation failed: ' + type(exc).__name__ + detail + '; inspect local state; nothing was automatically deleted', file=sys.stderr)
        sys.exit(1)
