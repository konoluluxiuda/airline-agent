"""Real Chromium + fresh full stack, including inherited business flow checks."""
import base64
import json
import os
import re
from pathlib import Path
import signal
import sys
import time
from uuid import uuid4

from playwright.sync_api import expect

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'integration/stack_probe'))
import test_stack as stack
from support_workbench.knowledge import Principal
from support_workbench.imports import Imports
from support_workbench.objects import LocalObjects


class LibraryFlow(stack.StackFlow):
    port=18185

    def importer(self,sig):
        receipt=self.manifest()['processes']['import_worker']
        if stack.alive(receipt):os.kill(receipt['pid'],sig)

    def tearDown(self):
        self.importer(signal.SIGCONT)
        super().tearDown()

    def library(self,user='demo-editor',job_id=None):
        self.page.goto(self.url+'/#view=library'+('&import='+job_id if job_id else ''))
        self.page.locator('#access-token').fill(self.tokens[user]);self.page.locator('#login-button').click()
        expect(self.page.locator('#library-view')).to_be_visible()
        expect(self.page.locator('#user-role')).to_have_text('资料管理员' if user=='demo-editor' else '支持人员')

    def upload(self,content=b'Lifecycle TestClient fixture',source=None,title='TestClient 操作指南',version='0.123.2'):
        source=source or 'guide-'+uuid4().hex[:8]
        self.page.locator('#upload-title').fill(title)
        self.page.locator('#upload-source').fill(source)
        self.page.locator('#upload-version').fill(version)
        self.page.locator('#upload-file').set_input_files({'name':'guide.md','mimeType':'text/markdown','buffer':content})
        self.page.locator('#upload-submit').click()
        return source

    def selected_import(self):
        expect(self.page.locator('#upload-submit')).to_be_enabled(timeout=15000)
        expect(self.page).to_have_url(re.compile(r'[#&]import=[a-f0-9-]{36}'))
        return self.page.evaluate("new URLSearchParams(location.hash.slice(1)).get('import')")

    def import_state(self,job_id,wanted):
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            result=self.api('/imports/'+job_id,user='demo-editor')
            if result['state']==wanted:return result
            time.sleep(.1)
        self.fail('import did not reach '+wanted)

    def test_07_editor_upload_preview_download_and_member_controls(self):
        self.library()
        body='# 使用说明\n\nTestClient lifespan fixture.\n<script>window.importInjected=true</script>'
        self.upload(body.encode(),title='生命周期 <img src=x onerror=alert(1)>')
        job_id=self.selected_import()
        self.import_state(job_id,'succeeded')
        expect(self.page.locator('#import-status')).to_have_text('导入完成',timeout=15000)
        expect(self.page.locator('#import-download')).to_be_enabled()
        self.page.locator('#import-preview').click()
        expect(self.page.locator('#import-preview-body')).to_have_text(body)
        self.assertIsNone(self.page.evaluate('window.importInjected'))
        self.page.locator('#close-import-preview').click()
        with self.page.expect_download() as event:self.page.locator('#import-download').click()
        self.assertEqual(Path(event.value.path()).read_bytes(),body.encode())
        self.page.screenshot(path=stack.OUT/'library-editor.png',full_page=True)
        headers={'Authorization':'Bearer '+self.tokens['demo-editor']}
        self.assertEqual(self.http.get('/requests',headers=headers).status_code,403)
        self.page.locator('#logout').click()
        expect(self.page.locator('#import-title')).to_have_text('')
        self.library('demo-support',job_id)
        expect(self.page.locator('#upload-form')).to_be_hidden()
        expect(self.page.locator('#import-withdraw')).to_be_hidden()
        expect(self.page.locator('#import-download')).to_be_enabled()
        self.page.screenshot(path=stack.OUT/'library-reader.png',full_page=True)
        self.page.set_viewport_size({'width':390,'height':844})
        self.page.screenshot(path=stack.OUT/'library-mobile.png',full_page=True)
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'),390)

    def test_08_queue_refresh_cancel_and_retry_without_browser_auto_post(self):
        self.importer(signal.SIGSTOP)
        self.library();self.upload()
        job_id=self.selected_import();expect(self.page.locator('#import-status')).to_have_text('等待解析')
        before=len(self.posts);self.page.reload()
        expect(self.page.locator('#import-status')).to_have_text('等待解析')
        self.assertEqual(len(self.posts),before)
        self.page.locator('#import-cancel').click()
        expect(self.page.locator('#import-status')).to_have_text('已取消')
        self.importer(signal.SIGCONT)
        self.assertEqual(self.api('/imports/'+job_id,user='demo-editor')['attempts'],0)

    def test_09_replacement_old_visible_until_ready_then_withdraw(self):
        self.library();source=self.upload(b'old lifecycle marker')
        old=self.selected_import();self.import_state(old,'succeeded')
        expect(self.page.locator('#import-status')).to_have_text('导入完成')
        self.importer(signal.SIGSTOP)
        self.page.locator('#import-update').click()
        expect(self.page.locator('#upload-source')).to_have_value(source)
        self.upload(b'new lifecycle marker',source=source)
        fresh=self.selected_import();self.assertNotEqual(fresh,old)
        old_response=self.http.get('/imports/'+old+'/original',headers={'Authorization':'Bearer '+self.tokens['demo-support']})
        self.assertEqual(old_response.content,b'old lifecycle marker')
        self.importer(signal.SIGCONT);self.import_state(fresh,'succeeded')
        expect(self.page.locator('#import-status')).to_have_text('导入完成')
        expect(self.page.locator('#import-history')).to_contain_text('修订 2')
        old_response=self.http.get('/imports/'+old+'/original',headers={'Authorization':'Bearer '+self.tokens['demo-support']})
        self.assertEqual(old_response.status_code,404)
        self.page.once('dialog',lambda dialog:dialog.accept())
        self.page.locator('#import-withdraw').click()
        expect(self.page.locator('#import-visibility')).to_contain_text('已撤回')
        expect(self.page.locator('#import-download')).to_be_disabled()
        response=self.http.get('/imports/'+fresh+'/original',headers={'Authorization':'Bearer '+self.tokens['demo-support']})
        self.assertEqual(response.status_code,404)
        self.page.screenshot(path=stack.OUT/'library-withdrawn.png',full_page=True)

    def test_10_lost_upload_response_keeps_idempotency_key_on_explicit_retry(self):
        self.importer(signal.SIGSTOP);self.library()
        lost=[]
        def drop(route):
            if route.request.method!='POST':route.continue_();return
            response=route.fetch();lost.append(response.json()['id']);route.abort()
        self.page.route('**/imports',drop)
        source=self.upload(source='lost-'+uuid4().hex[:8])
        expect(self.page.locator('#library-notice')).to_contain_text('尚未确认')
        self.assertEqual(len(lost),1)
        before=len(self.posts);self.page.reload()
        expect(self.page.locator('#upload-pending')).to_be_visible()
        self.assertEqual(len(self.posts),before)
        self.page.unroute('**/imports',drop)
        self.upload(source=source)
        self.assertEqual(self.selected_import(),lost[0])
        with self.db.transaction() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM import_job WHERE source_key=?',(source,)).fetchone()[0],1)

    def test_11_invalid_encoding_and_oversized_input_have_clear_feedback(self):
        self.library();self.upload(b'\xff')
        job_id=self.selected_import();self.import_state(job_id,'failed')
        expect(self.page.locator('#import-status')).to_have_text('导入失败')
        expect(self.page.locator('#import-reason')).to_contain_text('UTF-8')
        before=len(self.posts)
        self.upload(b'x'*256001)
        expect(self.page.locator('#library-notice')).to_contain_text('256,000')
        self.assertEqual(len(self.posts),before)

    def test_12_restart_preserves_original_queue_and_editor_credentials(self):
        self.importer(signal.SIGSTOP);self.library();self.upload(b'restart original marker')
        job_id=self.selected_import()
        before=self.manifest();tokens=dict(self.tokens)
        stopped=self.launch('stop');self.assertFalse(any(stopped['processes'].values()))
        self.assertTrue((self.state/'objects'/'.binding').exists())
        started=self.launch('start');self.assertTrue(started['processes']['import_worker'])
        self.assertEqual(self.manifest()['volume'],before['volume'])
        self.assertEqual(json.loads((self.state/'access.json').read_text()),tokens)
        self.import_state(job_id,'succeeded');self.page.reload()
        expect(self.page.locator('#import-status')).to_have_text('导入完成',timeout=15000)
        with self.page.expect_download() as event:self.page.locator('#import-download').click()
        self.assertEqual(Path(event.value.path()).read_bytes(),b'restart original marker')
        (stack.OUT/'imports-restart.json').write_text(json.dumps({'queue_and_original_retained':True,'editor_credentials_preserved':True,'real_model_calls':0}))

    def test_13_scoped_listing_history_and_cursor_reject_other_workspace(self):
        self.queue.workflow.knowledge.provision('outside-editor','outside','editor')
        imports=Imports(self.db,LocalObjects(self.state/'objects'))
        other=imports.submit(Principal('outside-editor'),content=b'private foreign marker',filename='secret.txt',
            source_key='outside-source',version='1',title='outside-private-title',idempotency_key='outside')
        headers={'Authorization':'Bearer '+self.tokens['demo-support']}
        response=self.http.get('/imports',headers=headers)
        self.assertNotIn('outside-private-title',response.text)
        for suffix in ['?before='+other['id'],'?source_job='+other['id'],'/'+other['id'],'/'+other['id']+'/original']:
            self.assertEqual(self.http.get('/imports'+suffix,headers=headers).status_code,404)
        self.library('demo-support')
        self.assertNotIn('outside-private-title',self.page.locator('#library-view').inner_text())

    def test_14_stale_withdraw_does_not_remove_new_submission(self):
        self.library();source=self.upload(b'stale original')
        first=self.selected_import();self.import_state(first,'succeeded')
        expect(self.page.locator('#import-status')).to_have_text('导入完成')
        injected=[]
        def replace_on_withdraw(route):
            newer=self.api('/imports',{'filename':'new.txt','source_key':source,'version':'0.123.2',
                'title':'New title','idempotency_key':'new-'+uuid4().hex,'content_base64':base64.b64encode(b'new private version').decode()},user='demo-editor')
            injected.append(newer['id']);route.continue_()
        self.page.route('**/imports/*/withdraw',replace_on_withdraw)
        self.page.once('dialog',lambda dialog:dialog.accept());self.page.locator('#import-withdraw').click()
        expect(self.page.locator('#library-notice')).to_contain_text('资料已被更新')
        self.import_state(injected[0],'succeeded')
        response=self.http.get('/imports/'+injected[0]+'/original',headers={'Authorization':'Bearer '+self.tokens['demo-support']})
        self.assertEqual(response.content,b'new private version')

    def test_15_late_original_response_after_logout_cannot_reopen_preview(self):
        self.library();self.upload(b'late private original')
        job_id=self.selected_import();self.import_state(job_id,'succeeded')
        expect(self.page.locator('#import-preview')).to_be_enabled(timeout=15000)
        held=[]
        def delay(route):held.append((route,route.fetch()))
        self.page.route('**/imports/*/original',delay)
        self.page.locator('#import-preview').click()
        deadline=time.monotonic()+3
        while not held and time.monotonic()<deadline:self.page.wait_for_timeout(50)
        self.assertTrue(held)
        self.page.locator('#logout').click()
        held[0][0].fulfill(response=held[0][1])
        self.page.wait_for_timeout(100)
        expect(self.page.locator('#import-preview-dialog')).not_to_be_visible()
        expect(self.page.locator('#import-preview-body')).to_have_text('')
        expect(self.page.locator('#import-title')).to_have_text('')
