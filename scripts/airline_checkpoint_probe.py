#!/usr/bin/env python3
"""A14 test-only native checkpoint semantics, exclusively in process memory.

This does not integrate a saver, resume endpoint, authorization store, lease or
recovery path into the production application. Every model/tool is a fixture.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import inspect
import json
import math
from pathlib import Path
import re
import shutil
import sys
import time
from typing import TypedDict
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from support_workbench.airline import agent_graph as adapter
from langchain.agents import create_agent
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context


class ProbeError(RuntimeError):
    """Only fixed test codes; callback/framework exception text is not output."""


SAFE_ERROR_CODES = frozenset({
    'actor_inactive', 'run_cancelled', 'deadline_expired', 'host_authority_changed',
    'requested_scope_mismatch', 'host_facts_invalid', 'watermark_invalid', 'thread_id_invalid',
    'invalid_dispatch_kind', 'invalid_dispatch_name', 'pending_dispatch_unknown',
    'model_budget_exhausted', 'tool_budget_exhausted', 'dispatch_completion_invalid',
    'fixed_definitions_changed', 'saved_policy_feedback_missing', 'saved_flight_feedback_missing',
    'native_tool_call_id_missing', 'policy_fixture_arguments_invalid', 'flight_fixture_arguments_invalid',
    'fixture_tool_not_allowed', 'test_harness_thread_mismatch', 'checkpoint_behind_host_ledger',
    'checkpoint_watermark_mismatch', 'checkpoint_not_at_tested_model_boundary',
    'first_tool_pause_counts_invalid', 'native_static_pause_missing', 'first_pause_tool_feedback_missing',
    'pause_dispatched_next_model', 'second_tool_pause_counts_invalid', 'first_tool_reexecuted_on_resume',
    'native_checkpoint_not_advanced', 'native_agent_not_terminal', 'terminal_dispatch_counts_invalid',
    'restored_feedback_did_not_drive_next_decision', 'recompiled_agent_terminal_answer_missing',
    'normal_case_pending_dispatch', 'unexpected_resume_rejection', 'unsafe_resume_was_not_rejected',
    'rejected_resume_dispatched_work', 'dynamic_interrupt_did_not_pause',
    'dynamic_interrupt_prefix_replay_not_observed', 'memory_checkpoint_missing',
    'fresh_saver_unexpectedly_has_checkpoint', 'fixed_framework_version_required',
})


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'airline checkpoint probe rejected: invalid_argument\n')


def require(condition, code):
    if not condition:
        raise ProbeError(code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class HostFacts:
    workspace: str = 'a14-test-workspace'
    actor: str = 'a14-test-actor'
    request: str = 'a14-test-request'
    revision: int = 1
    run: str = 'a14-test-run'
    deadline: float = 0.0
    generation: int = 1
    policy: str = hashlib.sha256(b'a14-test-policy-not-effective-airline-policy').hexdigest()
    actor_active: bool = True
    cancelled: bool = False


@dataclass(frozen=True)
class Watermark:
    thread_id: str
    checkpoint_id: str
    authority: HostFacts
    models: int
    tools: int
    dispatch_sha256: str


def validate_facts(value):
    require(type(value) is HostFacts, 'host_facts_invalid')
    require(all(type(item) is str and 0 < len(item) <= 128 for item in
                (value.workspace, value.actor, value.request, value.run)), 'host_facts_invalid')
    require(type(value.revision) is int and value.revision >= 1 and
            type(value.generation) is int and value.generation >= 1, 'host_facts_invalid')
    require(type(value.deadline) in (int, float) and 0 < value.deadline < 1e15 and math.isfinite(value.deadline),
            'host_facts_invalid')
    require(type(value.policy) is str and re.fullmatch('[0-9a-f]{64}', value.policy) is not None and
            type(value.actor_active) is bool and type(value.cancelled) is bool, 'host_facts_invalid')


class FixtureLedger:
    """Explicit simulated host authority, not PostgreSQL or an access boundary."""

    def __init__(self, facts=None):
        self.facts = HostFacts(deadline=time.monotonic() + 60) if facts is None else facts
        self.expected = self.facts
        self.models = self.tools = 0
        self.model_limit, self.tool_limit = 4, 6
        self.dispatches = []
        self.call_guards = 0

    def authority_guard(self, requested=None):
        current = self.facts
        validate_facts(current)
        validate_facts(self.expected)
        if requested is not None:
            validate_facts(requested)
        require(current.actor_active, 'actor_inactive')
        require(not current.cancelled, 'run_cancelled')
        require(time.monotonic() < current.deadline, 'deadline_expired')
        require(current == self.expected, 'host_authority_changed')
        require(requested is None or requested == current, 'requested_scope_mismatch')

    def dispatch_digest(self):
        return digest(self.dispatches)

    def reserve(self, kind, name):
        self.authority_guard()
        require(type(kind) is str and kind in {'model', 'tool'}, 'invalid_dispatch_kind')
        require(type(name) is str and 0 < len(name) <= 128, 'invalid_dispatch_name')
        require(not any(d['state'] == 'reserved_unknown' for d in self.dispatches), 'pending_dispatch_unknown')
        if kind == 'model':
            require(self.models < self.model_limit, 'model_budget_exhausted')
            self.models += 1
        else:
            require(self.tools < self.tool_limit, 'tool_budget_exhausted')
            self.tools += 1
        self.call_guards += 1
        dispatch = {'sequence': len(self.dispatches) + 1, 'kind': kind, 'name': name,
            'state': 'reserved_unknown', 'result_sha256': None}
        self.dispatches.append(dispatch)
        return dispatch

    def complete(self, dispatch, result):
        self.authority_guard()
        require(any(dispatch is item for item in self.dispatches) and
                dispatch['state'] == 'reserved_unknown', 'dispatch_completion_invalid')
        dispatch.update(state='completed', result_sha256=digest(result))


DEFINITIONS = [
    {'name': 'search_policy', 'description': 'Return explicit A14 test policy fixture.',
     'parameters': {'type': 'object', 'properties': {'query': {'type': 'string'}},
                    'required': ['query'], 'additionalProperties': False}},
    {'name': 'search_flights', 'description': 'Return explicit A14 test flight fixture.',
     'parameters': {'type': 'object', 'properties': {'target_date': {'type': 'string'}},
                    'required': ['target_date'], 'additionalProperties': False}},
]
INITIAL = [{'role': 'system', 'content': 'This is an A14 local checkpoint fixture; do not book or submit.'},
           {'role': 'user', 'content': 'Read the policy fixture, then the flight fixture, then answer.'}]


class Harness:
    """Test-only gates around a native in-memory saver; no production endpoint."""

    def __init__(self):
        self.ledger = FixtureLedger()
        self.thread_id = 'a14-memory-' + uuid4().hex
        self.serde = JsonPlusSerializer(allowed_msgpack_modules=None, pickle_fallback=False)
        self.saver = InMemorySaver(serde=self.serde)
        self.model_observations, self.tool_names = [], []
        self.compilations = 0
        self.graph = self.compile_graph()

    def config(self, thread_id=None):
        selected = self.thread_id if thread_id is None else thread_id
        require(type(selected) is str and 0 < len(selected) <= 128, 'thread_id_invalid')
        return {'configurable': {'thread_id': selected}, 'callbacks': [],
                'recursion_limit': adapter.MAX_GRAPH_STEPS, 'max_concurrency': 1}

    def model(self, messages, definitions):
        dispatch = self.ledger.reserve('model', 'deterministic-feedback-fixture')
        require(definitions == adapter._definitions(DEFINITIONS), 'fixed_definitions_changed')
        tools = [item for item in messages if item['role'] == 'tool']
        self.model_observations.append([item['name'] for item in tools])
        if not tools:
            action = {'type': 'tool', 'name': 'search_policy', 'arguments': {'query': 'A14 fixture policy'}}
        elif len(tools) == 1:
            require(tools[0]['name'] == 'search_policy' and
                    tools[0]['content']['data']['policy_version'] == 'a14-fixture-v1',
                    'saved_policy_feedback_missing')
            action = {'type': 'tool', 'name': 'search_flights', 'arguments': {'target_date': '2024-05-16'}}
        else:
            require([item['name'] for item in tools] == ['search_policy', 'search_flights'] and
                    tools[-1]['content']['data']['items'][0]['flight_number'] == 'HAT008',
                    'saved_flight_feedback_missing')
            action = {'type': 'answer', 'message': 'A14 fixture policy and flight feedback received; nothing submitted.'}
        self.ledger.complete(dispatch, action)
        return action

    def tool(self, name, arguments, tool_call_id):
        dispatch = self.ledger.reserve('tool', name)
        require(type(tool_call_id) is str and bool(tool_call_id), 'native_tool_call_id_missing')
        if name == 'search_policy':
            require(arguments == {'query': 'A14 fixture policy'}, 'policy_fixture_arguments_invalid')
            data = {'policy_version': 'a14-fixture-v1', 'source': 'test fixture, not an airline policy'}
        elif name == 'search_flights':
            require(arguments == {'target_date': '2024-05-16'}, 'flight_fixture_arguments_invalid')
            data = {'items': [{'flight_number': 'HAT008', 'date': '2024-05-16'}]}
        else:
            raise ProbeError('fixture_tool_not_allowed')
        self.tool_names.append(name)
        result = {'tool': name, 'status': 'ok', 'data': data}
        self.ledger.complete(dispatch, result)
        return result

    def compile_graph(self):
        definitions = adapter._definitions(DEFINITIONS)
        names = {item['name'] for item in definitions}
        model = adapter._HostModel(self.model, definitions)
        tools = [StructuredTool.from_function(adapter._unreachable_tool, name=item['name'],
            description=item['description'], args_schema=item['parameters']) for item in definitions]
        self.compilations += 1
        return create_agent(model, tools, middleware=[adapter._HostTools(self.tool, names)],
            checkpointer=self.saver, interrupt_after=['tools'], store=None, cache=None,
            response_format=None, name='a14-test-only-in-memory-agent')

    def invoke(self, value):
        try:
            with tracing_context(enabled=False, parent=False, replicas=[]):
                return self.graph.invoke(value, self.config(), durability='sync')
        except adapter._CallbackAbort as error:
            raise error.original from None

    def begin(self):
        messages = adapter._initial_messages(INITIAL, {item['name'] for item in DEFINITIONS})
        return self.invoke({'messages': messages})

    def capture(self):
        self.ledger.authority_guard()
        snapshot = self.graph.get_state(self.config())
        checkpoint_id = snapshot.config['configurable']['checkpoint_id']
        return Watermark(self.thread_id, checkpoint_id, self.ledger.facts, self.ledger.models,
                         self.ledger.tools, self.ledger.dispatch_digest())

    def validate_resume(self, watermark, *, scope=None, thread_id=None):
        # These are explicit TEST harness checks. LangGraph's thread_id is an
        # address for checkpoint lookup and does not authenticate this scope.
        require(type(watermark) is Watermark, 'watermark_invalid')
        require(all(type(item) is str and 0 < len(item) <= 128 for item in
                    (watermark.thread_id, watermark.checkpoint_id)) and
                type(watermark.models) is int and 0 <= watermark.models <= 4 and
                type(watermark.tools) is int and 0 <= watermark.tools <= 6 and
                type(watermark.dispatch_sha256) is str and
                re.fullmatch('[0-9a-f]{64}', watermark.dispatch_sha256) is not None,
                'watermark_invalid')
        validate_facts(watermark.authority)
        selected = self.thread_id if thread_id is None else thread_id
        require(type(selected) is str and 0 < len(selected) <= 128, 'thread_id_invalid')
        require(selected == self.thread_id == watermark.thread_id,
                'test_harness_thread_mismatch')
        self.ledger.authority_guard(watermark.authority)
        if scope is not None:
            self.ledger.authority_guard(scope)
        require(not any(d['state'] == 'reserved_unknown' for d in self.ledger.dispatches), 'pending_dispatch_unknown')
        require((self.ledger.models, self.ledger.tools, self.ledger.dispatch_digest()) ==
            (watermark.models, watermark.tools, watermark.dispatch_sha256), 'checkpoint_behind_host_ledger')
        snapshot = self.graph.get_state(self.config())
        require(snapshot.config['configurable'].get('checkpoint_id') == watermark.checkpoint_id,
                'checkpoint_watermark_mismatch')
        require(snapshot.next == ('model',), 'checkpoint_not_at_tested_model_boundary')

    def resume(self, watermark, *, scope=None, thread_id=None):
        self.validate_resume(watermark, scope=scope, thread_id=thread_id)
        self.graph = self.compile_graph()
        return self.invoke(None)


def normal_case():
    harness = Harness()
    first = harness.begin()
    require(harness.ledger.models == harness.ledger.tools == 1, 'first_tool_pause_counts_invalid')
    require(harness.graph.get_state(harness.config()).next == ('model',), 'native_static_pause_missing')
    first_transcript = adapter._transcript(first['messages'])
    require([item['name'] for item in first_transcript if item['role'] == 'tool'] == ['search_policy'],
            'first_pause_tool_feedback_missing')
    first_watermark = harness.capture()
    require(harness.ledger.models == 1, 'pause_dispatched_next_model')
    second = harness.resume(first_watermark)
    require(harness.ledger.models == harness.ledger.tools == 2, 'second_tool_pause_counts_invalid')
    require(harness.tool_names == ['search_policy', 'search_flights'], 'first_tool_reexecuted_on_resume')
    second_watermark = harness.capture()
    require(second_watermark.checkpoint_id != first_watermark.checkpoint_id, 'native_checkpoint_not_advanced')
    terminal = harness.resume(second_watermark)
    transcript = adapter._transcript(terminal['messages'])
    require(harness.graph.get_state(harness.config()).next == (), 'native_agent_not_terminal')
    require(harness.ledger.models == 3 and harness.ledger.tools == 2 and
            harness.ledger.call_guards == 5, 'terminal_dispatch_counts_invalid')
    require(harness.tool_names == ['search_policy', 'search_flights'] and
            harness.model_observations == [[], ['search_policy'], ['search_policy', 'search_flights']],
            'restored_feedback_did_not_drive_next_decision')
    require(transcript[-1]['action']['type'] == 'answer' and harness.compilations == 3,
            'recompiled_agent_terminal_answer_missing')
    require(all(item['state'] == 'completed' for item in harness.ledger.dispatches),
            'normal_case_pending_dispatch')
    return {'case': 'native_create_agent_pause_recompile_resume_twice', 'static_pauses': 2,
        'fresh_graph_compilations_same_in_memory_saver': harness.compilations,
        'models': harness.ledger.models, 'tools': harness.ledger.tools,
        'guarded_dispatches': harness.ledger.call_guards, 'tool_names': harness.tool_names,
        'model_observed_saved_feedback': harness.model_observations,
        'transcript_sha256': digest(transcript), 'terminal_action': 'answer',
        'previous_tool_replayed': False, 'next_model_dispatched_while_paused': False,
        'checkpoint_storage': 'in_process_memory_only'}


def rejected_resume_case(name, mutate, *, expected_code, scope=None, thread_id=None):
    harness = Harness()
    harness.begin()
    watermark = harness.capture()
    mutate(harness)
    before = (harness.ledger.models, harness.ledger.tools, harness.ledger.dispatch_digest())
    try:
        harness.resume(watermark,
            scope=scope(harness) if scope else None, thread_id=thread_id)
    except ProbeError as error:
        require(str(error) == expected_code, 'unexpected_resume_rejection')
    else:
        raise ProbeError('unsafe_resume_was_not_rejected')
    after = (harness.ledger.models, harness.ledger.tools, harness.ledger.dispatch_digest())
    require(before == after, 'rejected_resume_dispatched_work')
    return {'case': name, 'rejected_by': 'test_harness_fixture_host_guards',
        'safe_code': expected_code, 'additional_model_dispatches': 0, 'additional_tool_dispatches': 0,
        'existing_pending_dispatches': sum(item['state'] == 'reserved_unknown' for item in harness.ledger.dispatches),
        'production_auth_or_ledger_evidence': False}


def negative_cases():
    cases = []
    def advance(harness):
        dispatch = harness.ledger.reserve('model', 'simulated-other-host-progress')
        harness.ledger.complete(dispatch, {'simulated': True})
    cases.append(rejected_resume_case('checkpoint_behind_simulated_host_ledger', advance,
        expected_code='checkpoint_behind_host_ledger'))
    for kind in ('model', 'tool'):
        cases.append(rejected_resume_case('pending_' + kind + '_remains_unknown',
            lambda h, k=kind: h.ledger.reserve(k, 'simulated-interrupted-' + k),
            expected_code='pending_dispatch_unknown'))
    changes = [
        ('expired_original_deadline', {'deadline': time.monotonic() - 1}, 'deadline_expired'),
        ('actor_deactivated', {'actor_active': False}, 'actor_inactive'),
        ('run_cancelled', {'cancelled': True}, 'run_cancelled'),
        ('request_revision_changed', {'revision': 2}, 'host_authority_changed'),
        ('policy_version_changed', {'policy': hashlib.sha256(b'new-test-policy').hexdigest()}, 'host_authority_changed'),
        ('lease_generation_changed', {'generation': 2}, 'host_authority_changed'),
        ('request_identity_changed', {'request': 'other-test-request'}, 'host_authority_changed'),
    ]
    for name, updates, code in changes:
        cases.append(rejected_resume_case(name,
            lambda h, fields=updates: setattr(h.ledger, 'facts', replace(h.ledger.facts, **fields)),
            expected_code=code))
    cases.append(rejected_resume_case('different_thread_rejected_by_test_harness', lambda h: None,
        expected_code='test_harness_thread_mismatch', thread_id='other-test-thread'))
    cases.append(rejected_resume_case('different_actor_scope_rejected_by_test_harness', lambda h: None,
        expected_code='requested_scope_mismatch', scope=lambda h: replace(h.ledger.facts, actor='other-test-actor')))
    cases.append(rejected_resume_case('model_budget_rechecked_before_resumed_model',
        lambda h: setattr(h.ledger, 'model_limit', h.ledger.models), expected_code='model_budget_exhausted'))
    return cases


class InterruptState(TypedDict):
    confirmed: bool


def dynamic_interrupt_case():
    """Native node replay, with only a harmless local prefix counter."""
    counter = {'prefix': 0, 'after_interrupt': 0}
    def node(state: InterruptState):
        counter['prefix'] += 1
        answer = interrupt({'question': 'A14 test-only confirmation'})
        counter['after_interrupt'] += 1
        return {'confirmed': answer is True}
    saver = InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=None, pickle_fallback=False))
    builder = StateGraph(InterruptState)
    builder.add_node('confirm', node)
    builder.add_edge(START, 'confirm')
    builder.add_edge('confirm', END)
    graph = builder.compile(checkpointer=saver)
    config = {'configurable': {'thread_id': 'a14-dynamic-' + uuid4().hex}, 'callbacks': []}
    with tracing_context(enabled=False, parent=False, replicas=[]):
        paused = graph.invoke({'confirmed': False}, config, durability='sync')
        require(bool(paused.get('__interrupt__')) and counter == {'prefix': 1, 'after_interrupt': 0},
                'dynamic_interrupt_did_not_pause')
        result = graph.invoke(Command(resume=True), config, durability='sync')
    require(result['confirmed'] is True and counter == {'prefix': 2, 'after_interrupt': 1},
            'dynamic_interrupt_prefix_replay_not_observed')
    return {'case': 'native_dynamic_interrupt_reexecutes_node_prefix',
        'node_prefix_executions': counter['prefix'], 'after_interrupt_executions': counter['after_interrupt'],
        'only_effect': 'harmless_in_memory_counter', 'model_or_tool_dispatches': 0,
        'implication': 'Do not place an unguarded side effect before an interrupt.'}


def fresh_saver_case():
    harness = Harness()
    harness.begin()
    require(harness.saver.get_tuple(harness.config()) is not None, 'memory_checkpoint_missing')
    fresh = InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=None, pickle_fallback=False))
    require(fresh.get_tuple(harness.config()) is None, 'fresh_saver_unexpectedly_has_checkpoint')
    return {'case': 'new_in_memory_saver_has_no_previous_checkpoint',
        'original_saver_has_checkpoint': True, 'fresh_saver_has_checkpoint': False,
        'cross_process_persistence_tested': False, 'durable_storage': False}


def execute_probe():
    require(all(version(name) == expected for name, expected in adapter.FRAMEWORK_VERSIONS.items()),
            'fixed_framework_version_required')
    cases = [normal_case(), *negative_cases(), dynamic_interrupt_case(), fresh_saver_case()]
    return {'stage': 'A14_native_checkpoint_semantics_only', 'status': 'passed',
        'framework_semantics_only': True, 'durable_checkpoint': False, 'production_resume': False,
        'provider_calls': 0, 'real_airline_transactions': 0, 'model_quality_score': None,
        'human_review_status': 'human_pending', 'old_runtime_or_keys_read': False,
        'remote_network_or_publication': False, 'framework_versions': adapter.FRAMEWORK_VERSIONS,
        'serializer': {'class': 'JsonPlusSerializer', 'allowed_msgpack_modules': None, 'pickle_fallback': False},
        'native_checkpoint_durability_option': 'sync',
        'checkpoint_backend': 'InMemorySaver', 'checkpoint_scope': 'single_process_memory_only',
        'authority_scope': 'explicit simulated fixture host facts, not production authorization or database ledger',
        'decision': 'defer_production_resume_integration',
        'integration_requirements': ['external durable saver with version and trust policy',
            'reconstruct and compare host authority and complete dispatch ledger from authoritative storage',
            'prove lease generation, token, deadline and budget fencing before every model/tool and final delivery',
            'prove atomic checkpoint-to-ledger mapping and unknown-dispatch rejection across process failure'],
        'limitations': ['No PostgreSQL, filesystem saver, graph checkpoint recovery or production API is added.',
            'Fixture callbacks establish framework semantics, not autonomous model capability or RAG quality.',
            'Thread ID lookup does not authenticate user, workspace, request or actor.',
            'The watermark and call guards are test harness logic and are not integrated with production.',
            'Checkpoint ID and ledger watermark do not establish checkpoint content authenticity.',
            'Native dynamic interrupt reexecutes the beginning of its node on resume.'],
        'cases': cases, 'checks': len(cases)}


def snapshot(output):
    files = [Path(__file__), ROOT / 'requirements/airline-agent.lock',
             ROOT / 'src/support_workbench/airline/agent_graph.py']
    files.extend(Path(inspect.getsourcefile(value)) for value in
        (create_agent, InMemorySaver, JsonPlusSerializer, StateGraph, interrupt))
    sources, hashes = [], {}
    for source in dict.fromkeys(files):
        try:
            relative = source.relative_to(ROOT)
        except ValueError:
            relative = Path('installed-framework') / source.name
        destination = output / 'executed-source' / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        sha = hashlib.sha256(source.read_bytes()).hexdigest()
        hashes[str(relative)] = sha
        sources.append((source, sha))
    (output / 'source-snapshot.json').write_text(json.dumps(hashes, indent=2) + '\n')
    return sources


def main(argv=None):
    parser = SafeParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output.absolute()
    evidence = ROOT / 'evidence'
    if (ROOT.resolve() != ROOT or evidence.is_symlink() or not evidence.is_dir() or
            evidence.resolve() != evidence or output.parent != evidence or
            output.exists() or output.is_symlink()):
        parser.error('new_direct_project_evidence_directory_required')
    output.mkdir()
    sources, snapshot_complete = [], False
    began = time.monotonic()
    started = datetime.now(timezone.utc).isoformat()
    try:
        sources = snapshot(output)
        snapshot_complete = True
        report = execute_probe()
    except Exception as error:
        report = {'stage': 'A14_native_checkpoint_semantics_only', 'status': 'failed',
            'framework_semantics_only': True, 'durable_checkpoint': False, 'production_resume': False,
            'provider_calls': 0, 'model_quality_score': None, 'human_review_status': 'human_pending',
            'error_type': 'probe_or_framework_failure', 'checks': 0,
            'safe_error_code': 'probe_or_framework_failure'}
        if type(error) is ProbeError and str(error) in SAFE_ERROR_CODES:
            report.update(error_type='ProbeError', safe_error_code=str(error))
    report['execution_started_at_utc'] = started
    report['seconds'] = round(time.monotonic() - began, 3)
    report['source_snapshot_complete'] = snapshot_complete
    try:
        report['sources_unchanged_during_execution'] = snapshot_complete and all(
            hashlib.sha256(path.read_bytes()).hexdigest() == sha for path, sha in sources)
    except OSError:
        report['sources_unchanged_during_execution'] = False
    if not report['sources_unchanged_during_execution']:
        report['status'] = 'failed'
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'checks': report['checks'],
        'provider_calls': 0, 'report': str(output / 'report.json')}))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
