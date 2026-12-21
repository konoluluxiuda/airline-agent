import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'integration/postgres_probe'),str(ROOT/'integration/workflow_probe')]
import test_postgres as pg
import test_workflow as contracts
from support_workbench.postgres import PostgresDatabase, Connection
from support_workbench.tasks import TaskQueue, QueuedWorkflow
from support_workbench.knowledge import Principal, AccessDenied
from support_workbench.observability import Observer, observer, trace_id, attempt_id, opaque
from support_workbench.workflow_runtime import WorkflowRuntime
from support_workbench.workflow_api import create_app
from fastapi.testclient import TestClient
from fixture import FakeLLM
from business_policy import policy

OUT=Path(os.environ['PROBE_OUTPUT'])
CANARY='OBS_CANARY_context_token_exception'


class ObservationContracts(pg.PostgresFixture, contracts.WorkflowFixture):
    def open_workflow(self): return QueuedWorkflow(PostgresDatabase(self.path))

    def setUp(self):
        super().setUp()
        self.queue=TaskQueue(self.w.ledger.database)

    def enqueue(self):
        self.w.supplement(self.support,self.request,1,CANARY+' TestClient lifespan without with context.')
        return self.queue.enqueue(self.support,self.request,2)

    def execute(self):
        tid=self.enqueue();claim=self.queue.claim('obs-worker')
        bound=QueuedWorkflow(PostgresDatabase(self.path),claim)
        fake=FakeLLM(policy);runtime=WorkflowRuntime(bound,lambda:fake)
        state=runtime.execute_attempt(self.support,claim)
        return tid,claim,state,runtime,fake

    def test_trace_links_all_levels_and_exports_no_private_content(self):
        tid,claim,state,runtime,fake=self.execute()
        self.assertEqual(state['state'],'draft')
        trace=self.queue.trace(self.support,self.request)
        self.assertEqual(trace['trace_id'],trace_id(self.request))
        task=trace['tasks'][0];a=task['attempts'][0]
        self.assertEqual((task['id'],a['run_id']),(tid,claim['run_id']))
        self.assertEqual(a['attempt_id'],attempt_id(tid,1,claim['run_id']))
        self.assertEqual(a['worker_ref'],opaque('worker','obs-worker'))
        self.assertTrue(a['snapshot_available']);self.assertTrue(a['idle'])
        self.assertEqual(len(a['dispatches']),5)
        self.assertEqual(sum(d['kind']=='models' for d in a['dispatches']),3)
        self.assertTrue(all(d['status']=='completed' for d in a['dispatches']))
        encoded=json.dumps(trace)
        self.assertNotIn(CANARY,encoded)
        for forbidden in ('snapshot"','context"','messages"','body"','result"','text"'):
            self.assertNotIn(forbidden,encoded)
        with self.w.ledger.transaction() as db:
            raw=db.execute('SELECT snapshot FROM runtime_audit WHERE run_id=?',(claim['run_id'],)).fetchone()[0]
            self.assertTrue(CANARY in raw)  # private record exists but is never exported
        (OUT/'trace-redacted.json').write_text(json.dumps(trace,indent=2)+'\n')

    def test_trace_and_metrics_require_current_workspace_membership(self):
        self.execute()
        with self.assertRaises(AccessDenied):self.queue.trace(self.outsider,self.request)
        self.assertEqual(sum(self.queue.metrics(self.outsider)['tasks'].values()),0)
        self.assertEqual(self.queue.metrics(self.support)['dispatch']['models']['completed'],3)
        self.w.knowledge.revoke_member('support')
        with self.assertRaises(AccessDenied):self.queue.trace(self.support,self.request)
        with self.assertRaises(AccessDenied):self.queue.metrics(self.support)

    def test_unknown_dispatch_trace_read_does_not_reserve_or_replay(self):
        tid=self.enqueue();claim=self.queue.claim('obs-worker')
        bound=QueuedWorkflow(PostgresDatabase(self.path),claim)
        bound.ledger.reserve(claim['run_id'],'alpha',CANARY,'models')
        for _ in range(3):
            trace=self.queue.trace(self.support,self.request)
            metric=self.queue.metrics(self.support)
            self.assertEqual(metric['dispatch']['models']['reserved_unknown'],1)
        self.assertEqual(trace['models'],1)
        self.assertNotIn(CANARY,json.dumps(trace))
        self.assertEqual(trace['tasks'][0]['attempts'][0]['dispatches'][0]['dispatch_ref'],opaque('dispatch',claim['run_id']+':'+CANARY))
        with self.w.ledger.transaction() as db:
            db.execute('UPDATE task SET lease_until=0 WHERE id=?',(tid,))
        self.queue.recover_one()
        self.assertIsNone(self.queue.claim('new-worker'))
        self.assertEqual(self.queue.trace(self.support,self.request)['tasks'][0]['state'],'failed')

    def test_private_audit_failure_leaves_success_and_missing_snapshot_metric(self):
        tid=self.enqueue();claim=self.queue.claim('obs-worker')
        fake=FakeLLM(policy);runtime=WorkflowRuntime(QueuedWorkflow(PostgresDatabase(self.path),claim),lambda:fake)
        original=Connection.execute
        def failure(db,sql,args=()):
            if 'INSERT INTO runtime_audit' in sql:raise OSError(CANARY)
            return original(db,sql,args)
        with patch.object(Connection,'execute',failure):
            state=runtime.execute_attempt(self.support,claim)
        self.assertEqual((state['state'],state['models'],state['tools']),('draft',3,2))
        self.assertEqual((runtime.audit_failures,len(fake.requests)),(1,3))
        self.assertEqual(runtime._runs,{})
        self.assertEqual(self.queue.get(self.support,tid)['state'],'succeeded')
        self.assertEqual(self.queue.metrics(self.support)['finished_attempts_without_snapshot'],1)
        self.assertFalse(self.queue.trace(self.support,self.request)['tasks'][0]['attempts'][0]['snapshot_available'])
        d=state['draft'];first=self.w.confirm(self.reviewer,self.request,2,d['number'],d['digest'],'audit-confirm')
        self.assertEqual(first,self.w.confirm(self.reviewer,self.request,2,d['number'],d['digest'],'audit-confirm'))

    def faulty_worker(self,mode):
        tid=self.enqueue()
        child=subprocess.run([sys.executable,str(ROOT/'integration/observation_probe/fault_worker.py'),str(self.path),mode],
                             stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=15)
        self.assertEqual(child.returncode,0,child.stderr)
        self.assertNotIn('OBS_CANARY',child.stdout+child.stderr)
        result=json.loads(child.stdout)
        self.assertLess(result['elapsed'],8)
        state=self.w.get(self.support,self.request)
        self.assertEqual((state['state'],state['models'],state['tools'],len(state['runs'])),('draft',3,2,1))
        self.assertEqual(self.queue.get(self.support,tid)['attempts'],1)
        self.assertIsNone(self.queue.claim('no-replay'))
        (OUT/('export-'+mode+'.json')).write_text(json.dumps(result,indent=2)+'\n')
        return result

    def test_exporter_exception_does_not_stop_or_repeat_real_worker(self):
        result=self.faulty_worker('raise')
        self.assertGreaterEqual(result['outcome']['observation']['export_errors'],2)

    def test_blocked_and_overflowed_exporter_does_not_stop_real_worker(self):
        result=self.faulty_worker('block')
        self.assertGreater(result['outcome']['observation']['export_dropped'],0)
        self.assertLessEqual(result['outcome']['observation']['queued'],64)

    def test_normal_worker_logs_join_trace_without_content(self):
        tid=self.enqueue()
        child=subprocess.run([sys.executable,str(ROOT/'scripts/local_worker.py'),'--postgres-config',str(self.path),'--fixture','--once'],
                             stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=15)
        self.assertEqual(child.returncode,0,child.stderr)
        self.assertNotIn(CANARY,child.stdout+child.stderr)
        events=[json.loads(line) for line in child.stdout.splitlines()]
        self.assertEqual([e['event'] for e in events],['attempt_started','attempt_exited'])
        trace=self.queue.trace(self.support,self.request);a=trace['tasks'][0]['attempts'][0]
        for e in events:
            self.assertEqual((e['trace_id'],e['attempt_id'],e['owner']),(trace['trace_id'],a['attempt_id'],a['worker_ref']))
        (OUT/'worker-redacted.json').write_text(json.dumps(events,indent=2)+'\n')

    def test_http_logs_redact_body_header_query_and_malformed_path(self):
        self.execute();events=[]
        tokens={hashlib.sha256((u+CANARY).encode()).hexdigest():u for u in ('support','outsider')}
        app=create_app(self.w,tokens,task_queue=self.queue,event_sink=events.append)
        with TestClient(app) as client:
            headers={'Authorization':'Bearer support'+CANARY,'X-Workbench-HTTP-ID':CANARY}
            response=client.get('/requests/'+self.request+'/trace?token='+CANARY,headers=headers)
            self.assertEqual(response.status_code,200)
            http_id=response.headers['X-Workbench-HTTP-ID'];self.assertNotEqual(http_id,CANARY)
            self.assertEqual(client.get('/requests/'+self.request+'/trace').status_code,401)
            self.assertEqual(client.get('/requests/'+self.request+'/trace',headers={'Authorization':'Bearer outsider'+CANARY}).status_code,403)
            self.assertEqual(client.get('/observability/metrics',headers={'Authorization':'Bearer outsider'+CANARY}).json()['tasks']['succeeded'],0)
            client.get('/'+CANARY,headers=headers)
            client.get('/requests/'+CANARY+'/trace',headers=headers)
            uuid_secret='12345678-1234-1234-1234-123456789abc'
            client.get('/requests/'+uuid_secret+'/trace',headers=headers)
            client.post('/requests',headers=headers,json={'text':CANARY,'version':CANARY,'secret':CANARY})
        self.assertTrue(observer().drain(1))
        self.assertNotIn(CANARY,json.dumps(events))
        self.assertNotIn(uuid_secret,json.dumps(events))
        self.assertTrue(any(e.get('http_id')==http_id and e.get('trace_id')==trace_id(self.request) for e in events))
        self.assertTrue(any(e.get('route')=='unmatched' for e in events))
        (OUT/'http-redacted.json').write_text(json.dumps(events,indent=2)+'\n')

    def test_http_export_failure_still_returns_single_business_commit(self):
        def failed(event):raise OSError(CANARY)
        tokens={hashlib.sha256(b'support').hexdigest():'support'}
        app=create_app(self.w,tokens,task_queue=self.queue,event_sink=failed)
        with TestClient(app) as client:
            response=client.post('/queued-requests',headers={'Authorization':'Bearer support'},json={'text':CANARY,'version':'0.123.2'})
            self.assertEqual(response.status_code,202);rid=response.json()['request_id']
            self.assertEqual(client.get('/requests/'+rid+'/trace',headers={'Authorization':'Bearer support'}).status_code,200)
        observer().drain(1)
        with self.w.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM task WHERE request_id=?',(rid,)).fetchone()[0],1)
        self.assertEqual(self.queue.trace(self.support,rid)['models'],0)

    def test_bounded_queue_drops_and_filters_unknown_fields(self):
        obs=Observer(capacity=2);entered=threading.Event();release=threading.Event();events=[]
        def blocked(event):entered.set();release.wait(5);events.append(event)
        try:
            obs.submit(blocked,{'event':'attempt_started','request_id':self.request,'owner':CANARY,
                                'reason':CANARY,'text':CANARY,'headers':{'token':CANARY}})
            self.assertTrue(entered.wait(1))
            for _ in range(20):obs.submit(events.append,{'event':'attempt_exited','raw_exception':CANARY})
            self.assertFalse(obs.drain(.01));self.assertLessEqual(obs.stats()['queued'],2)
            self.assertGreater(obs.stats()['export_dropped'],0)
            self.assertNotIn(CANARY,json.dumps(events))
        finally:release.set()
        self.assertTrue(obs.drain(1));self.assertNotIn(CANARY,json.dumps(events))
        self.assertEqual(events[0]['reason'],'other')


    def test_trace_history_is_bounded_without_mutating_queue(self):
        ids=[]
        for _ in range(51):
            tid=self.queue.enqueue(self.support,self.request,1);ids.append(tid)
            self.queue.cancel(self.support,tid)
        trace=self.queue.trace(self.support,self.request)
        self.assertTrue(trace['truncated']);self.assertEqual(trace['task_limit'],50)
        self.assertEqual([t['id'] for t in trace['tasks']],ids[-50:])
        self.assertEqual(trace['models'],0)
        self.assertEqual(self.queue.metrics(self.support)['tasks']['cancelled'],51)

    def test_reclaimed_attempt_has_new_attempt_id_and_same_request_trace(self):
        tid=self.enqueue();old=self.queue.claim('old-worker')
        before=self.queue.trace(self.support,self.request)
        with self.w.ledger.transaction() as db:
            db.execute('UPDATE task SET lease_until=0 WHERE id=?',(tid,))
        self.queue.recover_one();new=self.queue.claim('new-worker')
        after=self.queue.trace(self.support,self.request)
        self.assertEqual(before['trace_id'],after['trace_id'])
        attempts=after['tasks'][0]['attempts']
        self.assertEqual(len(attempts),2)
        self.assertEqual([a['owner_version'] for a in attempts],[1,2])
        self.assertNotEqual(attempts[0]['attempt_id'],attempts[1]['attempt_id'])
        self.assertEqual([a['run_id'] for a in attempts],[old['run_id'],new['run_id']])
