import json
import unittest

from support_workbench.airline.context_runtime import BudgetedAgentController
from support_workbench.airline.context_budget import ArtifactStore, ContextBudgetManager
from support_workbench.airline.policy_index import PolicyIndex
from tests import test_airline_agent_runtime as runtime


def history():
    messages = [dict(role='system', content='只读'), dict(role='user', content='改签')]
    for i in range(4):
        result = dict(tool='search', status='ok', data=dict(
            reservation_id='R', version=2, cabin='economy', origin='A', destination='B',
            party_size=2, quote_id=f'q{i}', delta_cents=123, expires_at=789,
            evidence_id=f'e{i}', flight_number='HAT008', section='退改', text='票' * 600))
        messages.extend([dict(role='assistant', content='', tool_calls=[dict(id=str(i))]),
                         dict(role='tool', tool_call_id=str(i), content=result)])
    return messages


def size(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


class BudgetTests(unittest.TestCase):
    def test_normal_identity_and_threshold(self):
        messages = history()
        manager = ContextBudgetManager(inline_tool_bytes=size(messages[-1]['content']))
        view, stats = manager.prepare(messages, run_id='r')
        self.assertIs(messages, view)
        self.assertEqual(stats['watermark'], 'normal')
        self.assertEqual(stats['effective_bytes'], size(messages))
        with self.assertRaises(TypeError):
            stats['watermark'] = 'x'

    def test_external_artifact_and_eviction(self):
        store = ArtifactStore(max_entries=2)
        manager = ContextBudgetManager(inline_tool_bytes=512, artifact_store=store)
        messages = history()
        view, stats = manager.prepare(messages, run_id='r')
        self.assertEqual(stats['compacted_tools'], 4)
        item = view[-1]['content']
        self.assertEqual(store.get(**item['artifact_ref']), messages[-1]['content'])
        self.assertIsNone(store.get('r', '0'))
        self.assertIsNone(store.get('other', '3'))
        self.assertEqual(item['flights'][0]['flight_number'], 'HAT008')
        self.assertIn('退改', item['policy_sections'])
        self.assertEqual(item['seen_quotes'][0]['delta_cents'], 123)
        self.assertEqual(item['evidence_ids'], ['e3'])

    def test_trim_older_tools(self):
        messages = history()
        manager = ContextBudgetManager(budget_bytes=size(messages) * 100 // 85)
        view, stats = manager.prepare(messages, run_id='r')
        self.assertEqual(stats['watermark'], 'trim_tool_outputs')
        self.assertEqual(stats['compacted_tools'], 3)
        self.assertEqual(view[-2:], messages[-2:])
        self.assertEqual(view[3]['content']['quote_id'], 'q0')

    def test_summarize_pairs(self):
        messages = history()
        view, stats = ContextBudgetManager(size(messages)).prepare(messages, run_id='r')
        self.assertEqual(stats['watermark'], 'summarize_history')
        self.assertEqual(view[:2], messages[:2])
        self.assertEqual(view[3:], messages[-4:])
        self.assertEqual(view[2]['role'], 'system')
        facts = json.loads(view[2]['content'])['observed_tools']
        self.assertEqual(facts[0]['reservations'][0]['route'], ['A', 'B'])
        self.assertEqual(facts[1]['seen_quotes'][0]['expires_at'], 789)
        self.assertIn('e0', stats['preserved_ids'])
        self.assertEqual(stats['compacted_turns'], 2)


class RuntimeBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime.AirlineAgentRuntime.setUpClass()

    def setUp(self):
        self.host = runtime.AirlineAgentRuntime()
        self.addCleanup(self.host.doCleanups)
        self.host.setUp()

    def execute(self, manager, runner=None, **options):
        host = self.host
        controller = BudgetedAgentController(
            host.service, host.store, context_manager=manager, graph_runner=runner,
            policy_index=PolicyIndex.load() if runner is None else None, **options)
        host.controllers.append(controller)
        request = host.request('modify flight reservation 2024-05-16 HAT008 economy gift_card_1617909')
        run = controller.start(host.owner, request['request_id'], 1, 'start')
        return host.wait(controller, run['run_id'])

    def test_exceeded_before_dispatch(self):
        def runner(messages, definitions, model, tool):
            model(messages + [dict(role='user', content='超' * 41000)], definitions)
        run = self.execute(ContextBudgetManager(), runner)
        self.assertEqual(run['state'], 'failed')
        self.assertEqual(run['context_telemetry']['watermark'], 'exceeded')
        self.assertEqual(run['model_calls'], 0)

    def test_compressible_raw_overflow_never_dispatches(self):
        manager = ContextBudgetManager(budget_bytes=200_000)
        calls = []

        def runner(messages, definitions, model, tool):
            pair = history()[-2:]
            pair[-1]['content']['data']['text'] = '票' * 41000
            model(messages + pair, definitions)

        run = self.execute(manager, runner, model_factory=lambda: lambda *args: calls.append(args))
        stats = run['context_telemetry']
        self.assertGreater(stats['raw_bytes'], 120_000)
        self.assertEqual(stats['watermark'], 'exceeded')
        self.assertEqual(stats['compacted_tools'], 0)
        self.assertEqual(run['state'], 'failed')
        self.assertEqual(run['model_calls'], 0)
        self.assertEqual(calls, [])
        self.assertIsNone(manager.artifacts.get(run['run_id'], '3'))

    def test_runtime_projection(self):
        run = self.execute(ContextBudgetManager(inline_tool_bytes=1))
        self.assertEqual(run['context_telemetry']['compacted_tools'], 4)
        self.assertEqual(run['state'], 'proposal_ready')
        self.assertEqual(run['context_telemetry']['watermark'], 'normal')
        self.assertEqual(len(run['timeline']), 8)
        self.assertIn(run['action']['quote_id'], run['context_telemetry']['preserved_ids'])

    def test_disabled(self):
        run = self.execute(None)
        self.assertEqual(run['state'], 'proposal_ready')
        self.assertNotIn('context_telemetry', run)
        self.assertNotIn('timeline', run)
