"""Real stopped-stack DB/object backup into fresh state; fixture models only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'src')]
import local_backup as backup
from local_stack import initialize, stop, owned, save, command
from run_postgres_probe import remove_private_state
from support_workbench.postgres import PostgresDatabase, PostgresWorkflow
from support_workbench.knowledge import Principal, EvidenceUnavailable
from support_workbench.imports import Imports, run_once
from support_workbench.objects import LocalObjects
from support_workbench.tasks import TaskQueue, QueuedWorkflow

OUT=Path(os.environ['PROBE_OUTPUT'])


class BackupFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tag=uuid4().hex[:10]; cls.states=[]; cls.directories=[]
        cls.addClassCleanup(cls.clean)
        cls.source=ROOT/'runtime'/('backup-source-'+cls.tag); cls.states.append(cls.source)
        cls.bundle=ROOT/'runtime'/('backup-bundle-'+cls.tag); cls.directories.append(cls.bundle)
        cls.manifest=initialize(cls.source,18187)
        cls.db=PostgresDatabase(cls.source/'postgres.json'); cls.workflow=PostgresWorkflow(cls.db)
        cls.editor,cls.support,cls.reviewer=map(Principal,['demo-editor','demo-support','demo-reviewer'])
        cls.imports=Imports(cls.db,LocalObjects(cls.source/'objects'))
        def submit(key,content):
            return cls.imports.submit(cls.editor,content=content,filename='fixture.txt',source_key=key,
                                      version='backup-1',title='Backup fixture',idempotency_key=uuid4().hex)
        cls.old=submit('versioned',b'Old original fixture')
        assert run_once(cls.imports,'backup-seed')['state']=='succeeded'
        cls.current=submit('versioned',b'Current original fixture')
        assert run_once(cls.imports,'backup-seed')['state']=='succeeded'
        cls.withdrawn=submit('withdrawn',b'Withdrawn original fixture')
        assert run_once(cls.imports,'backup-seed')['state']=='succeeded'
        row=cls.imports.get(cls.editor,cls.withdrawn['id'])
        cls.imports.withdraw(cls.editor,row['id'],row['document_generation'])
        cls.pending=submit('pending',b'Queued original fixture')
        # Orphan must not be backed up; no DB reference exists.
        cls.orphan=cls.imports.objects.put('support-demo',b'Orphan fixture')
        rid=cls.workflow.create(cls.support,'TestClient lifespan backup fixture','0.123.2')['id']
        attempt=cls.workflow.start(cls.support,rid,1)
        found=cls.workflow.access(cls.support,attempt['run_id']).search(query='TestClient lifespan',version='0.123.2')
        state=cls.workflow.publish(cls.support,attempt['run_id'],{'action':'draft','text':'Backup fixture only',
                                                    'citations':[found['hits'][0]['evidence_id']]})
        d=state['draft']; cls.confirm_args=(rid,1,d['number'],d['digest'],'backup-confirm-key')
        cls.ticket=cls.workflow.confirm(cls.reviewer,*cls.confirm_args)
        cls.queue=TaskQueue(cls.db)
        cls.unknown=cls.queue.create_and_enqueue(cls.support,'Unknown dispatch fixture','0.123.2')
        claim=cls.queue.claim('before-backup-owner'); cls.claim=claim
        QueuedWorkflow(cls.db,claim).ledger.reserve(claim['run_id'],'support-demo','backup-unknown-dispatch','models')
        with cls.db.transaction() as db:
            db.execute('UPDATE task SET lease_until=0 WHERE id=?',(claim['task_id'],))
        cls.waiting=cls.queue.create_and_enqueue(cls.support,'TestClient lifespan issue','0.123.2')
        cls.tokens=json.loads((cls.source/'access.json').read_text())
        # Only DB is live; backup must reject even though no managed host is running.
        try: backup.backup(cls.source,cls.bundle)
        except ValueError as error: assert str(error)=='stop_database_before_backup'
        else: raise AssertionError('running DB backup accepted')
        stop(cls.source,cls.manifest)
        cls.backup_result=backup.backup(cls.source,cls.bundle)
        (OUT/'backup.json').write_text(json.dumps(cls.backup_result,indent=2))

    @classmethod
    def clean(cls):
        removed=[]
        for state in reversed(cls.states):
            if not (state/'stack.json').exists(): continue
            manifest=json.loads((state/'stack.json').read_text())
            stop(state,manifest); owned(manifest,'container'); owned(manifest,'volume')
            command('docker','rm',manifest['container']); command('docker','volume','rm',manifest['volume'])
            remove_private_state(state,manifest['container']); removed.append(state.name)
        for directory in cls.directories:
            for path in directory.parent.glob(directory.name+'*'):
                if path.is_dir(): shutil.rmtree(path)
        (OUT/'cleanup.json').write_text(json.dumps({'states_removed':removed,'backups_removed':True,
            'first_project_used':False,'real_model_calls':0},indent=2))

    def copy(self,label):
        path=ROOT/'runtime'/('backup-'+label+'-'+self.tag)
        shutil.copytree(self.bundle,path); self.directories.append(path)
        return path

    def target(self,label):
        path=ROOT/'runtime'/('restore-'+label+'-'+self.tag); self.states.append(path); return path

    def test_01_private_complete_backup_without_credentials_or_orphans(self):
        record=backup.verify_backup(self.bundle)
        self.assertNotIn(self.orphan,record['objects'])
        self.assertEqual(set(p.name for p in self.bundle.iterdir()),{'backup.json','objects','database.dump'})
        for path in self.bundle.rglob('*'):
            self.assertEqual(path.stat().st_mode & 0o077,0)
        dump=(self.bundle/'database.dump').read_bytes()
        for token in self.tokens.values(): self.assertNotIn(token.encode(),dump)
        self.assertFalse(owned(self.manifest,'container')['State']['Running'])
        self.assertFalse(record['credentials_included'])

    def test_02_restore_fresh_credentials_search_visibility_ticket_and_recovery(self):
        target=self.target('roundtrip'); result=backup.restore(self.bundle,target,18188)
        (OUT/'restore.json').write_text(json.dumps(result,indent=2))
        manifest=json.loads((target/'stack.json').read_text())
        self.assertFalse(owned(manifest,'container')['State']['Running'])
        self.assertEqual(manifest['processes'],{})
        tokens=json.loads((target/'access.json').read_text())
        self.assertTrue(set(tokens.values()).isdisjoint(self.tokens.values()))
        self.assertNotEqual((target/'objects/.binding').read_bytes(),(self.source/'objects/.binding').read_bytes())
        start=subprocess.run(['sh','scripts/run_local_stack.sh','start','--state',str(target),'--port','18188','--fixture'],
                             cwd=ROOT,capture_output=True,text=True,timeout=60)
        self.assertEqual(start.returncode,0,start.stderr)
        db=PostgresDatabase(target/'postgres.json'); workflow=PostgresWorkflow(db)
        imports=Imports(db,LocalObjects(target/'objects'))
        self.assertEqual(workflow.confirm(self.reviewer,*self.confirm_args)['ticket_id'],self.ticket['ticket_id'])
        self.assertEqual(imports.download(self.support,self.current['id']),b'Current original fixture')
        for row in [self.old,self.withdrawn]:
            with self.assertRaises(EvidenceUnavailable): imports.download(self.support,row['id'])
        deadline=time.monotonic()+25
        while time.monotonic()<deadline:
            unknown=workflow.get(self.support,self.unknown['request_id'])
            waiting=workflow.get(self.support,self.waiting['request_id'])
            imported=imports.get(self.support,self.pending['id'])
            if unknown['state']=='failed' and waiting['state']=='needs_info' and imported['state']=='succeeded': break
            time.sleep(.1)
        self.assertEqual((unknown['state'],unknown['models'],len(unknown['runs'])),('failed',1,1))
        self.assertEqual(waiting['state'],'needs_info')
        self.assertEqual(imported['state'],'succeeded')
        self.assertEqual(imports.download(self.support,self.pending['id']),b'Queued original fixture')
        with db.transaction() as conn:
            self.assertEqual(conn.execute("SELECT status FROM dispatch WHERE id='backup-unknown-dispatch'").fetchone()[0],'reserved_unknown')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM ticket').fetchone()[0],1)
            self.assertGreater(conn.execute("SELECT count(*) FROM evidence WHERE search_terms @@ plainto_tsquery('simple','lifespan')").fetchone()[0],0)
        with httpx.Client(base_url='http://127.0.0.1:18188',trust_env=False) as http:
            self.assertEqual(http.get('/session',headers={'Authorization':'Bearer '+self.tokens['demo-support']}).status_code,401)
            self.assertEqual(http.get('/session',headers={'Authorization':'Bearer '+tokens['demo-support']}).status_code,200)
        (OUT/'roundtrip.json').write_text(json.dumps({'new_credentials':True,'new_object_binding':True,
             'confirmed_ticket_idempotent':True,'original_download_verified':True,'old_and_withdrawn_hidden':True,
             'search_index_restored':True,'queued_import_parsed':True,'queued_request_completed':True,
             'unknown_dispatch_not_replayed':True,'real_model_calls':0},indent=2))
        stop(target,json.loads((target/'stack.json').read_text()))

    def test_03_damaged_database_rejected_before_creating_target(self):
        bundle=self.copy('bad-db'); path=bundle/'database.dump'
        data=bytearray(path.read_bytes()); data[-1]^=1; path.write_bytes(data)
        target=self.target('bad-db')
        with self.assertRaisesRegex(ValueError,'integrity'): backup.restore(bundle,target,18188)
        self.assertFalse(target.exists())

    def test_04_missing_corrupt_symlink_and_public_objects_rejected(self):
        for kind in ['missing','corrupt','symlink','public']:
            with self.subTest(kind=kind):
                bundle=self.copy(kind); path=next((bundle/'objects').iterdir())
                if kind=='missing': path.unlink()
                elif kind=='corrupt': path.write_bytes(b'damaged')
                elif kind=='public': path.chmod(0o644)
                else: path.unlink(); path.symlink_to('/etc/hostname')
                with self.assertRaises(ValueError): backup.verify_backup(bundle)

    def test_05_existing_destination_and_first_project_paths_rejected(self):
        original=(self.source/'stack.json').read_bytes()
        with self.assertRaisesRegex(ValueError,'new_restore'): backup.restore(self.bundle,self.source,18187)
        with self.assertRaisesRegex(ValueError,'runtime_child'):
            backup.restore(self.bundle,ROOT.parent/'Multi-Agent-Medical-Assistant',18188)
        with self.assertRaisesRegex(ValueError,'independent_port'):
            backup.restore(self.bundle,self.target('bad-port'),7896)
        with self.assertRaisesRegex(ValueError,'new_backup'): backup.backup(self.source,self.bundle)
        self.assertEqual((self.source/'stack.json').read_bytes(),original)

    def test_06_lock_blocks_start_backup_and_restore_races(self):
        with backup.state_lock(self.source):
            with self.assertRaises(BlockingIOError): backup.backup(self.source,self.target('lock-backup'))
        target=self.target('lock-restore')
        with backup.state_lock(target):
            with self.assertRaises(BlockingIOError): backup.restore(self.bundle,target,18188)
        self.assertFalse(target.exists())

    def test_07_failed_dump_remains_unpublished_and_source_stopped(self):
        bundle=ROOT/'runtime'/('backup-failed-'+self.tag); self.directories.append(bundle)
        with patch.object(backup,'database_command',side_effect=RuntimeError('injected_dump_failure')):
            with self.assertRaises(RuntimeError): backup.backup(self.source,bundle)
        self.assertFalse(bundle.exists())
        self.assertTrue(list(bundle.parent.glob(bundle.name+'.partial-*')))
        self.assertFalse(owned(self.manifest,'container')['State']['Running'])

    def test_08_restore_failure_retains_unstartable_private_state(self):
        target=self.target('failed')
        with patch.object(backup,'database_command',side_effect=RuntimeError('injected_restore_failure')):
            with self.assertRaises(RuntimeError): backup.restore(self.bundle,target,18188)
        manifest=json.loads((target/'stack.json').read_text())
        self.assertFalse(manifest['initialized']); self.assertEqual(manifest['processes'],{})
        self.assertFalse(owned(manifest,'container')['State']['Running'])
        result=subprocess.run(['sh','scripts/run_local_stack.sh','start','--state',str(target),'--port','18188','--fixture'],
                              cwd=ROOT,capture_output=True,text=True,timeout=15)
        self.assertNotEqual(result.returncode,0)

    def test_09_compatibility_and_path_metadata_rejected(self):
        for kind in ['image','migrations','path']:
            with self.subTest(kind=kind):
                bundle=self.copy('bad-'+kind); path=bundle/'backup.json'; data=json.loads(path.read_text())
                if kind=='image': data['image']='wrong'
                elif kind=='migrations': data['migrations']={}
                else: data['objects']['../../etc/hostname']=next(iter(data['objects'].values()))
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError): backup.verify_backup(bundle)


    def test_10_interrupted_initialization_never_marks_restore_ready(self):
        target=self.target('init-interrupt')
        original=backup.initialize
        def interrupted(state,port,**kwargs):
            manifest=original(state,port,**kwargs)
            self.assertFalse(manifest['initialized'])
            raise RuntimeError('injected_after_initialization')
        with patch.object(backup,'initialize',side_effect=interrupted):
            with self.assertRaises(RuntimeError): backup.restore(self.bundle,target,18188)
        manifest=json.loads((target/'stack.json').read_text())
        self.assertFalse(manifest['initialized'])
        self.assertFalse(owned(manifest,'container')['State']['Running'])

    def test_11_database_and_object_copy_share_exclusive_application_gate(self):
        bundle=ROOT/'runtime'/('backup-gate-'+self.tag); self.directories.append(bundle)
        original=backup.database_command
        checked=[]
        def observe(*args,**kwargs):
            import psycopg
            with psycopg.connect(**self.db._config,autocommit=True,connect_timeout=3) as conn:
                granted=conn.execute('SELECT pg_try_advisory_lock_shared(%s,%s)',backup.IDENTITY_GATE).fetchone()[0]
                self.assertFalse(granted)
            checked.append(True)
            return original(*args,**kwargs)
        with patch.object(backup,'database_command',side_effect=observe): backup.backup(self.source,bundle)
        self.assertEqual(checked,[True])
        backup.verify_backup(bundle)

    def test_12_valid_manifest_but_wrong_database_object_references_cannot_publish(self):
        bundle=self.copy('wrong-refs'); path=bundle/'backup.json'; data=json.loads(path.read_text())
        key=next(iter(data['objects'])); del data['objects'][key]; (bundle/'objects'/key).unlink()
        path.write_text(json.dumps(data))
        backup.verify_backup(bundle)  # files self-consistent; DB must still disagree
        target=self.target('wrong-refs')
        with self.assertRaisesRegex(ValueError,'reference_mismatch'): backup.restore(bundle,target,18188)
        manifest=json.loads((target/'stack.json').read_text())
        self.assertFalse(manifest['initialized'])
        self.assertFalse(owned(manifest,'container')['State']['Running'])

    def test_13_operator_cli_verifies_and_explains_rejection_without_secrets(self):
        result=subprocess.run(['sh','scripts/run_local_backup.sh','verify','--backup',str(self.bundle)],
                              cwd=ROOT,capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(json.loads(result.stdout)['verified'])
        result=subprocess.run(['sh','scripts/run_local_backup.sh','restore','--backup',str(self.bundle),
                               '--state',str(self.source),'--port','18187'],
                              cwd=ROOT,capture_output=True,text=True,timeout=15)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('new_restore_directory_required',result.stderr)
        for token in self.tokens.values(): self.assertNotIn(token,result.stdout+result.stderr)


if __name__=='__main__': unittest.main()
