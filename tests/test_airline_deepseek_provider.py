"""Offline provider wire/usage/fencing tests: every request uses MockTransport."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from support_workbench.airline import deepseek_provider as provider
from support_workbench.airline.deepseek_provider import DeepSeekAdapter, ProviderError


DEFINITIONS = [
    {"name": "read_reservation", "description": "Read host-bound order", "parameters": {
        "type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"name": "search_policy", "description": "Read the fixed policy", "parameters": {
        "type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 2048},
        "limit": {"type": "integer", "minimum": 1, "maximum": 3}}, "required": ["query"], "additionalProperties": False}},
]
INITIAL = [{"role": "system", "content": "Host controls transactions."}, {"role": "user", "content": "原始 query"}]


def usage():
    return {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
            "prompt_cache_hit_tokens": 40, "prompt_cache_miss_tokens": 60,
            "prompt_tokens_details": {"cached_tokens": 40}}


def completion(action=None, *, native=None):
    message = {"role": "assistant", "content": json.dumps(action or {"type": "needs_info", "message": "请补充日期"})}
    finish = "stop"
    if native:
        message.update(content=None, tool_calls=[{"id": native, "type": "function", "function": {
            "name": "search_policy", "arguments": '{ "query": "原始 query", "limit": 3 }'}}])
        finish = "tool_calls"
    return {"id": "safe-completion-id", "object": "chat.completion", "created": 1,
            "model": "deepseek-flash", "system_fingerprint": "fixture",
            "choices": [{"index": 0, "message": message, "finish_reason": finish, "logprobs": None}], "usage": usage()}


def pair(action, identifier="airline-tool-graph-random"):
    return [{"role": "assistant", "content": "", "tool_calls": [{"id": identifier, "name": action["name"], "arguments": action["arguments"]}]},
            {"role": "tool", "name": action["name"], "tool_call_id": identifier, "content": {"status": "ok", "data": {"result": "source text"}}}]


class DeepSeekProviderTests(unittest.TestCase):
    def adapter(self, responses, **options):
        self.requests = []
        remaining = iter(responses)
        def handle(request):
            self.requests.append(request)
            response = next(remaining)
            return response(request) if callable(response) else httpx.Response(200, json=response)
        return DeepSeekAdapter("offline-fixture-credential", transport=httpx.MockTransport(handle), **options)

    def invoke(self, adapter, messages=None, definitions=None):
        return adapter.invoke(INITIAL if messages is None else messages,
                              DEFINITIONS if definitions is None else definitions, timeout_seconds=5)

    def test_one_final_json_call_has_fixed_origin_flags_and_normalized_usage(self):
        adapter = self.adapter([completion()])
        result = self.invoke(adapter)
        request = self.requests[0]
        self.assertEqual(str(request.url), provider.ENDPOINT)
        self.assertEqual(request.method, "POST")
        body = json.loads(request.content)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual((body["stream"], body["temperature"], body["max_tokens"]), (False, 0, 1024))
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertNotIn("parallel_tool_calls", body)
        self.assertEqual({t["type"] for t in body["tools"]}, {"function"})
        self.assertEqual(body["messages"][-1], INITIAL[-1])
        self.assertEqual(result["usage"], {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 40})
        self.assertEqual(result["response_model"], "deepseek-flash")
        self.assertNotIn("offline-fixture-credential", repr(adapter))
        with self.assertRaisesRegex(ProviderError, "provider_run_closed"):
            self.invoke(adapter)
        self.assertEqual(len(self.requests), 1)

    def test_host_preparation_is_system_data_and_not_fabricated_native_history(self):
        prep = pair({"name": "read_reservation", "arguments": {}}, "host-dispatch-id")
        adapter = self.adapter([completion()])
        self.invoke(adapter, INITIAL + prep)
        messages = json.loads(self.requests[0].content)["messages"]
        self.assertFalse(any(m["role"] in {"assistant", "tool"} for m in messages))
        self.assertIn("HOST PREPARATION DATA", messages[-1]["content"])
        self.assertIn('"provider_generated":false', messages[-1]["content"])
        self.assertNotIn("host-dispatch-id", messages[-1]["content"])

    def test_native_ids_restore_across_two_graph_assigned_ids_without_hidden_calls(self):
        adapter = self.adapter([completion(native="call-provider-1"), completion(native="call-provider-2"), completion()])
        original = INITIAL + pair({"name": "read_reservation", "arguments": {}}, "prefetch")
        first = self.invoke(adapter, original)
        second_input = original + pair(first["action"], "graph-random-one")
        second = self.invoke(adapter, second_input)
        third = self.invoke(adapter, second_input + pair(second["action"], "graph-random-two"))
        self.assertEqual(third["action"]["type"], "needs_info")
        wire = json.loads(self.requests[-1].content)["messages"]
        self.assertEqual([m["tool_call_id"] for m in wire if m["role"] == "tool"], ["call-provider-1", "call-provider-2"])
        self.assertEqual([m["tool_calls"][0]["id"] for m in wire if m["role"] == "assistant"], ["call-provider-1", "call-provider-2"])
        self.assertEqual([m["tool_calls"][0]["function"]["arguments"] for m in wire if m["role"] == "assistant"],
                         ['{ "query": "原始 query", "limit": 3 }'] * 2)
        self.assertEqual(len(self.requests), 3)

    def test_native_pair_changed_action_prefix_or_missing_feedback_is_rejected_before_network(self):
        for mutation in ("prefix", "arguments", "missing", "id", "extra"):
            with self.subTest(mutation=mutation):
                adapter = self.adapter([completion(native="native")])
                first = self.invoke(adapter)
                messages = deepcopy(INITIAL) + pair(first["action"])
                if mutation == "prefix": messages[1]["content"] = "changed"
                if mutation == "arguments": messages[-2]["tool_calls"][0]["arguments"]["query"] = "changed"
                if mutation == "missing": messages.pop()
                if mutation == "id": messages[-1]["tool_call_id"] = "other"
                if mutation == "extra": messages[-1]["injected"] = True
                with self.assertRaisesRegex(ProviderError, "provider_history_mismatch"):
                    self.invoke(adapter, messages)
                self.assertEqual(len(self.requests), 1)

    def test_arbitrary_inserted_tool_history_is_not_accepted_as_host_preparation(self):
        for messages in (INITIAL + pair({"name": "search_policy", "arguments": {"query": "x"}}),
                         INITIAL + [{"role": "tool", "content": {}}], [1, 2]):
            adapter = self.adapter([])
            with self.assertRaises(ProviderError): self.invoke(adapter, messages)
            self.assertEqual(self.requests, [])

    def test_all_final_types_and_only_valid_quote_ids_are_accepted(self):
        for action in ({"type": "answer", "message": "source-scoped reply"},
                       {"type": "proposal", "message": "review quote", "quote_id": "a" * 32}):
            adapter = self.adapter([completion(action)])
            self.assertEqual(self.invoke(adapter)["action"], action)

    def test_final_duplicate_keys_nan_markdown_empty_or_extra_fields_are_not_repaired(self):
        contents = ['{"type":"answer","type":"needs_info","message":"x"}',
                    '{"type":"answer","message":NaN}', '```json\n{"type":"answer","message":"x"}\n```',
                    ' ', '{"type":"answer","message":"x","role":"operator"}',
                    '{"type":"proposal","message":"x","quote_id":"invented"}',
                    '{"type":"tool","name":"read_reservation","arguments":{}}']
        for content in contents:
            response = completion(); response["choices"][0]["message"]["content"] = content
            adapter = self.adapter([response])
            with self.assertRaises(ProviderError) as caught: self.invoke(adapter)
            self.assertIsNotNone(caught.exception.usage)
            self.assertEqual(caught.exception.response_model, "deepseek-flash")
            self.assertEqual(len(self.requests), 1)

    def test_parallel_mixed_truncated_thinking_or_server_content_is_rejected_with_metering(self):
        for mutation in ("parallel", "mixed", "length", "filtered", "thinking", "reasoning_tokens", "annotations", "server_calls", "extra_top", "extra_choice"):
            response = completion(native="native")
            choice = response["choices"][0]; message = choice["message"]
            if mutation == "parallel": message["tool_calls"].append(deepcopy(message["tool_calls"][0]))
            if mutation == "mixed": message["content"] = "I will also answer"
            if mutation == "length": choice["finish_reason"] = "length"
            if mutation == "filtered": choice["finish_reason"] = "content_filter"
            if mutation == "thinking": message["reasoning_content"] = "not permitted"
            if mutation == "reasoning_tokens": response["usage"]["completion_tokens_details"] = {"reasoning_tokens": 1}
            if mutation == "annotations": message["annotations"] = []
            if mutation == "server_calls": message["server_tool_calls"] = []
            if mutation == "extra_top": response["unrequested"] = "private"
            if mutation == "extra_choice": choice["unrequested"] = "private"
            adapter = self.adapter([response])
            with self.assertRaises(ProviderError) as caught: self.invoke(adapter)
            self.assertIsNotNone(caught.exception.usage)
            self.assertEqual(caught.exception.response_model, "deepseek-flash")

    def test_native_tool_name_arguments_types_and_extra_fields_follow_host_schema(self):
        for change in ("name", "json", "extra", "bool_limit", "limit", "empty", "call_extra"):
            response = completion(native="native")
            call = response["choices"][0]["message"]["tool_calls"][0]
            if change == "name": call["function"]["name"] = "submit"
            if change == "json": call["function"]["arguments"] = "not JSON"
            if change == "extra": call["function"]["arguments"] = '{"query":"x","actor":"operator"}'
            if change == "bool_limit": call["function"]["arguments"] = '{"query":"x","limit":true}'
            if change == "limit": call["function"]["arguments"] = '{"query":"x","limit":4}'
            if change == "empty": call["function"]["arguments"] = '{}'
            if change == "call_extra": call["url"] = "https://example.invalid"
            adapter = self.adapter([response])
            with self.assertRaises(ProviderError): self.invoke(adapter)

    def assert_metered_tool_rejection(self, adapter, code, *, messages=None, requests=1):
        with self.assertRaises(ProviderError) as caught:
            self.invoke(adapter, messages)
        error = caught.exception
        self.assertEqual(error.code, code)
        self.assertEqual(error.usage, {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 40})
        self.assertEqual(error.request_id, "safe-completion-id")
        self.assertEqual(error.response_model, "deepseek-flash")
        self.assertEqual(set(vars(error)), {"code", "usage", "request_id", "response_model"})
        self.assertIsNone(error.__context__)
        self.assertNotIn("synthetic-sensitive-marker", repr(error) + json.dumps(vars(error)))
        self.assertEqual(len(self.requests), requests)
        with self.assertRaisesRegex(ProviderError, "provider_run_closed"):
            self.invoke(adapter, messages)
        self.assertEqual(len(self.requests), requests)

    def test_tool_container_fields_and_id_rejections_have_distinct_safe_metered_codes(self):
        cases = (
            ("nonlist", "provider_tool_calls_not_list"),
            ("empty_nonlist", "provider_tool_calls_not_list"),
            ("multiple", "provider_parallel_tools_rejected"),
            ("nonobject_call", "provider_tool_call_fields_invalid"),
            ("extra_index", "provider_tool_call_fields_invalid"),
            ("extra_sensitive_field", "provider_tool_call_fields_invalid"),
            ("missing_field", "provider_tool_call_fields_invalid"),
            ("unsafe_id", "provider_tool_call_id_invalid"),
            ("nonstring_id", "provider_tool_call_id_invalid"),
        )
        for mutation, code in cases:
            with self.subTest(mutation=mutation):
                response = completion(native="native")
                message = response["choices"][0]["message"]
                call = message["tool_calls"][0]
                if mutation == "nonlist": message["tool_calls"] = {"synthetic-sensitive-marker": "private"}
                if mutation == "empty_nonlist": message["tool_calls"] = {}
                if mutation == "multiple": message["tool_calls"].append(deepcopy(call))
                if mutation == "nonobject_call": message["tool_calls"] = ["synthetic-sensitive-marker"]
                if mutation == "extra_index": call["index"] = 0
                if mutation == "extra_sensitive_field": call["synthetic-sensitive-marker"] = "private"
                if mutation == "missing_field": del call["id"]
                if mutation == "unsafe_id": call["id"] = "synthetic-sensitive-marker\nunsafe"
                if mutation == "nonstring_id": call["id"] = {"synthetic-sensitive-marker": "private"}
                self.assert_metered_tool_rejection(self.adapter([response]), code)

    def test_wrong_tool_type_and_function_shape_are_rejected_without_leaking_fields(self):
        for mutation in ("type", "nonobject_function", "missing_function_field",
                         "extra_function_field", "nonstring_arguments"):
            with self.subTest(mutation=mutation):
                response = completion(native="native")
                call = response["choices"][0]["message"]["tool_calls"][0]
                if mutation == "type": call["type"] = "synthetic-sensitive-marker"
                if mutation == "nonobject_function": call["function"] = "synthetic-sensitive-marker"
                if mutation == "missing_function_field": del call["function"]["arguments"]
                if mutation == "extra_function_field": call["function"]["synthetic-sensitive-marker"] = "private"
                if mutation == "nonstring_arguments": call["function"]["arguments"] = {"query": "synthetic-sensitive-marker"}
                code = "provider_tool_call_type_invalid" if mutation == "type" else "provider_tool_function_shape_invalid"
                self.assert_metered_tool_rejection(self.adapter([response]), code)

    def test_duplicate_provider_id_is_distinct_from_bad_id_and_retains_second_usage(self):
        adapter = self.adapter([completion(native="native-reused"), completion(native="native-reused")])
        first = self.invoke(adapter)
        messages = INITIAL + pair(first["action"])
        self.assert_metered_tool_rejection(adapter, "provider_tool_call_id_duplicate", messages=messages, requests=2)

    def test_shape_diagnostic_never_exports_secret_decoys_or_unknown_names(self):
        marker, events = "synthetic-sensitive-marker", []
        response = completion(native=marker + "\nunsafe")
        response[marker] = "private top value"
        choice = response["choices"][0]
        choice["finish_reason"] = marker
        message = choice["message"]
        message["content"] = message["reasoning_content"] = marker
        message[marker] = "private message value"
        call = message["tool_calls"][0]
        call[marker] = marker
        call["index"] = 0
        call["function"].update(name=marker, arguments=json.dumps({"query": marker}))
        adapter = self.adapter([response], diagnostic_sink=events.append)
        self.assert_metered_tool_rejection(adapter, "provider_invalid_response")
        self.assertEqual(len(events), 1)
        event = events[0]
        encoded = json.dumps(event)
        self.assertNotIn(marker, encoded)
        self.assertNotIn("offline-fixture-credential", encoded)
        self.assertNotIn("safe-completion-id", encoded)
        self.assertEqual(event["finish_reason"], "other_string")
        self.assertEqual(event["response"]["unknown_key_count"], 1)
        self.assertEqual(event["calls"][0]["unknown_key_count"], 2)
        self.assertTrue(event["calls"][0]["has_unsupported_index"])
        self.assertFalse(event["calls"][0]["id"]["safe"])
        self.assertFalse(event["calls"][0]["function"]["name_allowlisted"])
        self.assertIsNone(event["calls"][0]["function"]["allowlisted_name"])
        self.assertEqual(event["parser_code"], "provider_invalid_response")

    def test_shape_counts_lengths_and_inspected_calls_are_bounded(self):
        response, events = completion(native="native"), []
        calls = response["choices"][0]["message"]["tool_calls"]
        calls.extend(deepcopy(calls[0]) for _ in range(299))
        calls[0]["id"] = "s" * 5000
        calls[0]["function"]["arguments"] = "s" * 5000
        calls[0].update({"synthetic-sensitive-marker-" + str(n): True for n in range(300)})
        self.assertLess(len(json.dumps(response).encode()), provider.MAX_RESPONSE_BYTES)
        adapter = self.adapter([response], diagnostic_sink=events.append)
        self.assert_metered_tool_rejection(adapter, "provider_parallel_tools_rejected")
        event = events[0]
        self.assertEqual(len(event["calls"]), 3)
        self.assertTrue(event["call_inspection_truncated"])
        self.assertEqual(event["tool_call_count"], 256)
        self.assertTrue(event["tool_call_count_capped"])
        self.assertEqual(event["calls"][0]["unknown_key_count"], 256)
        self.assertTrue(event["calls"][0]["unknown_key_count_capped"])
        self.assertEqual(event["calls"][0]["id"]["length"], 4096)
        self.assertTrue(event["calls"][0]["id"]["length_capped"])
        self.assertTrue(event["calls"][0]["function"]["arguments"]["length_capped"])
        self.assertEqual(event["calls"][0]["function"]["allowlisted_name"], "search_policy")
        self.assertLessEqual(len(json.dumps(event).encode()), provider.MAX_DIAGNOSTIC_BYTES)
        self.assertNotIn("synthetic-sensitive-marker", json.dumps(event))

    def test_shape_surrogates_and_invalid_json_do_not_change_original_rejection(self):
        response, events = completion(native="native"), []
        call = response["choices"][0]["message"]["tool_calls"][0]
        call["id"] = call["function"]["arguments"] = "\ud800"
        raw = json.dumps(response, ensure_ascii=True).encode()
        adapter = self.adapter([lambda request: httpx.Response(200, content=raw,
                                headers={"content-type": "application/json"})], diagnostic_sink=events.append)
        self.assert_metered_tool_rejection(adapter, "provider_tool_call_id_invalid")
        self.assertFalse(events[0]["calls"][0]["id"]["utf8_encodable"])
        self.assertIsNone(events[0]["calls"][0]["id"]["utf8_bytes"])
        self.assertFalse(events[0]["calls"][0]["function"]["arguments"]["utf8_encodable"])
        events.clear()
        adapter = self.adapter([lambda request: httpx.Response(200, content=b'{"synthetic-sensitive-marker":',
                                headers={"content-type": "application/json"})], diagnostic_sink=events.append)
        with self.assertRaisesRegex(ProviderError, "provider_invalid_json") as caught:
            self.invoke(adapter)
        self.assertIsNone(caught.exception.usage)
        self.assertFalse(events[0]["json_parsed"])
        self.assertEqual(events[0]["response_kind"], "unavailable")
        self.assertEqual(events[0]["parser_stage"], "json")
        self.assertEqual(events[0]["calls"], [])
        self.assertNotIn("synthetic-sensitive-marker", json.dumps(events))
        self.assertEqual(len(self.requests), 1)

    def test_sink_mutation_and_failure_do_not_change_actions_usage_or_retry(self):
        def broken(event):
            event.clear()
            raise RuntimeError("synthetic-sensitive-marker")
        adapter = self.adapter([completion()], diagnostic_sink=broken)
        result = self.invoke(adapter)
        self.assertEqual(result["action"]["type"], "needs_info")
        self.assertEqual(result["usage"]["input_tokens"], 100)
        self.assertEqual(len(self.requests), 1)
        response = completion(native="native")
        response["choices"][0]["message"]["tool_calls"][0]["index"] = 0
        self.assert_metered_tool_rejection(self.adapter([response], diagnostic_sink=broken),
                                          "provider_tool_call_fields_invalid")
        events = []
        def mutate(event):
            events.append(deepcopy(event))
            event["calls"][0]["function"]["allowlisted_name"] = "submit"
        adapter = self.adapter([completion(native="native")], diagnostic_sink=mutate)
        self.assertEqual(self.invoke(adapter)["action"]["name"], "search_policy")
        self.assertEqual(events[0]["parser_code"], "accepted")

    def test_single_action_json_four_turn_wire_preserves_checked_graph_feedback(self):
        definitions = deepcopy(DEFINITIONS) + [
            {"name": "search_flights", "description": "Read host flight candidates", "parameters": {
                "type": "object", "properties": {"target_date": {"type": "string"}, "cabin": {"type": "string"}},
                "required": ["target_date", "cabin"], "additionalProperties": False}},
            {"name": "quote_change", "description": "Prepare a quote", "parameters": {
                "type": "object", "properties": {"target_flight_number": {"type": "string"},
                "target_date": {"type": "string"}, "cabin": {"type": "string"}, "payment_id": {"type": "string"}},
                "required": ["target_flight_number", "target_date", "cabin", "payment_id"], "additionalProperties": False}},
        ]
        actions = [
            {"type": "tool", "name": "search_policy", "arguments": {"query": "modify flight", "limit": 3}},
            {"type": "tool", "name": "search_flights", "arguments": {"target_date": "2024-05-16", "cabin": "economy"}},
            {"type": "tool", "name": "quote_change", "arguments": {"target_flight_number": "HAT008",
                "target_date": "2024-05-16", "cabin": "economy", "payment_id": "gift_card_1617909"}},
            {"type": "proposal", "message": "请核对未提交方案", "quote_id": "a" * 32},
        ]
        feedback = [{"parents": [{"text": "fixed source policy"}]}, {"items": [{"flight_number": "HAT008"}]},
                    {"quote_id": "a" * 32, "status": "awaiting_confirmation"}]
        responses, events = [completion(action) for action in actions], []
        adapter = self.adapter(responses, protocol=provider.PROTOCOL_SINGLE_ACTION_JSON, diagnostic_sink=events.append)
        history = INITIAL + pair({"name": "read_reservation", "arguments": {}}, "host-preparation")
        for turn, action in enumerate(actions):
            result = self.invoke(adapter, history, definitions)
            self.assertEqual(result["action"], action)
            body = json.loads(self.requests[-1].content)
            self.assertNotIn("tools", body)
            self.assertNotIn("tool_choice", body)
            self.assertNotIn("parallel_tool_calls", body)
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertTrue(any("HOST TOOL DEFINITIONS" in m.get("content", "") for m in body["messages"]))
            self.assertFalse(any(m["role"] == "tool" or "tool_calls" in m for m in body["messages"]))
            if turn:
                self.assertEqual(body["messages"][-2], {"role": "assistant", "content": responses[turn-1]["choices"][0]["message"]["content"]})
                self.assertEqual(body["messages"][-1]["role"], "system")
                self.assertIn("HOST TOOL FEEDBACK DATA", body["messages"][-1]["content"])
                data = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
                self.assertEqual(data["tool"], actions[turn-1]["name"])
                self.assertEqual(data["result"], {"status": "ok", "data": feedback[turn-1]})
                self.assertFalse(data["provider_generated"])
            if turn < 3:
                following = pair(action, "graph-id-" + str(turn))
                following[-1]["content"] = {"status": "ok", "data": feedback[turn]}
                history += following
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(len(events), 4)
        self.assertTrue(all(event["parser_code"] == "accepted" for event in events))
        self.assertEqual(adapter.protocol, "single_action_json")

    def test_single_action_json_is_model_selected_and_rejects_batch_mixed_or_native_actions(self):
        tool = {"type": "tool", "name": "read_reservation", "arguments": {}}
        adapter = self.adapter([completion(tool)], protocol="single_action_json")
        self.assertEqual(self.invoke(adapter)["action"], tool)
        cases = (
            ("batch", "provider_invalid_action"), ("two_json_objects", "provider_invalid_action"),
            ("mixed", "provider_invalid_action"), ("native", "provider_native_tools_rejected"),
            ("illegal_tool", "provider_illegal_tool"), ("extra_arguments", "provider_invalid_tool_arguments"),
        )
        for mutation, code in cases:
            with self.subTest(mutation=mutation):
                response = completion(tool)
                content = response["choices"][0]["message"]
                if mutation == "batch": content["content"] = json.dumps([tool, tool])
                if mutation == "two_json_objects": content["content"] = json.dumps(tool) + json.dumps(tool)
                if mutation == "mixed": content["content"] = json.dumps(tool | {"message": "synthetic-sensitive-marker"})
                if mutation == "native": response = completion(native="native")
                if mutation == "illegal_tool": content["content"] = json.dumps(tool | {"name": "synthetic-sensitive-marker"})
                if mutation == "extra_arguments": content["content"] = json.dumps(tool | {"arguments": {"synthetic-sensitive-marker": True}})
                self.assert_metered_tool_rejection(self.adapter([response], protocol="single_action_json"), code)

    def test_json_protocol_history_still_rejects_changed_host_pair_before_second_request(self):
        adapter = self.adapter([completion({"type": "tool", "name": "search_policy", "arguments": {"query": "x"}})],
                               protocol="single_action_json")
        first = self.invoke(adapter)
        messages = INITIAL + pair(first["action"])
        messages[-1]["tool_call_id"] = "changed-feedback-id"
        with self.assertRaisesRegex(ProviderError, "provider_history_mismatch"):
            self.invoke(adapter, messages)
        self.assertEqual(len(self.requests), 1)

    def test_protocol_and_sink_configuration_are_explicit_and_local(self):
        for options in ({"protocol": "unknown"}, {"protocol": []}, {"diagnostic_sink": 42}):
            with self.assertRaisesRegex(ProviderError, "provider_invalid_configuration"):
                DeepSeekAdapter("offline", **options)
        self.assertEqual(provider.protocol_prompt("native"), provider._PROTOCOL)
        self.assertIn('"type":"tool"', provider.protocol_prompt("single_action_json"))
        self.assertEqual(self.adapter([completion()]).protocol, "native")

    def test_cache_arithmetic_true_integers_and_output_ceiling_are_required(self):
        for mutation in ("hit", "total", "negative", "bool", "float", "details", "missing", "over_output", "web_charge"):
            response = completion(); u = response["usage"]
            if mutation == "hit": u["prompt_cache_hit_tokens"] += 1
            if mutation == "total": u["total_tokens"] += 1
            if mutation == "negative": u["prompt_cache_miss_tokens"] = -1
            if mutation == "bool": u["completion_tokens"] = True
            if mutation == "float": u["prompt_tokens"] = 100.0
            if mutation == "details": u["prompt_tokens_details"]["cached_tokens"] = 1
            if mutation == "missing": del u["prompt_cache_miss_tokens"]
            if mutation == "over_output": u.update(completion_tokens=1025, total_tokens=1125)
            if mutation == "web_charge": u["server_tool_use"] = {"tool_search": 1}
            adapter = self.adapter([response])
            with self.assertRaisesRegex(ProviderError, "provider_invalid_usage") as caught: self.invoke(adapter)
            self.assertIsNone(caught.exception.usage)

    def test_wrong_model_keeps_safe_model_and_known_usage_for_conservative_ledger(self):
        response = completion(); response["model"] = "deepseek-v4-pro"
        adapter = self.adapter([response])
        with self.assertRaisesRegex(ProviderError, "provider_model_mismatch") as caught: self.invoke(adapter)
        self.assertEqual(caught.exception.response_model, "deepseek-v4-pro")
        self.assertEqual(caught.exception.usage["input_tokens"], 100)

    def test_timeout_and_transport_failures_are_safe_single_attempt_and_poison_run(self):
        for exception in (httpx.ReadTimeout("do not expose fixture credential"), RuntimeError("do not expose body")):
            def fail(request): raise exception
            adapter = self.adapter([fail])
            with self.assertRaises(ProviderError) as caught: self.invoke(adapter)
            self.assertIsNone(caught.exception.usage)
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn("expose", str(caught.exception))
            with self.assertRaisesRegex(ProviderError, "provider_run_closed"): self.invoke(adapter)
            self.assertEqual(len(self.requests), 1)

    def test_redirect_auth_rate_and_http_error_never_follow_or_retry(self):
        for status, code in ((307, "provider_redirect_rejected"), (401, "provider_auth_rejected"),
                             (429, "provider_rate_limited"), (500, "provider_http_error")):
            adapter = self.adapter([lambda req: httpx.Response(status, headers={"location": "https://other.invalid", "x-request-id": "safe-http-id"}, text="private body")])
            with self.assertRaisesRegex(ProviderError, code) as caught: self.invoke(adapter)
            self.assertEqual(caught.exception.request_id, "safe-http-id")
            self.assertIsNone(caught.exception.usage)
            self.assertEqual(len(self.requests), 1)

    def test_invalid_json_content_type_or_bounded_body_never_leaks_raw_response(self):
        for response in (httpx.Response(200, text="private raw body"),
                         httpx.Response(200, headers={"content-type": "application/json"}, content=b'{bad'),
                         httpx.Response(200, headers={"content-type": "application/json"}, content=b"x" * (provider.MAX_RESPONSE_BYTES + 1))):
            adapter = self.adapter([lambda req: response])
            with self.assertRaises(ProviderError) as caught: self.invoke(adapter)
            self.assertIsNone(caught.exception.usage)
            self.assertNotIn("private", str(caught.exception))

    def test_request_ids_are_allowlisted_and_error_projection_has_no_raw_body(self):
        response = completion(); response["id"] = "unsafe\nidentifier"
        adapter = self.adapter([response]); self.assertIsNone(self.invoke(adapter)["request_id"])
        error = ProviderError("not safe", {"input_tokens": 1, "secret": "x"}, "unsafe value", "unsafe model")
        self.assertEqual(set(vars(error)), {"code", "usage", "request_id", "response_model"})
        self.assertEqual(error.code, "provider_error"); self.assertIsNone(error.usage)
        self.assertIsNone(error.request_id); self.assertIsNone(error.response_model)

    def test_absolute_deadline_stops_drip_response_without_retry_or_delivery(self):
        now, yielded = [0.0], []
        class Drip(httpx.SyncByteStream):
            def __iter__(self):
                for chunk in (b'{', b'"id"', b':"unfinished', b'late"}'):
                    now[0] += 2
                    yielded.append(chunk)
                    yield chunk
        adapter = self.adapter([lambda request: httpx.Response(200, headers={"content-type": "application/json"}, stream=Drip())])
        with patch.object(provider.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaisesRegex(ProviderError, "provider_timeout") as caught: self.invoke(adapter)
        self.assertIsNone(caught.exception.usage)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(yielded), 3, "absolute deadline must not wait for a buffered/full body")

    def test_configuration_timeout_definitions_and_environment_bypass_are_local(self):
        for options in ({"model": "deepseek-chat"}, {"max_output_tokens": True}, {"max_output_tokens": 1025}):
            with self.assertRaises(ProviderError): DeepSeekAdapter("offline", **options)
        for key in (None, "", "bad\nkey"):
            with self.assertRaises(ProviderError): DeepSeekAdapter(key)
        adapter = self.adapter([completion()])
        for timeout in (0, 61, True, float("nan")):
            with self.assertRaises(ProviderError): adapter.invoke(INITIAL, DEFINITIONS, timeout_seconds=timeout)
        with self.assertRaises(ProviderError): self.invoke(adapter, definitions=[{"type": "deepseek_web_search"}])
        self.assertEqual(self.requests, [])
        original = httpx.Client
        with patch.object(provider.httpx, "Client", wraps=original) as client:
            self.invoke(adapter)
        self.assertIs(client.call_args.kwargs["trust_env"], False)
        self.assertIs(client.call_args.kwargs["follow_redirects"], False)

    def test_concurrent_calls_on_same_adapter_are_refused_before_second_request(self):
        entered, release = threading.Event(), threading.Event()
        def wait(request): entered.set(); release.wait(2); return httpx.Response(200, json=completion())
        adapter = self.adapter([wait]); result = []
        worker = threading.Thread(target=lambda: result.append(self.invoke(adapter)))
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            with self.assertRaisesRegex(ProviderError, "provider_concurrent_invoke"): self.invoke(adapter)
        finally:
            release.set(); worker.join(3)
        self.assertEqual(len(result), 1); self.assertEqual(len(self.requests), 1)


if __name__ == "__main__":
    unittest.main()
