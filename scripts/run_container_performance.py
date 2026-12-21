"""Protocol: docs/CONTAINER_PERFORMANCE_PLAN.md; all models are fixtures."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

from container_stack import (ROOT, ROLES, LIMITS, initialize_container, create_arguments,
                             service_name, inspect_service, network_info, start, stop)
from local_stack import save, owned
from run_postgres_probe import command, remove_private_state
from run_performance_probe import quantiles, memory, rss
from support_workbench.postgres import PostgresDatabase
from support_workbench.tasks import TaskQueue
from support_workbench.knowledge import Principal
from support_workbench.parsing import LABEL as PARSER_LABEL
import httpx

PORT=18191
FILES=['docs/CONTAINER_PERFORMANCE_PLAN.md','scripts/run_container_performance.py',
       'integration/performance_probe/worker.py','scripts/summarize_container_performance.py','scripts/container_stack.py','src/support_workbench/worker.py',
       'src/support_workbench/tasks.py','src/support_workbench/baseline.py']


def write(path,value):path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
def hashes():return {p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in FILES}


SAMPLER="""import json,pathlib,time
p=pathlib.Path('/sys/fs/cgroup')
def pairs(name):return {k:int(v) for k,v in [x.split() for x in (p/name).read_text().splitlines()]}
while True:
 print(json.dumps({'wall':time.time(),'current':int((p/'memory.current').read_text()),'peak':int((p/'memory.peak').read_text()),'events':pairs('memory.events'),'pids_events':pairs('pids.events'),'cpu':pairs('cpu.stat'),'pids':int((p/'pids.current').read_text()),'memory_max':(p/'memory.max').read_text().strip(),'pids_max':(p/'pids.max').read_text().strip()}),flush=True)
 time.sleep(.2)
