"""Exercise the Chinese live path with the real protocol and local HTTP mocks."""
import hashlib
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx

import test_airline_chinese_review as fixtures
from airline_chinese_live import ChineseLiveController, ConversationRouter
from airline_chinese_web import ChineseAgentStore, chinese_app
from support_workbench.airline.deepseek_provider import DeepSeekAdapter
from support_workbench.airline.provider_store import ProviderBudgetStore


class ChineseLiveTest(unittest.TestCase):
    def test_decision_query_change_and_unknown_share_a_bounded_ledger(self):
        source = fixtures.ChineseHostReview('test_explicit_basic_target_never_becomes_regular_economy')
        fixtures.ChineseHostReview.setUpClass()
        source.setUp()
        self.addCleanup(source.doCleanups)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o700)
            budget = ProviderBudgetStore(root / 'budget.sqlite3', workspace=source.service.workspace,
                                         max_attempts=8, max_cost_microusd=3_000_000)
            graph = ChineseAgentStore(root / 'agent.sqlite3')
            calls = []
            turns = root / 'turns.sqlite3'
            ConversationRouter.prepare(turns)

            def mock_provider(request):
                messages = json.loads(request.content)['messages']
                calls.append(messages)
                user = next(m['content'] for m in messages if m['role'] == 'user')
                scenario = any('单轮决策器' in (m['content'] or '') for m in messages if m['role'] == 'system')
                if scenario:
                    if '超时' in user:
                        raise httpx.ReadTimeout('mock timeout')
                    if '多少钱' in user:
                        decision = {'intent': 'preview', 'target_date': '2024-05-16',
                                    'flight_number': 'HAT008', 'cabin': 'economy'}
                    elif '卡' in user and '有哪些' in user:
                        decision = {'intent': 'payment_methods'}
                    else:
                        decision = {'intent': 'change'}
                    action = {'type': 'answer', 'message': json.dumps(decision)}
                else:
                    feedback = next((m for m in reversed(messages)
                                     if (m.get('content') or '').startswith('HOST TOOL FEEDBACK DATA')), None)
                    if feedback is None:
                        action = {'type': 'tool', 'name': 'search_policy', 'arguments': {'query': 'flight change'}}
                    elif '"tool":"search_policy"' in feedback['content']:
                        action = {'type': 'tool', 'name': 'search_flights',
                                  'arguments': {'target_date': '2024-05-16', 'cabin': 'economy'}}
                    elif '"tool":"search_flights"' in feedback['content']:
                        action = {'type': 'tool', 'name': 'quote_change',
                                  'arguments': {'target_date': '2024-05-16', 'target_flight_number': 'HAT008',
                                                'cabin': 'economy', 'payment_id': 'gift_card_1617909'}}
                    else:
                        quote = json.loads(feedback['content'].split('\n', 1)[1])['result']['data']
                        action = {'type': 'proposal', 'message': '请核对方案。', 'quote_id': quote['quote_id']}
                return httpx.Response(200, json={'id': 'mock-response', 'object': 'chat.completion',
                    'model': 'deepseek-flash', 'choices': [{'index': 0, 'finish_reason': 'stop',
                        'message': {'role': 'assistant', 'content': json.dumps(action)}}],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                              'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90}})

            def factory():
                return DeepSeekAdapter('local-test-only', transport=httpx.MockTransport(mock_provider),
                                       protocol='single_action_json')

            controller = ChineseLiveController(source.service, graph, budget, policy_index=source.index,
                                               live_enabled=True, adapter_factory=factory,
                                               action_protocol='single_action_json')
            router = ConversationRouter(turns, source.service, controller, factory)
            tokens = {hashlib.sha256(value.encode()).hexdigest(): value for value in ('owner', 'other')}
            with TestClient(chinese_app(source.service, tokens, controller, router)) as client:
                client.headers['Authorization'] = 'Bearer owner'
                order_path = '/reservations/0BMOWC'
                request_path = '/requests/' + source.request_id
                before = client.get(request_path).json()
                first = {'turn_key': str(uuid4()), 'reservation_id': '0BMOWC',
                         'text': '如果改到2024年5月16日需要多少钱'}
                route = '/conversation-decisions'
                decision = client.post(route, json=first).json()
                self.assertEqual(decision.get('state'), 'ready', decision)
                self.assertEqual(decision['decision']['intent'], 'preview')
                self.assertEqual(client.get(order_path + '/change-preview', params={
                    'target_date': '2024-05-16', 'flight_number': 'HAT008'}).json()['delta_cents'], 4200)
                self.assertEqual(client.post(route, json=first).json(), decision)
                self.assertEqual(client.get(route + '/' + first['turn_key']).json(), decision)
                self.assertEqual(client.get(route + '/' + first['turn_key'],
                    headers={'Authorization': 'Bearer other'}).json(), {'state': 'absent'})
                self.assertEqual(len(calls), 1)
                self.assertEqual(client.get(request_path).json(), before)
                self.assertEqual(client.get(request_path + '/agent-runs/current').json()['request_budget'], {'models': 0, 'tools': 0})
                self.assertEqual(client.post(route, json={**first, 'turn_key': str(uuid4()), 'text': '有哪些卡'}).json()['decision']['intent'], 'payment_methods')
                self.assertEqual(client.post(route, json={**first, 'turn_key': str(uuid4()), 'text': source.intent}).json()['decision']['intent'], 'change')
                self.assertEqual(client.get(request_path).json(), before)
                run = client.post(request_path + '/agent-runs', json={'revision': 1, 'start_key': 'apply-test'}).json()
                self.assertIn('run_id', run, run)
                for _ in range(100):
                    run = client.get('/agent-runs/' + run['run_id']).json()
                    if run['state'] != 'running':
                        break
                    time.sleep(.02)
                self.assertEqual(run['state'], 'proposal_ready', run)
                self.assertEqual(client.get('/quotes/' + run['action']['quote_id']).json()['proposal']['delta_cents'], 4200)
                self.assertIsNone(source.service.receipt_for_quote(source.owner, run['action']['quote_id'])['receipt'])
                duplicate = client.post(request_path + '/agent-runs', json={'revision': 1, 'start_key': 'second-tab'}).json()
                self.assertEqual(duplicate['run_id'], run['run_id'])
                uncertain = {**first, 'turn_key': str(uuid4()), 'text': '超时'}
                self.assertEqual(client.post(route, json=uncertain).json(), {'state': 'unknown'})
                self.assertEqual(client.post(route, json=uncertain).json(), {'state': 'unknown'})
                self.assertEqual(client.post(route, json={**first, 'turn_key': str(uuid4())}).json(), {'state': 'limit'})
                self.assertEqual(len(calls), 8)
            self.assertEqual(budget.summary()['settled_attempts'], 7)
            self.assertEqual(budget.summary()['unknown_attempts'], 1)
            with closing(sqlite3.connect(turns)) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM turns').fetchone()[0], 5)
