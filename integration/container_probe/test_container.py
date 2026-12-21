"""Existing browser contract on bounded containers plus actual resource faults."""
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import time
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'src'),str(ROOT/'integration/library_probe')]
import test_library as library
import container_stack as stack
from run_postgres_probe import remove_private_state
from support_workbench.parser_rpc import remote_parse, send, receive, MAX_REQUEST, MAX_RESPONSE
from support_workbench.parsing import ParseRejected
OUT=Path(os.environ['PROBE_OUTPUT'])


class ContainerFlow(library.LibraryFlow):
    port=18189
    @classmethod
    def launch(cls,action):
        result=subprocess.run(['sh','scripts/run_container_stack.sh',action,'--state',str(cls.state),
            '--port',str(cls.port),'--fixture'],cwd=ROOT,capture_output=True,text=True,timeout=90)
        if result.returncode:raise RuntimeError('container_'+action+'_failed: '+result.stderr)
        value=json.loads(result.stdout);value['processes']=value['services']
        return value

    @classmethod
    def clean(cls):
        if not (cls.state/'stack.json').exists():return
        manifest=cls.manifest();cls.launch('stop')
        for role in stack.ROLES:
            info=stack.inspect_service(manifest,role)
            if info:stack.command('docker','rm',info['Id'])
        if stack.network_info(manifest):stack.command('docker','network','rm',manifest['network'])
        stack.owned(manifest,'container');stack.owned(manifest,'volume')
        stack.command('docker','rm',manifest['container']);stack.command('docker','volume','rm',manifest['volume'])
        remove_private_state(cls.state,manifest['container'])
        (OUT/'cleanup.json').write_text(json.dumps({'services_removed':True,'network_removed':True,
            'container_removed':True,'volume_removed':True,'private_state_removed':not cls.state.exists(),
            'first_project_used':False},indent=2))

    def pause(self,role,sig):
        info=stack.inspect_service(self.manifest(),role)
        if not info or not info['State']['Running']:return
        if sig==signal.SIGSTOP and not info['State'].get('Paused'):stack.command('docker','pause',info['Id'])
        elif sig==signal.SIGCONT and info['State'].get('Paused'):stack.command('docker','unpause',info['Id'])

    def test_22_built_image_has_shared_mixed_query_profile(self):
        code=f"""import json
from support_workbench.postgres import PostgresDatabase,PostgresKnowledgeStore
from support_workbench.knowledge import Principal
store=PostgresKnowledgeStore(PostgresDatabase({str(self.state/'postgres.json')!r}))
queries=['TestClient中如何触发lifespan初始化并在测试后清理？','返回对象含password，如何只返回公开字段？']
results=[store.search(Principal('demo-support'),query=q,version='0.123.2',expected_workspace='support-demo') for q in queries]
print(json.dumps(results))
"""
        results=json.loads(self.execute('api',code))
        self.assertEqual(len(results),2)
        for result in results:
            self.assertEqual(result['retriever'],'postgres-simple-fts-mixed-and-stable-id-v2')
            self.assertEqual(result['query_processing']['profile'],'han-ascii-literal-v1')
            self.assertTrue(result['query_processing']['non_ascii_omitted'])
            self.assertTrue(any(h['provenance'].get('origin')=='official_snapshot' for h in result['hits']))
            self.assertTrue(all(h['version']=='0.123.2' for h in result['hits']))
        (OUT/'mixed-query-image.json').write_text(json.dumps({'inside_built_api_container':True,
            'real_model_calls':0,'queries':results},ensure_ascii=False,indent=2)+'\n')

    def workers(self,sig):
        for role in ['worker1','worker2']:self.pause(role,sig)

    def importer(self,sig):self.pause('import_worker',sig)

    def execute(self,role,code,timeout=30):
        return stack.command('docker','exec',stack.service_name(self.manifest(),role),'python','-B','-c',code,timeout=timeout)

    def test_05_start_idempotent_and_missing_fixture_rejected(self):
        before={r:stack.inspect_service(self.manifest(),r)['Id'] for r in stack.ROLES}
        self.launch('start')
        self.assertEqual(before,{r:stack.inspect_service(self.manifest(),r)['Id'] for r in stack.ROLES})
        result=subprocess.run(['sh','scripts/run_container_stack.sh','start','--state',str(self.state),'--port',str(self.port)],cwd=ROOT,capture_output=True,text=True)
        self.assertEqual(result.returncode,2)
        result=subprocess.run(['sh','scripts/run_local_stack.sh','start','--state',str(self.state),'--port',str(self.port),'--fixture'],cwd=ROOT,capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(before,{r:stack.inspect_service(self.manifest(),r)['Id'] for r in stack.ROLES})

    def test_16_limits_mounts_and_business_containers_have_no_daemon(self):
        report={}
        for role in stack.ROLES:
            info=stack.inspect_service(self.manifest(),role);host=info['HostConfig'];mib,cpu,pids=stack.LIMITS[role]
            self.assertEqual(host['Memory'],mib*1024**2);self.assertEqual(host['MemorySwap'],host['Memory'])
            self.assertEqual(host['NanoCpus'],int(cpu*1e9));self.assertEqual(host['PidsLimit'],pids)
            self.assertTrue(host['ReadonlyRootfs']);self.assertIn('ALL',host['CapDrop'])
            self.assertIn('no-new-privileges',host['SecurityOpt'])
            self.assertNotEqual(info['Config']['User'],'0')
            mounts=[m['Destination'] for m in info['Mounts']]
            if role!='broker':self.assertNotIn('/var/run/docker.sock',mounts)
            else:
                self.assertIn('/var/run/docker.sock',mounts)
                self.assertNotIn(str(self.state/'postgres.json'),mounts)
                self.assertNotIn(str(self.state/'objects'),mounts)
            if role not in ['api','broker']:self.assertEqual(host['NetworkMode'],'none')
            record=json.loads(self.execute(role,"import json,pathlib; p=pathlib.Path('/sys/fs/cgroup'); print(json.dumps({k:(p/k).read_text().strip() for k in ['memory.max','memory.swap.max','pids.max','cpu.max']}))"))
            self.assertEqual(record['memory.max'],str(mib*1024**2));self.assertEqual(record['memory.swap.max'],'0')
            report[role]={'limits':record,'mounts':mounts,'network':host['NetworkMode']}
        info=stack.network_info(self.manifest());self.assertFalse(info['Internal'])
        binding=stack.inspect_service(self.manifest(),'api')['HostConfig']['PortBindings']['18189/tcp']
        self.assertEqual(binding,[{'HostIp':'127.0.0.1','HostPort':str(self.port)}])
        inaccessible=json.loads(self.execute('worker1',f"import pathlib,json,socket; s=socket.socket();s.settimeout(1);print(json.dumps({{'docker':pathlib.Path('/var/run/docker.sock').exists(),'first_project':pathlib.Path({str(ROOT.parent/'Multi-Agent-Medical-Assistant')!r}).exists(),'tokens':pathlib.Path({str(self.state/'access.json')!r}).exists(),'egress_errno':s.connect_ex(('198.51.100.1',443))}}))"))
        self.assertEqual({k:inaccessible[k] for k in ['docker','first_project','tokens']},{'docker':False,'first_project':False,'tokens':False})
        self.assertNotEqual(inaccessible['egress_errno'],0)
        (OUT/'isolation.json').write_text(json.dumps({'roles':report,'worker_access':inaccessible},indent=2))

    def test_17_actual_worker_cgroup_memory_processes_and_cpu_enforced(self):
        code="""import subprocess,json,pathlib,time
p=pathlib.Path('/sys/fs/cgroup')
def values(name):return dict(x.split() for x in (p/name).read_text().splitlines())
before=values('memory.events')
child=subprocess.run(['python','-c','x=bytearray(1024*1024*1024);print(len(x))'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
after=values('memory.events')
children=[];blocked=False
try:
 for _ in range(140):
  try:children.append(subprocess.Popen(['/bin/sleep','10']))
  except OSError:blocked=True;break
finally:
 for c in children:c.terminate()
 for c in children:c.wait()
cpu_before=values('cpu.stat')
code='import time; end=time.monotonic()+2; x=0\\nwhile time.monotonic()<end:x+=1'
load=[subprocess.Popen(['python','-c',code]) for _ in range(2)]
for c in load:c.wait()
cpu_after=values('cpu.stat')
print(json.dumps({'child_returncode':child.returncode,'oom_kill_delta':int(after['oom_kill'])-int(before['oom_kill']), 'pids_limit_rejected':blocked,'spawned_sleep_children':len(children),'cpu_throttled_delta':int(cpu_after['nr_throttled'])-int(cpu_before['nr_throttled']),'memory_peak':(p/'memory.peak').read_text().strip()}))
"""
        result=json.loads(self.execute('worker1',code,timeout=40))
        self.assertEqual(result['child_returncode'],-9);self.assertGreaterEqual(result['oom_kill_delta'],1)
        self.assertTrue(result['pids_limit_rejected']);self.assertGreater(result['cpu_throttled_delta'],0)
        self.assertTrue(stack.inspect_service(self.manifest(),'worker1')['State']['Running'])
        (OUT/'resource-faults.json').write_text(json.dumps(result,indent=2))

    def test_18_parser_broker_rejects_extra_commands_and_oversized_frames(self):
        path=self.state/'parser-rpc/service.sock'
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3);client.connect(str(path))
            send(client,{'filename':'x.txt','content':'eA==','command':'run'},MAX_REQUEST)
            self.assertEqual(receive(client,MAX_RESPONSE),{'error':'invalid_request'})
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3);client.connect(str(path));client.sendall(struct.pack('!I',MAX_REQUEST+1))
            self.assertEqual(receive(client,MAX_RESPONSE),{'error':'invalid_request'})
        with self.assertRaisesRegex(ParseRejected,'unsupported_format'):remote_parse(path,b'hello',filename='x.py')
        parsed=remote_parse(path,b'Broker fixture literal text',filename='x.txt')
        self.assertEqual(parsed['body'],'Broker fixture literal text')
        self.assertNotIn('command',parsed)

    def test_19_broker_unavailable_does_not_publish_and_can_retry(self):
        info=stack.inspect_service(self.manifest(),'broker');stack.command('docker','stop','--time','8',info['Id'])
        try:
            self.library();self.upload(source='broker-outage')
            job=self.selected_import();deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                row=self.api('/imports/'+job,user='demo-editor')
                if row['attempts']>=1 and row['attempt_history']:break
                time.sleep(.1)
            self.assertFalse(row['current']);self.assertGreaterEqual(row['attempts'],1)
        finally:stack.command('docker','start',info['Id'])
        self.import_state(job,'succeeded')
        row=self.api('/imports/'+job,user='demo-editor');self.assertLessEqual(row['attempts'],3)

    def test_20_killed_worker_container_preserves_unknown_dispatch(self):
        # Stop PID 1 only to let an operator fault injector claim in this cgroup.
        self.workers(signal.SIGSTOP)
        worker=stack.service_name(self.manifest(),'worker1')
        stack.command('docker','unpause',worker)
        # No task is admitted until the main coordinator is stopped.
        stack.command('docker','kill','--signal','STOP',worker)
        self.assertEqual(self.execute('worker1',"from pathlib import Path; print(Path('/proc/1/stat').read_text().rsplit(')',1)[1].split()[0])"),'T')
        row=self.request();rid=row['id'];self.api('/requests/'+rid+'/tasks',{'revision':1})
        code=f"""import sys,time
sys.path.insert(0,{str(ROOT/'src')!r})
from support_workbench.postgres import PostgresDatabase
from support_workbench.tasks import TaskQueue,QueuedWorkflow
q=TaskQueue(PostgresDatabase({str(self.state/'postgres.json')!r}))
c=q.claim('container-fault-injector')
if c is None:raise RuntimeError('fault_claim_race')
QueuedWorkflow(q.database,c).ledger.reserve(c['run_id'],'support-demo','container-unknown','models')
print('reserved',flush=True)
time.sleep(60)
"""
        child=subprocess.Popen(['docker','exec',worker,'python','-B','-c',code],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:
            import selectors
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout,selectors.EVENT_READ)
                self.assertTrue(selector.select(5),'fault injector did not reserve')
                self.assertEqual(child.stdout.readline().strip(),'reserved')
            stack.command('docker','kill',worker)
            child.wait(timeout=5)
            with self.db.transaction() as db:db.execute('UPDATE task SET lease_until=0 WHERE request_id=?',(rid,))
        finally:
            if child.poll() is None:child.kill();child.wait()
            child.stdout.close()
            info=stack.inspect_service(self.manifest(),'worker1')
            if info['State']['Running']:stack.command('docker','kill','--signal','CONT',worker)
            else:stack.command('docker','start',worker)
            self.workers(signal.SIGCONT)
        result=self.wait_state(rid,'failed')
        self.assertEqual((result['models'],len(result['runs'])),(1,1))
        self.assertEqual(result['tasks'][0]['attempts'],1)
        (OUT/'container-kill.json').write_text(json.dumps({'unknown_dispatch_not_replayed':True,'forced_lease_expiry':True,'fault_injector_in_worker_cgroup':True,'real_model_calls':0}))

    def test_21_stopped_container_state_backup_and_explicit_host_restore(self):
        import shutil
        import local_backup
        bundle=ROOT/'runtime'/('container-backup-'+self.manifest()['id'])
        target=ROOT/'runtime'/('container-restored-'+self.manifest()['id'])
        try:
            with self.assertRaisesRegex(ValueError,'stop_stack_before_backup'):local_backup.backup(self.state,bundle)
            self.launch('stop')
            result=local_backup.backup(self.state,bundle);self.assertTrue(result['source_stopped'])
            local_backup.verify_backup(bundle)
            restored=local_backup.restore(bundle,target,18190)
            self.assertEqual(restored['backend'],'host');self.assertFalse(restored['workers_started'])
            manifest=json.loads((target/'stack.json').read_text())
            self.assertFalse(stack.owned(manifest,'container')['State']['Running'])
            (OUT/'container-backup.json').write_text(json.dumps({'offline_container_backup_verified':True,
                'restore_backend':'host','restore_requires_explicit_start':True,'real_model_calls':0}))
        finally:
            if (target/'stack.json').exists():
                from local_stack import stop
                manifest=json.loads((target/'stack.json').read_text());stop(target,manifest)
                stack.owned(manifest,'container');stack.owned(manifest,'volume')
                stack.command('docker','rm',manifest['container']);stack.command('docker','volume','rm',manifest['volume'])
                remove_private_state(target,manifest['container'])
            if bundle.exists():shutil.rmtree(bundle)
            self.launch('start')
