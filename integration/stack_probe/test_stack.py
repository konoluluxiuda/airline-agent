"""Actual local launcher, PostgreSQL, two Workers, HTTP and Chromium.

Fixtures only. Worker suspension and lease edits are explicit fault injections.
The private test deployment is removed; ordinary launcher stop retains data.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest
from uuid import uuid4

import httpx
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'src')]
from local_stack import owned, alive
from run_postgres_probe import command, remove_private_state
from support_workbench.postgres import PostgresDatabase
from support_workbench.tasks import TaskQueue, QueuedWorkflow
from support_workbench.knowledge import Principal

OUT = Path(os.environ['PROBE_OUTPUT'])


class StackFlow(unittest.TestCase):
    port = 18183
    @classmethod
    def launch(cls, action):
        result = subprocess.run(['sh', 'scripts/run_local_stack.sh', action, '--state', str(cls.state),
                                 '--port', str(cls.port), '--fixture'], cwd=ROOT, capture_output=True, text=True, timeout=60)
        if result.returncode:
            raise RuntimeError('stack_' + action + '_failed: ' + result.stderr)
        return json.loads(result.stdout)

    @classmethod
    def manifest(cls):
        return json.loads((cls.state / 'stack.json').read_text())

    @classmethod
    def setUpClass(cls):
        cls.state = ROOT / 'runtime' / ('stack-probe-' + uuid4().hex[:12])
        cls.addClassCleanup(cls.clean)
        cls.started = cls.launch('start')
        cls.tokens = json.loads((cls.state / 'access.json').read_text())
        cls.db = PostgresDatabase(cls.state / 'postgres.json')
        cls.queue = TaskQueue(cls.db)
        cls.url = 'http://127.0.0.1:' + str(cls.port)
        cls.http = httpx.Client(base_url=cls.url, trust_env=False, timeout=8)
        cls.addClassCleanup(cls.http.close)
        cls.pw = sync_playwright().start(); cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(); cls.addClassCleanup(cls.browser.close)

    @classmethod
    def clean(cls):
        if not (cls.state / 'stack.json').exists(): return
        manifest = cls.manifest()
        cls.launch('stop')
        owned(manifest, 'container'); owned(manifest, 'volume')
        command('docker', 'rm', manifest['container'])
        command('docker', 'volume', 'rm', manifest['volume'])
        remove_private_state(cls.state, manifest['container'])
        (OUT / 'cleanup.json').write_text(json.dumps({'container_removed': True, 'volume_removed': True,
            'private_state_removed': not cls.state.exists(), 'first_project_used': False}))

    def setUp(self):
        self.ctx = self.browser.new_context(viewport={'width':1440, 'height':1050}, locale='zh-CN')
        self.page = self.ctx.new_page()
        self.errors = []; self.posts = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.on('request', lambda request: self.posts.append(request.url) if request.method == 'POST' else None)
        self.ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(self.url + '/') else route.abort())

    def tearDown(self):
        self.workers(signal.SIGCONT)
        self.ctx.close()
        self.assertEqual(self.errors, [])

    def workers(self, sig):
        for key, receipt in self.manifest()['processes'].items():
            if key.startswith('worker') and alive(receipt): os.kill(receipt['pid'], sig)

    def api(self, path, body=None, user='demo-support'):
        response = self.http.request('POST' if body is not None else 'GET', path,
            headers={'Authorization': 'Bearer ' + self.tokens[user]}, **({'json':body} if body is not None else {}))
        response.raise_for_status()
        return response.json()

    def request(self, full=False):
        row = self.api('/requests', {'text':'TestClient lifespan 状态问题', 'version':'0.123.2'})
        if full:
            row = self.api('/requests/' + row['id'] + '/supplements', {'revision':1, 'text':'未使用 with TestClient(app) 上下文。'})
        return row

    def login(self, rid, user='demo-support'):
        self.page.goto(self.url + '/#request=' + rid)
        self.page.locator('#access-token').fill(self.tokens[user]); self.page.locator('#login-button').click()
        expect(self.page.locator('#request-short-id')).to_contain_text(rid[:8].upper())
        expect(self.page.locator('#mode-label')).to_contain_text('持久队列')

    def wait_state(self, rid, wanted):
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            row = self.api('/requests/' + rid)
            if row['state'] == wanted: return row
            time.sleep(.1)
        self.fail('state did not reach ' + wanted)

    def test_01_queue_reload_cancel_without_dispatch(self):
        self.workers(signal.SIGSTOP)
        row = self.request(); rid = row['id']; self.login(rid)
        self.page.locator('#run').click(); expect(self.page.locator('#status')).to_have_text('排队中')
        before = len(self.posts); self.page.reload()
        expect(self.page.locator('#status')).to_have_text('排队中')
        self.assertEqual(len(self.posts), before)
        self.assertEqual(len(self.api('/requests/' + rid)['tasks']), 1)
        self.page.screenshot(path=OUT / 'queued.png', full_page=True)
        self.page.locator('#cancel').click(); expect(self.page.locator('#status')).to_have_text('已停止')
        row = self.api('/requests/' + rid)
        self.assertEqual((row['models'], row['tools'], len(row['runs'])), (0, 0, 0))
        self.assertEqual(row['tasks'][0]['state'], 'cancelled')

    def test_02_lost_enqueue_response_reload_does_not_resubmit(self):
        self.workers(signal.SIGSTOP)
        rid = self.request()['id']; self.login(rid)
        def lost(route):
            response = route.fetch()
            self.assertEqual(response.status, 202)
            route.abort()
        self.page.route('**/requests/' + rid + '/tasks', lost)
        self.page.locator('#run').click()
        expect(self.page.locator('#notice')).to_contain_text('不会自动重发')
        self.page.reload(); expect(self.page.locator('#status')).to_have_text('排队中')
        self.assertEqual(sum(url.endswith('/tasks') for url in self.posts), 1)
        self.assertEqual(len(self.api('/requests/' + rid)['tasks']), 1)
        self.page.locator('#cancel').click(); expect(self.page.locator('#status')).to_have_text('已停止')

    def test_03_two_workers_draft_review_and_refresh(self):
        self.workers(signal.SIGSTOP)
        rows = [self.request(full=True) for _ in range(2)]
        for row in rows: self.api('/requests/' + row['id'] + '/tasks', {'revision':2})
        self.workers(signal.SIGCONT)
        results = [self.wait_state(row['id'], 'draft') for row in rows]
        owners = []
        for row in results:
            self.assertEqual((row['models'], row['tools']), (3, 2))
            task = self.api('/tasks/' + row['tasks'][0]['id'])
            self.assertEqual(task['state'], 'succeeded'); owners.append(task['owner'])
        self.assertEqual(len(set(owners)), 2)
        rid = results[0]['id']; self.login(rid, 'demo-reviewer')
        self.page.locator('#review-check').check(); self.page.locator('#confirm').click()
        expect(self.page.locator('#status')).to_have_text('已确认')
        ticket = self.page.locator('#ticket-id').inner_text()
        before = len(self.posts); self.page.reload()
        expect(self.page.locator('#ticket-id')).to_have_text(ticket)
        self.assertEqual(len(self.posts), before)
        self.page.screenshot(path=OUT / 'confirmed.png', full_page=True)
        (OUT / 'two-workers.json').write_text(json.dumps({'owners': owners, 'fixture_only': True,
            'real_model_calls': 0, 'counts_per_request': {'models':3, 'tools':2}, 'ticket_persisted':True}))

    def test_04_restart_queue_and_unknown_receipt(self):
        self.workers(signal.SIGSTOP)
        unknown = self.request(); waiting = self.request()
        self.api('/requests/' + unknown['id'] + '/tasks', {'revision':1})
        claim = self.queue.claim('fault-injection-owner')
        self.assertEqual(claim['context']['request_id'], unknown['id'])
        QueuedWorkflow(self.db, claim).ledger.reserve(claim['run_id'], 'support-demo', 'unknown-stack-probe', 'models')
        self.api('/requests/' + waiting['id'] + '/tasks', {'revision':1})
        # Fault injection accelerates lease expiry; this is not a real 10 s wait.
        with self.db.transaction(workspace='support-demo') as db:
            db.execute('UPDATE task SET lease_until=0 WHERE id=?', (claim['task_id'],))
        before = self.manifest()
        stopped = self.launch('stop')
        self.assertFalse(stopped['database_running']); self.assertFalse(any(stopped['processes'].values()))
        self.assertTrue((self.state / 'access.json').is_file())
        started = self.launch('start')
        self.assertTrue(all(started['processes'].values()))
        self.assertEqual(self.manifest()['volume'], before['volume'])
        self.assertTrue(json.loads((self.state / 'access.json').read_text()) == self.tokens, 'Credentials must survive restart')
        row = self.wait_state(unknown['id'], 'failed')
        self.assertEqual((row['models'], len(row['runs']), len(row['tasks'])), (1, 1, 1))
        self.assertEqual(row['tasks'][0]['attempts'], 1)
        with self.db.transaction() as db:
            self.assertEqual(db.execute("SELECT status FROM dispatch WHERE id='unknown-stack-probe'").fetchone()[0], 'reserved_unknown')
        self.wait_state(waiting['id'], 'needs_info')
        self.login(unknown['id']); expect(self.page.locator('#status')).to_have_text('运行失败')
        expect(self.page.locator('#tasks-panel')).to_contain_text('执行失败')
        expect(self.page.locator('#tasks-panel')).to_contain_text('未自动重放')
        self.page.screenshot(path=OUT / 'recovered-failure.png', full_page=True)
        (OUT / 'restart.json').write_text(json.dumps({'queued_survived':True, 'credentials_reused_within_second_project':True,
            'unknown_dispatch_counted_not_replayed':True, 'forced_lease_expiry':True, 'real_model_calls':0}))

    def test_05_start_idempotent_and_missing_fixture_rejected(self):
        before = self.manifest()['processes']
        self.launch('start')
        self.assertEqual(self.manifest()['processes'], before)
        result = subprocess.run(['sh', 'scripts/run_local_stack.sh', 'start', '--state', str(self.state), '--port', str(self.port)],
                                 cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.manifest()['processes'], before)

    def test_06_running_cancel_and_revised_queue_refresh(self):
        self.workers(signal.SIGSTOP)
        rid = self.request()['id']
        self.api('/requests/' + rid + '/tasks', {'revision':1})
        claim = self.queue.claim('held-before-dispatch-fixture')
        self.assertEqual(claim['context']['request_id'], rid)
        self.login(rid)
        expect(self.page.locator('#status')).to_have_text('处理中')
        self.page.locator('#cancel').click()
        expect(self.page.locator('#status')).to_have_text('已停止')
        self.page.locator('#supplement-text').fill('补充：未使用 with 上下文。')
        self.page.locator('#supplement-submit').click()
        expect(self.page.locator('#request-revision')).to_have_text('请求修订 2')
        self.page.locator('#run').click()
        expect(self.page.locator('#status')).to_have_text('排队中')
        self.page.locator('#supplement-text').fill('补充新版本的请求上下文。')
        self.page.locator('#supplement-submit').click()
        expect(self.page.locator('#request-revision')).to_have_text('请求修订 3')
        self.page.reload(); expect(self.page.locator('#status')).to_have_text('待分析')
        row = self.api('/requests/' + rid)
        self.assertEqual([task['state'] for task in row['tasks']], ['cancelled', 'cancelled'])
        self.assertEqual((row['models'], row['tools']), (0, 0))


if __name__ == '__main__':
    unittest.main()
