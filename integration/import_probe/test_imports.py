import base64
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'integration/postgres_probe'))
import test_postgres as pg
from support_workbench import parsing
from support_workbench.guard import Rejected
from support_workbench.imports import Imports, parser_config, run_once
from support_workbench.knowledge import AccessDenied, EvidenceUnavailable, Principal
from support_workbench.knowledge_api import create_app
from support_workbench.objects import LocalObjects
from support_workbench.postgres import PostgresDatabase


class ImportContracts(pg.PostgresFixture, unittest.TestCase):
    def setUp(self):
        self.path = self.storage_target()
        self.database = PostgresDatabase(self.path)
        self.object_root = self.path.parent / (self.path.stem + '-objects')
        self.objects = LocalObjects(self.object_root)
        self.addCleanup(shutil.rmtree, self.object_root)
        self.imports = Imports(self.database, self.objects)
        self.store = self.imports.knowledge
        self.editor, self.reader, self.other = map(Principal, ['editor', 'reader', 'other'])
        for user, workspace, role in [('editor', 'alpha', 'editor'), ('reader', 'alpha', 'reader'), ('other', 'beta', 'editor')]:
            self.store.provision(user, workspace, role)

    def submit(self, key='one', data=b'Original TestClient fixture', user=None, **kwargs):
        fields = dict(content=data, filename='guide.md', source_key='guide', version='1', title='Guide', idempotency_key=key)
        fields.update(kwargs)
        return self.imports.submit(user or self.editor, **fields)

    def parsed(self, raw=b'Original TestClient fixture'):
        return {**json.loads(parser_config()), 'raw_sha256': hashlib.sha256(raw).hexdigest(),
                'trust': 'untrusted_source_data', 'body': raw.decode()}

    def complete(self, raw=b'Original TestClient fixture'):
        claim = self.imports.claim('fixture-owner')
        self.imports.finish(claim, self.parsed(raw))
        return claim

    def make_ready(self, job_id):
        with self.database.transaction() as db:
            db.execute('UPDATE import_job SET not_before=0,lease_until=0 WHERE id=?', (job_id,))

    def test_01_real_worker_process_parses_and_persists_original(self):
        job = self.submit()
        child = subprocess.run([sys.executable, str(ROOT / 'scripts/local_imports.py'), 'worker-once',
            '--postgres-config', str(self.path), '--objects', str(self.object_root)],
            capture_output=True, text=True, timeout=30,
            env={'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(ROOT / 'src')})
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(json.loads(child.stdout)['state'], 'succeeded')
        reopened = Imports(PostgresDatabase(self.path), LocalObjects(self.object_root))
        state = reopened.get(self.reader, job['id'])
        self.assertEqual((state['state'], state['attempts'], state['current']), ('succeeded', 1, True))
        self.assertEqual(reopened.download(self.reader, job['id']), b'Original TestClient fixture')
        self.assertEqual(self.store.search(self.reader, query='TestClient', version='1')['hits'][0]['evidence_id'], state['evidence_id'])
        (Path(os.environ['PROBE_OUTPUT']) / 'real-import.json').write_text(json.dumps(state, indent=2))

    def test_02_idempotency_dedup_scope_and_conflicts(self):
        job = self.submit()
        self.assertEqual(self.submit()['id'], job['id'])
        self.assertEqual(self.submit('another', filename='renamed.txt')['id'], job['id'])
        with self.assertRaisesRegex(Rejected, 'idempotency_conflict'):
            self.submit(data=b'different')
        other = self.submit(user=self.other)
        self.assertNotEqual(other['id'], job['id'])
        self.assertEqual(len(self.objects.keys()), 2)
        with self.assertRaises(EvidenceUnavailable):
            self.imports.get(self.other, job['id'])
        with self.assertRaises(AccessDenied):
            self.submit(user=self.reader)

    def test_03_new_version_switch_is_atomic_and_failed_parse_keeps_old(self):
        old = self.submit(); self.complete()
        bad = self.submit('bad', b'\xff')
        self.assertEqual(self.imports.download(self.reader, old['id']), b'Original TestClient fixture')
        with patch.object(parsing, 'parse_document', side_effect=parsing.ParseRejected('invalid_text')):
            run_once(self.imports, 'bad-parser')
        self.assertEqual(self.imports.get(self.reader, bad['id'])['state'], 'failed')
        self.assertTrue(self.imports.get(self.reader, old['id'])['current'])
        fresh = self.submit('new', b'New replacementmarker'); self.complete(b'New replacementmarker')
        with self.assertRaises(EvidenceUnavailable):
            self.imports.download(self.reader, old['id'])
        self.assertEqual(self.imports.download(self.reader, fresh['id']), b'New replacementmarker')
        self.assertEqual(self.store.search(self.reader, query='TestClient', version='1')['hits'], [])

    def test_04_superseded_worker_cannot_publish(self):
        old = self.submit(); claim = self.imports.claim('old')
        fresh = self.submit('new', b'New content')
        with self.assertRaisesRegex(Rejected, 'stale_import_owner'):
            self.imports.finish(claim, self.parsed())
        self.assertEqual(self.imports.get(self.reader, old['id'])['reason'], 'superseded')
        self.complete(b'New content')
        self.assertTrue(self.imports.get(self.reader, fresh['id'])['current'])

    def test_05_cancel_and_withdraw_fence_running_and_downloads(self):
        job = self.submit(); claim = self.imports.claim('old')
        self.imports.cancel(self.editor, job['id'])
        with self.assertRaises(Rejected):
            self.imports.finish(claim, self.parsed())
        next_job = self.submit('new'); self.complete()
        generation = next_job['generation']
        with self.assertRaisesRegex(Rejected, 'import_generation_conflict'):
            self.imports.withdraw(self.editor, next_job['id'], generation-1)
        self.imports.withdraw(self.editor, next_job['id'], generation)
        with self.assertRaises(EvidenceUnavailable):
            self.imports.download(self.reader, next_job['id'])
        self.assertEqual(self.store.search(self.reader, query='TestClient', version='1')['hits'], [])
        self.assertEqual(self.imports.collect()['removed_objects'], 1)
        self.assertFalse(self.objects.keys())
        # Reusing the old submission key returns its historical outcome, never
        # resurrects withdrawn content; an explicit new key creates a new job.
        self.assertEqual(self.submit('new')['id'], next_job['id'])
        revived = self.submit('fresh-key')
        self.assertGreater(revived['generation'], generation)

    def test_06_lease_recovery_bounded_and_old_owner_fenced(self):
        job = self.submit(); old = self.imports.claim('killed')
        self.make_ready(job['id'])
        self.assertIsNone(self.imports.claim('recover'))  # backoff is persisted
        self.make_ready(job['id'])
        new = self.imports.claim('recover')
        with self.assertRaises(Rejected):
            self.imports.finish(old, self.parsed())
        self.assertGreater(new['owner_version'], old['owner_version'])
        self.make_ready(job['id']); self.imports.claim('recover')
        self.make_ready(job['id']); third = self.imports.claim('recover')
        self.assertEqual(third['attempts'], 3)
        self.make_ready(job['id']); self.assertIsNone(self.imports.claim('recover'))
        self.assertEqual(self.imports.get(self.reader, job['id'])['state'], 'failed')

    def test_07_revocation_or_reassignment_before_claim_and_commit(self):
        job = self.submit(); claim = self.imports.claim('owner')
        self.store.provision('editor', 'beta', 'editor')
        with self.assertRaises(AccessDenied):
            self.imports.finish(claim, self.parsed())
        self.imports.fail(claim, 'permission_revoked')
        self.assertEqual(self.imports.get(self.reader, job['id'])['state'], 'failed')
        self.store.provision('editor', 'alpha', 'editor')
        other = self.submit('new')
        self.store.revoke_member('editor')
        self.assertIsNone(self.imports.claim('owner'))
        self.assertEqual(self.imports.get(self.reader, other['id'])['reason'], 'permission_revoked')

    def test_08_failure_after_object_write_is_collectable_and_retryable(self):
        original = self.objects.put
        def interrupted(*args):
            original(*args)
            raise OSError('fixture crash after fsync')
        with patch.object(self.objects, 'put', side_effect=interrupted):
            with self.assertRaises(OSError):
                self.submit()
        self.assertEqual(len(self.objects.keys()), 1)
        self.assertEqual(self.imports.collect()['removed_objects'], 1)
        self.assertEqual(self.submit()['state'], 'queued')

    def test_09_atomic_publish_rolls_back_index_job_and_visible_pointer(self):
        old = self.submit(); self.complete()
        job = self.submit('new', b'New content'); claim = self.imports.claim('owner')
        with patch.object(self.imports, '_close', side_effect=RuntimeError('after indexing')):
            with self.assertRaises(RuntimeError):
                self.imports.finish(claim, self.parsed(b'New content'))
        self.assertEqual(self.imports.get(self.reader, job['id'])['state'], 'running')
        self.assertTrue(self.imports.get(self.reader, old['id'])['current'])
        self.assertEqual(self.store.search(self.reader, query='New', version='1')['hits'], [])
        self.imports.finish(claim, self.parsed(b'New content'))

    def test_10_objects_digest_symlinks_and_wrong_database_binding(self):
        job = self.submit(); claim = self.imports.claim('owner')
        path = self.object_root / self.objects.keys()[0]
        path.write_bytes(b'corrupt')
        with self.assertRaisesRegex(Rejected, 'object_integrity_failure'):
            self.imports.load(claim)
        path.unlink(); path.symlink_to(self.path)
        with self.assertRaisesRegex(Rejected, 'object_store_unavailable'):
            self.imports.load(claim)
        with self.assertRaises(ValueError):
            self.objects.read('../postgres.json')
        changed = self.storage_target()
        with self.assertRaisesRegex(ValueError, 'object_database_binding_mismatch'):
            Imports(PostgresDatabase(changed), self.objects)

    def test_11_gc_preserves_shared_live_originals(self):
        first = self.submit(); self.complete()
        second = self.submit('other-source', source_key='another'); self.complete()
        self.assertEqual(len(self.objects.keys()), 1)
        self.imports.withdraw(self.editor, first['id'], first['generation'])
        self.assertEqual(self.imports.collect()['removed_objects'], 0)
        self.assertEqual(self.imports.download(self.reader, second['id']), b'Original TestClient fixture')
        self.imports.withdraw(self.editor, second['id'], second['generation'])
        with patch.object(self.objects, 'delete', side_effect=Rejected('object_store_unavailable')):
            with self.assertRaises(Rejected):
                self.imports.collect()
        with self.assertRaises(EvidenceUnavailable):
            self.imports.download(self.reader, second['id'])
        self.assertEqual(self.imports.collect()['removed_objects'], 1)

    def test_12_two_process_claim_race_one_owner(self):
        job = self.submit()
        code = '''import json,sys
from support_workbench.imports import Imports
from support_workbench.postgres import PostgresDatabase
from support_workbench.objects import LocalObjects
i=Imports(PostgresDatabase(sys.argv[1]),LocalObjects(sys.argv[2]))
print('ready',flush=True); input()
print(json.dumps(i.claim(sys.argv[3])))
'''
        children = [subprocess.Popen([sys.executable, '-c', code, str(self.path), str(self.object_root), 'worker-'+str(n)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env={'PATH':'/usr/bin:/bin', 'PYTHONPATH':str(ROOT/'src')}) for n in range(2)]
        try:
            for child in children:
                self.assertEqual(child.stdout.readline().strip(), 'ready')
            for child in children:
                child.stdin.write('\n'); child.stdin.flush()
            claimed = []
            for child in children:
                stdout, stderr = child.communicate(timeout=10)
                self.assertEqual(child.returncode, 0, stderr)
                claimed.append(json.loads(stdout))
            self.assertEqual(sum(c is not None for c in claimed), 1)
            self.assertEqual(self.imports.get(self.reader, job['id'])['attempts'], 1)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill(); child.wait()
                for stream in [child.stdin,child.stdout,child.stderr]:
                    stream.close()

    def test_13_query_responds_while_parser_pending(self):
        old = self.submit(); self.complete()
        self.submit('replacement', b'New content')
        entered, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(4):
                raise RuntimeError('fixture timeout')
            return self.parsed(b'New content')
        with patch.object(parsing, 'parse_document', side_effect=slow), concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run_once, self.imports, 'worker')
            try:
                self.assertTrue(entered.wait(2))
                start = time.monotonic()
                for _ in range(5):
                    self.assertTrue(self.store.search(self.reader, query='TestClient', version='1')['hits'])
                    self.assertTrue(self.imports.get(self.reader, old['id'])['current'])
                duration = time.monotonic() - start
                self.assertLess(duration, 1)
            finally:
                release.set()
            self.assertEqual(future.result(5)['state'], 'succeeded')
        (Path(os.environ['PROBE_OUTPUT']) / 'query-during-import.json').write_text(json.dumps({'five_query_status_pairs_seconds':duration,'parser':'blocked fixture','target_seconds':1}))

    def test_14_http_upload_status_download_and_limits(self):
        from fastapi.testclient import TestClient
        token = 'e'*32; reader = 'r'*32; other='o'*32
        client = TestClient(create_app(self.store, {hashlib.sha256(t.encode()).hexdigest():u for t,u in
            [(token,'editor'),(reader,'reader'),(other,'other')]}, imports=self.imports))
        self.addCleanup(client.close)
        headers = lambda t: {'Authorization':'Bearer '+t}
        body = dict(filename='guide.md', source_key='guide',version='1',title='Guide',idempotency_key='http',
                    content_base64=base64.b64encode(b'Original TestClient fixture').decode())
        self.assertEqual(client.post('/imports',json=body).status_code,401)
        self.assertEqual(client.post('/imports',json=body,headers=headers(reader)).status_code,403)
        response = client.post('/imports',json=body,headers=headers(token))
        self.assertEqual(response.status_code,202,response.text)
        job_id = response.json()['id']
        self.assertEqual(client.get('/imports/'+job_id,headers=headers(other)).status_code,404)
        self.assertEqual(client.get('/imports/'+job_id+'/original',headers=headers(reader)).status_code,404)
        self.complete()
        download = client.get('/imports/'+job_id+'/original',headers=headers(reader))
        self.assertEqual(download.content,b'Original TestClient fixture')
        self.assertEqual(download.headers['cache-control'],'no-store')
        self.assertEqual(download.headers['x-content-type-options'],'nosniff')
        self.assertEqual(client.post('/imports',content=b'x'*350001,headers=headers(token)).status_code,413)
        self.assertEqual(client.post('/imports',json={**body,'filename':'../guide.md'},headers=headers(token)).status_code,422)
        self.assertEqual(client.post('/imports/'+job_id+'/withdraw',json={'generation':1},headers=headers(reader)).status_code,403)
        self.assertEqual(client.post('/imports/'+job_id+'/withdraw',json={'generation':1},headers=headers(token)).status_code,200)
        self.assertEqual(client.get('/imports/'+job_id+'/original',headers=headers(reader)).status_code,404)

    def test_15_retryable_failure_has_bounded_backoff_no_model_calls(self):
        job = self.submit()
        with patch.object(parsing, 'parse_document', side_effect=parsing.ParseRejected('parser_busy')):
            for n in range(3):
                self.make_ready(job['id']); run_once(self.imports,'worker')
                state = self.imports.get(self.reader,job['id'])
                self.assertEqual(state['attempts'], n+1)
                if n < 2:
                    self.assertEqual(state['state'],'queued')
                    self.assertIsNone(self.imports.claim('early'))
        self.assertEqual(state['state'],'failed')
        with self.database.transaction() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM dispatch').fetchone()[0],0)

    def test_16_queue_limit_and_parser_version_pin(self):
        for i in range(20):
            self.submit(str(i),source_key='source-'+str(i))
        with self.assertRaisesRegex(Rejected,'import_queue_full'):
            self.submit('over',source_key='over')
        claim=self.imports.claim('owner')
        with patch('support_workbench.imports.parser_config',return_value='changed'):
            with self.assertRaisesRegex(Rejected,'parser_version_changed'):
                self.imports.load(claim)
        with self.assertRaisesRegex(Rejected,'parser_version_or_digest_mismatch'):
            self.imports.finish(claim,{**self.parsed(),'raw_sha256':'wrong'})

    def test_17_killed_owner_can_be_recovered_without_duplicate_publish(self):
        job = self.submit()
        code = '''import json,sys,time
from support_workbench.imports import Imports
from support_workbench.postgres import PostgresDatabase
from support_workbench.objects import LocalObjects
i=Imports(PostgresDatabase(sys.argv[1]),LocalObjects(sys.argv[2]))
c=i.claim('killed-owner'); i.load(c)
print(json.dumps(c),flush=True); time.sleep(60)
'''
        child = subprocess.Popen([sys.executable,'-c',code,str(self.path),str(self.object_root)],
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,
            env={'PATH':'/usr/bin:/bin','PYTHONPATH':str(ROOT/'src')})
        try:
            old = json.loads(child.stdout.readline())
            child.kill(); child.wait(timeout=3)
            self.assertEqual(self.imports.get(self.reader,job['id'])['state'],'running')
            self.make_ready(job['id']); self.imports.claim('recovery')
            self.make_ready(job['id'])
            with patch.object(parsing,'parse_document',return_value=self.parsed()):
                self.assertEqual(run_once(self.imports,'recovery')['state'],'succeeded')
            with self.assertRaises(Rejected):
                self.imports.finish(old,self.parsed())
            state=self.imports.get(self.reader,job['id'])
            self.assertEqual(state['attempts'],2)
            self.assertEqual(len(state['attempt_history']),2)
            with self.database.transaction() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM evidence').fetchone()[0],1)
        finally:
            if child.poll() is None:
                child.kill(); child.wait()
            child.stdout.close()

    def test_18_submit_and_gc_are_serialized_before_publication(self):
        entered, release = threading.Event(),threading.Event()
        real_put=self.objects.put
        def slow(*args):
            result=real_put(*args); entered.set()
            if not release.wait(3):
                raise RuntimeError('fixture timeout')
            return result
        with patch.object(self.objects,'put',side_effect=slow), concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            submitted=pool.submit(self.submit)
            try:
                self.assertTrue(entered.wait(1))
                collected=pool.submit(self.imports.collect)
                time.sleep(.1)
                self.assertFalse(collected.done())
            finally:
                release.set()
            self.assertEqual(submitted.result(3)['state'],'queued')
            self.assertEqual(collected.result(3)['removed_objects'],0)

    def test_19_real_container_import_keeps_queries_responsive(self):
        old=self.submit(); self.complete()
        raw=b'replacementmarker ' * 14000
        job=self.submit('large',raw)
        child=subprocess.Popen([sys.executable,str(ROOT/'scripts/local_imports.py'),'worker-once',
            '--postgres-config',str(self.path),'--objects',str(self.object_root)],
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
            env={'PATH':'/usr/bin:/bin','PYTHONPATH':str(ROOT/'src')})
        samples=[]; during_container=[]
        try:
            deadline=time.monotonic()+15
            while child.poll() is None:
                self.assertLess(time.monotonic(),deadline)
                running=bool(parsing._docker('ps','--filter','label='+parsing.LABEL,'--format','{{.Names}}'))
                started=time.monotonic()
                self.store.search(self.reader,query='TestClient',version='1')
                self.imports.get(self.reader,job['id'])
                elapsed=time.monotonic()-started
                samples.append(elapsed)
                if running:
                    during_container.append(elapsed)
            stdout,stderr=child.communicate(timeout=3)
            self.assertEqual(child.returncode,0,stderr)
            self.assertEqual(json.loads(stdout)['state'],'succeeded')
            self.assertTrue(during_container)
            self.assertLess(max(samples),.5)
            (Path(os.environ['PROBE_OUTPUT'])/'real-query-during-import.json').write_text(json.dumps({
                'input_bytes':len(raw),'query_status_pair_seconds':samples,
                'pairs_during_running_container':len(during_container),'target_seconds':.5},indent=2))
        finally:
            if child.poll() is None:
                child.kill(); child.wait()
            child.stdout.close(); child.stderr.close()

    def test_20_direct_visibility_revocation_and_member_revocation_block_original(self):
        job=self.submit(); self.complete()
        state=self.imports.get(self.reader,job['id'])
        self.store.withdraw(self.editor,state['evidence_id'])
        self.assertFalse(self.imports.get(self.reader,job['id'])['current'])
        with self.assertRaises(EvidenceUnavailable):
            self.imports.download(self.reader,job['id'])
        fresh=self.submit('explicit-reimport')
        self.assertNotEqual(fresh['id'],job['id'])
        self.assertEqual(fresh['state'],'queued')
        self.store.revoke_member('reader')
        with self.assertRaises(AccessDenied):
            self.imports.download(self.reader,job['id'])

    def test_21_http_upload_concurrency_rejects_excess_without_queue(self):
        from fastapi.testclient import TestClient
        token='e'*32
        client=TestClient(create_app(self.store,{hashlib.sha256(token.encode()).hexdigest():'editor'},imports=self.imports))
        self.addCleanup(client.close)
        body=dict(filename='x.txt',source_key='x',version='1',title='X',idempotency_key='key',content_base64='eA==')
        entered=threading.Barrier(3); release=threading.Event()
        def pending(*args,**kwargs):
            entered.wait(timeout=3)
            if not release.wait(3):
                raise RuntimeError('fixture timeout')
            return {'state':'queued'}
        def post():
            return client.post('/imports',json=body,headers={'Authorization':'Bearer '+token})
        with patch.object(self.imports,'submit',side_effect=pending),concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            first,second=pool.submit(post),pool.submit(post)
            try:
                entered.wait(timeout=3)
                excess=post()
                self.assertEqual(excess.status_code,429)
                self.assertEqual(excess.json()['detail'],'upload_busy')
            finally:
                release.set()
            self.assertEqual(first.result(3).status_code,202)
            self.assertEqual(second.result(3).status_code,202)
        self.assertEqual(post().status_code,202)  # released slots are reusable

    def test_22_upgrade_from_v2_preserves_existing_agent_queue(self):
        from support_workbench.tasks import TaskQueue
        queue=TaskQueue(self.database)
        queue.workflow.provision_role(self.reader,'support')
        before=queue.create_and_enqueue(self.reader,'Existing queued request','1')
        with self.database.transaction() as db:
            db.execute('DROP TABLE import_attempt, import_submission, import_document, import_job')
            db.execute('DELETE FROM schema_migration WHERE version=3')
        self.database.migrate()
        self.assertEqual(queue.get(self.reader,before['task_id'])['state'],'queued')
        self.assertEqual(self.submit()['state'],'queued')

    def test_23_invalid_metadata_cannot_leave_precommit_objects(self):
        with patch.object(self.objects,'put') as put:
            for fields in [{'title':'bad\x00title'},{'filename':'bad\ud800.txt'},
                           {'source_key':'bad\nkey'},{'version':'bad\x00version'},
                           {'idempotency_key':'bad\x00key'}]:
                with self.subTest(fields=repr(fields)),self.assertRaises(ValueError):
                    self.submit(**fields)
            put.assert_not_called()
        self.assertFalse(self.objects.keys())

    def test_24_scoped_keyset_listing_and_source_history(self):
        ids=[]
        for i in range(53):
            job=self.submit(str(i),source_key='source-'+str(i%3),version=str(i))
            self.imports.cancel(self.editor,job['id']);ids.append(job['id'])
        first=self.imports.list(self.reader)
        second=self.imports.list(self.reader,before=first['next_before'])
        self.assertEqual(len(first['items']),50)
        self.assertEqual(len(second['items']),3)
        self.assertIsNone(second['next_before'])
        self.assertEqual([r['id'] for r in first['items']+second['items']],list(reversed(ids)))
        history=self.imports.list(self.reader,source_job=ids[0])
        self.assertEqual({r['source_key'] for r in history['items']},{'source-0'})
        self.assertEqual(self.imports.list(self.other)['items'],[])
        for filters in ({'before':ids[0]},{'source_job':ids[0]}):
            with self.assertRaises(EvidenceUnavailable):self.imports.list(self.other,**filters)

    def test_25_graceful_shutdown_releases_only_pure_parse_with_bounded_retry(self):
        job=self.submit()
        def shutdown(*args,**kwargs):raise SystemExit(0)
        for attempt in range(1,4):
            with self.assertRaises(SystemExit):run_once(self.imports,'stopping-importer',parse=shutdown)
            row=self.imports.get(self.reader,job['id'])
            self.assertEqual(row['attempts'],attempt)
            self.assertFalse(row['current'])
            self.assertEqual(row['state'],'queued' if attempt<3 else 'failed')
            self.assertEqual(row['attempt_history'][-1]['reason'],'parser_infrastructure_unavailable')
            self.make_ready(job['id'])
        self.assertIsNone(self.imports.claim('no-fourth-attempt'))
