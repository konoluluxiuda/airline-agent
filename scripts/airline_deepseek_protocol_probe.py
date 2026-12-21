#!/usr/bin/env python3
"""Frozen protocol continuation: one native diagnostic and one JSON business run.

Uses the EXISTING eight-attempt/USD3 ledger, never resets or retries old runs.
--plan is offline. Each execution flag claims one new request exactly once.
Only the existing private A5 key is read; no credential command-line arguments.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
spec = importlib.util.spec_from_file_location('pilot_helpers', ROOT / 'scripts/airline_deepseek_pilot.py')
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)
STATE = helpers.STATE
OUT = ROOT / 'evidence/airline-a5-protocol-20261116'
CASES = {
    'native': {'case_id': 'PROTO-001', 'protocol': 'native', 'max_provider_calls': 1,
               'reservation_id': '0BMOWC', 'text': helpers.CASES[1]['text'],
               'purpose': 'one-turn native response shape diagnosis, not business task acceptance'},
    'json': {'case_id': 'PROTO-002', 'protocol': 'single_action_json', 'max_provider_calls': 4,
             'reservation_id': '0BMOWC', 'text': helpers.CASES[0]['text'],
             'purpose': 'actual single-action policy/flight/quote feedback and uncommitted proposal'},
}


def binding():
    paths = sorted((ROOT / 'src/support_workbench/airline').glob('*.py'))
    paths += [Path(__file__).resolve(), ROOT / 'scripts/airline_deepseek_pilot.py',
              ROOT / 'scripts/airline_deepseek_web.py', ROOT / 'requirements/airline-agent.lock']
    return {str(path.relative_to(ROOT)): helpers.sha(path) for path in paths}


def preflight():
    from support_workbench.airline.policy_index import PolicyIndex
    module = helpers.launcher()
    state, budget = module.checked_state(STATE, PolicyIndex.load())
    return module, state, budget


def make_plan():
    module, state, budget = preflight()
    if budget['attempts_reserved'] != 2 or budget['charged_microusd'] != 823:
        raise RuntimeError('original_shared_budget_required')
    OUT.mkdir(mode=0o700, exist_ok=True)
    plan = {'date': '2026-11-16', 'authorization': 'User said continue after real-model permission and first bounded pilot results.',
            'scope': 'at most two new simulated requests; existing global eight attempts/USD3 unchanged',
            'old_unknown_runs_replayed': False, 'cases': CASES, 'source_sha256': binding(),
            'provider_budget_before': budget, 'max_new_provider_calls': 5,
            'max_cumulative_provider_reservations': 8, 'max_cumulative_cost_microusd': 3_000_000,
            'new_request_limit': 2, 'automatic_retry': False, 'confirmation_or_submit': False}
    helpers.write_new(OUT / 'plan.json', plan)
    for name in plan['source_sha256']:
        target = OUT / 'executed-source' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as handle:
            handle.write((ROOT / name).read_bytes())
    print('protocol plan and source archive frozen; no key read or provider call')


def execute(which):
    module = helpers.launcher()
    lock_fd = module._host_lock(STATE / 'deepseek-host.lock')
    controller, events, diagnostics = None, [], []
    repository = provider = None
    case = CASES[which]
    try:
        module, state, before_budget = preflight()
        plan = json.loads((OUT / 'plan.json').read_bytes())
        if plan['cases'] != CASES or plan['source_sha256'] != binding():
            raise RuntimeError('frozen_protocol_plan_changed')
        if which == 'native':
            expected_budget = plan['provider_budget_before']
        else:
            expected_budget = json.loads((OUT / 'PROTO-001-result.json').read_bytes())['provider_budget_after']
        if expected_budget != before_budget:
            raise RuntimeError('shared_ledger_changed')
        helpers.write_new(state.path / ('protocol-' + case['case_id'] + '.claim.json'),
                          {'plan_sha256': helpers.sha(OUT / 'plan.json'), 'protocol': case['protocol']})
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline.agent_store import AgentStore
        from support_workbench.airline.provider_store import ProviderBudgetStore
        from support_workbench.airline.deepseek_provider import DeepSeekAdapter, ENDPOINT
        from support_workbench.airline.deepseek_runtime import DeepSeekController
        from support_workbench.airline.policy_index import PolicyIndex
        from support_workbench.airline.contracts import Actor, AirlineError
        import httpx

        class CountedTransport(httpx.BaseTransport):
            def __init__(self):
                self.inner = httpx.HTTPTransport(retries=0, trust_env=False)

            def handle_request(self, request):
                if (request.method != 'POST' or str(request.url) != ENDPOINT
                        or len(events) >= case['max_provider_calls']
                        or len(events) + before_budget['attempts_reserved'] >= 8):
                    raise RuntimeError('protocol_physical_attempt_limit')
                event = {'case_id': case['case_id'], 'sequence': len(events) + 1,
                         'cumulative_sequence': before_budget['attempts_reserved'] + len(events) + 1,
                         'endpoint': ENDPOINT, 'state': 'dispatch_started', 'transport': 'actual_httpx_tls'}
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

        class DiagnosticController(DeepSeekController):
            def _model_callback(self):
                inner = super()._model_callback()
                used = 0
                def one_turn(messages, definitions):
                    nonlocal used
                    if used >= 1:
                        # This deliberate diagnostic cap runs BEFORE the
                        # parent's financial reserve and before physical HTTP.
                        raise AirlineError('diagnostic_single_turn_limit')
                    used += 1
                    return inner(messages, definitions)
                return one_turn

        repository = SQLiteRepository(state.path / 'airline.sqlite3')
        repository.initialize()
        service = AirlineService(repository, workspace=state.workspace)
        store = AgentStore(state.path / module.AGENT_DB)
        if store.recover(state.workspace)['recovered']:
            raise RuntimeError('unfinished_run_refuse_new_protocol_request')
        provider = ProviderBudgetStore(state.path / module.PROVIDER_DB, workspace=state.workspace, **module.PROVIDER_CONFIG)
        before = helpers.effects(repository, state.workspace)
        original_before = json.loads((ROOT / 'evidence/airline-a5-live-20261116/business-before.json').read_bytes())
        if before != original_before:
            raise RuntimeError('protected_business_rows_changed')
        key = module.read_provider_key(state, state.path / 'deepseek.key')
        factory = lambda: DeepSeekAdapter(key, protocol=case['protocol'], transport=CountedTransport(), diagnostic_sink=diagnostics.append)
        cls = DiagnosticController if which == 'native' else DeepSeekController
        controller = cls(service, store, provider, live_enabled=True, policy_index=PolicyIndex.load(),
                         action_protocol=case['protocol'], adapter_factory=factory)
        actor = Actor(state.metadata['accounts']['traveler-charge']['actor_id'])
        request = service.create_request(actor, case['reservation_id'], case['text'])
        helpers.write_new(OUT / (case['case_id'] + '-request.json'), request)
        started = time.monotonic()
        run = controller.start(actor, request['request_id'], request['revision'], case['case_id'] + '-once')
        while run['state'] == 'running' and time.monotonic() - started < 70:
            time.sleep(.1)
            run = controller.get(actor, run['run_id'])
        if run['state'] == 'running':
            controller.cancel(actor, run['run_id'])
        controller.close(wait=True)
        run = controller.get(actor, run['run_id'])
        after = helpers.effects(repository, state.workspace)
        result = {'case_id': case['case_id'], 'purpose': case['purpose'], 'protocol': case['protocol'],
                  'run': run, 'seconds': time.monotonic() - started, 'transport_events': events,
                  'safe_response_shapes': diagnostics, 'provider_budget_before': before_budget,
                  'provider_budget_after': provider.summary(), 'business_effects_unchanged': before == after,
                  'protected_business_after': after, 'confirmation_or_submit_called': False,
                  'old_runs_replayed': False, 'new_server_ports': [], 'human_review_status': 'human_pending'}
        if (run.get('action') or {}).get('type') == 'proposal':
            result['observed_quote'] = service.get_quote(actor, run['action']['quote_id'])
        helpers.write_new(OUT / (case['case_id'] + '-result.json'), result)
        print(json.dumps({'case_id': case['case_id'], 'protocol': case['protocol'], 'state': run['state'],
                          'new_physical_requests': len(events), 'cumulative_reservations': result['provider_budget_after']['attempts_reserved'],
                          'charged_microusd': result['provider_budget_after']['charged_microusd'],
                          'business_effects_unchanged': before == after}, ensure_ascii=False))
    except BaseException as error:
        # A read/delivery/evidence failure can happen while an HTTP response is
        # still in flight. Join first so the snapshot includes late usage.
        if controller is not None:
            controller.close(wait=True)
        final_state = {}
        if provider is not None:
            try:
                final_state['provider_budget_after_join'] = provider.summary()
            except Exception:
                final_state['provider_budget_error'] = 'final_budget_unavailable'
        if repository is not None:
            try:
                final_state['protected_business_after_join'] = helpers.effects(repository, state.workspace)
            except Exception:
                final_state['business_snapshot_error'] = 'final_business_snapshot_unavailable'
        helpers.write_new(OUT / (case['case_id'] + '-interrupted.json'),
                          {'status': 'interrupted_do_not_retry', 'safe_error_code': getattr(error, 'code', 'protocol_probe_failed'),
                           'transport_events': events, 'safe_response_shapes': diagnostics, **final_state})
        print('protocol request stopped; inspect frozen local evidence; no retry', file=sys.stderr)
        raise SystemExit(2) from None
    finally:
        if controller is not None:
            controller.close(wait=True)
        os.close(lock_fd)


if __name__ == '__main__':
    if sys.argv[1:] == ['--plan']:
        make_plan()
    elif sys.argv[1:] == ['--native-diagnostic']:
        execute('native')
    elif sys.argv[1:] == ['--json-business']:
        execute('json')
    else:
        raise SystemExit('use --plan, --native-diagnostic or --json-business; no credential arguments')
