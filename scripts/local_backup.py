"""Offline, private, same-version backup and restore for the local fixture stack.

Only trusted operator-created backups are accepted: pg_restore consumes SQL.
Never starts API/Workers, overwrites a state directory or exports credentials.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
from uuid import uuid4

from local_stack import (ROOT, IMAGE, alive, owned, initialize, save,
                         command, ready)
from support_workbench.postgres import PostgresDatabase, IDENTITY_GATE
from support_workbench.imports import Imports
from support_workbench.objects import LocalObjects, KEY

MAX_DUMP = 128 * 1024**2
MAX_OBJECTS = 128 * 1024**2
MAX_FILES = 10000


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''): h.update(block)
    return h.hexdigest()


def private_file(path, maximum):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or not 0 < info.st_size <= maximum:
        raise ValueError('invalid_private_backup_file')
    return info.st_size


def private_dir(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('invalid_private_directory')


def location(value):
    path = Path(value).absolute()
    if path.is_symlink() or path.parent.resolve() != (ROOT / 'runtime').resolve():
        raise ValueError('dedicated_runtime_child_required')
    return path.resolve()


@contextmanager
def state_lock(state):
    path = ROOT / 'runtime' / ('.stack-' + hashlib.sha256(str(state).encode()).hexdigest()[:16] + '.lock')
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'w') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def write_file(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
        stream.write(content); stream.flush(); os.fsync(stream.fileno())


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def migrations():
    return {p.name:digest(p) for p in sorted((ROOT / 'src/support_workbench/migrations').glob('*.sql'))}


def refs(connection, schema):
    from psycopg import sql
    rows = connection.execute(sql.SQL('SELECT workspace,object_key,raw_sha256,size FROM {}.import_job WHERE released=0').format(sql.Identifier(schema))).fetchall()
    result = {}
    for workspace, key, sha, size in rows:
        if key != LocalObjects.key(workspace, sha) or not 0 < size <= 256000:
            raise ValueError('invalid_object_reference')
        entry = {'sha256':sha, 'size':size}
        if key in result and result[key] != entry: raise ValueError('object_reference_conflict')
        result[key] = entry
    if len(result) > MAX_FILES or sum(r['size'] for r in result.values()) > MAX_OBJECTS:
        raise ValueError('backup_object_limit')
    return result


def database_command(container, action, *, stdout=None, stdin=None):
    # Password expands only inside the owned container; never enters argv/logs.
    commands = {
        'dump': 'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_dump -h /var/run/postgresql -U "$POSTGRES_USER" -d support_workbench --format=custom --schema=support_local --no-owner --no-acl',
        'restore': 'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_restore -h /var/run/postgresql -U "$POSTGRES_USER" -d support_workbench --role=support_app --single-transaction --exit-on-error --clean --if-exists --no-owner --no-acl',
    }
    def file_limit():
        import resource
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_DUMP, MAX_DUMP))
    result = subprocess.run(['docker','exec', *(['-i'] if stdin else []), container, 'sh','-c',commands[action]],
        stdin=stdin or subprocess.DEVNULL, stdout=stdout or subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=120, preexec_fn=file_limit)
    if result.returncode: raise RuntimeError('database_' + action + '_failed')


def backup(source, destination):
    source, destination = location(source), location(destination)
    if destination.exists(): raise ValueError('new_backup_directory_required')
    started = time.monotonic()
    with state_lock(source), state_lock(destination):
        private_dir(source); private_file(source / 'stack.json', 65536)
        manifest = json.loads((source / 'stack.json').read_text())
        if manifest.get('format') != 1 or not manifest.get('initialized') or not manifest.get('imports'):
            raise ValueError('initialized_import_stack_required')
        if manifest.get('backend') == 'containers':
            from container_stack import services_stopped
            if not services_stopped(manifest): raise ValueError('stop_stack_before_backup')
        if any(alive(p) for p in manifest['processes'].values()):
            raise ValueError('stop_stack_before_backup')
        owned(manifest, 'volume')
        info = owned(manifest, 'container')
        if info['State']['Running']: raise ValueError('stop_database_before_backup')
        temporary = destination.with_name(destination.name + '.partial-' + uuid4().hex[:8])
        temporary.mkdir(mode=0o700); (temporary / 'objects').mkdir(mode=0o700)
        try:
            command('docker','start',manifest['container']); ready(manifest['container'])
            database = PostgresDatabase(source / 'postgres.json')
            if database.schema != 'support_local' or database._config['dbname'] != 'support_workbench':
                raise ValueError('local_stack_database_required')
            objects = LocalObjects(source / 'objects'); Imports(database, objects)
            import psycopg
            # Ordinary application writes/GC take the shared gate, and therefore
            # cannot race DB dump and object copy. No parser/model is invoked.
            with psycopg.connect(**database._config, connect_timeout=3,
                    options='-c statement_timeout=120000 -c lock_timeout=2000 -c idle_in_transaction_session_timeout=180000') as db:
                db.execute('SELECT pg_advisory_xact_lock(%s,%s)', IDENTITY_GATE)
                history = db.execute('SELECT version,sha256 FROM support_local.schema_migration ORDER BY version').fetchall()
                if history != list(enumerate(migrations().values(), 1)):
                    raise ValueError('source_migration_mismatch')
                references = refs(db, database.schema)
                with os.fdopen(os.open(temporary / 'database.dump', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
                    database_command(manifest['container'], 'dump', stdout=stream)
                    stream.flush(); os.fsync(stream.fileno())
                for key, entry in references.items():
                    data = objects.read(key)
                    if len(data) != entry['size']: raise ValueError('object_size_mismatch')
                    write_file(temporary / 'objects' / key, data)
            size = private_file(temporary / 'database.dump', MAX_DUMP)
            record = {'format':1,'kind':'support-local-offline','image':IMAGE,'migrations':migrations(),
                'database':{'size':size,'sha256':digest(temporary / 'database.dump')},'objects':references,
                'credentials_included':False,'real_model_calls':0}
            write_file(temporary / 'backup.json', json.dumps(record,sort_keys=True).encode())
            sync_dir(temporary / 'objects'); sync_dir(temporary)
            # Publish only after returning source DB to its original stopped state.
            command('docker','stop','--time','10',manifest['container'])
            temporary.rename(destination); sync_dir(destination.parent)
            return {'backup':str(destination),'objects':len(references),'database_bytes':size,
                    'elapsed_seconds':round(time.monotonic()-started,3),'source_stopped':True}
        finally:
            if owned(manifest,'container')['State']['Running']:
                command('docker','stop','--time','10',manifest['container'])
            # Incomplete .partial directories are deliberately retained for inspection.


def verify_backup(path):
    path = location(path); private_dir(path)
    private_file(path / 'backup.json', 4 * 1024**2)
    data = json.loads((path / 'backup.json').read_text())
    if (data.get('format') != 1 or data.get('kind') != 'support-local-offline' or
            data.get('image') != IMAGE or data.get('migrations') != migrations() or data.get('credentials_included') is not False):
        raise ValueError('backup_compatibility_mismatch')
    entry = data['database']
    if private_file(path / 'database.dump', MAX_DUMP) != entry['size'] or digest(path / 'database.dump') != entry['sha256']:
        raise ValueError('backup_database_integrity_failure')
    private_dir(path / 'objects'); records = data['objects']
    if not isinstance(records,dict) or len(records)>MAX_FILES: raise ValueError('backup_object_limit')
    if set(p.name for p in (path / 'objects').iterdir()) != set(records): raise ValueError('backup_object_set_mismatch')
    total = 0
    for key, entry in records.items():
        if not KEY.fullmatch(key) or key[-64:] != entry['sha256']: raise ValueError('invalid_backup_object_key')
        size = private_file(path / 'objects' / key, 256000); total += size
        if size != entry['size'] or digest(path / 'objects' / key) != entry['sha256']:
            raise ValueError('backup_object_integrity_failure')
    if total > MAX_OBJECTS: raise ValueError('backup_object_limit')
    return data


def restore(backup_path, destination, port):
    backup_path, destination = location(backup_path), location(destination)
    if destination.exists(): raise ValueError('new_restore_directory_required')
    if port in {7896,7934,3037,3038,18180} or not 1024<=port<=65535: raise ValueError('independent_port_required')
    record = verify_backup(backup_path)  # reject damaged input before creating resources
    import socket
    with socket.socket() as check: check.bind(('127.0.0.1',port))
    available = int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))
    if available < 4 * 1024**2: raise RuntimeError('insufficient_memory_headroom')
    started = time.monotonic()
    with state_lock(destination):
        if destination.exists(): raise ValueError('new_restore_directory_required')
        try:
            manifest = initialize(destination, port, restoring=True)
            with (backup_path / 'database.dump').open('rb') as stream:
                database_command(manifest['container'],'restore',stdin=stream)
            database = PostgresDatabase(destination / 'postgres.json'); database.migrate()
            objects = LocalObjects(destination / 'objects'); Imports(database,objects)
            import psycopg
            with psycopg.connect(**database._config,connect_timeout=3) as db:
                actual = refs(db, database.schema)
            if actual != record['objects']: raise ValueError('restored_object_reference_mismatch')
            for key in actual:
                write_file(objects.root / key, (backup_path / 'objects' / key).read_bytes())
                objects.read(key)
            sync_dir(objects.root)
            # No task lease, budget, dispatch, confirmation or visibility is reset.
            # On explicit start existing recovery rules decide whether work is safe.
            manifest['restored_from_sha256'] = digest(backup_path / 'backup.json')
            command('docker','stop','--time','10',manifest['container'])
            manifest['initialized'] = True; save(destination,manifest)
            return {'state':str(destination),'port':port,'objects':len(actual),'database_stopped':True,
                    'workers_started':False,'backend':'host','new_credentials_file':str(destination / 'access.json'),
                    'elapsed_seconds':round(time.monotonic()-started,3)}
        finally:
            if (destination / 'stack.json').exists():
                partial = json.loads((destination / 'stack.json').read_text())
                if owned(partial,'container')['State']['Running']:
                    command('docker','stop','--time','10',partial['container'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action',required=True)
    b=sub.add_parser('backup'); b.add_argument('--state',required=True); b.add_argument('--output',required=True)
    r=sub.add_parser('restore'); r.add_argument('--backup',required=True); r.add_argument('--state',required=True); r.add_argument('--port',type=int,required=True)
    v=sub.add_parser('verify'); v.add_argument('--backup',required=True)
    args=parser.parse_args()
    if args.action=='backup': result=backup(args.state,args.output)
    elif args.action=='restore': result=restore(args.backup,args.state,args.port)
    else: data=verify_backup(args.backup); result={'verified':True,'objects':len(data['objects'])}
    print(json.dumps(result))


if __name__=='__main__':
    try: main()
    except Exception as exc:
        safe = {'stop_stack_before_backup', 'stop_database_before_backup', 'new_backup_directory_required',
                'new_restore_directory_required', 'dedicated_runtime_child_required', 'independent_port_required',
                'initialized_import_stack_required', 'backup_compatibility_mismatch', 'backup_database_integrity_failure',
                'backup_object_integrity_failure', 'backup_object_set_mismatch', 'invalid_private_backup_file',
                'invalid_private_directory', 'insufficient_memory_headroom', 'source_migration_mismatch',
                'database_dump_failed', 'database_restore_failed', 'restored_object_reference_mismatch'}
        reason = str(exc) if str(exc) in safe else type(exc).__name__
        print('Backup operation failed: '+reason+'; any partial state is retained; no automatic overwrite',file=sys.stderr)
        sys.exit(1)
