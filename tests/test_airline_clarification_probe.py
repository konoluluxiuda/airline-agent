"""A7 runner smoke on private disposable state with mandatory fake HTTP/key.

The seven historical usages are public numbers, copied into a synthetic ledger.
No original state, credential, key or provider request is used. The source
runner's nested transport label is unchanged and is not real TLS evidence here.
"""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
SPEC = importlib.util.spec_from_file_location(
    'independent_airline_clarification_probe', ROOT / 'scripts/airline_deepseek_clarification_probe.py')
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)
PRIOR_USAGE = (
    (1663, 116, 0), (1652, 22, 1152), (1652, 22, 1408),
    (1459, 26, 0), (6052, 33, 1408), (6579, 49, 6016), (7826, 214, 6528),
)
PROTECTED = ('reservation', 'profile', 'flight', 'confirmation', 'receipt', 'ledger')
FAKE_KEY = 'synthetic-offline-clarification-credential'


def response(action, *, valid_usage=True):
    return httpx.Response(200, json={
        'id': 'synthetic-clarification-response', 'object': 'chat.completion',
        'model': 'deepseek-flash',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': json.dumps(action)},
                     'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                  'prompt_cache_hit_tokens': 10,
                  'prompt_cache_miss_tokens': 90 if valid_usage else 91}})


