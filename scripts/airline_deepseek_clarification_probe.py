#!/usr/bin/env python3
"""One new JSON clarification request within the ORIGINAL last attempt.

--plan is read-only for runtime and never reads a key. --execute-live claims
exactly one new request, uses the existing seven-attempt ledger and permits at
most one physical HTTP attempt. The original financial gate stops a second
provider call; no prompt, tools, budget, ledger or old run is reset or resumed.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
SPEC = importlib.util.spec_from_file_location('clarification_pilot_helpers', ROOT / 'scripts/airline_deepseek_pilot.py')
helpers = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(helpers)
STATE = helpers.STATE
OUT = ROOT / 'evidence/airline-a7-clarification-20261116'
ORIGINAL_PROTECTED = ROOT / 'evidence/airline-a5-live-20261116/business-before.json'
CASE = {'case_id': 'CLARIFY-001', 'reservation_id': '0BMOWC',
        'protocol': 'single_action_json', 'text': helpers.CASES[1]['text']}
KINDS = ('reservation', 'profile', 'flight', 'request', 'quote', 'confirmation', 'receipt', 'ledger', 'policy')


def binding():
    paths = sorted((ROOT / 'src/support_workbench/airline').glob('*.py'))
    paths += [Path(__file__).resolve(), Path(helpers.__file__),
              ROOT / 'scripts/airline_deepseek_web.py', ROOT / 'requirements/airline-agent.lock',
              ROOT / 'migrations/airline_001.sql']
    return {str(p.relative_to(ROOT)): helpers.sha(p) for p in paths}


def full_business_snapshot(repository, workspace, *, exclude_request=None):
    """All nine entity kinds and workspace membership/operations/audit facts.

    Entity hashes retain ID, owner, version and data. Only this probe's newly
    created request may be excluded, never a quote or an older request.
    """
    import hashlib
    result = {'entities': {}}
    with repository.transaction(workspace) as tx:
        for kind in KINDS:
            digest, count, after = hashlib.sha256(), 0, None
            while True:
                batch = tx.list(kind, limit=1000, after_id=after)
                for row in batch:
                    if kind == 'request' and row['id'] == exclude_request:
                        continue
                    digest.update(helpers.dump(row))
                    count += 1
                if len(batch) < 1000:
                    break
                after = batch[-1]['id']
            result['entities'][kind] = {'rows': count, 'sha256': digest.hexdigest()}
        # Static host-only queries; never tool arguments or model-visible SQL.
        queries = {
            'members': 'SELECT actor_id,role,owner_id,active FROM airline_members WHERE workspace=? ORDER BY actor_id',
            'operations': 'SELECT operation_key,actor_id,quote_id,digest,receipt_id FROM airline_operations WHERE workspace=? ORDER BY operation_key',
            'audit': 'SELECT event_id,event,data_json,created_at_ns FROM airline_audit WHERE workspace=? ORDER BY event_id',
        }
        for name, query in queries.items():
            rows = [list(row) for row in tx._execute(query, (workspace,)).fetchall()]
            result[name] = {'rows': len(rows), 'sha256': hashlib.sha256(helpers.dump(rows)).hexdigest()}
    return result


def no_active_runs(state, module):
    path = state.path / module.AGENT_DB
    connection = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)
    try:
        connection.execute('PRAGMA query_only=ON')
        if connection.execute("SELECT 1 FROM airline_agent_runs WHERE workspace=? AND state='running' LIMIT 1",
                              (state.workspace,)).fetchone() is not None:
            raise RuntimeError('active_run_refuse_new_clarification')
    finally:
        connection.close()


def preflight():
    from support_workbench.airline.policy_index import PolicyIndex
    module = helpers.launcher()
    state, budget = module.checked_state(STATE, PolicyIndex.load())
    if (budget['attempts_reserved'] != 7 or budget['charged_microusd'] != 3793
            or budget['attempts_remaining'] != 1 or budget['max_attempts'] != 8
            or budget['max_cost_microusd'] != 3_000_000
            or budget['pending_attempts'] or budget['unknown_attempts']):
        raise RuntimeError('original_last_attempt_required')
    no_active_runs(state, module)
    return module, state, budget


def make_plan():
    _module, state, budget = preflight()
    OUT.mkdir(mode=0o700, exist_ok=True)
    plan = {'date': '2026-11-16', 'status': 'frozen_before_new_live_request',
            'authorization': 'User continued after real-model permission and A6 results; use only the original remaining attempt.',
            'case': CASE, 'workspace': state.workspace, 'state': str(STATE),
            'provider_budget_before': budget, 'source_sha256': binding(),
            'original_business_hashes_sha256': helpers.sha(ORIGINAL_PROTECTED),
            'max_new_requests': 1, 'max_new_physical_attempts': 1,
            'max_cumulative_attempts': 8, 'max_cumulative_cost_microusd': 3_000_000,
            'automatic_retry': False, 'confirmation_or_submit': False,
            'old_runs_resumed_or_replayed': False,
            'second_model_callback': 'original_provider_attempt_budget_gate_before_physical_HTTP',
            'success_review': ['Host delivers needs_info with a request for the missing target date.',
                               'No invented date, quote, transaction or request confirmation.',
                               'Only this one new request differs in the business tables.'],
            'model_quality_score': False, 'human_review_status': 'human_pending'}
    helpers.write_new(OUT / 'plan.json', plan)
    for name, expected in plan['source_sha256'].items():
        target = OUT / 'executed-source' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as handle:
            handle.write((ROOT / name).read_bytes())
        if helpers.sha(target) != expected:
            raise RuntimeError('source_archive_mismatch')
    print('one-request clarification plan frozen; runtime read-only; no key read or provider call')


def execute():
    module = helpers.launcher()
    lock_fd = module._host_lock(STATE / 'deepseek-host.lock')
    controller = repository = provider = state = request = None
    claimed = False
    events, diagnostics = [], []
    try:
        module, state, budget = preflight()
        plan = json.loads((OUT / 'plan.json').read_bytes())
        if (plan['case'] != CASE or plan['workspace'] != state.workspace or plan['state'] != str(STATE)
                or plan['provider_budget_before'] != budget or plan['source_sha256'] != binding()
                or plan['original_business_hashes_sha256'] != helpers.sha(ORIGINAL_PROTECTED)
                or plan['max_new_requests'] != 1 or plan['max_new_physical_attempts'] != 1
                or plan['max_cumulative_attempts'] != 8 or plan['max_cumulative_cost_microusd'] != 3_000_000
                or plan['automatic_retry'] is not False or plan['confirmation_or_submit'] is not False):
            raise RuntimeError('frozen_clarification_plan_changed')
        if any(helpers.sha(OUT / 'executed-source' / name) != expected
               for name, expected in plan['source_sha256'].items()):
            raise RuntimeError('source_archive_mismatch')
        helpers.write_new(state.path / 'clarification-CLARIFY-001.claim.json',
                          {'plan_sha256': helpers.sha(OUT / 'plan.json'), 'max_new_requests': 1, 'max_new_attempts': 1})
        claimed = True
        helpers.write_new(OUT / 'execution-claim.json', {'plan_sha256': helpers.sha(OUT / 'plan.json')})
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline.agent_store import AgentStore
        from support_workbench.airline.provider_store import ProviderBudgetStore
        from support_workbench.airline.deepseek_provider import DeepSeekAdapter, ENDPOINT
        from support_workbench.airline.deepseek_runtime import DeepSeekController
        from support_workbench.airline.policy_index import PolicyIndex
        from support_workbench.airline.contracts import Actor
        import httpx

        class CountedTransport(httpx.BaseTransport):
            def __init__(self):
                self.inner = httpx.HTTPTransport(retries=0, trust_env=False)

            def handle_request(self, request):
                if (request.method != 'POST' or str(request.url) != ENDPOINT or len(events) >= 1
                        or budget['attempts_reserved'] + len(events) >= 8):
                    raise RuntimeError('clarification_physical_attempt_limit')
                event = {'case_id': CASE['case_id'], 'sequence': len(events) + 1,
                         'cumulative_sequence': budget['attempts_reserved'] + len(events) + 1,
                         'transport': 'actual_httpx_tls', 'state': 'dispatch_started', 'endpoint': ENDPOINT}
                events.append(event)
                try:
                    response = self.inner.handle_request(request)
                except Exception:
                    event['state'] = 'transport_outcome_unknown'
                    raise
                event.update(state='response_headers_received', http_status=response.status_code)
                return response

            def close(self):
                self.inner.close()

        repository = SQLiteRepository(state.path / 'airline.sqlite3')
        repository.initialize()
        service = AirlineService(repository, workspace=state.workspace)
        store = AgentStore(state.path / module.AGENT_DB)
        provider = ProviderBudgetStore(state.path / module.PROVIDER_DB, workspace=state.workspace, **module.PROVIDER_CONFIG)
        before = full_business_snapshot(repository, state.workspace)
        original = json.loads(ORIGINAL_PROTECTED.read_bytes())
        if (set(original) != set(helpers.EFFECT_KINDS)
                or any(before['entities'][kind] != value for kind, value in original.items())):
            raise RuntimeError('original_protected_business_rows_changed')
        helpers.write_new(OUT / 'business-before.json', before)
        key = module.read_provider_key(state, state.path / 'deepseek.key')
        controller = DeepSeekController(service, store, provider, live_enabled=True,
            policy_index=PolicyIndex.load(), action_protocol=CASE['protocol'],
            adapter_factory=lambda: DeepSeekAdapter(key, protocol=CASE['protocol'],
                transport=CountedTransport(), diagnostic_sink=diagnostics.append))
        actor = Actor(state.metadata['accounts']['traveler-charge']['actor_id'])
        request = service.create_request(actor, CASE['reservation_id'], CASE['text'])
        helpers.write_new(OUT / 'CLARIFY-001-request.json', request)
        started = time.monotonic()
        run = controller.start(actor, request['request_id'], request['revision'], 'CLARIFY-001-once')
        while run['state'] == 'running' and time.monotonic() - started < 70:
            time.sleep(.1)
            run = controller.get(actor, run['run_id'])
        if run['state'] == 'running':
            controller.cancel(actor, run['run_id'])
        controller.close(wait=True)
        run = controller.get(actor, run['run_id'])
        after = full_business_snapshot(repository, state.workspace, exclude_request=request['request_id'])
        current_request = service.get_request(actor, request['request_id'])
        result = {'case_id': CASE['case_id'], 'protocol': CASE['protocol'], 'run': run,
            'seconds': time.monotonic() - started, 'transport_events': events,
            'safe_response_shapes': diagnostics, 'provider_budget_before': budget,
            'provider_budget_after': provider.summary(), 'business_before': before,
            'business_after_excluding_one_new_request': after,
            'only_one_new_request_business_change': before == after,
            'current_request': current_request,
            'needs_info_delivered': run['state'] == 'needs_info' and (run.get('action') or {}).get('type') == 'needs_info',
            'quote_generated': current_request['quote_id'] is not None,
            'confirmation_or_submit_called': False, 'old_runs_resumed_or_replayed': False,
            'new_server_ports': [], 'human_review_status': 'human_pending', 'model_quality_score': False,
            'executed_sources_still_match': plan['source_sha256'] == binding()}
        helpers.write_new(OUT / 'CLARIFY-001-result.json', result)
        print(json.dumps({'case_id': CASE['case_id'], 'state': run['state'],
            'new_physical_requests': len(events), 'cumulative_attempts': result['provider_budget_after']['attempts_reserved'],
            'charged_microusd': result['provider_budget_after']['charged_microusd'],
            'only_one_new_request_business_change': before == after}, ensure_ascii=False))
    except BaseException as error:
        # Join BEFORE any final evidence, including a response that arrived late.
        if controller is not None:
            controller.close(wait=True)
        final = {}
        if provider is not None:
            try:
                final['provider_budget_after_join'] = provider.summary()
            except Exception:
                final['provider_budget_error'] = 'final_budget_unavailable'
        if repository is not None and state is not None:
            try:
                final['business_after_join'] = full_business_snapshot(repository, state.workspace,
                    exclude_request=None if request is None else request['request_id'])
            except Exception:
                final['business_snapshot_error'] = 'final_business_snapshot_unavailable'
        # Preflight/claim rejection is still recorded without disturbing an old result.
        interrupted = OUT / 'CLARIFY-001-interrupted.json'
        if claimed and not interrupted.exists():
            helpers.write_new(interrupted, {'status': 'interrupted_do_not_retry',
                'safe_error_code': getattr(error, 'code', 'clarification_probe_failed'),
                'transport_events': events, 'safe_response_shapes': diagnostics, **final})
        print('clarification request stopped; inspect frozen evidence; no retry', file=sys.stderr)
        raise SystemExit(2) from None
    finally:
        if controller is not None:
            controller.close(wait=True)
        os.close(lock_fd)


if __name__ == '__main__':
    if sys.argv[1:] == ['--plan']:
        make_plan()
    elif sys.argv[1:] == ['--execute-live']:
        execute()
    else:
        raise SystemExit('use --plan or --execute-live; no credential or state overrides')
