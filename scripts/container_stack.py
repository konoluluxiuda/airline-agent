"""Optional fixture-only container stack; never modifies legacy deployments."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from local_stack import ROOT, initialize, save, owned, command, ready
from local_backup import location, state_lock
from support_workbench.postgres import PostgresDatabase
from support_workbench.imports import Imports
from support_workbench.objects import LocalObjects
from support_workbench.parsing import STATE as PARSER_STATE

LABEL='support-workbench.services'
ROLES=('broker','api','worker1','worker2','import_worker')
LIMITS={'api':(384,.5,64),'worker1':(768,1,96),'worker2':(768,1,96),
        'import_worker':(192,.25,32),'broker':(192,.25,32)}


def image_record(record=None):
    record=record or json.loads((ROOT/'runtime/container-image.json').read_text())
    info=json.loads(command('docker','image','inspect',record['image']))[0]
    if info['Config'].get('Labels',{}).get('support-workbench.runtime-image')!='fixture-v1' or record['root']!=str(ROOT):
        raise ValueError('runtime_image_identity_mismatch')
    # Refuse launching stale executable snapshots after local edits.
    for name,sha in record['source_hashes'].items():
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=sha:
            raise ValueError('runtime_image_source_changed_rebuild_required')
    return record


def service_name(manifest,role): return 'support-service-'+manifest['id']+'-'+role


def inspect_service(manifest,role):
    name=service_name(manifest,role)
    result=subprocess.run(['docker','inspect',name],capture_output=True,text=True)
    if result.returncode:return None
    info=json.loads(result.stdout)[0]
    if (info['Config'].get('Labels',{}).get(LABEL)!=manifest['id'] or info['Image']!=manifest['runtime_image']):
        raise ValueError('service_ownership_mismatch')
    return info


def network_info(manifest):
    result=subprocess.run(['docker','network','inspect',manifest['network']],capture_output=True,text=True)
    if result.returncode:return None
    info=json.loads(result.stdout)[0]
    if info.get('Labels',{}).get(LABEL)!=manifest['id'] or info['Internal']:
        raise ValueError('network_ownership_mismatch')
    return info


def services_stopped(manifest):
    return all(not (info:=inspect_service(manifest,role)) or not info['State']['Running'] for role in ROLES)


def create_arguments(state,manifest,role):
    mib,cpu,pids=LIMITS[role]; args=['docker','create','--pull=never','--name',service_name(manifest,role),
        '--label',LABEL+'='+manifest['id'],'--label','support-workbench.role='+role,
        '--user',f'{os.getuid()}:{os.getgid()}','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges',
        '--memory',f'{mib}m','--memory-swap',f'{mib}m','--cpus',str(cpu),'--pids-limit',str(pids),
        '--shm-size=1m','--ipc=none','--ulimit','core=0:0','--ulimit','nofile=256:256',
        '--log-driver=json-file','--log-opt','max-size=2m','--log-opt','max-file=2',
        '--tmpfs',f'/tmp:rw,noexec,nosuid,nodev,size=16m,uid={os.getuid()},gid={os.getgid()},mode=700']
    def mount(source,destination=None,readonly=True):
        args.extend(['--mount',f'type=bind,src={source},dst={destination or source}'+(',readonly' if readonly else '')])
    args += ['--network',manifest['network'] if role=='api' else 'none']
    if role=='api':args+=['--publish',f'127.0.0.1:{manifest["port"]}:18189']
    if role!='broker':
        mount(state/'postgres.json');mount(state/'socket')
    if role=='api':
        mount(state/'access.json');mount(state/'objects',readonly=False)
    if role=='import_worker':
        mount(state/'objects');mount(state/'parser-rpc')
    if role=='broker':
        mount(state/'parser-rpc',readonly=False)
        mount(PARSER_STATE,readonly=False)
        # Docker daemon sees host paths, so mount exactly the three parser files
        # it will bind into children. No whole project or database mount.
        for name in ['parser_payload.py','parser_supervisor.py']:
            mount(ROOT/'src/support_workbench'/name)
        mount(Path('/usr/bin/docker').resolve(),'/usr/bin/docker')
        mount(Path('/var/run/docker.sock'),readonly=False)
        args+=['--group-add',str(Path('/var/run/docker.sock').stat().st_gid)]
    args += [manifest['runtime_image']]
    config=str(state/'postgres.json')
    if role=='api':args+=['scripts/queued_web.py','--postgres-config',config,'--port','18189','--fixture','--imports','--container-listen']
    elif role.startswith('worker'):args+=['scripts/local_worker.py','--postgres-config',config,'--fixture']
    elif role=='import_worker':args+=['scripts/local_imports.py','worker','--postgres-config',config,'--objects',str(state/'objects'),'--parser-socket',str(state/'parser-rpc/service.sock')]
    else:args+=['scripts/parser_broker.py','--socket',str(state/'parser-rpc/service.sock')]
    return args


def stop(state,manifest):
    if manifest.get('backend')!='containers': raise ValueError('container_stack_required')
    # Stop producers, then parser coordinator; Docker terminates whole cgroups.
    for role in ('api','worker1','worker2','import_worker','broker'):
        info=inspect_service(manifest,role)
        if info and info['State']['Running']:
            command('docker','stop','--time','8',info['Id'],timeout=15)
    owned(manifest,'volume')
    if owned(manifest,'container')['State']['Running']:
        command('docker','stop','--time','10',manifest['container'])
    save(state,manifest)


def start(state,manifest):
    if manifest.get('backend')!='containers' or not manifest['initialized']:raise ValueError('initialized_container_stack_required')
    record=image_record(manifest.get('runtime_build'))
    if record['image']!=manifest['runtime_image']:raise ValueError('pinned_stack_image_mismatch')
    owned(manifest,'volume');pg=owned(manifest,'container')
    states=[inspect_service(manifest,r) for r in ROLES]
    running=[bool(i and i['State']['Running']) for i in states]
    if all(running) and pg['State']['Running']:return
    if any(running):raise ValueError('partial_stack_stop_before_restart')
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);sock.bind(('127.0.0.1',manifest['port']))
    try:
        if not pg['State']['Running']:command('docker','start',manifest['container'])
        ready(manifest['container'])
        database=PostgresDatabase(state/'postgres.json');database.migrate()
        Imports(database,LocalObjects(state/'objects'))
        (state/'parser-rpc').mkdir(mode=0o700,exist_ok=True)
        PARSER_STATE.mkdir(mode=0o700,exist_ok=True)
        if network_info(manifest) is None:
            command('docker','network','create','--label',LABEL+'='+manifest['id'],manifest['network'])
        for role in ROLES:
            if inspect_service(manifest,role) is None:command(*create_arguments(state,manifest,role))
            command('docker','start',service_name(manifest,role))
        import httpx
        token=json.loads((state/'access.json').read_text())['demo-support']
        deadline=time.monotonic()+30
        with httpx.Client(trust_env=False,timeout=1) as client:
            while True:
                if not all((i:=inspect_service(manifest,r)) and i['State']['Running'] for r in ROLES):raise RuntimeError('service_exited_inspect_private_logs')
                try:
                    response=client.get(f'http://127.0.0.1:{manifest["port"]}/session',headers={'Authorization':'Bearer '+token})
                    if response.status_code==200 and (state/'parser-rpc/service.sock').is_socket():return
                except httpx.TransportError:pass
                if time.monotonic()>deadline:raise TimeoutError('container_readiness_timeout')
                time.sleep(.2)
    except BaseException:
        stop(state,manifest);raise


def initialize_container(state,port):
    record=image_record()
    manifest=initialize(state,port,restoring=True)
    manifest.update(backend='containers',runtime_image=record['image'],runtime_build=record,network='support-network-'+manifest['id'],initialized=True)
    save(state,manifest)
    return manifest


def status(state,manifest):
    return {'url':f'http://127.0.0.1:{manifest["port"]}','backend':'containers','mode':'fixture',
        'database_running':owned(manifest,'container')['State']['Running'],
        'services':{r:bool((i:=inspect_service(manifest,r)) and i['State']['Running']) for r in ROLES},
        'limits_mib_cpu_pids':LIMITS,'state_retained':str(state),'credentials_file':str(state/'access.json')}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['start','stop','status'])
    parser.add_argument('--state',type=Path,required=True);parser.add_argument('--port',type=int,required=True)
    parser.add_argument('--fixture',action='store_true')
    args=parser.parse_args();state=location(args.state)
    if args.port in {7896,7934,3037,3038,18180} or not 1024<=args.port<=65535:parser.error('independent_port_required')
    if args.action=='start' and not args.fixture:parser.error('explicit_fixture_required')
    with state_lock(state):
        if args.action=='start':
            available=int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:')))
            if available<4*1024**2:raise ValueError('insufficient_memory_headroom')
            if not state.exists():
                with socket.socket() as sock:sock.bind(('127.0.0.1',args.port))
                try:initialize_container(state,args.port)
                except BaseException:
                    if (state/'stack.json').exists():
                        partial=json.loads((state/'stack.json').read_text())
                        try:
                            from local_stack import stop as stop_host
                            (stop if partial.get('backend')=='containers' else stop_host)(state,partial)
                        except Exception:pass
                    raise
        if state.stat().st_mode & 0o077:raise ValueError('private_state_required')
        manifest=json.loads((state/'stack.json').read_text())
        if manifest.get('backend')!='containers' or manifest['port']!=args.port:raise ValueError('container_state_or_port_mismatch')
        if args.action=='start':start(state,manifest)
        elif args.action=='stop':stop(state,manifest)
        print(json.dumps(status(state,manifest)))

if __name__=='__main__':
    try:main()
    except Exception as error:
        print('Container stack operation failed: '+type(error).__name__+'; inspect private state; no automatic overwrite',file=sys.stderr)
        sys.exit(1)
