#!/usr/bin/env python3
"""Fresh-state browser replay for indexed policy + actual graph + local fixture.

Only the newly created airline-a3-replay-* state is removed. No provider,
embedding, old credentials, frozen evaluation outputs or remote writes.
"""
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
    parser.add_argument('--port', type=int, default=18202)
    args = parser.parse_args()
    validate_port(args.port)
    if args.port in {18195, 18198, 18201}:
        parser.error('existing demo ports are reserved')
    output = (ROOT / args.out).resolve()
    if output.parent != ROOT / 'evidence' or not output.name.startswith('airline-a3-'):
        parser.error('use a new evidence/airline-a3-* output directory')
    output.mkdir(mode=0o700, exist_ok=False)
    state = ROOT / 'runtime' / ('airline-a3-replay-' + uuid4().hex)
    process, credentials, headers, metadata = None, {}, {}, {}
    base = 'http://127.0.0.1:' + str(args.port)
    checks, page_errors, writes, external_requests = [], [], [], []
    report = {'status': 'failed', 'mode': 'actual-create_agent-indexed-policy-local-fixture',
              'provider_calls': 0, 'checks': checks,
              'limitations': ['One short benchmark source; chunks are not independent documents.',
                              'Fixture feedback does not establish model quality or RAG improvement.',
                              'SQLite reference and one local process; no multi-machine acceptance.',
                              'Manual seen-evidence cache is bounded, temporary, and requires a new search after restart.']}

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
        child = subprocess.Popen([sys.executable, str(ROOT / 'scripts/airline_rag_web.py'),
                                  '--sqlite-reference', '--agent-fixture', '--policy-index',
                                  '--state', str(state), '--port', str(args.port)], cwd=ROOT,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and child.poll() is None:
            try:
                response = httpx.get(base + '/session', headers=headers, trust_env=False, timeout=1)
                if response.status_code == 200 and response.json().get('workspace') == metadata['workspace']:
                    return child
            except (httpx.HTTPError, ValueError):
                pass
            time.sleep(.05)
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
        raise RuntimeError('own_a3_server_not_ready')

    try:
        manifest_path = ROOT / 'data/candidates/airline-rag-v1/manifest.json'
        frozen_candidate = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        init = subprocess.run([sys.executable, str(ROOT / 'scripts/airline_rag_web.py'),
                               '--sqlite-reference', '--agent-fixture', '--policy-index',
                               '--state', str(state), '--init'], cwd=ROOT, capture_output=True, timeout=30)
        record('new_isolated_a3_state_initialized', init.returncode == 0)
        credentials = json.loads((state / 'credentials.json').read_text())['accounts']
        metadata = json.loads((state / 'state.json').read_text())
        headers = {'Authorization': 'Bearer ' + credentials['traveler-charge']['token']}
        process = start()
        with httpx.Client(base_url=base, headers=headers, trust_env=False) as client, sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={'width': 1440, 'height': 1100})
            page.on('pageerror', lambda error: page_errors.append(type(error).__name__))
            page.on('request', lambda request: writes.append(request.url)
                    if request.method == 'POST' and re.search(r'/requests/[^/]+/agent-runs$', request.url) else None)
            page.on('request', lambda request: external_requests.append(request.url)
                    if not request.url.startswith(base + '/') else None)
            page.goto(base, wait_until='networkidle')

            def login(alias, role):
                report['stage'] = 'login-' + alias
                page.locator('#token').fill(credentials[alias]['token'])
                page.locator('#loginForm button[type="submit"]').click()
                expect(page.locator('#identity')).to_contain_text(role)
                expect(page.locator('#token')).to_have_value('')
                expect(page.locator('#agentCapability')).to_contain_text('fixture')

            login('traveler-charge', '旅客')
            capability = client.get('/agent-capabilities').json()
            record('a3_index_is_explicit_single_source_capability',
                   capability['policy_retriever'] == 'bm25-parent-child-v1'
                   and capability['policy_index']['counts'] == {
                       'source_documents': 1, 'parents': 6, 'children': 13,
                       'source_characters': 7676, 'source_utf8_bytes': 7676})
            expect(page.locator('#policyRagPanel')).to_be_visible()
            expect(page.locator('#agentExample')).to_contain_text('Change flight')
            record('page_load_and_capability_do_not_start_graph', not writes)
            page.locator('#loadOrders').click()
            page.locator('#reservationSelect').select_option('0BMOWC')
            expect(page.locator('#reservationDetails')).to_contain_text('0BMOWC')
            page.locator('#requestText').fill('我想改签，请提供可用政策')
            page.locator('#createRequest').click()
            expect(page.locator('#requestInfo')).to_contain_text('修订 1')
            request_id = page.locator('#lookupRequestId').input_value()
            current = '/requests/' + request_id
            report['stage'] = 'manual-policy'
            page.locator('#policyQuery').fill('basic economy flight change')
            with page.expect_response('**/policy-search') as observed:
                page.locator('#searchPolicy').click()
            manual = observed.value.json()
            expect(page.locator('#policySearchResults')).to_contain_text('BM25 分数')
            expect(page.locator('#policySearchResults')).to_contain_text('UTF-8 字节区间')
            evidence_id = manual['hits'][0]['evidence_id']
            page.locator('#policyEvidenceId').fill(evidence_id)
            page.locator('#readPolicy').click()
            expect(page.locator('#policyReadResult')).to_contain_text(evidence_id)
            record('manual_search_read_do_not_start_graph_or_consume_model_budget',
                   not writes and client.get(current + '/agent-runs/current').json()['run'] is None)
            page.screenshot(path=str(output / '01-manual-policy.png'), full_page=True)
            other_request = client.post('/requests', json={'reservation_id': '0BMOWC', 'text': 'separate review context'}).json()['request_id']
            unseen = client.post('/requests/' + other_request + '/policy-read', json={'revision': 1, 'evidence_id': evidence_id})
            record('manual_seen_evidence_is_scoped_to_request', unseen.status_code == 409 and unseen.json()['detail'] == 'evidence_not_observed')
            page.locator('#policyQuery').fill('能不能给我改签')
            with page.expect_response('**/policy-search') as observed:
                page.locator('#searchPolicy').click()
            chinese = observed.value.json()
            expect(page.locator('#policyQueryNotice')).to_contain_text('空结果不能证明')
            record('pure_chinese_is_empty_without_hidden_translation', chinese['status'] == 'empty' and chinese['hits'] == [] and chinese['parents'] == [])
            login('operator', '办理人员')
            expect(page.locator('#searchPolicy')).to_be_disabled()
            expect(page.locator('#policyEvidenceId')).to_have_value('')
            record('identity_switch_clears_manual_policy_and_read_state',
                   not page.locator('#policySearchResults').inner_text() and not page.locator('#policyReadResult').inner_text())
            login('traveler-charge', '旅客')
            page.locator('#lookupRequestId').fill(request_id)
            page.locator('#loadRequest').click()
            expect(page.locator('#requestInfo')).to_contain_text('修订 1')
            page.locator('#policyEvidenceId').fill(evidence_id)
            page.locator('#readPolicy').click()
            expect(page.locator('#notice')).to_contain_text('先手工检索')
            record('page_cannot_reuse_old_identity_seen_ids_without_new_manual_search', not writes)

            report['stage'] = 'first-fixture-run'
            lost = []
            def lose_start(route):
                response = route.fetch()
                lost.append(response.json()['run_id'])
                route.abort('failed')
            page.route('**/requests/*/agent-runs', lose_start)
            page.locator('#startAgent').click()
            expect(page.locator('#agentNotice')).to_contain_text('启动响应未确认')
            page.unroute('**/requests/*/agent-runs', lose_start)
            page.locator('#findAgent').click()
            expect(page.locator('#agentState')).to_have_text('需要补充', timeout=10000)
            first_id = page.locator('#lookupAgentRunId').input_value()
            first = client.get('/agent-runs/' + first_id).json()
            record('unknown_start_is_recovered_without_second_post', len(writes) == 1 and first_id == lost[0])
            record('empty_policy_feedback_ends_first_run', first['counters'] == {'models': 2, 'tools': 2, 'total_models': 2, 'total_tools': 2})
            record('preparation_and_empty_policy_are_real_counted_feedback',
                   [m['name'] for m in first['transcript'] if m['role'] == 'tool'] == ['read_reservation', 'search_policy'])
            page.screenshot(path=str(output / '02-needs-info.png'), full_page=True)

            report['stage'] = 'supplement-and-proposal'
            intent = 'Change flight to 2024-05-16 HAT008 economy gift_card_1617909'
            page.locator('#supplementText').fill(intent)
            page.locator('#supplement').click()
            expect(page.locator('#requestInfo')).to_contain_text('修订 2')
            record('new_revision_clears_ui_seen_ids', page.locator('#policyEvidenceId').input_value() == '' and not page.locator('#policySearchResults').inner_text())
            stale_seen = client.post(current + '/policy-read', json={'revision': 2, 'evidence_id': evidence_id})
            record('new_revision_does_not_inherit_manual_seen_ids', stale_seen.status_code == 409 and stale_seen.json()['detail'] == 'evidence_not_observed')
            page.locator('#startAgent').click()
            expect(page.locator('#agentState')).to_have_text('方案就绪', timeout=10000)
            expect(page.locator('#quoteDetails')).to_contain_text('需补差 42.00')
            expect(page.locator('#agentPolicyEvidence')).to_contain_text('BM25 分数')
            second_id = page.locator('#lookupAgentRunId').input_value()
            quote_id = page.locator('#lookupQuoteId').input_value()
            second = client.get('/agent-runs/' + second_id).json()
            record('full_intent_creates_new_run_with_persistent_request_totals', first_id != second_id and second['revision'] == 2
                   and second['counters'] == {'models': 4, 'tools': 4, 'total_models': 6, 'total_tools': 6})
            feedback = [m for m in second['transcript'] if m['role'] == 'tool']
            record('actual_graph_contains_preparation_policy_flight_and_quote_feedback',
                   [m['name'] for m in feedback] == ['read_reservation', 'search_policy', 'search_flights', 'quote_change']
                   and all(type(m['content']) is dict for m in feedback))
            saved = client.get(current).json()['text']
            retrieval = second['action']['host_policy_evidence']
            record('policy_query_uses_saved_verbatim_request_and_real_index_feedback',
                   retrieval['query'] == saved and retrieval['hits'] == feedback[1]['content']['data']['hits']
                   and retrieval['parents'] == feedback[1]['content']['data']['parents'])
            record('host_delivery_quote_is_observed_and_uncommitted', second['action']['quote_id'] == quote_id
                   and feedback[-1]['content']['data']['quote_id'] == quote_id
                   and client.get('/quotes/' + quote_id + '/receipt').json()['status'] == 'pending'
                   and client.get('/reservations/0BMOWC').json()['flights'][0]['flight_number'] == 'HAT250')
            old = client.get('/agent-runs/' + first_id).json()
            record('old_revision_action_is_suppressed', old.get('stale') is True and old['action'] is None and old['transcript'] == [])
            page.screenshot(path=str(output / '03-rag-proposal.png'), full_page=True)
            for alias in ('traveler-refund', 'operator', 'viewer'):
                other = {'Authorization': 'Bearer ' + credentials[alias]['token']}
                record(alias + '_cannot_read_owner_agent_or_policy_context',
                       client.get('/agent-runs/' + second_id, headers=other).status_code == 403
                       and client.post(current + '/policy-search', headers=other, json={'revision': 2, 'query': 'flight', 'limit': 3}).status_code == 403)

            report['stage'] = 'refresh-and-restart'
            page.reload(wait_until='networkidle')
            login('traveler-charge', '旅客')
            page.locator('#lookupAgentRunId').fill(second_id)
            page.locator('#loadAgentRun').click()
            expect(page.locator('#agentState')).to_have_text('方案就绪')
            expect(page.locator('#agentPolicyEvidence')).to_contain_text('BM25 分数')
            record('refresh_restores_rag_delivery_without_redispatch', len(writes) == 2
                   and client.get('/agent-runs/' + second_id).json()['counters'] == second['counters'])
            before_restart = client.post(current + '/policy-search', json={'revision': 2, 'query': 'basic economy', 'limit': 3}).json()
            cached_id = before_restart['hits'][0]['evidence_id']
            record('manual_read_before_restart_has_no_graph_effect', client.post(current + '/policy-read', json={'revision': 2, 'evidence_id': cached_id}).status_code == 200)
            stop(); process = start()
            page.reload(wait_until='networkidle')
            login('traveler-charge', '旅客')
            page.locator('#lookupAgentRunId').fill(second_id)
            page.locator('#loadAgentRun').click()
            expect(page.locator('#agentState')).to_have_text('方案就绪')
            record('restart_restores_budget_and_revalidates_stored_policy_evidence', len(writes) == 2
                   and client.get('/agent-runs/' + second_id).json()['counters'] == second['counters'])
            cache_lost = client.post(current + '/policy-read', json={'revision': 2, 'evidence_id': cached_id})
            record('restart_requires_new_manual_search_for_seen_ids', cache_lost.status_code == 409 and cache_lost.json()['detail'] == 'evidence_not_observed')

            report['stage'] = 'authorized-host-transaction'
            page.locator('#ownerConsent').check(); page.locator('#confirmQuote').click()
            expect(page.locator('#quoteState')).to_have_text('旅客已确认')
            login('operator', '办理人员')
            expect(page.locator('#startAgent')).to_be_disabled()
            expect(page.locator('#searchPolicy')).to_be_disabled()
            record('operator_login_clears_agent_retrieval_evidence', not page.locator('#agentPolicyEvidence').inner_text())
            page.locator('#lookupQuoteId').fill(quote_id); page.locator('#loadQuote').click()
            expect(page.locator('#quoteState')).to_have_text('旅客已确认')
            page.locator('#operatorConsent').check(); page.locator('#submitQuote').click()
            expect(page.locator('#receiptDetails')).to_contain_text('已办理')
            final = client.get('/reservations/0BMOWC').json()
            gift = next(m for m in final['payment_methods'] if m['id'] == 'gift_card_1617909')
            record('explicit_owner_consent_then_operator_commit_updates_simulated_booking',
                   client.get('/quotes/' + quote_id + '/receipt').json()['status'] == 'committed'
                   and final['flights'][0]['flight_number'] == 'HAT008' and gift['balance_cents'] == 23000)
            page.screenshot(path=str(output / '04-authorized-receipt.png'), full_page=True)
            record('no_uncaught_browser_error_or_external_browser_request', not page_errors and not external_requests)
            browser.close()
            (output / 'runs.json').write_text(json.dumps({'needs_info': first, 'proposal': second}, ensure_ascii=False, indent=2) + '\n')
            (output / 'manual-policy.json').write_text(json.dumps({'search': manual, 'chinese_empty': chinese}, ensure_ascii=False, indent=2) + '\n')
        frozen = json.loads((ROOT / 'runtime/container-image.json').read_text())['source_hashes']
        record('frozen_support_runtime_unchanged', all(hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sha for path, sha in frozen.items()))
        record('candidate_manifest_activation_flags_unchanged', hashlib.sha256(manifest_path.read_bytes()).hexdigest() == frozen_candidate)
        report.update(status='passed', stage='completed', check_count=len(checks), fixture_models=6,
                      tool_dispatches=6, graph_start_posts=len(writes), manual_graph_start_posts=0,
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
        if state.is_dir() and state.parent == ROOT / 'runtime' and state.name.startswith('airline-a3-replay-'):
            shutil.rmtree(state)
        report['temporary_state_removed'] = not state.exists()
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print(json.dumps(report, ensure_ascii=False))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
