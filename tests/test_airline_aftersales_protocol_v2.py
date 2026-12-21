"""Exercise the V2 HTTP request and host delivery without contacting DeepSeek."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts"), str(ROOT / "experiments/airline_business")]

from run_aftersales_live_remaining import frozen, g01
from run_aftersales_protocol_v2 import LiveAgent
from run_aftersales_provider_probe import completion
from support_workbench.airline.aftersales_model import tool_definitions
from support_workbench.airline.aftersales_protocol_v2 import AftersalesLiveProtocolV2Adapter


_DUMMY_KEY = "sk-" + "offline-protocol-v2-placeholder"
_DEFINITIONS_PREFIX = "HOST TOOL DEFINITIONS "
_FEEDBACK_PREFIX = "HOST TOOL FEEDBACK DATA "


def _tool(name, arguments):
    return {"type": "tool", "name": name, "arguments": arguments}


class AftersalesProtocolV2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases, cls.source, cls.policy, cls.last_day, _ = frozen("G02")

    def run_case(self, case, actions):
        requests = []

        def reply(_transport, request):
            requests.append(request)
            return completion(actions[len(requests) - 1], len(requests))

        with tempfile.TemporaryDirectory(prefix="aftersales-v2-test-") as temporary:
            directory = Path(temporary)
            service = g01.seed(directory, case, self.source, self.policy, self.last_day)
            g01.initialize_aftersales_provider_runs(service.repository, g01.WORKSPACE)
            budget = g01.ProviderBudgetStore(directory / "provider.sqlite3", **g01.setup_budget())
            adapter = AftersalesLiveProtocolV2Adapter(_DUMMY_KEY)
            with patch.object(httpx.HTTPTransport, "handle_request", reply):
                fixed, result, unchanged, _ = g01.run_case(
                    directory, case, str(uuid4()), self.last_day, budget, adapter, LiveAgent,
                )
            self.assertEqual(adapter.transport_entries, len(requests))
            self.assertEqual(budget.summary()["settled_attempts"], len(requests))
            self.assertEqual(budget.summary()["unresolved_reserved_microusd"], 0)
        self.assertTrue(unchanged)
        self.assertEqual(len(requests), len(actions))
        self.assertTrue(all(request.headers["authorization"] == f"Bearer {_DUMMY_KEY}" for request in requests))
        return fixed, result, [json.loads(request.content) for request in requests]

    def assert_requests(self, requests, fields, actions, expected_feedback):
        for index, body in enumerate(requests):
            messages = body["messages"]
            system_messages = [message["content"] for message in messages if message["role"] == "system"]
            guide, = [message for message in system_messages
                      if not message.startswith((_DEFINITIONS_PREFIX, _FEEDBACK_PREFIX))]
            for instruction in ("Omit null fields from arguments", "both tool results", "in either order"):
                self.assertIn(instruction, guide)
            definitions, = [json.loads(message.split("\n", 1)[1]) for message in system_messages
                            if message.startswith(_DEFINITIONS_PREFIX)]
            self.assertEqual(definitions, tool_definitions())
            user, = [message for message in messages if message["role"] == "user"]
            self.assertEqual(json.loads(user["content"]), fields)
            self.assertEqual(body["response_format"], {"type": "json_object"})
            sent_actions = [json.loads(message["content"]) for message in messages if message["role"] == "assistant"]
            self.assertEqual(sent_actions, actions[:index])
            feedback = [json.loads(message.split("\n", 1)[1]) for message in system_messages
                        if message.startswith(_FEEDBACK_PREFIX)]
            self.assertEqual(feedback, [
                {"origin": "host_tool_feedback", "provider_generated": False, "tool": tool, "result": result}
                for tool, result in expected_feedback[:index]
            ])

    def test_missing_fields_keep_both_options_and_both_tool_orders(self):
        date_missing, reason_missing = self.cases
        runs = (
            (
                date_missing,
                [_tool("preview_change", {"flight_number": "HAT197", "cabin": "economy"}),
                 _tool("check_cancellation", {"reason": "change_of_plan"})],
                [("preview_change", {"status": "needs_info", "missing": ["target_date"]}),
                 ("check_cancellation", {"status": "available"})],
                "目标出发日期", "cancellation", "refund_cents", 21800,
            ),
            (
                reason_missing,
                [_tool("check_cancellation", {}),
                 _tool("preview_change", {"target_date": "2024-05-16", "flight_number": "HAT197",
                                         "cabin": "economy"})],
                [("check_cancellation", {"status": "needs_info", "missing": ["reason"]}),
                 ("preview_change", {"status": "available"})],
                "取消原因", "change", "delta_cents", 3600,
            ),
        )
        for case, actions, feedback, missing_label, option, amount_key, amount in runs:
            for ordered_actions, ordered_feedback in ((actions, feedback), (actions[::-1], feedback[::-1])):
                with self.subTest(case=case["id"], first_tool=ordered_actions[0]["name"]):
                    steps = [*ordered_actions, {"type": "needs_info", "message": "模型原文不用于交付"}]
                    fixed, result, requests = self.run_case(case, steps)
                    fields = {key: case["fields"].get(key) for key in g01.KEYS}
                    self.assert_requests(requests, fields, steps, ordered_feedback)
                    self.assertEqual(result["state"], "needs_info")
                    self.assertEqual(result["comparison"], fixed["comparison"])
                    self.assertEqual(result["comparison"][option][amount_key], amount)
                    self.assertIn(missing_label, result["action"]["message"])
                    self.assertNotIn("模型原文", result["action"]["message"])
                    self.assertEqual([event["tool"] for event in result["trace"]],
                                     [name for name, _ in ordered_feedback])

    def test_first_turn_terminal_action_remains_rejected(self):
        case = self.cases[0]
        for action_type in ("needs_info", "answer"):
            with self.subTest(action_type=action_type):
                actions = [{"type": action_type, "message": "缺少目标日期"}]
                _, result, requests = self.run_case(case, actions)
                self.assert_requests(requests, {key: case["fields"].get(key) for key in g01.KEYS}, actions, [])
                self.assertEqual((result["state"], result["stop_reason"]),
                                 ("stopped", "aftersales_invalid_delivery"))
                self.assertEqual(result["counters"], {"model_calls": 1, "tool_calls": 0})
                self.assertIsNone(result["comparison"])
