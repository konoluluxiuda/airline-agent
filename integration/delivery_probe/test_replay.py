"""Reviewable fresh-container walkthrough. Model decisions are deterministic fixtures."""
import json
import sys
from pathlib import Path
from playwright.sync_api import expect
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'integration/container_probe'))
from test_container import ContainerFlow,OUT


class DeliveryReplay(ContainerFlow):
    def test_walkthrough(self):
        row=self.request();rid=row['id'];self.login(rid)
        self.page.locator('#run').click()
        first=self.wait_state(rid,'needs_info')
        expect(self.page.locator('#status')).to_have_text('待补充')
        self.assertEqual((first['models'],first['tools']),(1,0))
        self.page.screenshot(path=OUT/'01-needs-info.png',full_page=True)
        self.page.locator('#supplement-text').fill('复现：未使用 with TestClient(app) 上下文管理器，在上下文外发送请求。')
        self.page.locator('#supplement-submit').click()
        expect(self.page.locator('#request-revision')).to_have_text('请求修订 2')
        self.page.locator('#run').click()
        draft=self.wait_state(rid,'draft')
        expect(self.page.locator('#status')).to_have_text('待审核')
        self.assertEqual((draft['models'],draft['tools'],len(draft['runs'])),(4,2,2))
        self.assertTrue(draft['draft']['citations'])
        self.page.screenshot(path=OUT/'02-draft.png',full_page=True)
        self.page.locator('#logout').click();self.login(rid,'demo-reviewer')
        self.page.locator('#review-check').check();self.page.locator('#confirm').click()
        expect(self.page.locator('#status')).to_have_text('已确认')
        ticket=self.page.locator('#ticket-id').inner_text()
        self.page.reload();expect(self.page.locator('#ticket-id')).to_have_text(ticket)
        self.page.screenshot(path=OUT/'03-confirmed.png',full_page=True)
        trace=self.api('/requests/'+rid+'/trace')
        (OUT/'trace.json').write_text(json.dumps(trace,ensure_ascii=False,indent=2))
        final=self.api('/requests/'+rid)
        (OUT/'walkthrough.json').write_text(json.dumps({'request_id':rid,'fixture_only':True,'real_model_calls':0,
            'states':['needs_info','draft','confirmed'],'clarification_models_tools':[1,0],
            'cumulative_models_tools':[final['models'],final['tools']],'run_count':len(final['runs']),
            'ticket_persisted_after_reload':True,'version':'0.123.2','citations':final['draft']['citations'],
            'business_resume_is_new_run':True},ensure_ascii=False,indent=2))
