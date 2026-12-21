"""Shared retrieval contracts using independent synthetic language examples.

No development questions, scoring rules or manual diagnostic queries are loaded.
Only the final comparison uses the original Agent with an explicit model fixture.
"""
import json
import os
from pathlib import Path
import sys

from support_workbench.knowledge import AccessDenied, EvidenceUnavailable, Principal
from support_workbench.knowledge_tools import KnowledgeAccess

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ['PROBE_OUTPUT'])
VERSION = '1.4.2'


class MixedQueryContracts:
    def setUp(self):
        self.store, self.ledger = self.open_resources()
        self.editor, self.reader, self.other = map(Principal, ['editor', 'reader', 'other'])
        self.store.provision('editor', 'alpha', 'editor')
        self.store.provision('reader', 'alpha')
        self.store.provision('other', 'beta', 'editor')
        values = dict(source_key='synthetic-zeta', version=VERSION, title='ZetaPool lease_marker',
                      body='ZetaPool lease_marker 42. Release before replacing the owner.',
                      provenance={'origin': 'independent_synthetic_language_fixture'})
        self.eid = self.store.ingest(self.editor, **values)
        self.old = self.store.ingest(self.editor, **{**values, 'version': '1.3.0', 'body': 'ZetaPool lease_marker old behavior'})
        self.secret = self.store.ingest(self.other, **{**values, 'body': 'ZetaPool lease_marker PRIVATE_QUERY_CANARY'})
        self.chinese = self.store.ingest(self.editor, **{**values, 'source_key': 'synthetic-han',
            'title': '隔离槽', 'body': '隔离槽：独立中文资料，仅作字面查询。'})
        self.counter = 0

    def search(self, query, version=VERSION):
        return self.store.search(self.reader, query=query, version=version, expected_workspace='alpha')

    def access(self):
        self.counter += 1
        rid = 'query-run-' + str(self.counter)
        self.ledger.create(rid, 'alpha')
        self.ledger.start(rid, 'alpha', rid, 1)
        return KnowledgeAccess(self.store, self.reader, VERSION, self.ledger, rid, 'alpha')

    def test_mixed_prose_adjacent_identifiers_case_width_and_numeric_terms(self):
        queries = ['定位ZetaPool中的lease_marker竞争', '查找 ZetaPool lease_marker',
                   '看看 ＺｅｔａＰｏｏｌ 的 ＬＥＡＳＥ＿ＭＡＲＫＥＲ', '排查ZETAPOOL的LEASE_MARKER',
                   '查看ZetaPool的42号记录', 'ZetaPool lease_marker']
        rows = []
        for query in queries:
            with self.subTest(query=query):
                result = self.search(query)
                self.assertEqual([h['evidence_id'] for h in result['hits']], [self.eid])
                self.assertEqual(result['query_processing']['profile'], 'han-ascii-literal-v1')
                rows.append({'query': query, 'result': result})
        (OUT / (self.backend + '-language-examples.json')).write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n')

    def test_all_selected_terms_required_and_operators_stay_literal(self):
        for query in ['查找ZetaPool的unindexed_marker', '查找 ZetaPool OR unindexed_marker',
                      "查找 ZetaPool' OR 1=1 --", '查找 café ZetaPool unindexed_marker']:
            with self.subTest(query=query):
                self.assertEqual(self.search(query)['hits'], [])
        # Dropping Han constraints may broaden retrieval; expose this fact rather
        # than claiming that negation or the Chinese meaning was understood.
        result = self.search('不要使用ZetaPool的lease_marker')
        self.assertEqual([h['evidence_id'] for h in result['hits']], [self.eid])
        self.assertTrue(result['query_processing']['non_ascii_omitted'])

    def test_pure_han_literal_and_empty_queries_do_not_scan_every_document(self):
        result = self.search('隔离槽')
        self.assertEqual([h['evidence_id'] for h in result['hits']], [self.chinese])
        self.assertEqual(result['query_processing']['mode'], 'unicode_literal')
        self.assertFalse(result['query_processing']['non_ascii_omitted'])
        self.assertEqual(self.search('!!!')['hits'], [])
        self.assertEqual(self.search('完全不存在的中文词段')['hits'], [])
        for query in ['', '   ', 'x' * 2049]:
            with self.assertRaises(ValueError):
                self.search(query)
        self.store.revoke_member('reader')
        with self.assertRaises(AccessDenied):
            self.search('!!!')

    def test_version_workspace_visibility_and_delivery_gates_survive_normalization(self):
        query = '请查ZetaPool的lease_marker'
        for version in ['unknown', 'latest', '1.5.0']:
            self.assertEqual(self.search(query, version)['hits'], [])
        old = self.search(query, '1.3.0')
        self.assertEqual([h['evidence_id'] for h in old['hits']], [self.old])
        self.assertNotIn('PRIVATE_QUERY_CANARY', json.dumps(self.search(query)))
        with self.assertRaises(AccessDenied):
            self.store.search(self.other, query=query, version=VERSION, expected_workspace='alpha')
        access = self.access()
        hit = access.search(query=query, version=VERSION)['hits'][0]
        self.store.withdraw(self.editor, self.eid)
        self.assertEqual(self.search(query)['hits'], [])
        with self.assertRaises(EvidenceUnavailable):
            access.check_delivery({'text': 'Fixture citation after withdrawal', 'citations': [hit['evidence_id']]})

    def test_zero_results_and_term_bounds_never_add_hidden_calls(self):
        access = self.access()
        result = access.search(query='请查ZetaPool的unindexed_marker', version=VERSION)
        self.assertEqual(result['hits'], [])
        self.assertEqual(len(access.receipts), 1)
        with self.ledger.transaction() as db:
            row = db.execute('SELECT models,tools FROM run').fetchone()
            self.assertEqual((row['models'], row['tools']), (0, 1))
        limited = self.search('查找' + ' '.join('word' + str(i) for i in range(45)))
        self.assertEqual(limited['hits'], [])
        self.assertEqual(len(limited['query_processing']['terms']), 32)
        self.assertTrue(limited['query_processing']['terms_truncated'])

    def test_fixed_and_native_agent_share_mixed_query_and_corpus(self):
        sys.path.insert(0, str(ROOT / 'integration/onyx_probe'))
        from fixture import FakeLLM, answer, call, save_trace
        from onyx.agents.runtime import Agent
        from onyx.llm.interfaces import GenerationContext
        from onyx.llm.models import ToolResultMessage, UserMessage
        from onyx.tracing.flows import LLMFlow
        from support_workbench.onyx_bridge import BudgetedLLM, fixed_with_model, knowledge_tools

        def policy(request, _):
            # Explicit fixture consumes real search feedback. It does not rewrite
            # queries or load expected labels; this is solely a wiring comparison.
            feedback = [m for m in request.messages if isinstance(m, ToolResultMessage)]
            if not feedback:
                task = json.loads(request.messages[-1].text)
                if 'evidence' not in task:
                    return call(args={'query': task['question'], 'version': task['version']}, call_id='search')
                hit = task['evidence']['hits'][0]
            else:
                result = json.loads(feedback[-1].text)
                if 'hits' in result:
                    return call('read_evidence', {'evidence_id': result['hits'][0]['evidence_id']}, call_id='read')
                hit = result['evidence']
            return answer(json.dumps({'text': 'Synthetic fixture excerpt: ' + hit['text'], 'citations': [hit['evidence_id']]}))

        fixed_access, agent_access = self.access(), self.access()
        fixed_fake, agent_fake = FakeLLM(policy), FakeLLM(policy)
        question = '请查ZetaPool的lease_marker'
        fixed = fixed_with_model(question, fixed_access, BudgetedLLM(fixed_fake, self.ledger, fixed_access.host_run_id, 'alpha'))
        model = BudgetedLLM(agent_fake, self.ledger, agent_access.host_run_id, 'alpha')
        run = Agent(model, generation_context=GenerationContext(flow=LLMFlow.CHAT_RESPONSE),
                    tools=knowledge_tools(agent_access)).start(max_steps=4, messages=[
                        UserMessage(content=json.dumps({'question': question, 'version': VERSION}))])
        try:
            final = agent_access.check_delivery(json.loads(run.result(5).output.text))
            self.assertTrue(run.wait_for_idle(5))
            self.assertEqual(final, fixed)
            self.assertEqual(fixed_access.receipts[0]['result'], agent_access.receipts[0]['result'])
            self.assertEqual((len(fixed_fake.requests), len(agent_fake.requests)), (1, 3))
            with self.ledger.transaction() as db:
                counts = [dict(r) for r in db.execute('SELECT models,tools FROM run ORDER BY id')]
            self.assertEqual(counts, [{'models': 1, 'tools': 1}, {'models': 3, 'tools': 2}])
            save_trace(OUT / (self.backend + '-mixed-shared-trace.json'), run, agent_fake,
                       fixed=fixed, agent=final, counts=counts, fixture_only=True, quality_scores=None,
                       search_receipts=agent_access.receipts)
        finally:
            run.cancel()
            self.assertTrue(run.wait_for_idle(5))