"""


class Monitor:
    def __init__(self,manifest,output):
        self.output=output;self.latest={};self.readers=[];self.threads=[];self.rows=[];self.events=[]
        self.phase='warmup';self.error=None;self.done=threading.Event()
        for role in (*ROLES,'postgres'):
            name=manifest['container'] if role=='postgres' else service_name(manifest,role)
            argv=['docker','exec',name]
            if role=='postgres':argv+=['sh','-c','while :; do cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak; sleep 0.2; done']
            else:argv+=['python','-B','-c',SAMPLER]
            child=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
            self.readers.append(child)
            thread=threading.Thread(target=self.read,args=(role,child),daemon=True);thread.start();self.threads.append(thread)
        self.event_child=subprocess.Popen(['docker','events','--since',str(int(time.time())),'--filter','type=container',
            '--filter','label='+PARSER_LABEL,'--filter','event=start','--filter','event=die','--format','{{json .}}'],
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        self.readers.append(self.event_child)
        thread=threading.Thread(target=self.read_events,daemon=True);thread.start();self.threads.append(thread)
        deadline=time.monotonic()+10
        while len(self.latest)!=6:
            if time.monotonic()>deadline or any(c.poll() is not None for c in self.readers):
                self.close();raise RuntimeError('resource_sampler_unavailable')
            time.sleep(.05)
        self.thread=threading.Thread(target=self.loop,daemon=True);self.thread.start()

    def read(self,role,child):
        try:
            while True:
                line=child.stdout.readline()
                if not line:return
                if role=='postgres':
                    second=child.stdout.readline()
                    if not second:return
                    value={'current':int(line),'peak':int(second)}
                else:value=json.loads(line)
                self.latest[role]=(time.monotonic(),value)
        except Exception:self.error='sampler_decode_failure'

    def read_events(self):
        try:
            with (self.output/'parser-events.jsonl').open('x') as stream:
                for line in self.event_child.stdout:
                    event=json.loads(line);wall=event['timeNano']/1e9
                    value={'action':event.get('Action',event.get('status')),'container_id':event['Actor']['ID'],
                           'wall':wall,'received_wall':time.time(),'lag_s':time.time()-wall}
                    self.events.append(value);stream.write(json.dumps(value)+'\n');stream.flush()
        except Exception:self.error='parser_event_reader_failure'

    def loop(self):
        try:
            with (self.output/'memory.jsonl').open('x') as stream:
                while not self.done.is_set():
                    row={'monotonic':time.monotonic(),'phase':self.phase,**memory(),'generator_rss_bytes':rss(os.getpid()),'roles':{}}
                    for role,(timestamp,value) in list(self.latest.items()):
                        age=time.monotonic()-timestamp
                        if age>2:raise RuntimeError('sampler_stalled')
                        if role!='postgres':
                            limit=LIMITS[role]
                            if value['memory_max']!=str(limit[0]*1024**2) or value['pids_max']!=str(limit[2]):raise RuntimeError('resource_limit_mismatch')
                            if value['events'].get('oom_kill',0) or value['events'].get('oom',0):raise RuntimeError('unexpected_oom')
                            if value['pids_events'].get('max',0):raise RuntimeError('unexpected_pid_rejection')
                        row['roles'][role]={**value,'age_s':age}
                    self.rows.append(row);stream.write(json.dumps(row)+'\n');stream.flush()
                    if row['MemAvailable_kib']<3*1024**2:raise RuntimeError('host_memory_floor')
                    self.done.wait(.2)
        except Exception as error:self.error=str(error)

    def check(self):
        if self.error:raise RuntimeError(self.error)
    def close(self):
        self.done.set()
        if hasattr(self,'thread'):self.thread.join(3)
        for child in self.readers:
            if child.poll() is None:child.terminate()
        for child in self.readers:
            try:child.wait(3)
            except subprocess.TimeoutExpired:child.kill();child.wait()
        for thread in self.threads:thread.join(1)
        for child in self.readers:child.stdout.close()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('output',type=Path);parser.add_argument('--smoke',action='store_true');args=parser.parse_args()
    output=args.output.resolve()
    if output.parent!=ROOT/'evidence':raise ValueError('new_project_evidence_child_required')
    output.mkdir(exist_ok=False)
    before=hashes();write(output/'implementation-before.json',before)
    report={'passed':False,'smoke':args.smoke,'real_model_calls':0,'model_delay_ms':100,'input_bytes':10240,
            'protocol':'docs/CONTAINER_PERFORMANCE_PLAN.md','port':PORT,'host_before':memory(),'scenarios':[],'failures':[]}
    first_before=subprocess.check_output(['git','-C',str(ROOT.parent/'Multi-Agent-Medical-Assistant'),'status','--short'],text=True)
    listeners_before=command('ss','-ltnp','( sport = :18182 or sport = :18186 )')
    state=ROOT/'runtime'/('container-perf-'+uuid4().hex[:10]);manifest=None;monitor=None;records=[];tokens={};measured=[];all_imports=[]
    def client(user='demo-support'):return httpx.Client(base_url=f'http://127.0.0.1:{PORT}',trust_env=False,timeout=8,headers={'Authorization':'Bearer '+tokens[user]})
    def required(http,method,path,body=None):
        response=http.request(method,path,**({'json':body} if body is not None else {}))
        if response.status_code not in (200,202):raise RuntimeError('http_'+str(response.status_code))
        return response.json()
    def timed(http,method,path,phase,kind,body=None):
        wall=time.time();began=time.monotonic()
        try:
            response=http.request(method,path,**({'json':body} if body is not None else {}))
            status=response.status_code
        except Exception as error:
            records.append({'phase':phase,'kind':kind,'method':method,'status':0,'seconds':time.monotonic()-began,
                            'wall_started':wall,'wall_ended':time.time(),'error':type(error).__name__});raise
        records.append({'phase':phase,'kind':kind,'method':method,'status':status,'seconds':time.monotonic()-began,
                        'wall_started':wall,'wall_ended':time.time()})
        if status not in (200,202):raise RuntimeError(kind+'_http_'+str(status))
        return response.json()
    def prepare(http):
        supplement='FastAPI 0.123.2; TestClient without with context manager.';prefix='TestClient lifespan reproduction. '
        text=prefix+'x'*(10240-len(prefix.encode())-len(supplement.encode()))
        assert len((text+supplement).encode())==10240
        row=required(http,'POST','/requests',{'text':text,'version':'0.123.2'})
        required(http,'POST','/requests/'+row['id']+'/supplements',{'revision':1,'text':supplement})
        return row['id']
    def burst(rids,phase,import_count,eid):
        wall_started=time.time()
        barrier=threading.Barrier(len(rids)+bool(import_count));done=threading.Event();imports=[];errors=[]
        def work(rid):
            with client() as http:
                barrier.wait(timeout=10);began=time.monotonic()
                task=timed(http,'POST','/requests/'+rid+'/tasks',phase,'enqueue',{'revision':2})
                while time.monotonic()-began<120:
                    monitor.check();row=timed(http,'GET','/requests/'+rid,phase,'status')
                    if row['state'] not in ('open','queued','running'):
                        return {'request_id':rid,'task_id':task['id'],'state':row['state'],'models':row['models'],
                                'tools':row['tools'],'began':began,'ended':time.monotonic()}
                    time.sleep(.25)
                raise TimeoutError('request_deadline')
        def producer():
            try:
                with client('demo-editor') as http, client() as reader:
                    barrier.wait(timeout=10)
                    for number in range(import_count):
                        monitor.check()
                        marker=(phase+'-'+str(number)+'-'+uuid4().hex).encode()
                        pattern=b'Import fixture harmless support data.\n'
                        raw=(marker+b'\n'+pattern*((252000//len(pattern))+1))[:252000]
                        source='perf-'+uuid4().hex
                        started=time.monotonic()
                        job=timed(http,'POST','/imports',phase,'upload',{'filename':'load.md','source_key':source,
                            'version':'perf-import-1','title':'Synthetic import fixture','idempotency_key':source,
                            'content_base64':base64.b64encode(raw).decode()})
                        imports.append({'id':job['id'],'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw),'began':started})
                    while not done.is_set():
                        if imports:
                            timed(reader,'GET','/requests/'+rids[0]+'/evidence/'+eid,phase,'evidence')
                            timed(http,'GET','/imports/'+imports[-1]['id'],phase,'import_status')
                        done.wait(.1)
            except Exception as error:errors.append(type(error).__name__+':'+str(error))
        def observe_imports():
            with client('demo-editor') as http:
                deadline=time.monotonic()+120
                while time.monotonic()<deadline:
                    monitor.check()
                    for row in imports:
                        if 'ended' in row:continue
                        job=timed(http,'GET','/imports/'+row['id'],phase,'import_status')
                        if job['state'] in ('failed','cancelled'):raise RuntimeError('import_terminal_failure')
                        if job['state']=='succeeded':row.update(ended=time.monotonic(),attempts=job['attempts'])
                    if len(imports)==import_count and all('ended' in row for row in imports):return
                    time.sleep(.1)
                raise TimeoutError('imports_deadline')
        thread=threading.Thread(target=producer,daemon=True) if import_count else None
        if thread:thread.start()
        try:
            with ThreadPoolExecutor(max_workers=len(rids)) as pool:results=list(pool.map(work,rids))
            if import_count:
                deadline=time.monotonic()+10
                while len(imports)<import_count and not errors:
                    if time.monotonic()>deadline:raise TimeoutError('upload_producer_deadline')
                    time.sleep(.05)
                if errors:raise RuntimeError('producer_'+errors[0])
                observe_imports()
            if any(r['state']!='draft' for r in results):raise RuntimeError('request_terminal_failure')
            return {'results':results,'imports':imports,'duration_s':max(r['ended'] for r in results)-min(r['began'] for r in results),
                    'wall_started':wall_started,'wall_ended':time.time(),'all_work_duration_s':max([r['ended'] for r in results]+[r['ended'] for r in imports])-min(r['began'] for r in results)}
        finally:
            done.set()
            if thread:thread.join(10)
    try:
        if memory()['MemAvailable_kib']<4*1024**2:raise RuntimeError('insufficient_memory_headroom')
        with socket.socket() as s:s.bind(('127.0.0.1',PORT))
        if command('docker','ps','-aq','--filter','label='+PARSER_LABEL):raise RuntimeError('existing_parser_not_idle')
        manifest=initialize_container(state,PORT);report['image']=manifest['runtime_image']
        db=PostgresDatabase(state/'postgres.json');workflow=TaskQueue(db).workflow
        workflow.knowledge.provision('other-reviewer','other-workspace');workflow.provision_role(Principal('other-reviewer'),'reviewer')
        tokens=json.loads((state/'access.json').read_text());tokens['other-reviewer']=secrets.token_urlsafe(32)
        (state/'access.json').write_text(json.dumps(tokens));(state/'access.json').chmod(0o600)
        for role in ('worker1','worker2'):
            argv=create_arguments(state,manifest,role);index=argv.index(manifest['runtime_image'])
            path=ROOT/'integration/performance_probe/worker.py'
            argv[index:index]=['--mount',f'type=bind,src={path},dst={path},readonly']
            index=argv.index(manifest['runtime_image'])
            argv[index+1:]=['integration/performance_probe/worker.py',str(state/'postgres.json'),'--fixture-100ms']
            command(*argv)
        start(state,manifest)
        monitor=Monitor(manifest,output)
        with client() as http:
            hits=workflow.knowledge.search(Principal('demo-support'),query='TestClient lifespan',version='0.123.2')['hits'];eid=hits[0]['evidence_id']
            write(output/'warmup.json',burst([prepare(http)],'warmup',0,eid))
            phases=[('1',1,0),('mixed-3',3,2)] if args.smoke else [('1',1,0),('5',5,0),('20',20,0),('mixed-20',20,10)]
            for phase,n,import_count in phases:
                scenario={'phase':phase,'concurrency':n,'imports_per_round':import_count,'rounds':[]};report['scenarios'].append(scenario)
                for number in range(1,2 if args.smoke else 4):
                    monitor.check();monitor.phase='setup';rids=[prepare(http) for _ in range(n)]
                    monitor.phase=phase;row=burst(rids,phase,import_count,eid);row['round']=number
                    scenario['rounds'].append(row);measured.extend(row['results']);all_imports.extend(row['imports'])
                    write(output/f'burst-{phase}-{number}.json',row)
                    print(f'{phase} round {number}: {len(row["results"])} drafts, {len(row["imports"])} imports, {row["duration_s"]:.3f}s',flush=True)
                monitor.phase='verification';write(output/'result-partial.json',report)
        with db.transaction() as connection:
            for row in measured:
                task=connection.execute('SELECT * FROM task WHERE id=?',(row['task_id'],)).fetchone()
                attempts=connection.execute('SELECT * FROM task_attempt WHERE task_id=?',(task['id'],)).fetchall()
                assert task['state']=='succeeded' and len(attempts)==1
                attempt=attempts[0];row['queue_s']=attempt['started']-task['created'];row['execution_s']=attempt['finished']-attempt['started']
                for table in ('task','run','draft'):assert connection.execute(f'SELECT count(*) FROM {table} WHERE request_id=?',(row['request_id'],)).fetchone()[0]==1
                dispatch=connection.execute('SELECT kind,status FROM dispatch WHERE run_id=?',(attempt['run_id'],)).fetchall()
                assert len(dispatch)==5 and all(d['status']=='completed' for d in dispatch)
                assert sum(d['kind']=='models' for d in dispatch)==3 and (row['models'],row['tools'])==(3,2)
                body=json.loads(connection.execute('SELECT body FROM draft WHERE request_id=?',(row['request_id'],)).fetchone()[0])
                for ref in body['citations']:assert connection.execute('SELECT workspace FROM evidence WHERE id=?',(ref,)).fetchone()[0]=='support-demo'
            changes=[]
            for a in connection.execute('SELECT started,finished FROM task_attempt'):
                assert a['finished'] is not None;changes.extend([(a['started'],1),(a['finished'],-1)])
            active=peak=0
            for _,change in sorted(changes):active+=change;peak=max(peak,active)
            assert peak<=2 and active==0
            for row in all_imports:
                job=connection.execute('SELECT * FROM import_job WHERE id=?',(row['id'],)).fetchone()
                assert job['state']=='succeeded' and job['attempts']==1 and job['raw_sha256']==row['sha256']
                assert connection.execute("SELECT count(*) FROM evidence WHERE id=? AND search_terms @@ plainto_tsquery('simple','harmless')",(job['evidence_id'],)).fetchone()[0]==1
        checks={'idempotent_tickets':0,'cross_scope_denials':0,'imports_verified':0,'max_logical_running':peak}
        with client() as http,client('demo-reviewer') as reviewer,client('other-reviewer') as other:
            for row in measured:
                rid=row['request_id'];current=required(http,'GET','/requests/'+rid);draft=current['draft']
                body={'revision':2,'number':draft['number'],'digest':draft['digest'],'idempotency_key':'perf-'+rid}
                a=required(reviewer,'POST','/requests/'+rid+'/confirm',body);b=required(reviewer,'POST','/requests/'+rid+'/confirm',body)
                assert a['ticket_id']==b['ticket_id'];checks['idempotent_tickets']+=1
                for path,method,data in [('/requests/'+rid,'GET',None),('/tasks/'+row['task_id'],'GET',None),
                    ('/requests/'+rid+'/evidence/'+draft['citations'][0],'GET',None),('/requests/'+rid+'/confirm','POST',body)]:
                    response=other.request(method,path,**({'json':data} if data else {}));assert response.status_code==403
                    checks['cross_scope_denials']+=1
            for row in all_imports:
                response=http.get('/imports/'+row['id']+'/original');assert response.status_code==200
                assert len(response.content)==row['bytes'] and hashlib.sha256(response.content).hexdigest()==row['sha256']
                for suffix in ['', '/original']:
                    assert other.get('/imports/'+row['id']+suffix).status_code==404;checks['cross_scope_denials']+=1
                checks['imports_verified']+=1
        with db.transaction() as connection:assert connection.execute('SELECT count(*) FROM ticket').fetchone()[0]==len(measured)
        checks.update(one_task_run_attempt_draft_per_request=True,all_dispatch_completed=True,budget_per_request=[3,2],imports_single_attempt=True)
        monitor.check();report['checks']=checks
        time.sleep(.3)
        starts={};intervals=[]
        for event in monitor.events:
            if event['action']=='start':starts[event['container_id']]=event['wall']
            elif event['container_id'] in starts:intervals.append((starts.pop(event['container_id']),event['wall']))
        assert not starts and len(intervals)==len(all_imports)
        if monitor.events and max(abs(e['lag_s']) for e in monitor.events)>2:raise RuntimeError('parser_event_delay')
        report['parser_intervals']=intervals
        for row in records:row['parser_overlap']=any(row['wall_started']<end and row['wall_ended']>begin for begin,end in intervals)
        for scenario in report['scenarios']:
            phase=scenario['phase'];rows=[r for r in records if r['phase']==phase]
            results=[r for b in scenario['rounds'] for r in b['results']]
            scenario['http']={kind:quantiles([r['seconds'] for r in rows if r['kind']==kind and r['status'] in (200,202)]) for kind in {r['kind'] for r in rows}}
            scenario['parse_overlap_http']={kind:quantiles([r['seconds'] for r in rows if r['kind']==kind and r['parser_overlap'] and r['status']==200]) for kind in ['status','evidence','import_status']}
            scenario['http_errors']=sum(r['status'] not in (200,202) for r in rows)
            scenario['queue_s']=quantiles([r['queue_s'] for r in results]);scenario['execution_s']=quantiles([r['execution_s'] for r in results])
            scenario['e2e_s']=quantiles([r['ended']-r['began'] for r in results]);scenario['drafts_per_s']=len(results)/sum(b['duration_s'] for b in scenario['rounds'])
            scenario['passed']=not scenario['http_errors'] and all(scenario['http'][kind]['p95']<.5 for kind in ['status']+(['evidence','import_status'] if scenario['imports_per_round'] else []))
            if scenario['imports_per_round']:
                for b in scenario['rounds']:
                    b['overlap_http_count']=sum(r['parser_overlap'] and r['kind'] in ['status','evidence','import_status'] and b['wall_started']<=r['wall_started']<=b['wall_ended'] for r in rows)
                    assert b['overlap_http_count']>0
            samples=[r for r in monitor.rows if r['phase']==phase]
            scenario['resource']={'samples':len(samples),'max_age_s':max(v['age_s'] for r in samples for v in r['roles'].values()),
                'sample_gap_max_s':max((b['monotonic']-a['monotonic'] for a,b in zip(monitor.rows,monitor.rows[1:]) if a['phase']==phase and b['phase']==phase),default=0),
                'sampled_current_max_bytes':{role:max(r['roles'][role]['current'] for r in samples) for role in (*ROLES,'postgres')},
                'sampled_sum_current_max_bytes':max(sum(v['current'] for v in r['roles'].values()) for r in samples)}
        report['passed']=all(s['passed'] for s in report['scenarios'])
        if not report['passed']:report['failures'].append('read_latency_target_not_met')
    except Exception as error:
        report['passed']=False;report['failures'].append(type(error).__name__+':'+str(error))
    finally:
        if monitor:
            monitor.close();report['monitor_error']=monitor.error
            if monitor.error:report['passed']=False
            if monitor.rows:
                report['resource']={'host_available_min_kib':min(r['MemAvailable_kib'] for r in monitor.rows),'generator_rss_max_bytes':max(r['generator_rss_bytes'] for r in monitor.rows),
                    'lifetime_peak_bytes':{role:max(r['roles'][role]['peak'] for r in monitor.rows) for role in (*ROLES,'postgres')}}
        with (output/'http.jsonl').open('w') as stream:
            for row in records:stream.write(json.dumps(row)+'\n')
        try:
            if manifest is None and (state/'stack.json').exists():manifest=json.loads((state/'stack.json').read_text())
            if manifest:
                for role in ROLES:
                    info=inspect_service(manifest,role)
                    if info:
                        (output/(role+'.log')).write_text(command('docker','logs',info['Id']))
                stop(state,manifest)
                for role in ROLES:
                    info=inspect_service(manifest,role)
                    if info:command('docker','rm',info['Id'])
                if network_info(manifest):command('docker','network','rm',manifest['network'])
                owned(manifest,'container');owned(manifest,'volume')
                command('docker','rm',manifest['container']);command('docker','volume','rm',manifest['volume'])
                remove_private_state(state,manifest['container'])
            report['cleanup']={'services_network_volume_state_removed':not state.exists()}
        except Exception as error:report['passed']=False;report['cleanup']={'error':type(error).__name__}
        after=hashes();write(output/'implementation-after.json',after)
        report['source_unchanged']=before==after
        report['protection']={'first_project_unchanged':first_before==subprocess.check_output(['git','-C',str(ROOT.parent/'Multi-Agent-Medical-Assistant'),'status','--short'],text=True),
            'existing_listeners_unchanged':listeners_before==command('ss','-ltnp','( sport = :18182 or sport = :18186 )')}
        if not report['source_unchanged'] or not all(report['protection'].values()):report['passed']=False
        report['host_after']=memory();write(output/'result.json',report)
    print(json.dumps({'passed':report['passed'],'failures':report['failures'],'cleanup':report.get('cleanup')},ensure_ascii=False),flush=True)
    if not report['passed']:raise SystemExit(1)

if __name__=='__main__':main()
