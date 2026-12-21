"""Real Chromium + loopback HTTP + original Onyx runtime; all model decisions fake."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest

import httpx
from playwright.sync_api import sync_playwright, expect
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ['PROBE_OUTPUT'])
sys.path[:0] = [str(ROOT / 'integration/onyx_probe'), str(ROOT / 'integration/workflow_probe'), str(ROOT / 'scripts')]
from fixture import FakeLLM
from business_policy import policy
from local_web import prepare
from support_workbench.knowledge import Principal
from support_workbench.workflow_api import create_app
from support_workbench.workflow_runtime import WorkflowRuntime


class BrowserFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='web-probe-', dir=ROOT / 'runtime')
        cls.state_dir = Path(cls.temp.name) / 'state'
        cls.workflow, hashes = prepare(cls.state_dir)
        cls.tokens = json.loads((cls.state_dir / 'access.json').read_text())
        cls.support, cls.reviewer = Principal('demo-support'), Principal('demo-reviewer')
        cls.workflow.knowledge.provision('other-reviewer', 'other-workspace')
        cls.workflow.provision_role(Principal('other-reviewer'), 'reviewer')
        cls.tokens['other-reviewer'] = secrets.token_urlsafe(32)
        hashes[hashlib.sha256(cls.tokens['other-reviewer'].encode()).hexdigest()] = 'other-reviewer'
        cls.entered, cls.release = threading.Event(), threading.Event()
        cls.transports = []
        def fixture_policy(request, context):
            if any('CANCEL_FIXTURE' in getattr(m, 'text', '') for m in request.messages):
                cls.entered.set()
                if not cls.release.wait(10):
                    raise RuntimeError('Browser cancellation fixture timeout')
            return policy(request, context)
        def factory():
            fake = FakeLLM(fixture_policy); cls.transports.append(fake); return fake
        cls.runtime = WorkflowRuntime(cls.workflow, factory)
        cls.app = create_app(cls.workflow, hashes, cls.runtime, runtime_mode='fixture')
        cls.sock = socket.socket()
        cls.sock.bind(('127.0.0.1', 0))
        cls.url = 'http://127.0.0.1:' + str(cls.sock.getsockname()[1])
        cls.server = uvicorn.Server(uvicorn.Config(cls.app, access_log=False, log_level='warning'))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets':[cls.sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started: break
            time.sleep(.02)
        if not cls.server.started: raise RuntimeError('Local test server did not start')
        cls.http = httpx.Client(base_url=cls.url, timeout=10)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()
        (OUT / 'browser-version.json').write_text(json.dumps({'chromium': cls.browser.version,
            'mode': 'fixture', 'real_model_calls': 0, 'network': 'isolated namespace with loopback only'}))

    @classmethod
    def tearDownClass(cls):
        cls.release.set()
        cls.browser.close(); cls.pw.stop(); cls.http.close()
        cls.server.should_exit = True; cls.thread.join(5); cls.sock.close()
        cls.temp.cleanup()

    def setUp(self):
        self.context = self.browser.new_context(viewport={'width':1440, 'height':1000}, locale='zh-CN')
        self.page = self.context.new_page()
        self.js_errors = []
        self.page.on('pageerror', lambda error: self.js_errors.append(str(error)))
        self.posts = []
        self.page.on('request', lambda request: self.posts.append(request.url.split(self.url)[-1]) if request.method == 'POST' else None)
        self.context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(self.url + '/') else route.abort())

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.js_errors, [], 'JavaScript runtime errors')

    def headers(self, user='demo-support'):
        return {'Authorization': 'Bearer ' + self.tokens[user]}

    def login(self, request_id=None, user='demo-support'):
        self.page.goto(self.url + ('/#request=' + request_id if request_id else '/'))
        self.page.locator('#access-token').fill(self.tokens[user])
        self.page.locator('#login-button').click()
        expect(self.page.locator('#app-view')).to_be_visible()
        if request_id:
            expect(self.page.locator('#request-short-id')).to_contain_text(request_id[:8].upper())

    def request(self, text='TestClient lifespan 测试问题'):
        return self.workflow.create(self.support, text, '0.123.2')['id']

    def draft(self):
        rid = self.request()
        attempt = self.workflow.start(self.support, rid, 1)
        hit = self.workflow.access(self.support, attempt['run_id']).search(query='TestClient lifespan', version='0.123.2')['hits'][0]
        return self.workflow.publish(self.support, attempt['run_id'], {'action':'draft',
            'text':'Use TestClient as a context manager to execute lifespan.', 'citations':[hit['evidence_id']]})

    def test_browser_create_clarify_resume_edit_review_and_reload(self):
        self.login()
        self.page.locator('#new-request').click()
        self.page.locator('#new-text').fill('在 TestClient 测试中没有找到 lifespan 初始化的应用状态。')
        self.page.locator('#create-submit').click()
        expect(self.page.locator('#request-title')).to_contain_text('没有找到')
        rid = self.page.url.split('request=')[1]
        self.page.locator('#run').click()
        expect(self.page.locator('#status')).to_have_text('待补充', timeout=15000)
        self.assertEqual(self.workflow.get(self.support, rid)['models'], 1)
        before = len(self.posts)
        self.page.reload()
        expect(self.page.locator('#status')).to_have_text('待补充')
        self.assertEqual(len(self.posts), before, 'Refresh must not dispatch a model')
        self.page.locator('#supplement-text').fill('FastAPI 0.123.2；使用 TestClient，未通过 with 上下文管理器运行测试。')
        self.page.locator('#supplement-submit').click()
        expect(self.page.locator('#request-revision')).to_have_text('请求修订 2')
        self.page.locator('#run').click()
        expect(self.page.locator('#status')).to_have_text('待审核', timeout=15000)
        self.page.locator('#draft-text').fill('人工复核：请使用 with TestClient(app) 运行 lifespan，然后在上下文内执行测试请求。')
        self.page.locator('#save-draft').click()
        expect(self.page.locator('#draft-version')).to_have_text('草稿 v2')
        expect(self.page.locator('#confirm')).to_be_disabled()
        self.page.locator('.citation').first.click()
        expect(self.page.locator('#evidence-body')).to_contain_text('with TestClient(app)')
        self.page.locator('#close-evidence').click()
        self.page.evaluate('window.scrollTo(0, 0)')
        self.page.screenshot(path=OUT / 'desktop-support.png', full_page=True)
        self.page.locator('#logout').click()
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('support-desk-token')"))
        self.login(rid, 'demo-reviewer')
        expect(self.page.locator('#draft-text')).to_have_value('人工复核：请使用 with TestClient(app) 运行 lifespan，然后在上下文内执行测试请求。')
        self.page.locator('#review-check').check()
        self.page.locator('#confirm').click()
        expect(self.page.locator('#ticket-panel')).to_be_visible()
        ticket = self.page.locator('#ticket-id').inner_text()
        self.page.reload()
        expect(self.page.locator('#ticket-id')).to_have_text(ticket)
        expect(self.page.locator('#draft-text')).to_have_attribute('readonly', '')
        state = self.workflow.get(self.reviewer, rid)
        self.assertEqual((state['models'], state['tools']), (4, 2))
        self.assertEqual(state['draft']['number'], 2)
        self.assertEqual(self.page.evaluate('Object.keys(localStorage).length'), 0)
        self.page.evaluate('window.scrollTo(0, 0)')
        self.page.screenshot(path=OUT / 'desktop-confirmed.png', full_page=True)
        self.page.set_viewport_size({'width':390, 'height':844})
        expect(self.page.locator('#compact-logout')).to_be_visible()
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        self.page.screenshot(path=OUT / 'mobile-confirmed.png', full_page=True)
        (OUT / 'browser-flow.json').write_text(json.dumps({'fixture_only':True, 'real_model_calls':0,
            'state':state, 'browser_post_paths':self.posts, 'refresh_dispatches':0}, ensure_ascii=False, indent=2))

    def test_request_content_is_text_and_mobile_logout_clears_session(self):
        text = '<img src=x onerror="window.XSS_CANARY=1"> 复现日志'
        rid = self.request(text)
        self.login(rid)
        expect(self.page.locator('#request-title')).to_have_text(text)
        self.assertEqual(self.page.locator('#messages img').count(), 0)
        self.assertIsNone(self.page.evaluate('window.XSS_CANARY'))
        self.page.set_viewport_size({'width':390, 'height':844})
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)
        self.page.locator('#compact-logout').click()
        expect(self.page.locator('#login-view')).to_be_visible()
        self.assertEqual(self.page.locator('#request-title').inner_text(), '')
        self.assertIsNone(self.page.evaluate("sessionStorage.getItem('support-desk-token')"))
        self.page.screenshot(path=OUT / 'mobile-login.png', full_page=True)

    def test_unsaved_text_survives_refresh_and_stale_edit_is_blocked(self):
        state = self.draft(); rid = state['id']
        self.login(rid)
        self.page.locator('#draft-text').fill('本地尚未保存的修改')
        self.page.locator('#refresh-detail').click()
        expect(self.page.locator('#draft-text')).to_have_value('本地尚未保存的修改')
        self.workflow.edit_draft(self.support, rid, 1, 1, {'text':'另一位支持人员保存的新版', 'citations':state['draft']['citations']})
        self.page.locator('#refresh-detail').click()
        expect(self.page.locator('#draft-conflict')).to_be_visible()
        expect(self.page.locator('#draft-text')).to_have_value('本地尚未保存的修改')
        expect(self.page.locator('#save-draft')).to_be_disabled()
        expect(self.page.locator('#confirm')).to_be_disabled()
        self.page.once('dialog', lambda dialog: dialog.accept())
        self.page.locator('#discard-draft').click()
        expect(self.page.locator('#draft-text')).to_have_value('另一位支持人员保存的新版')
        expect(self.page.locator('#draft-conflict')).to_be_hidden()

    def test_stale_confirmation_refreshes_version_and_requires_new_review(self):
        state = self.draft(); rid = state['id']
        self.login(rid, 'demo-reviewer')
        self.page.locator('#review-check').check()
        self.workflow.edit_draft(self.support, rid, 1, 1, {'text':'确认前发生的外部修改', 'citations':state['draft']['citations']})
        self.page.locator('#confirm').click()
        expect(self.page.locator('#notice')).to_contain_text('草稿版本已变化')
        expect(self.page.locator('#draft-version')).to_have_text('草稿 v2')
        expect(self.page.locator('#review-check')).not_to_be_checked()
        expect(self.page.locator('#confirm')).to_be_disabled()
        self.assertIsNone(self.workflow.get(self.reviewer, rid)['ticket'])

    def test_lost_confirmation_response_recovers_ticket_without_reposting(self):
        state = self.draft(); rid = state['id']
        self.login(rid, 'demo-reviewer')
        confirmations = []
        def lose_response(route):
            response = route.fetch()
            confirmations.append(response.status)
            route.abort('connectionreset')
        self.page.route('**/requests/' + rid + '/confirm', lose_response)
        self.page.locator('#review-check').check()
        self.page.locator('#confirm').click()
        expect(self.page.locator('#ticket-panel')).to_be_visible()
        expect(self.page.locator('#notice')).to_contain_text('连接中断')
        self.assertEqual(confirmations, [200])
        with self.workflow.ledger.transaction() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM ticket WHERE request_id=?', (rid,)).fetchone()[0], 1)
        self.assertEqual(sum(path.endswith('/confirm') for path in self.posts), 1)

    def test_older_snapshot_cannot_replace_an_observed_newer_revision(self):
        rid = self.request()
        stale = self.workflow.get(self.support, rid)
        self.login(rid)
        self.page.locator('#supplement-text').fill('新的复现方式')
        self.page.locator('#supplement-submit').click()
        expect(self.page.locator('#request-revision')).to_have_text('请求修订 2')
        self.page.route('**/requests/' + rid, lambda route: route.fulfill(json=stale))
        self.page.locator('#refresh-detail').click()
        expect(self.page.locator('#request-revision')).to_have_text('请求修订 2')
        expect(self.page.locator('#messages')).to_contain_text('新的复现方式')

    def test_running_status_cancel_and_late_response(self):
        rid = self.request('CANCEL_FIXTURE TestClient lifespan')
        self.release.clear(); self.entered.clear()
        self.login(rid)
        self.page.locator('#run').click()
        try:
            self.assertTrue(self.entered.wait(5))
            expect(self.page.locator('#status')).to_have_text('处理中', timeout=5000)
            self.page.locator('#cancel').click()
            expect(self.page.locator('#status')).to_have_text('已停止')
        finally:
            self.release.set()
        expect(self.page.locator('#run')).to_have_text('重新尝试', timeout=10000)
        self.assertEqual(len(self.workflow.get(self.support, rid)['messages']), 1)
        self.assertEqual(self.workflow.get(self.support, rid)['models'], 1)

    def test_revoked_identity_clears_visible_data_on_refresh(self):
        rid = self.request()
        self.login(rid)
        self.workflow.knowledge.revoke_member('demo-support')
        try:
            self.page.locator('#refresh-detail').click()
            expect(self.page.locator('#login-view')).to_be_visible()
            self.assertEqual(self.page.locator('#request-title').inner_text(), '')
            self.assertIsNone(self.page.evaluate("sessionStorage.getItem('support-desk-token')"))
        finally:
            self.workflow.knowledge.provision('demo-support', 'support-demo')

    def test_metadata_list_evidence_and_static_boundary(self):
        state = self.draft(); rid = state['id']; eid = state['draft']['citations'][0]
        self.assertEqual(self.http.get('/session').status_code, 401)
        session = self.http.get('/session', headers=self.headers()).json()
        self.assertEqual(session['role'], 'support')
        self.assertEqual(session['runtime_mode'], 'fixture')
        other = self.headers('other-reviewer')
        self.assertEqual(self.http.get('/requests', headers=other).json()['items'], [])
        self.assertEqual(self.http.get('/requests/' + rid + '/evidence/' + eid, headers=other).status_code, 403)
        good = self.http.get('/requests/' + rid + '/evidence/' + eid, headers=self.headers())
        self.assertIn('with TestClient(app)', good.json()['text'])
        for url in ['/', '/assets/app.js', '/assets/app.css']:
            response = self.http.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['cache-control'], 'no-store')
            self.assertIn("script-src 'self'", response.headers['content-security-policy'])
            self.assertNotIn(self.tokens['demo-support'], response.text)
        self.assertEqual(self.http.get('/runtime/web-demo/access.json').status_code, 404)
        self.assertEqual(self.http.get('/', headers={'Host':'attacker.example'}).status_code, 400)
        self.workflow.knowledge.withdraw(Principal('demo-editor'), eid)
        try:
            self.assertEqual(self.http.get('/requests/' + rid + '/evidence/' + eid, headers=self.headers()).status_code, 409)
        finally:
            corpus = json.loads((ROOT / 'data/corpus-v1.json').read_text())
            for row in corpus['records']:
                self.workflow.knowledge.ingest(Principal('demo-editor'), **row)


if __name__ == '__main__':
    unittest.main()