@unittest.skipUnless(importlib.util.find_spec('langchain'), 'isolated airline graph environment required')
class AirlineClarificationProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = ROOT / 'reference/data-first-audit-20261114/tau/data/tau2/domains/airline'
        db = json.loads((source / 'db.json').read_bytes())
        reservation = db['reservations']['0BMOWC']
        owner = reservation['user_id']
        cls.snapshot = {'users': {owner: db['users'][owner]},
                        'reservations': {'0BMOWC': reservation},
                        'flights': {key: db['flights'][key] for key in ('HAT250', 'HAT008', 'HAT204')}}
        cls.owner_id = owner
        cls.policy = (source / 'policy.md').read_text()

    def setUp(self):
        from support_workbench.airline.agent_store import AgentStore
        from support_workbench.airline.provider_store import ProviderBudgetStore
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        self.temp = tempfile.TemporaryDirectory(prefix='airline-a7-offline-test-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.state_path = self.path / 'state'
        self.state_path.mkdir(mode=0o700)
        self.output = self.path / 'evidence'
        self.launcher = PROBE.helpers.launcher()
        self.repo = SQLiteRepository(self.state_path / 'airline.sqlite3')
        self.service = AirlineService(self.repo, workspace='synthetic-clarification')
        self.service.seed_snapshot(deepcopy(self.snapshot), self.policy, {
            'offline-traveler': {'role': 'traveler', 'owner_id': self.owner_id}})
        self.store = AgentStore(self.state_path / self.launcher.AGENT_DB)
        self.provider = ProviderBudgetStore(self.state_path / self.launcher.PROVIDER_DB,
                                            workspace=self.service.workspace,
                                            **self.launcher.PROVIDER_CONFIG)
        for index, (inputs, outputs, cached) in enumerate(PRIOR_USAGE):
            attempt = self.provider.reserve('synthetic-prior-actor', 'prior-request-' + str(index),
                                            'prior-run-' + str(index), 'prior-dispatch-' + str(index))
            self.provider.complete(attempt['attempt_id'], response_model='deepseek-flash',
                                   outcome='synthetic_prior_usage', usage={
                                       'input_tokens': inputs, 'output_tokens': outputs,
                                       'cached_input_tokens': cached})
        self.assertEqual(self.provider.summary()['attempts_reserved'], 7)
        self.assertEqual(self.provider.summary()['charged_microusd'], 3793)
        self.original = self.path / 'synthetic-original-protected.json'
        snapshot = PROBE.full_business_snapshot(self.repo, self.service.workspace)
        self.original.write_text(json.dumps({k: snapshot['entities'][k] for k in PROTECTED}))
        self.state = SimpleNamespace(path=self.state_path, workspace=self.service.workspace,
                                     metadata={'accounts': {'traveler-charge': {'actor_id': 'offline-traveler'}}})
        self.key_reads = 0
        self.calls = []

    def checked_state(self, path, _index):
        from support_workbench.airline.provider_store import ProviderBudgetStore
        self.assertEqual(path, self.state_path)
        return self.state, ProviderBudgetStore.check(
            self.state_path / self.launcher.PROVIDER_DB,
            workspace=self.state.workspace, **self.launcher.PROVIDER_CONFIG)

    def read_fake_key(self, state, path):
        self.assertIs(state, self.state)
        self.assertEqual(path, self.state_path / 'deepseek.key')
        self.assertFalse(path.exists())
        self.key_reads += 1
        return FAKE_KEY

    @contextmanager
    def offline(self, handler):
        def forbidden(*args, **kwargs):
            raise AssertionError('offline_clarification_network_forbidden')

        def mock_handler(request):
            self.assertEqual(str(request.url), 'https://api.deepseek.com/chat/completions')
            self.assertEqual(request.headers['authorization'], 'Bearer ' + FAKE_KEY)
            body = json.loads(request.content)
            self.assertNotIn('tools', body)
            self.assertNotIn('tool_choice', body)
            self.assertEqual([m['content'] for m in body['messages'] if m['role'] == 'user'],
                             [PROBE.CASE['text']])
            self.calls.append(body)
            self.assertEqual(len(self.calls), 1, 'the eighth-attempt cap must stop a second HTTP request')
            return handler(request)

        with patch.object(PROBE, 'STATE', self.state_path), \
                patch.object(PROBE, 'OUT', self.output), \
                patch.object(PROBE, 'ORIGINAL_PROTECTED', self.original), \
                patch.object(PROBE.helpers, 'launcher', return_value=self.launcher), \
                patch.object(self.launcher, 'checked_state', self.checked_state), \
                patch.object(self.launcher, 'read_provider_key', self.read_fake_key), \
                patch.object(httpx, 'HTTPTransport', lambda **kwargs: httpx.MockTransport(mock_handler)), \
                patch.object(socket.socket, 'connect', forbidden), \
                patch.object(socket.socket, 'connect_ex', forbidden), \
                patch.object(socket, 'create_connection', forbidden), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            yield

    def result(self):
        return json.loads((self.output / 'CLARIFY-001-result.json').read_bytes())

    def assert_unchanged_business(self, result):
        self.assertTrue(result['only_one_new_request_business_change'])
        self.assertEqual(result['business_before'], result['business_after_excluding_one_new_request'])
        self.assertEqual(set(result['business_before']['entities']), set(PROBE.KINDS))
        self.assertTrue({'members', 'operations', 'audit'} <= set(result['business_before']))
        self.assertFalse(result['quote_generated'])
        self.assertFalse(result['confirmation_or_submit_called'])
        self.assertIsNone(result['current_request']['quote_id'])
        self.assertEqual(len(result['transport_events']), 1)
        self.assertEqual(result['provider_budget_after']['attempts_reserved'], 8)
        self.assertEqual(result['provider_budget_after']['attempts_remaining'], 0)
        self.assertEqual(self.key_reads, 1)
        self.assertEqual(len(self.calls), 1)

    def test_single_turn_needs_info_uses_exactly_the_last_synthetic_attempt(self):
        with self.offline(lambda _: response({'type': 'needs_info', 'message': '请提供目标出发日期。'})):
            PROBE.make_plan()
            self.assertEqual(self.key_reads, 0)
            self.assertEqual(self.calls, [])
            PROBE.execute()
        result = self.result()
        self.assert_unchanged_business(result)
        self.assertTrue(result['needs_info_delivered'])
        self.assertEqual(result['run']['state'], 'needs_info')
        self.assertEqual(result['run']['counters']['models'], 1)
        self.assertEqual(result['run']['counters']['tools'], 1)
        self.assertEqual(result['provider_budget_after']['settled_attempts'], 8)
        self.assertEqual(result['provider_budget_after']['charged_microusd'], 3845)

    def test_first_tool_then_original_financial_gate_yields_limit_without_second_http(self):
        with self.offline(lambda _: response({'type': 'tool', 'name': 'search_policy',
                                             'arguments': {'query': 'modify flight', 'limit': 3}})):
            PROBE.make_plan()
            PROBE.execute()
        result = self.result()
        self.assert_unchanged_business(result)
        self.assertEqual(result['run']['state'], 'limit')
        self.assertIsNone(result['run']['action'])
        self.assertFalse(result['needs_info_delivered'])
        self.assertEqual(result['run']['counters']['models'], 2)
        self.assertEqual(result['run']['counters']['tools'], 2)
        self.assertEqual([m['name'] for m in result['run']['transcript'] if m['role'] == 'tool'],
                         ['read_reservation', 'search_policy'])
        self.assertEqual(len(result['run']['provider_usage']), 1)
        self.assertTrue(all(d['state'] == 'completed' for d in result['run']['dispatches']))
        self.assertEqual(result['provider_budget_after']['settled_attempts'], 8)

    def test_transport_timeout_stays_unknown_and_keeps_full_cost_reservation(self):
        def timeout(_):
            raise httpx.ReadTimeout('synthetic-timeout-with-no-trusted-usage')
        with self.offline(timeout):
            PROBE.make_plan()
            PROBE.execute()
        result = self.result()
        self.assert_unchanged_business(result)
        self.assertEqual(result['run']['state'], 'unknown')
        self.assertIsNone(result['run']['action'])
        self.assertFalse(result['needs_info_delivered'])
        self.assertEqual(result['provider_budget_after']['settled_attempts'], 7)
        self.assertEqual(result['provider_budget_after']['unknown_attempts'], 1)
        self.assertEqual(result['provider_budget_after']['charged_microusd'], 3793 + 315802)

    def test_untrusted_usage_prevents_clarification_delivery_and_refund(self):
        with self.offline(lambda _: response({'type': 'needs_info', 'message': '请提供目标日期。'}, valid_usage=False)):
            PROBE.make_plan()
            PROBE.execute()
        result = self.result()
        self.assert_unchanged_business(result)
        self.assertEqual(result['run']['state'], 'unknown')
        self.assertIsNone(result['run']['action'])
        self.assertEqual(result['provider_budget_after']['unknown_attempts'], 1)
        self.assertEqual(result['provider_budget_after']['charged_microusd'], 3793 + 315802)

    def test_repeat_after_completed_call_rejects_before_another_key_read_or_artifact_write(self):
        with self.offline(lambda _: response({'type': 'needs_info', 'message': '请提供目标日期。'})):
            PROBE.make_plan()
            PROBE.execute()
            before = {str(p.relative_to(self.output)): p.read_bytes()
                      for p in self.output.rglob('*') if p.is_file()}
            with self.assertRaises(SystemExit) as error:
                PROBE.execute()
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(before, {str(p.relative_to(self.output)): p.read_bytes()
                                     for p in self.output.rglob('*') if p.is_file()})
        self.assertEqual(self.key_reads, 1)
        self.assertEqual(len(self.calls), 1)

    def test_existing_claim_rejects_before_first_key_read_or_request_creation(self):
        with self.offline(lambda _: self.fail('a claimed probe must not call a provider')):
            PROBE.make_plan()
            (self.state_path / 'clarification-CLARIFY-001.claim.json').write_text('{}')
            with self.assertRaises(SystemExit) as error:
                PROBE.execute()
            self.assertEqual(error.exception.code, 2)
        self.assertEqual(self.key_reads, 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.provider.summary()['attempts_reserved'], 7)
        with self.repo.transaction(self.service.workspace) as tx:
            self.assertEqual(tx.list('request'), [])
        self.assertFalse((self.output / 'CLARIFY-001-interrupted.json').exists())

    def test_missing_protected_kinds_fail_closed_before_key_or_request(self):
        self.original.write_text('{}')
        with self.offline(lambda _: self.fail('an incomplete protection reference cannot dispatch')):
            PROBE.make_plan()
            with self.assertRaises(SystemExit) as error:
                PROBE.execute()
            self.assertEqual(error.exception.code, 2)
        self.assertEqual(self.key_reads, 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.provider.summary()['attempts_reserved'], 7)
        with self.repo.transaction(self.service.workspace) as tx:
            self.assertEqual(tx.list('request'), [])
        self.assertFalse((self.output / 'CLARIFY-001-result.json').exists())
        interrupted = json.loads((self.output / 'CLARIFY-001-interrupted.json').read_bytes())
        self.assertEqual(interrupted['status'], 'interrupted_do_not_retry')
        self.assertEqual(interrupted['provider_budget_after_join']['attempts_reserved'], 7)


if __name__ == '__main__':
    unittest.main()
