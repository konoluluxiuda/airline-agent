#!/usr/bin/env python3
"""Isolated browser replay for the actual graph + explicit fixture A2 host."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', str(ROOT / 'runtime/browser-cache'))
os.environ.setdefault('FONTCONFIG_FILE', str(ROOT / 'runtime/browser-fonts/fonts.conf'))

import httpx
from playwright.sync_api import expect, sync_playwright

from support_workbench.airline.bootstrap import validate_port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--port', type=int, default=18200)
    args = parser.parse_args()
    validate_port(args.port)
    if args.port in {18195, 18198}:
        parser.error('demo ports are reserved')
    output = (ROOT / args.out).resolve()
    if output.parent != ROOT / 'evidence' or not output.name.startswith('airline-a2-'):
        parser.error('use a new evidence/airline-a2-* output directory')
    output.mkdir(mode=0o700, exist_ok=False)
    state = ROOT / 'runtime' / ('airline-a2-replay-' + uuid4().hex)
    process, credentials = None, {}
    base = 'http://127.0.0.1:' + str(args.port)
    checks, page_errors, writes = [], [], []
    report = {'status': 'failed', 'mode': 'actual-create_agent-with-local-fixture',
              'provider_calls': 0, 'checks': checks,
              'limitations': ['Fixture actions do not establish model quality.',
                              'No graph checkpoint replay or real PostgreSQL acceptance.']}

    def record(name, condition=True):
        if not condition:
            raise AssertionError(name)
        checks.append(name)

    def stop():
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)

    def start():
        child = subprocess.Popen([sys.executable, str(ROOT / 'scripts/airline_agent_web.py'),
                                  '--sqlite-reference', '--agent-fixture', '--state', str(state),
                                  '--port', str(args.port)], cwd=ROOT,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and child.poll() is None:
            try:
                response = httpx.get(base + '/session', headers=headers, trust_env=False, timeout=1)
                if response.status_code == 200 and response.json().get('workspace') == metadata['workspace']:
                    return child
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(.05)
        child.terminate()
        child.wait(timeout=5)
        raise RuntimeError('own_a2_server_not_ready')

    try:
        init = subprocess.run([sys.executable, str(ROOT / 'scripts/airline_agent_web.py'),
                               '--sqlite-reference', '--agent-fixture', '--state', str(state), '--init'],
                              cwd=ROOT, capture_output=True, timeout=20)
        record('new_isolated_a2_state_initialized', init.returncode == 0)
        credentials = json.loads((state / 'credentials.json').read_text())['accounts']
        metadata = json.loads((state / 'state.json').read_text())
        headers = {'Authorization': 'Bearer ' + credentials['traveler-charge']['token']}
        process = start()
        with httpx.Client(base_url=base, headers=headers, trust_env=False) as client, sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={'width': 1440, 'height': 1100})
            page.on('pageerror', lambda error: page_errors.append(type(error).__name__))
            page.on('request', lambda request: writes.append(request.url) if request.method == 'POST' and re.search(r'/requests/[^/]+/agent-runs$', request.url) else None)
            page.goto(base, wait_until='networkidle')

            def login(alias, role):
                report['stage'] = 'login-' + alias
                page.locator('#token').fill(credentials[alias]['token'])
                page.locator('#loginForm button[type="submit"]').click()
                expect(page.locator('#identity')).to_contain_text(role)
                expect(page.locator('#token')).to_have_value('')

            login('traveler-charge', '旅客')
            expect(page.locator('#agentCapability')).to_contain_text('fixture')
            record('capability_explicitly_fixture_and_no_automatic_start', len(writes) == 0)
            page.locator('#loadOrders').click()
            expect(page.locator('#reservationSelect option[value="0BMOWC"]')).to_have_count(1)
            page.locator('#reservationSelect').select_option('0BMOWC')
            expect(page.locator('#reservationDetails')).to_contain_text('0BMOWC')
            page.locator('#requestText').fill('请更换一天，目标日期待补充')
            page.locator('#createRequest').click()
            expect(page.locator('#requestInfo')).to_contain_text('修订 1')
            request_id = page.locator('#lookupRequestId').input_value()
            record('request_creation_does_not_invoke_graph', client.get('/requests/' + request_id + '/agent-runs/current').json()['run'] is None)

            # The host executes, then the browser loses the start response.
            # Recovery must query the same persisted run, never replay the POST.
            lost = []
            def lose_start(route):
                response = route.fetch()
                lost.append(response.json()['run_id'])
                route.abort('failed')
            page.route('**/requests/*/agent-runs', lose_start)
            page.locator('#startAgent').click()
            expect(page.locator('#agentNotice')).to_contain_text('启动响应未确认')
            page.unroute('**/requests/*/agent-runs', lose_start)
            expect(page.locator('#startAgent')).to_be_disabled()
            record('lost_start_response_stops_write_retry', len(writes) == 1 and len(lost) == 1)
            page.locator('#findAgent').click()
            expect(page.locator('#agentState')).to_have_text('需要补充', timeout=10000)
            first_id = page.locator('#lookupAgentRunId').input_value()
            first = client.get('/agent-runs/' + first_id).json()
            record('current_query_recovers_exact_lost_start_run', first_id == lost[0])
            record('missing_date_tool_feedback_ends_run', first['counters']['models'] == 3 and first['counters']['tools'] == 2)
            page.screenshot(path=str(output / '01-needs-info.png'), full_page=True)

            page.locator('#supplementText').fill('改到 2024-05-16，HAT008，economy，gift_card_1617909')
            page.locator('#supplement').click()
            expect(page.locator('#requestInfo')).to_contain_text('修订 2')
            page.locator('#startAgent').click()
            expect(page.locator('#agentState')).to_have_text('方案就绪', timeout=10000)
            expect(page.locator('#quoteDetails')).to_contain_text('需补差 42.00')
            second_id = page.locator('#lookupAgentRunId').input_value()
            quote_id = page.locator('#lookupQuoteId').input_value()
            second = client.get('/agent-runs/' + second_id).json()
            record('new_revision_uses_new_run', first_id != second_id and second['revision'] == 2)
            record('persistent_request_budget_keeps_previous_run', second['counters'] == {'models': 4, 'tools': 3, 'total_models': 7, 'total_tools': 5})
            feedback = [m for m in second['transcript'] if m['role'] == 'tool']
            record('actual_graph_transcript_contains_three_structured_tool_feedbacks', [m['name'] for m in feedback] == ['read_reservation', 'search_flights', 'quote_change'] and all(type(m['content']) is dict for m in feedback))
            record('tool_quote_reference_matches_host_delivery', second['action']['quote_id'] == quote_id and feedback[-1]['content']['data']['quote_id'] == quote_id)
            old = client.get('/agent-runs/' + first_id).json()
            record('old_revision_model_output_is_not_delivered', old.get('stale') is True and old['action'] is None)
            record('agent_did_not_confirm_or_submit', client.get('/quotes/' + quote_id + '/receipt').json()['status'] == 'pending' and client.get('/reservations/0BMOWC').json()['flights'][0]['flight_number'] == 'HAT250')
            page.screenshot(path=str(output / '02-agent-proposal.png'), full_page=True)

            for alias in ('traveler-refund', 'operator', 'viewer'):
                other = {'Authorization': 'Bearer ' + credentials[alias]['token']}
                record(alias + '_cannot_read_owner_agent_run', client.get('/agent-runs/' + second_id, headers=other).status_code == 403)

            page.reload(wait_until='networkidle')
            login('traveler-charge', '旅客')
            page.locator('#lookupAgentRunId').fill(second_id)
            page.locator('#loadAgentRun').click()
            expect(page.locator('#agentState')).to_have_text('方案就绪')
            expect(page.locator('#quoteDetails')).to_contain_text('42.00')
            record('refresh_recovers_run_without_model_or_tool_dispatch', len(writes) == 2 and client.get('/agent-runs/' + second_id).json()['counters'] == second['counters'])

            stop()
            process = start()
            page.reload(wait_until='networkidle')
            login('traveler-charge', '旅客')
            page.locator('#lookupAgentRunId').fill(second_id)
            page.locator('#loadAgentRun').click()
            expect(page.locator('#agentState')).to_have_text('方案就绪')
            record('process_restart_keeps_budget_and_final_action', client.get('/agent-runs/' + second_id).json()['counters'] == second['counters'] and len(writes) == 2)
            page.locator('#ownerConsent').check()
            page.locator('#confirmQuote').click()
            expect(page.locator('#quoteState')).to_have_text('旅客已确认')
            login('operator', '办理人员')
            expect(page.locator('#startAgent')).to_be_disabled()
            page.locator('#lookupQuoteId').fill(quote_id)
            page.locator('#loadQuote').click()
            expect(page.locator('#quoteState')).to_have_text('旅客已确认')
            page.locator('#operatorConsent').check()
            page.locator('#submitQuote').click()
            expect(page.locator('#receiptDetails')).to_contain_text('已办理')
            record('trusted_owner_and_operator_finish_host_transaction', client.get('/quotes/' + quote_id + '/receipt').json()['status'] == 'committed')
            page.screenshot(path=str(output / '03-authorized-receipt.png'), full_page=True)
            record('no_uncaught_browser_error', not page_errors)
            browser.close()
            (output / 'runs.json').write_text(json.dumps({'needs_info': first, 'proposal': second}, ensure_ascii=False, indent=2) + '\n')
        frozen = json.loads((ROOT / 'runtime/container-image.json').read_text())['source_hashes']
        record('frozen_support_runtime_unchanged', all(hashlib.sha256((ROOT / p).read_bytes()).hexdigest() == sha for p, sha in frozen.items()))
        report.update(status='passed', stage='completed', check_count=len(checks),
                      fixture_models=7, tool_dispatches=5, graph_start_posts=len(writes),
                      frozen_files_checked=len(frozen), browser_errors=page_errors)
    except Exception as error:
        report['failure_type'] = type(error).__name__
        report['failed_after_check'] = checks[-1] if checks else None
        message = str(error)
        for account in credentials.values():
            message = message.replace(account['token'], '[redacted]')
        (output / 'failure.txt').write_text(message[:4000] + '\n')
    finally:
        stop()
        if state.is_dir() and state.parent == ROOT / 'runtime' and state.name.startswith('airline-a2-replay-'):
            shutil.rmtree(state)
        report['temporary_state_removed'] = not state.exists()
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps(report, ensure_ascii=False))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
