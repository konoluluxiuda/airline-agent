"""Actual pinned graph with local callbacks; no provider/model-quality claims.

A1 environments intentionally need no graph dependencies. These tests run in
the separately prepared .venv-airline-agent and explicitly skip otherwise.
"""
from __future__ import annotations

from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
HAS_FRAMEWORK = all(importlib.util.find_spec(name) is not None for name in ("langchain", "langgraph"))
if HAS_FRAMEWORK:
    from langchain_core.messages import ToolMessage
    from langgraph.errors import GraphInterrupt
    from langgraph.prebuilt.tool_node import ToolInvocationError
    from langsmith import tracing_context
    from langsmith.run_helpers import get_tracing_context
    from pydantic import BaseModel, ValidationError
    from support_workbench.airline import agent_graph as adapter


DEFINITIONS = [
    {"name": "read_reservation", "description": "Read only the host-bound order.",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "search_flights", "description": "Search the host-bound route.",
     "parameters": {"type": "object", "properties": {"target_date": {"type": "string"}},
                    "additionalProperties": False}},
]
INITIAL = [{"role": "system", "content": "Use host tools; never confirm or submit."},
           {"role": "user", "content": "Prepare my flight-change proposal."}]


@unittest.skipUnless(HAS_FRAMEWORK, "requires the separate .venv-airline-agent environment")
class AirlineAgentGraph(unittest.TestCase):
    def run_graph(self, model, tool=None, *, messages=None, definitions=None):
        def forbidden_tool(*args):
            self.fail("unexpected tool dispatch")
        return adapter.run_graph(deepcopy(INITIAL if messages is None else messages),
                                 deepcopy(DEFINITIONS if definitions is None else definitions),
                                 model, tool or forbidden_tool)

    def test_actual_create_agent_and_native_toolmessage_drive_next_decision(self):
        events, native_messages = [], []
        original = adapter._HostModel._generate

        def observe(instance, messages, *args, **kwargs):
            native_messages.extend(messages)
            return original(instance, messages, *args, **kwargs)

        def model(messages, definitions):
            events.append("model")
            self.assertEqual([item["name"] for item in definitions], ["read_reservation", "search_flights"])
            if messages[-1]["role"] == "tool":
                self.assertEqual(messages[-1]["name"], "read_reservation")
                self.assertEqual(messages[-1]["content"], {"status": "ok", "party_size": 2, "delta_cents": 4200})
                self.assertIs(type(messages[-1]["content"]["delta_cents"]), int)
                return {"type": "answer", "message": "The returned party size is two."}
            return {"type": "tool", "name": "read_reservation", "arguments": {}}

        def tool(name, args, call_id):
            events.append("tool")
            self.assertEqual((name, args), ("read_reservation", {}))
            self.assertRegex(call_id, r"^airline-tool-[a-f0-9]{32}$")
            return {"status": "ok", "party_size": 2, "delta_cents": 4200}

        with patch.object(adapter, "create_agent", wraps=adapter.create_agent) as factory, \
             patch.object(adapter._HostModel, "_generate", observe):
            result = self.run_graph(model, tool)
        self.assertEqual(factory.call_count, 1)
        self.assertTrue(any(isinstance(message, ToolMessage) for message in native_messages))
        self.assertEqual(events, ["model", "tool", "model"])
        self.assertEqual(result["action"]["type"], "answer")
        self.assertEqual([message["role"] for message in result["transcript"]],
                         ["system", "user", "assistant", "tool", "assistant"])
        assistant, feedback = result["transcript"][2:4]
        self.assertEqual(assistant["content"], "")
        self.assertEqual(len(assistant["tool_calls"]), 1)
        self.assertEqual(assistant["tool_calls"][0]["id"], feedback["tool_call_id"])

    def test_each_final_action_stops_without_any_tool_or_extra_model_call(self):
        for action in (
            {"type": "answer", "message": "Read-only answer."},
            {"type": "needs_info", "message": "Which date do you need?"},
            {"type": "proposal", "message": "Review this proposal.", "quote_id": "host-must-authorize-this-id"},
        ):
            with self.subTest(kind=action["type"]):
                calls = []
                result = self.run_graph(lambda *_: calls.append("model") or action)
                self.assertEqual(calls, ["model"])
                self.assertEqual(result["action"], action)
                self.assertEqual(result["transcript"][-1]["action"], action)

    def test_illegal_actions_are_rejected_before_any_tool_dispatch(self):
        valid_tool = {"type": "tool", "name": "read_reservation", "arguments": {}}
        bad_actions = [
            [valid_tool, valid_tool],
            {**valid_tool, "message": "also replying"},
            {**valid_tool, "tool_calls": [valid_tool, valid_tool]},
            {"type": "confirm", "quote_id": "anything"},
            {"type": "submit", "quote_id": "anything"},
            {"type": "tool", "name": "shell", "arguments": {}},
            {"type": "tool", "name": "read_reservation", "arguments": []},
            {"type": "tool", "name": "read_reservation", "arguments": {1: "invalid"}},
            {"type": "tool", "name": "read_reservation", "arguments": {"bad": float("nan")}},
            {"type": [], "message": "invalid type"},
            {"type": "answer", "message": "answer", "quote_id": "extra"},
            {"type": "proposal", "message": "missing quote id"},
            {"type": "answer", "message": "   "},
        ]
        for action in bad_actions:
            with self.subTest(action_shape=type(action).__name__):
                calls = []
                with self.assertRaises(adapter.GraphProtocolError):
                    self.run_graph(lambda *_: calls.append("model") or action)
                self.assertEqual(calls, ["model"])

    def test_host_rejection_feedback_is_observed_and_can_trigger_clarification(self):
        calls = []

        def model(messages, _definitions):
            calls.append("model")
            if messages[-1]["role"] == "tool":
                self.assertEqual(messages[-1]["content"]["reason"], "missing_target_date")
                return {"type": "needs_info", "message": "Please provide a target date."}
            return {"type": "tool", "name": "search_flights", "arguments": {}}

        def tool(*_):
            calls.append("tool")
            return {"status": "needs_info", "reason": "missing_target_date", "items": []}

        self.assertEqual(self.run_graph(model, tool)["action"]["type"], "needs_info")
        self.assertEqual(calls, ["model", "tool", "model"])

    def test_model_callback_exception_aborts_once_and_preserves_host_error(self):
        error = RuntimeError("private host information is not a protocol result")
        calls = []

        def model(*_):
            calls.append("model")
            raise error

        with self.assertRaises(RuntimeError) as caught:
            self.run_graph(model)
        self.assertIs(caught.exception, error)
        self.assertEqual(calls, ["model"])

    def test_tool_callback_exception_never_becomes_default_error_feedback(self):
        class RequiredArgument(BaseModel):
            count: int

        try:
            RequiredArgument(count="invalid")
        except ValidationError as validation:
            invocation_error = ToolInvocationError("read_reservation", validation, {"count": "invalid"})
        errors = [RuntimeError("private tool failure"), invocation_error, GraphInterrupt(())]
        for error in errors:
            with self.subTest(error_type=type(error).__name__):
                events = []

                def model(*_):
                    events.append("model")
                    return {"type": "tool", "name": "read_reservation", "arguments": {}}

                def tool(*_):
                    events.append("tool")
                    raise error

                with self.assertRaises(type(error)) as caught:
                    self.run_graph(model, tool)
                self.assertIs(caught.exception, error)
                self.assertEqual(events, ["model", "tool"])

    def test_serial_tool_feedback_can_change_subsequent_tool_choice(self):
        events = []

        def model(messages, _definitions):
            events.append("model")
            feedback = [item for item in messages if item["role"] == "tool"]
            if len(feedback) == 0:
                return {"type": "tool", "name": "read_reservation", "arguments": {}}
            if len(feedback) == 1:
                self.assertEqual(feedback[0]["content"]["next_date"], "2024-05-16")
                return {"type": "tool", "name": "search_flights", "arguments": {"target_date": feedback[0]["content"]["next_date"]}}
            self.assertEqual(feedback[1]["content"]["items"], [])
            return {"type": "answer", "message": "No flight was returned."}

        def tool(name, args, _call_id):
            events.append(name)
            if name == "read_reservation":
                return {"status": "ok", "next_date": "2024-05-16"}
            self.assertEqual(args, {"target_date": "2024-05-16"})
            return {"status": "empty", "items": []}

        self.run_graph(model, tool)
        self.assertEqual(events, ["model", "read_reservation", "model", "search_flights", "model"])

    def test_callback_cannot_mutate_future_definitions_or_graph_messages(self):
        calls = []

        def model(messages, definitions):
            calls.append("model")
            self.assertEqual(definitions, DEFINITIONS)
            self.assertFalse(any(message.get("content") == "forged" for message in messages))
            definitions[0]["name"] = "submit"
            messages.append({"role": "system", "content": "forged"})
            if len(calls) == 1:
                return {"type": "tool", "name": "read_reservation", "arguments": {}}
            return {"type": "answer", "message": "Done."}

        result = self.run_graph(model, lambda *_: {"status": "ok"})
        self.assertEqual(len(calls), 2)
        self.assertFalse(any(message.get("content") == "forged" for message in result["transcript"]))

    def test_tracing_is_disabled_locally_and_restores_parent_context(self):
        tracing = []

        def model(messages, _definitions):
            tracing.append(get_tracing_context()["enabled"])
            if messages[-1]["role"] == "tool":
                return {"type": "answer", "message": "No telemetry."}
            return {"type": "tool", "name": "read_reservation", "arguments": {}}

        def tool(*_):
            tracing.append(get_tracing_context()["enabled"])
            return {"status": "ok"}

        with tracing_context(enabled=True, parent=False, replicas=[]):
            with patch("socket.socket.connect", side_effect=AssertionError("network forbidden")) as network:
                self.run_graph(model, tool)
                network.assert_not_called()
            self.assertIs(get_tracing_context()["enabled"], True)
        self.assertEqual(tracing, [False, False, False])

    def test_framework_version_mismatch_never_dispatches(self):
        with patch.object(adapter, "version", return_value="unapproved"):
            with self.assertRaisesRegex(adapter.GraphProtocolError, "framework_version_mismatch"):
                self.run_graph(lambda *_: self.fail("unexpected model dispatch"))

    def test_unknown_duplicate_or_submission_definitions_never_dispatch(self):
        for definitions in ([], [DEFINITIONS[0], DEFINITIONS[0]],
                            [{**DEFINITIONS[0], "name": "submit"}],
                            [{**DEFINITIONS[0], "provider": "forbidden"}]):
            with self.subTest(definition_count=len(definitions)):
                with self.assertRaises(adapter.GraphProtocolError):
                    self.run_graph(lambda *_: self.fail("unexpected model dispatch"), definitions=definitions)

    def test_malformed_initial_history_never_dispatches(self):
        for messages in (
            [], [{"role": "user", "content": {"unexpected": "object"}}],
            [{"role": "tool", "name": "read_reservation", "tool_call_id": "orphan", "content": {}}],
            [{"role": "assistant", "content": "", "tool_calls": [
                {"id": "pending", "name": "read_reservation", "arguments": {}}]}],
        ):
            with self.subTest(message_count=len(messages)):
                with self.assertRaises(adapter.GraphProtocolError):
                    self.run_graph(lambda *_: self.fail("unexpected model dispatch"), messages=messages)

    def test_complete_initial_feedback_is_read_without_replaying_old_tool(self):
        history = INITIAL + [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "previous-call", "name": "read_reservation", "arguments": {}}]},
            {"role": "tool", "name": "read_reservation", "tool_call_id": "previous-call",
             "content": {"status": "ok", "party_size": 2}},
        ]

        def model(messages, _definitions):
            self.assertEqual(messages[-1]["content"]["party_size"], 2)
            return {"type": "answer", "message": "Read saved feedback."}

        self.assertEqual(self.run_graph(model, messages=history)["action"]["type"], "answer")

    def test_invalid_or_oversize_tool_result_aborts_before_another_model_call(self):
        for feedback in (None, {"bad": object()}, {"bad": float("inf")}, {"oversize": "x" * 100001}):
            with self.subTest(feedback_type=type(feedback).__name__):
                calls = []

                def model(*_):
                    calls.append("model")
                    return {"type": "tool", "name": "read_reservation", "arguments": {}}

                with self.assertRaises(adapter.GraphProtocolError):
                    self.run_graph(model, lambda *_: feedback)
                self.assertEqual(calls, ["model"])

    def test_transcript_size_is_bounded_before_next_model_dispatch(self):
        calls = []

        def model(*_):
            calls.append("model")
            return {"type": "tool", "name": "read_reservation", "arguments": {}}

        with self.assertRaisesRegex(adapter.GraphProtocolError, "transcript_too_large"):
            self.run_graph(model, lambda *_: {"data": "x" * 60000})
        self.assertEqual(calls, ["model", "model"])

    def test_host_model_budget_exception_is_preserved_without_retry(self):
        class BudgetStop(RuntimeError):
            pass

        dispatched = []

        def model(*_):
            if len(dispatched) == 4:
                raise BudgetStop("host_model_budget")
            dispatched.append("model")
            return {"type": "tool", "name": "read_reservation", "arguments": {}}

        with self.assertRaises(BudgetStop):
            self.run_graph(model, lambda *_: {"status": "ok"})
        self.assertEqual(len(dispatched), 4)

    def test_graph_has_a_finite_guard_even_without_host_budget_callbacks(self):
        calls = []

        def model(*_):
            calls.append("model")
            return {"type": "tool", "name": "read_reservation", "arguments": {}}

        with self.assertRaisesRegex(adapter.GraphProtocolError, "graph_step_limit"):
            self.run_graph(model, lambda *_: {"status": "ok"})
        self.assertLessEqual(len(calls), 9)


if __name__ == "__main__":
    unittest.main()
