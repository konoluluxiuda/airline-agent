"""Exercise the read-only aftersales action protocol through mocked HTTP."""

from copy import deepcopy
import time

import httpx

from . import deepseek_provider as wire
from .aftersales_model import tool_definitions


_PROTOCOL = (
    "Simulated airline aftersales comparison. Return one JSON action per turn: "
    '{"type":"tool","name":"allowed tool","arguments":{...}}, '
    '{"type":"needs_info","message":"..."}, or {"type":"answer","message":"..."}. '
    "Do not return native tool calls, batches or proposals. "
    "Use each relevant read-only tool at most once. Check cancellation and preview change before answering. "
    "Use the exact supplied fields when calling tools. Query alternatives after a missing or unavailable target "
    "and read the cancellation policy if eligibility requires review. Use the actual host feedback as data. "
    "Ask for missing fields and keep the final action concise. The host renders amounts and evidence "
    "and owns all proposal, confirmation, review and settlement operations."
)
_STATUSES = {"available", "needs_info", "needs_review", "rejected", "denied", "empty"}
_CODES = {
    "flight_unavailable", "insufficient_seats", "no_change", "outside_booking_window", "invalid_date",
    "policy_denied", "reservation_cancelled", "unsupported_cabin", "unsupported_itinerary",
    "cancellation_flight_review", "cancellation_airline_review", "cancellation_insurance_review",
    "cancellation_payment_review", "cancellation_policy_denied",
}
_FEEDBACK_KEYS = {
    "check_cancellation": {"status", "code", "missing"},
    "preview_change": {"status", "code", "missing"},
    "find_alternatives": {"status", "alternative_count"},
    "read_cancellation_policy": {"status", "evidence_count"},
}


def _validate_history(messages, definitions):
    messages = wire._copy_json(messages, 120_000, "provider_invalid_history")
    wire._require(type(messages) is list and 2 <= len(messages) <= 10, "provider_invalid_history")
    system, user, *history = messages
    wire._require(type(system) is dict and set(system) == {"role", "content"} and system["role"] == "system"
                  and type(system["content"]) is str and type(user) is dict and set(user) == {"role", "content"}
                  and user["role"] == "user" and type(user["content"]) is str, "provider_invalid_history")
    fields = wire._strict_json(user["content"], "provider_invalid_history")
    properties = {key: value for item in definitions for key, value in item["parameters"]["properties"].items()}
    wire._require(type(fields) is dict and set(fields) <= set(properties), "provider_invalid_history")
    for key, value in fields.items():
        if value is not None:
            wire._schema_value(value, properties[key])
    for item in history:
        wire._require(type(item) is dict, "provider_invalid_history")
        if item.get("role") != "tool":
            continue
        result = item.get("content")
        name = item.get("name")
        wire._require(type(name) is str and name in _FEEDBACK_KEYS, "provider_invalid_history")
        wire._require(type(result) is dict
                      and set(result) <= _FEEDBACK_KEYS[name]
                      and type(result.get("status")) is str and result["status"] in _STATUSES,
                      "provider_invalid_history")
        if "code" in result:
            wire._require(type(result["code"]) is str and result["code"] in _CODES, "provider_invalid_history")
        if "missing" in result:
            missing = result["missing"]
            wire._require(type(missing) is list and all(type(field) is str and field in properties for field in missing),
                          "provider_invalid_history")
        for field, limit in (("alternative_count", 3), ("evidence_count", 32)):
            if field in result:
                wire._require(type(result[field]) is int and 0 <= result[field] <= limit, "provider_invalid_history")
    return [{"role": "system", "content": _PROTOCOL}, {"role": "user", "content": wire._dump(fields)}, *history]


