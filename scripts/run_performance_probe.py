"""Bounded fixture-only burst measurements. Protocol: docs/PERFORMANCE_PLAN.md."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

from local_stack import ROOT, initialize, child_env, identity, save, stop, owned
from run_postgres_probe import command, remove_private_state
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.postgres import PostgresDatabase
from support_workbench.tasks import TaskQueue
from support_workbench.knowledge import Principal
import httpx

PORT = 18184
URL = f'http://127.0.0.1:{PORT}'


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def memory():
    values = {line.split(':')[0]: int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemTotal:', 'MemAvailable:', 'SwapTotal:', 'SwapFree:'))}
    return {key + '_kib': value for key, value in values.items()}


def descendants(pid):
    result, waiting = set(), [pid]
    while waiting:
        item = waiting.pop()
        if item in result: continue
        result.add(item)
        try:
            waiting.extend(int(child) for child in Path(f'/proc/{item}/task/{item}/children').read_text().split())
        except (FileNotFoundError, ProcessLookupError): pass
    return result


def rss(pid):
    try: return int(Path(f'/proc/{pid}/statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE')
    except (FileNotFoundError, ProcessLookupError): return 0


def quantiles(values):
    ordered = sorted(values)
    return {'n':len(ordered), 'p50':ordered[math.ceil(.5*len(ordered))-1],
            'p95':ordered[math.ceil(.95*len(ordered))-1], 'max':ordered[-1]} if ordered else {'n':0}


class Monitor:
    def __init__(self, manifest, output):
        self.manifest, self.output = manifest, output
        owned(manifest, 'container')
        # Docker's daemon PID namespace need not be visible to this host shell.
        # One persistent, unprivileged reader samples only this new container.
        self.reader = subprocess.Popen(['docker','exec','--user=postgres',manifest['container'],'sh','-c',
            'while :; do cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak; sleep 0.2; done'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.pg = None
        self.reader_thread = threading.Thread(target=self.read_postgres, daemon=True)
        self.reader_thread.start()
        deadline = time.monotonic()+5
        while self.pg is None:
            if self.reader.poll() is not None or time.monotonic()>deadline:
                self.reader.terminate(); self.reader.wait(3)
                raise RuntimeError('postgres_cgroup_reader_unavailable')
            time.sleep(.05)
        self.done = threading.Event(); self.thread = threading.Thread(target=self.loop, daemon=True)
        self.rows = []; self.phase = 'warmup'; self.error = None

    def read_postgres(self):
        while True:
            first = self.reader.stdout.readline()
            second = self.reader.stdout.readline()
            if not first or not second: return
            self.pg = (time.monotonic(), int(first), int(second))

    def loop(self):
        try:
            with (self.output / 'memory.jsonl').open('x') as log:
                while not self.done.is_set():
                    row = {'monotonic':time.monotonic(), 'phase':self.phase, **memory()}
                    for key, receipt in self.manifest['processes'].items():
                        row[key + '_rss_bytes'] = sum(rss(pid) for pid in descendants(receipt['pid']))
                    row['host_service_rss_sum_bytes'] = sum(row[key + '_rss_bytes'] for key in ('api','worker1','worker2'))
                    row['generator_rss_bytes'] = rss(os.getpid())
                    timestamp, current, peak = self.pg
                    row['postgres_sample_age_s'] = time.monotonic()-timestamp
                    if row['postgres_sample_age_s']>2: raise RuntimeError('postgres_sampler_stalled')
                    row['postgres_memory_current_bytes'] = current
                    row['postgres_lifetime_peak_bytes'] = peak
                    log.write(json.dumps(row) + '\n'); log.flush(); self.rows.append(row)
                    if row['MemAvailable_kib'] < 3 * 1024**2: raise RuntimeError('host_memory_floor_reached')
                    self.done.wait(.2)
        except Exception as exc:
            self.error = type(exc).__name__

    def start(self): self.thread.start()
    def close(self):
        self.done.set(); self.thread.join(3)
        self.reader.terminate(); self.reader.wait(3)
        # The exec shell is finally removed with this probe's container.
        self.reader_thread.join(1)

    def summary(self, phase):
        rows = [row for row in self.rows if row['phase'] == phase]
        return {'samples':len(rows), 'sample_max_gap_s':max((b['monotonic']-a['monotonic'] for a,b in zip(rows,rows[1:])),default=0),
                'postgres_sample_max_age_s':max(row['postgres_sample_age_s'] for row in rows),
                'sampled_max_bytes':{key:max(row[key] for row in rows) for key in rows[0] if key.endswith('_bytes')},
                'minimum_host_available_kib':min(row['MemAvailable_kib'] for row in rows)} if rows else {}


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('output', type=Path); args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / 'evidence'): raise ValueError('project_evidence_required')
    output.mkdir(parents=True, exist_ok=False)
    state = ROOT / 'runtime' / ('performance-' + uuid4().hex[:12])
    report = {'fixture_only':True, 'real_model_calls':0, 'protocol':'docs/PERFORMANCE_PLAN.md',
              'model_delay_ms':100, 'input_utf8_bytes':10240, 'rounds_per_concurrency':3,
              'port':PORT, 'host_before':memory(), 'cpu_count':os.cpu_count(), 'python':sys.version,
              'passed':False, 'scenarios':[], 'failures':[]}
    records, manifest, monitor, children = [], None, None, []
    protection = subprocess.check_output(['git','-C','/home/zry/workspace/Multi-Agent-Medical-Assistant','status','--short'], text=True)
    existing_ports = subprocess.check_output(['ss','-ltnp','( sport = :18180 or sport = :18182 )'],text=True)
    tokens = {}

    def client(user='demo-support'):
        return httpx.Client(base_url=URL, trust_env=False, timeout=8, headers={'Authorization':'Bearer ' + tokens[user]})

    def required(http, method, path, body=None):
        response = http.request(method, path, **({'json':body} if body is not None else {}))
        if response.status_code not in (200,202): raise RuntimeError('setup_or_verification_http_' + str(response.status_code))
        return response.json()

    def prepare_request(http):
        supplement = 'FastAPI 0.123.2; TestClient without with context manager.'
        prefix = 'TestClient lifespan reproduction. '
        text = prefix + 'x' * (10240-len(prefix.encode())-len(supplement.encode()))
        assert len((text+supplement).encode()) == 10240
        row = required(http,'POST','/requests',{'text':text,'version':'0.123.2'})
        required(http,'POST','/requests/'+row['id']+'/supplements',{'revision':1,'text':supplement})
        return row['id']

    def burst(rids, phase):
        barrier = threading.Barrier(len(rids))
        def run(rid):
            with client() as http:
                barrier.wait(timeout=10)
                began = time.monotonic()
                try:
                    response = http.post('/requests/'+rid+'/tasks',json={'revision':2})
                    records.append({'phase':phase,'request_id':rid,'method':'POST','status':response.status_code,'seconds':time.monotonic()-began})
                    if response.status_code != 202: return {'request_id':rid, 'error':'enqueue_'+str(response.status_code),'began':began,'ended':time.monotonic()}
                    task_id = response.json()['id']
                    while time.monotonic()-began < 120:
                        if monitor.error: raise RuntimeError('monitor_aborted')
                        read_start = time.monotonic(); response = http.get('/requests/'+rid)
                        records.append({'phase':phase,'request_id':rid,'method':'GET','status':response.status_code,'seconds':time.monotonic()-read_start})
                        if response.status_code != 200: return {'request_id':rid,'task_id':task_id,'error':'read_'+str(response.status_code),'began':began,'ended':time.monotonic()}
                        row = response.json()
                        if row['state'] not in ('open','queued','running'):
                            return {'request_id':rid,'task_id':task_id,'state':row['state'],'models':row['models'],'tools':row['tools'],
                                    'began':began,'ended':time.monotonic()}
                        time.sleep(.25)
                    raise TimeoutError('burst_deadline')
                except Exception as exc:
                    return {'request_id':rid,'error':type(exc).__name__,'began':began,'ended':time.monotonic()}
        with ThreadPoolExecutor(max_workers=len(rids)) as pool:
            return list(pool.map(run,rids))

    try:
        if report['host_before']['MemAvailable_kib'] < 4*1024**2: raise RuntimeError('insufficient_memory_headroom')
        with socket.socket() as probe: probe.bind(('127.0.0.1',PORT))
        manifest = initialize(state,PORT)
        database = PostgresDatabase(state/'postgres.json'); workflow = TaskQueue(database).workflow
        workflow.knowledge.provision('other-reviewer','other-workspace')
        workflow.provision_role(Principal('other-reviewer'),'reviewer')
        tokens = json.loads((state/'access.json').read_text()); tokens['other-reviewer'] = secrets.token_urlsafe(32)
        (state/'access.json').write_text(json.dumps(tokens)); os.chmod(state/'access.json',0o600)
        for key in ('api','worker1','worker2'):
            argv = [str(ROOT/'.venv-onyx/bin/python')]
            if key == 'api': argv += ['scripts/queued_web.py','--postgres-config',str(state/'postgres.json'),'--port',str(PORT),'--fixture']
            else: argv += ['integration/performance_probe/worker.py',str(state/'postgres.json'),'--fixture-100ms']
            with (state/(key+'.log')).open('ab') as log:
                os.chmod(log.name,0o600)
                child = subprocess.Popen(argv,cwd=ROOT,env=child_env(),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            children.append(child); manifest['processes'][key] = identity(child.pid); save(state,manifest)
        with client() as http:
            deadline = time.monotonic()+20
            while True:
                try:
                    if http.get('/session').status_code == 200: break
                except httpx.TransportError: pass
                if time.monotonic()>deadline: raise TimeoutError('api_readiness')
                time.sleep(.1)
            monitor = Monitor(manifest,output); monitor.start()
            warmup = burst([prepare_request(http)],'warmup'); dump(output/'warmup.json',warmup)
            if warmup[0].get('state') != 'draft': raise RuntimeError('warmup_failed')
            all_results = []
            for concurrency in (1,5,20):
                phase = str(concurrency); scenario = {'concurrency':concurrency,'rounds':[]}; report['scenarios'].append(scenario)
                for number in range(1,4):
                    monitor.phase='setup'
                    rids = [prepare_request(http) for _ in range(concurrency)]
                    monitor.phase=phase
                    results = burst(rids,phase); all_results.extend(results)
                    duration = max(row['ended'] for row in results)-min(row['began'] for row in results)
                    scenario['rounds'].append({'round':number,'duration_s':duration,'results':results})
                    dump(output/f'burst-{concurrency}-{number}.json',scenario['rounds'][-1])
                    print(f'Concurrency {concurrency}, round {number}: {sum(row.get("state")=="draft" for row in results)}/{concurrency} drafts, {duration:.3f}s',flush=True)
                    if any(row.get('state') != 'draft' for row in results): raise RuntimeError('burst_failure_no_automatic_retry')
                scenario['memory'] = monitor.summary(phase)
                monitor.phase='verification'
                measured = [row for round_ in scenario['rounds'] for row in round_['results']]
                with database.transaction() as db:
                    for row in measured:
                        task = db.execute('SELECT * FROM task WHERE id=?',(row['task_id'],)).fetchone()
                        attempts = db.execute('SELECT * FROM task_attempt WHERE task_id=?',(row['task_id'],)).fetchall()
                        assert len(attempts)==1 and task['state']=='succeeded'
                        attempt = attempts[0]
                        row['queue_s'] = attempt['started']-task['created']; row['execution_s']=attempt['finished']-attempt['started']
                        row['task_created']=task['created']; row['started']=attempt['started']; row['finished']=attempt['finished']
                        for table in ('task','run','draft'):
                            assert db.execute(f'SELECT count(*) FROM {table} WHERE request_id=?',(row['request_id'],)).fetchone()[0]==1
                        dispatch = [dict(d) for d in db.execute('SELECT kind,status FROM dispatch WHERE run_id=?',(attempt['run_id'],))]
                        assert len(dispatch)==5 and all(d['status']=='completed' for d in dispatch)
                        assert sum(d['kind']=='models' for d in dispatch)==3 and (row['models'],row['tools'])==(3,2)
                        body = json.loads(db.execute('SELECT body FROM draft WHERE request_id=?',(row['request_id'],)).fetchone()[0])
                        assert body['citations']
                        for eid in body['citations']:
                            assert db.execute('SELECT workspace FROM evidence WHERE id=?',(eid,)).fetchone()[0]=='support-demo'
                good_reads = [r['seconds'] for r in records if r['phase']==phase and r['method']=='GET' and r['status']==200]
                scenario['read_http_s']=quantiles(good_reads)
                scenario['enqueue_http_s']=quantiles([r['seconds'] for r in records if r['phase']==phase and r['method']=='POST'])
                for field in ('queue_s','execution_s'):
                    scenario[field]=quantiles([r[field] for r in measured])
                scenario['observed_end_to_end_s']=quantiles([r['ended']-r['began'] for r in measured])
                scenario['drafts_per_second']=len(measured)/sum(r['duration_s'] for r in scenario['rounds'])
                scenario['read_p95_under_500ms']=scenario['read_http_s']['p95']<.5
                scenario['http_error_count']=sum(r['status'] not in (200,202) for r in records if r['phase']==phase)
                dump(output/'result-partial.json',report)
            monitor.phase='verification'
            checks = {'requests':0,'idempotent_tickets':0,'cross_scope_denials':0}
            with client('demo-reviewer') as reviewer, client('other-reviewer') as other:
                for row in all_results:
                    rid = row['request_id']; current = required(http,'GET','/requests/'+rid); draft=current['draft']
                    body={'revision':2,'number':draft['number'],'digest':draft['digest'],'idempotency_key':'benchmark-'+rid}
                    first = required(reviewer,'POST','/requests/'+rid+'/confirm',body)
                    second = required(reviewer,'POST','/requests/'+rid+'/confirm',body)
                    assert first['ticket_id']==second['ticket_id']; checks['idempotent_tickets']+=1
                    for path,method,payload in [('/requests/'+rid,'GET',None),('/tasks/'+row['task_id'],'GET',None),
                        ('/requests/'+rid+'/evidence/'+draft['citations'][0],'GET',None),('/requests/'+rid+'/confirm','POST',body)]:
                        response=other.request(method,path,**({'json':payload} if payload else {}))
                        assert response.status_code==403; checks['cross_scope_denials']+=1
                    checks['requests']+=1
            with database.transaction() as db:
                assert db.execute('SELECT count(*) FROM ticket').fetchone()[0]==len(all_results)
                changes=[]
                for attempt in db.execute('SELECT started,finished FROM task_attempt'):
                    assert attempt['finished'] is not None
                    changes.extend([(attempt['started'],1),(attempt['finished'],-1)])
                running,peak=0,0
                for _,change in sorted(changes): running+=change;peak=max(peak,running)
                assert peak<=2 and running==0
            report['checks']={**checks,'max_logical_running':peak,'one_task_run_attempt_draft_per_request':True,
                'all_dispatch_completed':True,'budget_per_request':[3,2],'workspace_citations_verified':True}
            if monitor.error: raise RuntimeError('resource_monitor_failed')
            report['passed']=all(s['read_p95_under_500ms'] and not s['http_error_count'] for s in report['scenarios'])
            if not report['passed']: report['failures'].append('read_latency_target_not_met')
    except Exception as exc:
        report['failures'].append(type(exc).__name__)
        report['passed']=False
    finally:
        if monitor: monitor.close(); report['monitor_error']=monitor.error
        with (output/'http.jsonl').open('w') as f:
            for row in records: f.write(json.dumps(row)+'\n')
        try:
            if manifest is None and (state/'stack.json').exists(): manifest=json.loads((state/'stack.json').read_text())
            if manifest:
                for key in ('worker1','worker2'):
                    source=state/(key+'.log')
                    if source.exists(): (output/(key+'.log')).write_bytes(source.read_bytes())
                stop(state,manifest)
                for child in children: child.wait(timeout=5)
                owned(manifest,'container'); owned(manifest,'volume')
                command('docker','rm',manifest['container']); command('docker','volume','rm',manifest['volume'])
                remove_private_state(state,manifest['container'])
                report['cleanup']={'container_removed':True,'volume_removed':True,'private_state_removed':not state.exists()}
        except Exception as exc:
            report['cleanup']={'failure_class':type(exc).__name__};report['passed']=False
        after=subprocess.check_output(['git','-C','/home/zry/workspace/Multi-Agent-Medical-Assistant','status','--short'],text=True)
        ports_after=subprocess.check_output(['ss','-ltnp','( sport = :18180 or sport = :18182 )'],text=True)
        report['protection']={'first_project_status_unchanged':after==protection,'existing_listeners_unchanged':ports_after==existing_ports,
                              'initial_listeners':existing_ports.splitlines()}
        report['host_after']=memory()
        files=['docs/PERFORMANCE_PLAN.md','scripts/run_performance_probe.py','integration/performance_probe/worker.py',
               'src/support_workbench/worker.py','src/support_workbench/tasks.py','src/support_workbench/workflow.py',
               'src/support_workbench/workflow_api.py','src/support_workbench/baseline.py','src/support_workbench/workflow_runtime.py']
        dump(output/'implementation-sha256.json',{name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in files})
        dump(output/'result.json',report)
    print(json.dumps({'passed':report['passed'],'failures':report['failures'],'cleanup':report.get('cleanup')},ensure_ascii=False),flush=True)
    if not report['passed']: raise SystemExit(1)


if __name__=='__main__': main()
