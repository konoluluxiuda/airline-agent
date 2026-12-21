"""Pinned LangChain create_agent loop with exclusively host-owned dispatch.

This adapter contains no provider, credentials, checkpoint, automatic retry, or
booking submission. A callback may be a local fixture; using the real framework
does not turn that fixture into evidence of language-model quality. The host
must persist authorization, budgets, deadlines, dispatches and final delivery.
"""
from __future__ import annotations

from copy import deepcopy
from importlib.metadata import version
import json
import math
import re
from typing import Callable
from uuid import uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langgraph.errors import GraphRecursionError
from langsmith import tracing_context
from pydantic import PrivateAttr


FRAMEWORK_VERSIONS = {
    "langchain": "1.3.14", "langgraph": "1.2.10", "langchain-core": "1.8.0",
    "langgraph-prebuilt": "1.1.2", "langsmith": "0.14.17",
}
ALLOWED_TOOLS = frozenset({"read_reservation", "search_flights", "quote_change", "search_policy", "read_policy"})
MAX_TRANSCRIPT_BYTES = 120_000
MAX_RESULT_BYTES = 100_000
MAX_TEXT_CHARS = 24_000
MAX_GRAPH_STEPS = 16


class GraphProtocolError(RuntimeError):
    """Stable local adapter error; never include callback exception text."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class _CallbackAbort(RuntimeError):
    """Keep even framework-special callback errors out of ToolNode recovery."""

    def __init__(self, original):
        self.original = original
        super().__init__("host_callback_aborted")


def _require(condition, code="invalid_graph_protocol"):
    if not condition:
        raise GraphProtocolError(code)


def _json_copy(value, limit, code):
    def check(item, depth=0):
        _require(depth <= 20, code)
        if item is None or type(item) in (str, bool, int):
            return
        if type(item) is float:
            _require(math.isfinite(item), code)
            return
        if type(item) is list:
            for child in item:
                check(child, depth + 1)
            return
        if type(item) is dict:
            _require(all(type(key) is str for key in item), code)
            for child in item.values():
                check(child, depth + 1)
            return
        raise GraphProtocolError(code)

    check(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        _require(len(encoded.encode("utf-8")) <= limit, code)
        return json.loads(encoded)
    except (ValueError, TypeError, UnicodeError, OverflowError):
        raise GraphProtocolError(code) from None


def _text(value):
    _require(type(value) is str and bool(value.strip()) and len(value) <= MAX_TEXT_CHARS, "invalid_action")
    return value


def _action(value, tool_names):
    action = _json_copy(value, MAX_RESULT_BYTES, "invalid_action")
    _require(type(action) is dict, "invalid_action")
    kind = action.get("type")
    _require(type(kind) is str, "invalid_action")
    if kind == "tool":
        _require(set(action) == {"type", "name", "arguments"}, "invalid_action")
        _require(type(action["name"]) is str and action["name"] in tool_names, "illegal_tool")
        _require(type(action["arguments"]) is dict, "invalid_action")
    elif kind in {"needs_info", "answer", "proposal"}:
        keys = {"type", "message", "quote_id"} if kind == "proposal" else {"type", "message"}
        _require(set(action) == keys, "invalid_action")
        _text(action["message"])
        if kind == "proposal":
            _require(type(action["quote_id"]) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", action["quote_id"]) is not None,
                     "invalid_action")
    else:
        raise GraphProtocolError("invalid_action")
    return action


def _definitions(value):
    definitions = _json_copy(value, 24_000, "invalid_tool_definitions")
    _require(type(definitions) is list and 0 < len(definitions) <= len(ALLOWED_TOOLS), "invalid_tool_definitions")
    seen = set()
    for item in definitions:
        _require(type(item) is dict and set(item) == {"name", "description", "parameters"}, "invalid_tool_definitions")
        name = item["name"]
        _require(type(name) is str and name in ALLOWED_TOOLS and name not in seen, "invalid_tool_definitions")
        _require(type(item["description"]) is str and 0 < len(item["description"]) <= 3000
                 and type(item["parameters"]) is dict and item["parameters"].get("type") == "object",
                 "invalid_tool_definitions")
        seen.add(name)
    return definitions


def _transcript(messages):
    result = []
    for message in messages:
        if isinstance(message, SystemMessage):
            result.append({"role": "system", "content": message.content})
        elif isinstance(message, HumanMessage):
            result.append({"role": "user", "content": message.content})
        elif isinstance(message, ToolMessage):
            _require(type(message.artifact) is dict, "invalid_tool_feedback")
            result.append({"role": "tool", "name": message.name, "tool_call_id": message.tool_call_id,
                           "content": message.artifact})
        elif isinstance(message, AIMessage):
            item = {"role": "assistant", "content": message.content}
            if message.tool_calls:
                _require(len(message.tool_calls) == 1 and not message.content, "invalid_graph_protocol")
                item["tool_calls"] = [{"id": call["id"], "name": call["name"], "arguments": call["args"]}
                                      for call in message.tool_calls]
            elif "host_action" in message.additional_kwargs:
                item["action"] = message.additional_kwargs["host_action"]
            result.append(item)
        else:
            raise GraphProtocolError("invalid_graph_message")
    return _json_copy(result, MAX_TRANSCRIPT_BYTES, "transcript_too_large")


def _initial_messages(value, tool_names):
    items = _json_copy(value, MAX_TRANSCRIPT_BYTES, "invalid_initial_messages")
    _require(type(items) is list and 0 < len(items) <= 32, "invalid_initial_messages")
    messages, pending, observed_calls = [], None, set()
    for item in items:
        _require(type(item) is dict and type(item.get("role")) is str, "invalid_initial_messages")
        role = item["role"]
        if role in {"user", "system"}:
            _require(pending is None and set(item) == {"role", "content"}
                     and type(item["content"]) is str and len(item["content"]) <= MAX_TEXT_CHARS,
                     "invalid_initial_messages")
            messages.append((HumanMessage if role == "user" else SystemMessage)(content=item["content"]))
        elif role == "assistant":
            _require(pending is None and set(item) <= {"role", "content", "tool_calls", "action"}
                     and type(item.get("content")) is str and len(item["content"]) <= MAX_TEXT_CHARS,
                     "invalid_initial_messages")
            if "tool_calls" in item:
                calls = item["tool_calls"]
                _require(set(item) == {"role", "content", "tool_calls"} and item["content"] == ""
                         and type(calls) is list and len(calls) == 1, "invalid_initial_messages")
                call = calls[0]
                _require(type(call) is dict and set(call) == {"id", "name", "arguments"}
                         and type(call["id"]) is str and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", call["id"]) is not None
                         and call["id"] not in observed_calls, "invalid_initial_messages")
                _action({"type": "tool", "name": call["name"], "arguments": call["arguments"]}, tool_names)
                pending = call
                observed_calls.add(call["id"])
                messages.append(AIMessage(content="", tool_calls=[{
                    "id": call["id"], "name": call["name"], "args": call["arguments"], "type": "tool_call"}]))
            else:
                extras = {}
                if "action" in item:
                    action = _action(item["action"], tool_names)
                    _require(action["type"] != "tool" and item["content"] == action["message"], "invalid_initial_messages")
                    extras["host_action"] = action
                messages.append(AIMessage(content=item["content"], additional_kwargs=extras))
        elif role == "tool":
            _require(set(item) == {"role", "name", "tool_call_id", "content"}
                     and pending is not None and item["name"] == pending["name"]
                     and item["tool_call_id"] == pending["id"] and type(item["content"]) is dict,
                     "invalid_initial_messages")
            messages.append(ToolMessage(content=json.dumps(item["content"], ensure_ascii=False, allow_nan=False),
                                        artifact=item["content"], name=item["name"], tool_call_id=item["tool_call_id"]))
            pending = None
        else:
            raise GraphProtocolError("invalid_initial_messages")
    _require(pending is None, "invalid_initial_messages")
    return messages


class _HostModel(BaseChatModel):
    _callback: Callable = PrivateAttr()
    _definitions: list = PrivateAttr()
    _final_action: dict | None = PrivateAttr(default=None)

    def __init__(self, callback, definitions):
        super().__init__(cache=False, callbacks=None, rate_limiter=None)
        self._callback, self._definitions = callback, deepcopy(definitions)

    @property
    def _llm_type(self):
        return "airline-host-callback-local"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        # Only the fixed host definitions are supplied to the callback. Binding
        # never constructs a provider or dispatches an extra model request.
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        transcript = _transcript(messages)
        try:
            raw = self._callback(transcript, deepcopy(self._definitions))
        except Exception as error:
            raise _CallbackAbort(error) from None
        action = _action(raw, {item["name"] for item in self._definitions})
        if action["type"] == "tool":
            message = AIMessage(content="", tool_calls=[{
                "id": "airline-tool-" + uuid4().hex, "name": action["name"],
                "args": action["arguments"], "type": "tool_call",
            }])
        else:
            self._final_action = action
            message = AIMessage(content=action["message"], additional_kwargs={"host_action": action})
        return ChatResult(generations=[ChatGeneration(message=message)])


class _HostTools(AgentMiddleware):
    def __init__(self, callback, names):
        self._callback, self._names = callback, names

    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        _require(call["name"] in self._names and type(call["args"]) is dict, "illegal_tool")
        try:
            result = self._callback(call["name"], deepcopy(call["args"]), call["id"])
        except Exception as error:
            # ToolNode's default converts ToolInvocationError into feedback.
            # Wrapping every callback exception prevents that retry path; the
            # original exception is re-raised to the host after graph abortion.
            raise _CallbackAbort(error) from None
        data = _json_copy(result, MAX_RESULT_BYTES, "invalid_tool_feedback")
        _require(type(data) is dict, "invalid_tool_feedback")
        return ToolMessage(content=json.dumps(data, ensure_ascii=False, allow_nan=False),
                           artifact=data, name=call["name"], tool_call_id=call["id"])


def _unreachable_tool(**kwargs):
    raise GraphProtocolError("tool_bypassed_host_callback")


def run_graph(initial_messages, definitions, model_call, tool_call):
    """Run the real pinned single-tool Agent graph and return JSON delivery.

    Callback messages use JSON ``tool.content`` objects and native tool-call
    IDs. The graph itself carries real AIMessage/ToolMessage instances. A final
    action exits create_agent naturally because its AIMessage has no tool call.
    Tracing is disabled only in this invocation's context and is restored after
    completion; no environment or other runtime configuration is overwritten.
    """
    _require(all(version(name) == expected for name, expected in FRAMEWORK_VERSIONS.items()), "framework_version_mismatch")
    _require(callable(model_call) and callable(tool_call), "invalid_graph_callbacks")
    fixed_definitions = _definitions(definitions)
    names = {item["name"] for item in fixed_definitions}
    messages = _initial_messages(initial_messages, names)
    model = _HostModel(model_call, fixed_definitions)
    tools = [StructuredTool.from_function(_unreachable_tool, name=item["name"],
                                         description=item["description"], args_schema=item["parameters"])
             for item in fixed_definitions]
    try:
        with tracing_context(enabled=False, parent=False, replicas=[]):
            graph = create_agent(model, tools, middleware=[_HostTools(tool_call, names)],
                                 checkpointer=None, store=None, cache=None, response_format=None,
                                 name="airline-host-callback-agent")
            result = graph.invoke({"messages": messages}, config={
                "recursion_limit": MAX_GRAPH_STEPS, "callbacks": [], "max_concurrency": 1,
            })
    except _CallbackAbort as error:
        raise error.original from None
    except GraphRecursionError:
        raise GraphProtocolError("graph_step_limit") from None
    _require(model._final_action is not None, "graph_missing_final_action")
    return {"action": deepcopy(model._final_action), "transcript": _transcript(result["messages"])}