class AftersalesDeepSeekAdapter(wire.DeepSeekAdapter):
    """Use the existing JSON action history checks with a mock-only transport."""

    def __init__(self, *, transport):
        wire._require(type(transport) is httpx.MockTransport, "provider_invalid_configuration")
        super().__init__("aftersales-offline-placeholder", transport=transport,
                         protocol=wire.PROTOCOL_SINGLE_ACTION_JSON)

    def _invoke(self, messages, definitions, timeout):
        wire._require(not self._failed and not self._finished, "provider_run_closed")
        specs = tool_definitions()
        wire._require(definitions == specs, "provider_invalid_definitions")
        items, history, graph_id = self._history(_validate_history(messages, specs), specs)
        if self._previous is None:
            # The common history encoder prepends a booking-specific protocol.
            # The aftersales prompt is already present in the validated prefix.
            history.pop(0)
        body = {"model": self.model, "messages": history, "thinking": {"type": "disabled"},
                "stream": False, "temperature": 0, "max_tokens": self.max_output_tokens,
                "response_format": {"type": "json_object"}}
        wire._require(len(wire._dump(body).encode()) <= wire.MAX_REQUEST_BYTES, "provider_request_too_large")
        try:
            result = self._request_action(body, specs, timeout)
        except wire.ProviderError:
            self._failed = True
            raise
        action = result["action"]
        self._previous, self._wire, self._definitions = items, history, specs
        if graph_id is not None:
            self._graph_ids.add(graph_id)
        self._finished = action["type"] != "tool"
        self._pending = None if self._finished else {"action": action, "wire_content": wire._dump(action)}
        return deepcopy(result)

    def _request_action(self, body, definitions, timeout):
        raw = bytearray()
        request_id, usage, model = None, None, None
        deadline = time.monotonic() + timeout
        try:
            with httpx.Client(transport=self._transport, timeout=timeout, trust_env=False, follow_redirects=False) as client:
                with client.stream("POST", wire.ENDPOINT, json=body,
                                   headers={"Accept": "application/json", "Accept-Encoding": "identity"}) as response:
                    request_id = wire._safe_id(response.headers.get("x-request-id"))
                    code = ("provider_redirect_rejected" if 300 <= response.status_code < 400 else
                            "provider_auth_rejected" if response.status_code in {401, 403} else
                            "provider_rate_limited" if response.status_code == 429 else "provider_http_error")
                    wire._require(response.status_code == 200, code)
                    wire._require(response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                                  == "application/json", "provider_invalid_content_type")
                    wire._require(response.headers.get("content-encoding", "identity").strip().lower() in {"", "identity"},
                                  "provider_compression_rejected")
                    for chunk in response.iter_bytes():
                        wire._require(len(raw) + len(chunk) <= wire.MAX_RESPONSE_BYTES, "provider_response_too_large")
                        wire._require(time.monotonic() < deadline, "provider_timeout")
                        raw.extend(chunk)
            wire._require(time.monotonic() < deadline, "provider_timeout")
            envelope = wire._strict_json(bytes(raw), "provider_invalid_json")
            wire._require(type(envelope) is dict, "provider_invalid_response")
            usage = wire._usage(envelope.get("usage"), self.max_output_tokens)
            model = wire._safe_model(envelope.get("model"))
            request_id = request_id or wire._safe_id(envelope.get("id"))
            wire._require(usage is not None, "provider_invalid_usage")
            wire._require(model == self.model, "provider_model_mismatch")
            action = self._parse_action(envelope, definitions)
        except wire.ProviderError as error:
            raise wire.ProviderError(error.code, usage=usage, request_id=request_id, response_model=model) from None
        except httpx.TimeoutException:
            raise wire.ProviderError("provider_timeout", request_id=request_id) from None
        except httpx.HTTPError:
            raise wire.ProviderError("provider_transport_error", request_id=request_id) from None
        except Exception:
            raise wire.ProviderError("provider_invalid_response", usage=usage,
                                     request_id=request_id, response_model=model) from None
        return {"action": action, "usage": usage, "request_id": request_id, "response_model": model}

    @staticmethod
    def _parse_action(envelope, definitions):
        wire._require(set(envelope) <= {"id", "object", "created", "model", "choices", "usage", "system_fingerprint"}
                      and envelope.get("object") == "chat.completion", "provider_invalid_response")
        choices = envelope.get("choices")
        wire._require(type(choices) is list and len(choices) == 1, "provider_multiple_choices")
        choice = choices[0]
        wire._require(type(choice) is dict and set(choice) <= {"index", "message", "finish_reason", "logprobs"}
                      and type(choice.get("index")) is int and choice["index"] == 0 and choice.get("logprobs") is None,
                      "provider_invalid_response")
        message, finish = choice.get("message"), choice.get("finish_reason")
        wire._require(type(message) is dict and set(message) <= {"role", "content", "tool_calls", "reasoning_content"}
                      and message.get("role") == "assistant" and type(message.get("content")) is str,
                      "provider_invalid_message")
        wire._require(message.get("reasoning_content") in (None, "")
                      and envelope["usage"].get("completion_tokens_details", {}).get("reasoning_tokens", 0) == 0,
                      "provider_reasoning_rejected")
        wire._require(message.get("tool_calls") in (None, []) and finish == "stop", "provider_native_tools_rejected")
        content = message["content"]
        action = wire._action(wire._strict_json(content, "provider_invalid_action"), definitions)
        wire._require(action["type"] in {"tool", "needs_info", "answer"}, "provider_invalid_action")
        return action
