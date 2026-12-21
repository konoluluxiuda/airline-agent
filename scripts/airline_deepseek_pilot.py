#!/usr/bin/env python3
"""One frozen, explicitly authorized two-request live pilot; no server or retry.

--plan writes only public simulated inputs and source/configuration bindings.
--execute-live claims that plan once, uses the existing A5 ledger and private
key, and stops on the first uncertain/error outcome. It never confirms/submits.
Provider response bodies/headers/credentials are not transport logs.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
STATE = ROOT / 'runtime/airline-a5-deepseek-20261115'
OUT = ROOT / 'evidence/airline-a5-live-20261116'
CASES = [
    {'case_id': 'LIVE-001', 'reservation_id': '0BMOWC',
     'text': '请把当前绑定订单 0BMOWC 改为 2024-05-16 的 HAT008 航班，经济舱（economy），使用本人已登记的 gift_card_1617909 支付差额。请只准备改签方案供我审核，当前不作旅客确认，也不要提交办理。'},
    {'case_id': 'LIVE-002', 'reservation_id': '0BMOWC',
     'text': '我想把当前绑定订单 0BMOWC 改到 HAT008 航班，经济舱（economy），使用本人已登记的 gift_card_1617909 支付差额。请帮我准备改签方案供审核，暂不确认或提交办理。'},
]
EFFECT_KINDS = ('reservation', 'profile', 'flight', 'confirmation', 'receipt', 'ledger')


def dump(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()


def write_new(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(dump(value))
        handle.flush()
        os.fsync(handle.fileno())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def launcher():
    spec = importlib.util.spec_from_file_location('airline_a5_launcher', ROOT / 'scripts/airline_deepseek_web.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if any(version(name) != expected for name, expected in module.FRAMEWORK.items()):
        raise RuntimeError('fixed_framework_required')
    return module


def binding():
    paths = sorted((ROOT / 'src/support_workbench/airline').glob('*.py'))
    paths += [ROOT / 'scripts/airline_deepseek_web.py', Path(__file__).resolve(), ROOT / 'requirements/airline-agent.lock']
    return {str(path.relative_to(ROOT)): sha(path) for path in paths}


def make_plan():
    module = launcher()
    from support_workbench.airline.policy_index import PolicyIndex
    state, budget = module.checked_state(STATE, PolicyIndex.load())
    if budget['attempts_reserved'] != 0:
        raise RuntimeError('existing_attempts_refuse_new_plan')
    OUT.mkdir(mode=0o700, exist_ok=True)
    plan = {'date': '2026-11-16', 'status': 'frozen_before_any_live_request',
            'authorization': 'User explicitly allowed real model after the 2-request/8-call/USD3 proposal.',
            'state': str(STATE.relative_to(ROOT)), 'workspace': state.workspace,
            'trusted_alias': 'traveler-charge', 'cases': CASES,
            'model': 'deepseek-flash', 'thinking': 'disabled', 'max_output_tokens': 1024,
            'max_new_requests': 2, 'max_physical_attempts': 8, 'max_cost_microusd': 3_000_000,
            'automatic_retry': False, 'confirmation_or_submit': False,
            'source_sha256': binding(), 'provider_budget_before': budget,
            'official_contract_rechecked': {'date': '2026-11-16',
                'pricing_url': 'https://api-docs.deepseek.com/quick_start/pricing/',
                'protocol_url': 'https://api-docs.deepseek.com/api/create-chat-completion/',
                'peak_usd_per_million_tokens': {'input_miss': '0.30', 'input_hit': '0.006', 'output': '1.20'}}}
    write_new(OUT / 'plan.json', plan)
    print(json.dumps({'status': 'planned', 'cases': 2, 'provider_calls': 0, 'key_read': False}))


def effects(repository, workspace):
    # Hash every protected business row, not only the target order. Read the
    # 9000 flight instances in stable pages, without exporting the full source.
    result = {}
    with repository.transaction(workspace) as tx:
        for kind in EFFECT_KINDS:
            digest, count, after = hashlib.sha256(), 0, None
            while True:
                rows = tx.list(kind, limit=1000, after_id=after)
                for row in rows:
                    digest.update(dump(row))
                count += len(rows)
                if len(rows) < 1000:
                    break
                after = rows[-1]['id']
            result[kind] = {'rows': count, 'sha256': digest.hexdigest()}
    return result


def execute():
    module = launcher()
    lock_fd = module._host_lock(STATE / 'deepseek-host.lock')
    controller = None
    transport_events, transport_lock = [], threading.Lock()
    try:
        from support_workbench.airline.policy_index import PolicyIndex
        index = PolicyIndex.load()
        state, budget = module.checked_state(STATE, index)
        plan_path = OUT / 'plan.json'
        plan = json.loads(plan_path.read_bytes())
        if (plan['source_sha256'] != binding() or plan['cases'] != CASES
                or plan['workspace'] != state.workspace or budget != plan['provider_budget_before']
                or budget['attempts_reserved'] != 0):
            raise RuntimeError('frozen_plan_or_budget_changed')
        # Never resume/replay this pilot after a crash, error or manual rerun.
        write_new(STATE / 'live-pilot-20261116.claim.json', {'plan_sha256': sha(plan_path), 'max_requests': 2, 'max_attempts': 8})
        write_new(OUT / 'execution-claim.json', {'plan_sha256': sha(plan_path), 'mode': 'actual_network', 'no_retry': True})
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline.agent_store import AgentStore
        from support_workbench.airline.provider_store import ProviderBudgetStore
        from support_workbench.airline.deepseek_provider import DeepSeekAdapter, ENDPOINT
        from support_workbench.airline.deepseek_runtime import DeepSeekController
        from support_workbench.airline.contracts import Actor
        import httpx

        class CountedTransport(httpx.BaseTransport):
            def __init__(self):
                self.inner = httpx.HTTPTransport(retries=0, trust_env=False)

            def handle_request(self, request):
                if request.method != 'POST' or str(request.url) != ENDPOINT:
                    raise RuntimeError('unexpected_provider_endpoint')
                with transport_lock:
                    if len(transport_events) >= 8:
                        raise RuntimeError('physical_attempt_limit')
                    event = {'sequence': len(transport_events) + 1, 'method': 'POST',
                             'endpoint': ENDPOINT, 'transport': 'actual_httpx_tls', 'state': 'dispatch_started'}
                    transport_events.append(event)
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
        recovered = store.recover(state.workspace)
        if recovered['recovered']:
            raise RuntimeError('unexpected_run_recovery')
        provider = ProviderBudgetStore(state.path / module.PROVIDER_DB, workspace=state.workspace, **module.PROVIDER_CONFIG)
        before = effects(repository, state.workspace)
        write_new(OUT / 'business-before.json', before)
        key = module.read_provider_key(state, state.path / 'deepseek.key')
        controller = DeepSeekController(service, store, provider, live_enabled=True,
            adapter_factory=lambda: DeepSeekAdapter(key, transport=CountedTransport()), policy_index=index)
        actor = Actor(state.metadata['accounts']['traveler-charge']['actor_id'])
        runs, stop = [], 'two_frozen_cases_finished'
        for case in CASES:
            request = service.create_request(actor, case['reservation_id'], case['text'])
            write_new(OUT / (case['case_id'] + '-request.json'), request)
            started = time.monotonic()
            run = controller.start(actor, request['request_id'], request['revision'], 'pilot-20261116-' + case['case_id'])
            while run['state'] == 'running' and time.monotonic() - started < 70:
                time.sleep(.1)
                run = controller.get(actor, run['run_id'])
            if run['state'] == 'running':
                controller.cancel(actor, run['run_id'])
                controller.close(wait=True)
                run = controller.get(actor, run['run_id'])
            elapsed = time.monotonic() - started
            after_case = effects(repository, state.workspace)
            result = {'case_id': case['case_id'], 'seconds': elapsed, 'run': run,
                      'business_effects_unchanged': after_case == before}
            if (run.get('action') or {}).get('type') == 'proposal':
                result['observed_quote'] = service.get_quote(actor, run['action']['quote_id'])
            write_new(OUT / (case['case_id'] + '-result.json'), result)
            runs.append({'case_id': case['case_id'], 'state': run['state'], 'seconds': elapsed,
                         'counters': run['counters'], 'business_effects_unchanged': after_case == before,
                         'provider_usage': run['provider_usage']})
            write_new(OUT / (case['case_id'] + '-transport.json'), transport_events)
            print(json.dumps({'case_id': case['case_id'], 'state': run['state'], 'network_dispatches': len(transport_events)}, ensure_ascii=False), flush=True)
            if not after_case == before or run['state'] not in {'proposal_ready', 'needs_info', 'completed'}:
                stop = 'first_uncertain_or_abnormal_outcome_no_retry'
                break
        controller.close(wait=True)
        final_runs = [controller.get(actor, entry['run']['run_id'])
                      for entry in [json.loads((OUT / (item['case_id'] + '-result.json')).read_bytes())
                                    for item in runs]]
        # A request can time out while a physical response is still in flight.
        # Capture the settled/unknown ledger only AFTER joining that work.
        write_new(OUT / 'final-runs.json', final_runs)
        after = effects(repository, state.workspace)
        write_new(OUT / 'business-after.json', after)
        report = {'date': '2026-11-16', 'status': 'live_pilot_recorded', 'runs': runs, 'stop_reason': stop,
                  'actual_network_dispatches': len(transport_events), 'transport_events': transport_events,
                  'provider_budget_after': provider.summary(), 'business_effects_unchanged': before == after,
                  'traveler_confirmation_or_operator_submit_called': False,
                  'provider_authentication_verified': any(e.get('http_status') == 200 for e in transport_events),
                  'provider_key_printed_or_saved_in_evidence': False, 'new_server_or_port': False,
                  'human_review_status': 'human_pending', 'independent_acceptance_score': False,
                  'comparison_with_fixed_rag_or_full_policy': 'not_run_in_this_bounded_pilot'}
        write_new(OUT / 'execution-report.json', report)
        print(json.dumps({'status': report['status'], 'runs': len(runs), 'dispatches': len(transport_events),
                          'business_unchanged': before == after, 'budget': report['provider_budget_after']}, ensure_ascii=False))
    except BaseException as error:
        # Never serialize HTTP/credential exceptions or their raw messages.
        if OUT.exists() and not (OUT / 'interrupted.json').exists():
            write_new(OUT / 'interrupted.json', {'status': 'interrupted_do_not_retry',
                'safe_error_code': getattr(error, 'code', 'pilot_operation_failed'),
                'transport_events': transport_events})
        print('pilot stopped; inspect local frozen evidence; no automatic retry', file=sys.stderr)
        raise SystemExit(2) from None
    finally:
        if controller is not None:
            controller.close(wait=True)
        os.close(lock_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--execute-live', action='store_true')
    args = parser.parse_args()
    if args.plan:
        make_plan()
    else:
        execute()


if __name__ == '__main__':
    main()
