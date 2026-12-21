#!/usr/bin/env python3
"""A18 offline hub plus fresh A3 fixture booking lifecycle acceptance.

Uses only its own private state at loopback 18221. Historical real-model records
remain read-only, and candidate readback is never treated as the booking flow.
No provider environment, network publication, download or real payment.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / '.venv-airline-agent/bin/python'
CLI = ROOT / 'scripts/airline_rag_web.py'
FLAGS = ['--sqlite-reference', '--agent-fixture', '--policy-index']
INTENT = 'Change flight to 2024-05-16 HAT008 economy gift_card_1617909'
PORT = 18221


class ReplayError(RuntimeError):
    """Only fixed local check codes; no exception/credential reflection."""


def require(condition, code):
    if not condition:
        raise ReplayError(code)


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def binding(path):
    require(path.is_file() and not path.is_symlink(), 'source_file_invalid')
    body = path.read_bytes()
    return {'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}


def environment():
    return {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
            'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1',
            'LANGCHAIN_TRACING': 'false', 'LANGCHAIN_TRACING_V2': 'false', 'LANGSMITH_TRACING': 'false'}


def available():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', PORT))
    finally:
        listener.close()


class Child:
    def __init__(self, label, args):
        self.label, self.stopped = label, False
        # Logs are discarded, never copied into artifacts or failure messages.
        self.process = subprocess.Popen([str(PYTHON), *map(str, args)], cwd=ROOT, env=environment(),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def wait(self):
        try:
            require(self.process.wait(timeout=30) == 0, 'owned_init_failed')
        except subprocess.TimeoutExpired:
            raise ReplayError('owned_init_timeout') from None

    def stop(self):
        if self.stopped:
            return
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
                self.process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=5)
            except ProcessLookupError:
                self.process.wait(timeout=5)
        self.stopped = True


class Replay:
    def __init__(self, output, bundle):
        self.output, self.bundle = output, bundle
        self.state = ROOT / 'runtime' / ('airline-a3-a18-' + uuid4().hex)
        self.owned, self.state_identity, self.api = False, None, None
        self.tokens, self.metadata, self.children = {}, {}, []
        self.checks, self.stage = [], 'preflight'
        self.report = {'stage': 'A18_offline_hub_and_A3_fixture_business_closeout', 'status': 'running',
            'provider_calls': 0, 'external_network_calls': 0, 'real_payments': False,
            'candidate_used_for_booking': False, 'historical_real_records_executed': False,
            'model_quality_score': None, 'human_review_status': 'human_pending', 'checks': self.checks,
            'started_at_utc': datetime.now(timezone.utc).isoformat(),
            'limitations': ['A3 decisions are an explicit fixture over public simulated source data.',
                'The offline real-records page is historical read-only evidence, not a new model call.',
                'This checks one-host SQLite business mechanics; it is not airline/provider acceptance.']}

    def record(self, name, condition=True):
        require(condition, name)
        self.checks.append(name)

    def write(self, name, value):
        body = value if type(value) is bytes else encoded(value)
        require(not any(token.encode() in body for token in self.tokens.values()), 'credential_in_projection')
        descriptor = os.open(self.output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())

    def child(self, label, *extra):
        child = Child(label, [CLI, *FLAGS, '--state', self.state, *extra])
        self.children.append(child)
        return child

    def initialize(self):
        require(not self.state.exists() and not self.state.is_symlink(), 'new_state_collision')
        self.child('init', '--init').wait()
        require(self.state.is_dir() and not self.state.is_symlink(), 'new_state_missing')
        credentials = json.loads((self.state / 'credentials.json').read_bytes())
        metadata = json.loads((self.state / 'state.json').read_bytes())
        marker = json.loads((self.state / 'rag-agent-state.json').read_bytes())
        require(marker.get('instance_id') == metadata.get('instance_id') == credentials.get('instance_id')
            and marker.get('workspace') == metadata.get('workspace') == credentials.get('workspace')
            and marker.get('real_model_configured') is False, 'new_state_identity_invalid')
        info = self.state.lstat()
        self.state_identity, self.owned = (info.st_dev, info.st_ino), True
        self.metadata = metadata
        self.tokens = {alias: value['token'] for alias, value in credentials['accounts'].items()}

    def http(self, method, path, body=None, *, actor='traveler-charge', expected=200):
        require(type(path) is str and path.startswith('/') and not path.startswith('//'), 'loopback_path_invalid')
        headers = {'Content-Type': 'application/json'}
        if actor is not None:
            headers['Authorization'] = 'Bearer ' + self.tokens[actor]
        connection = http.client.HTTPConnection('127.0.0.1', PORT, timeout=3)
        try:
            connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            data = response.read(1_000_001)
            require(response.status == expected and len(data) <= 1_000_000, 'http_response_unexpected')
            return json.loads(data)
        finally:
            connection.close()

    def start(self):
        self.api = self.child('api', '--port', PORT)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            require(self.api.process.poll() is None, 'owned_api_exited')
            try:
                if self.http('GET', '/session')['workspace'] == self.metadata['workspace']:
                    return
            except (OSError, ConnectionError, http.client.HTTPException):
                pass
            time.sleep(.05)
        raise ReplayError('owned_api_readiness_timeout')

    def facts(self):
        require(self.owned, 'unowned_state_read_forbidden')
        connection = sqlite3.connect((self.state / 'airline.sqlite3').as_uri() + '?mode=ro', uri=True)
        try:
            connection.execute('BEGIN')
            def entity(kind, identifier):
                result = connection.execute('SELECT data_json FROM airline_entities WHERE workspace=? AND kind=? AND entity_id=?',
                    (self.metadata['workspace'], kind, identifier)).fetchone()
                require(result is not None, 'owned_business_fact_missing')
                return json.loads(result[0])
            owner = self.metadata['accounts']['traveler-charge']['owner_id']
            order, profile = entity('reservation', '0BMOWC'), entity('profile', owner)
            old, new = entity('flight', 'HAT250@2024-05-17'), entity('flight', 'HAT008@2024-05-16')
            def rows(kind):
                return [json.loads(row[0]) for row in connection.execute('SELECT data_json FROM airline_entities '
                    'WHERE workspace=? AND kind=? ORDER BY entity_id', (self.metadata['workspace'], kind)).fetchall()]
            receipts, ledger = rows('receipt'), rows('ledger')
            return {'flight': order['flights'][0]['flight_number'], 'date': order['flights'][0]['date'],
                'gift_amount': profile['payment_methods']['gift_card_1617909']['amount'],
                'old_available_seats': old['available_seats']['economy'], 'new_available_seats': new['available_seats']['economy'],
                'receipt_count': len(receipts), 'ledger_count': len(ledger),
                'receipt_ids': [row['receipt_id'] for row in receipts],
                'ledger_signed_cents': [row['signed_amount_cents'] for row in ledger],
                'external_payment_executed': any(row['external_payment_executed'] for row in ledger)}
        finally:
            connection.close()

    def offline_browser(self, browser):
        from playwright.sync_api import expect
        results = []
        for label, size in (('desktop', {'width': 1440, 'height': 1050}), ('mobile', {'width': 390, 'height': 844})):
            page, errors, external = browser.new_page(viewport=size), [], []
            page.on('pageerror', lambda error: errors.append(type(error).__name__))
            page.on('request', lambda request: external.append('external_request') if not request.url.startswith(self.bundle.as_uri() + '/') else None)
            try:
                page.goto((self.bundle / 'index.html').as_uri(), wait_until='load')
                expect(page.locator('[data-testid="main-demo-link"]')).to_have_attribute('href', 'http://127.0.0.1:18220')
                expect(page.locator('[data-testid="candidate-demo-link"]')).to_have_attribute('href', 'http://127.0.0.1:18219')
                expect(page.locator('[data-testid="real-records-link"]')).to_have_attribute('href', 'real-records/index.html')
                expect(page.locator('#demo-flow')).to_be_visible()
                text = page.locator('body').inner_text()
                require('替身' in text and '真实' in text, 'offline_truth_disclosures_missing')
                require(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), 'offline_hub_horizontal_overflow')
                page.screenshot(path=str(self.output / ('hub-' + label + '.png')), full_page=True)
                page.locator('[data-testid="real-records-link"]').click()
                expect(page).to_have_title('航空客票变更与政策核验 · 只读历史记录')
                expect(page.locator('body')).to_contain_text('真实')
                require(page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), 'real_records_horizontal_overflow')
                page.screenshot(path=str(self.output / ('real-records-' + label + '.png')), full_page=True)
                require(not errors and not external, 'offline_browser_error_or_external_request')
                results.append({'viewport': label, 'hub_and_internal_real_records_opened': True,
                    'browser_errors': errors, 'external_requests': external, 'no_horizontal_overflow': True})
            finally:
                page.close()
        return results

    def business_browser(self, browser):
        from playwright.sync_api import expect
        page, errors, external, starts, submissions = browser.new_page(viewport={'width': 1440, 'height': 1050}), [], [], [], []
        base = 'http://127.0.0.1:' + str(PORT)
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        def observe(request):
            if not request.url.startswith(base + '/'):
                external.append('external_request')
            if request.method == 'POST' and request.url.endswith('/agent-runs'):
                starts.append('graph_start')
            if request.method == 'POST' and request.url.endswith('/submit'):
                submissions.append(request.post_data_json['idempotency_key'])
        page.on('request', observe)
        def login(alias, label):
            page.locator('#token').fill(self.tokens[alias])
            page.locator('#loginForm button[type="submit"]').click()
            expect(page.locator('#identity')).to_contain_text(label)
            expect(page.locator('#token')).to_have_value('')
        try:
            self.stage = 'business-ui-quote'
            before = self.facts()
            page.goto(base, wait_until='networkidle')
            login('traveler-charge', '旅客')
            page.locator('#loadOrders').click()
            page.locator('#reservationSelect').select_option('0BMOWC')
            page.locator('#requestText').fill(INTENT)
            page.locator('#createRequest').click()
            expect(page.locator('#requestInfo')).to_contain_text('修订 1')
            page.locator('#startAgent').click()
            expect(page.locator('#agentState')).to_have_text('方案就绪', timeout=15000)
            expect(page.locator('#quoteDetails')).to_contain_text('需补差 42.00')
            run_id, quote_id = page.locator('#lookupAgentRunId').input_value(), page.locator('#lookupQuoteId').input_value()
            run, quote = self.http('GET', '/agent-runs/' + run_id), self.http('GET', '/quotes/' + quote_id)
            feedback = [item for item in run['transcript'] if item.get('role') == 'tool']
            self.record('A3_actual_fixture_graph_prepares_quote_with_four_models_four_tools',
                run['state'] == 'proposal_ready' and run['counters'] == {'models': 4, 'tools': 4, 'total_models': 4, 'total_tools': 4}
                and [item['name'] for item in feedback] == ['read_reservation', 'search_policy', 'search_flights', 'quote_change']
                and quote['proposal']['delta_cents'] == 4200 and len(starts) == 1)
            self.record('quote_preparation_does_not_change_booking_inventory_or_funds', before == self.facts())
            page.screenshot(path=str(self.output / 'business-quote.png'), full_page=True)
            refused = self.http('POST', '/quotes/' + quote_id + '/submit',
                {'digest': quote['digest'], 'idempotency_key': 'a18-before-confirmation'}, actor='operator', expected=409)
            self.record('operator_submission_before_traveler_confirmation_rejected_without_business_effect',
                refused['detail'] == 'confirmation_required' and self.facts() == before)
            self.stage = 'business-ui-consent-and-submit'
            page.locator('#ownerConsent').check()
            page.locator('#confirmQuote').click()
            expect(page.locator('#quoteState')).to_have_text('旅客已确认')
            self.record('traveler_confirmation_alone_has_no_booking_or_money_effect', self.facts() == before)
            login('operator', '办理人员')
            page.locator('#lookupQuoteId').fill(quote_id)
            page.locator('#loadQuote').click()
            expect(page.locator('#quoteState')).to_have_text('旅客已确认')
            page.locator('#operatorConsent').check()
            page.locator('#submitQuote').click()
            expect(page.locator('#receiptDetails')).to_contain_text('已办理')
            queried = self.http('GET', '/quotes/' + quote_id + '/receipt', actor='operator')
            receipt = queried['receipt']
            after = self.facts()
            self.record('authorized_operator_commit_has_one_receipt_and_exact_simulated_business_changes',
                queried['status'] == 'committed' and receipt['signed_delta_cents'] == 4200
                and after['flight'] == 'HAT008' and after['date'] == '2024-05-16'
                and before['gift_amount'] == 272 and after['gift_amount'] == 230
                and before['old_available_seats'] == 3 and after['old_available_seats'] == 5
                and before['new_available_seats'] == 19 and after['new_available_seats'] == 17
                and after['receipt_count'] == after['ledger_count'] == 1
                and after['ledger_signed_cents'] == [4200] and not after['external_payment_executed'])
            # The actual UI submission key stays in memory only. Its replay
            # must return the original receipt without repeating any effect.
            require(len(submissions) == 1, 'single_UI_submission_missing')
            replayed = self.http('POST', '/quotes/' + quote_id + '/submit',
                {'digest': quote['digest'], 'idempotency_key': submissions[0]}, actor='operator')
            repeated = self.http('POST', '/quotes/' + quote_id + '/submit',
                {'digest': quote['digest'], 'idempotency_key': 'a18-repeat-after-commit'}, actor='operator', expected=409)
            self.record('same_key_replays_one_receipt_and_new_key_cannot_duplicate_business_effects',
                replayed == {**receipt, 'replayed': True}
                and repeated['detail'] == 'already_committed' and self.facts() == after)
            # The UI preserves its actual submission key in the same page;
            # another click/query must only show the existing receipt.
            page.locator('#checkReceipt').click()
            expect(page.locator('#notice')).to_contain_text('已核对持久办理记录')
            page.screenshot(path=str(self.output / 'business-receipt.png'), full_page=True)
            page.reload(wait_until='networkidle')
            login('operator', '办理人员')
            page.locator('#lookupQuoteId').fill(quote_id)
            page.locator('#loadQuote').click()
            page.locator('#checkReceipt').click()
            expect(page.locator('#receiptDetails')).to_contain_text(receipt['receipt_id'])
            self.api.stop()
            self.start()
            page.reload(wait_until='networkidle')
            login('operator', '办理人员')
            page.locator('#lookupQuoteId').fill(quote_id)
            page.locator('#loadQuote').click()
            page.locator('#checkReceipt').click()
            expect(page.locator('#receiptDetails')).to_contain_text(receipt['receipt_id'])
            self.record('page_refresh_and_API_restart_query_same_persistent_receipt_without_redispatch',
                self.http('GET', '/receipts/' + receipt['receipt_id'], actor='operator') == receipt
                and self.facts() == after and len(starts) == 1)
            self.record('business_browser_has_no_errors_external_requests_or_token_storage',
                not errors and not external and page.evaluate('localStorage.length === 0 && sessionStorage.length === 0'))
            return {'mode': 'A3_raw_index_actual_graph_fixture_simulated_commit', 'provider_calls': 0,
                'graph_run_id': run_id, 'quote_id': quote_id, 'receipt_id': receipt['receipt_id'],
                'fixture_dispatches': run['counters'], 'before': before, 'after': after,
                'premature_operator_code': refused['detail'], 'repeat_new_key_code': repeated['detail'],
                'same_key_replayed_same_receipt': True,
                'browser_errors': errors, 'external_requests': external, 'graph_start_posts': len(starts),
                'token_input_empty_before_screenshots': True}
        finally:
            page.close()

    def execute(self):
        self.stage = 'offline-export'
        sys.path.insert(0, str(ROOT / 'src'))
        from support_workbench import airline_interview as interview
        if self.bundle.exists():
            interview.check(self.bundle)
        else:
            interview.export_bundle(self.bundle)
        self.record('offline_hub_bundle_validated_without_model_or_service')
        sources = [Path(__file__), CLI, ROOT / 'src/support_workbench/airline_interview.py',
            ROOT / 'src/support_workbench/airline_interview_view.html', ROOT / 'src/support_workbench/airline_delivery.py',
            ROOT / 'src/support_workbench/airline_delivery_view.html', ROOT / 'requirements/airline-agent.lock']
        sources += [ROOT / 'src/support_workbench/airline' / name for name in
            ('agent_runtime.py', 'agent_graph.py', 'agent_store.py', 'api.py', 'bootstrap.py', 'contracts.py',
             'service.py', 'repository.py', 'policy_index.py', 'tools.py')]
        source_bindings = {str(path.relative_to(ROOT)): binding(path) for path in sources}
        self.write('source-snapshot.json', source_bindings)
        available()
        self.stage = 'new-A3-instance'
        self.initialize()
        self.start()
        capabilities = self.http('GET', '/agent-capabilities', actor=None)
        self.record('fresh_A3_raw_fixture_instance_uses_separate_port_18221',
            capabilities.get('mode') == 'fixture' and capabilities.get('real_model_configured') is False
            and capabilities.get('policy_retriever') == 'bm25-parent-child-v1')
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser_environment = environment()
            browser_environment.update(PLAYWRIGHT_BROWSERS_PATH=str(ROOT / 'runtime/browser-cache'),
                FONTCONFIG_FILE=str(ROOT / 'runtime/browser-fonts/fonts.conf'))
            browser = playwright.chromium.launch(headless=True, env=browser_environment)
            try:
                offline = self.offline_browser(browser)
                self.record('offline_hub_and_historical_records_work_on_desktop_and_mobile_without_external_requests')
                business = self.business_browser(browser)
            finally:
                browser.close()
        require(all(binding(ROOT / relative) == value for relative, value in source_bindings.items()), 'executed_sources_changed')
        self.write('offline-browser.json', offline)
        self.write('business-flow.json', business)
        self.report.update(status='passed', source_bindings=source_bindings, bundle=str(self.bundle.relative_to(ROOT)),
            fixture_models=4, fixture_tools=4, simulated_business_commits=1,
            artifacts={name: binding(self.output / name) for name in ('offline-browser.json', 'business-flow.json')})

    def cleanup(self):
        failures = []
        for child in reversed(self.children):
            try:
                child.stop()
            except Exception:
                failures.append('owned_process_cleanup_failed')
        processes_stopped = all(child.process.poll() is not None for child in self.children)
        if self.owned and processes_stopped:
            try:
                require(self.state.parent == ROOT / 'runtime' and self.state.name.startswith('airline-a3-a18-')
                    and not self.state.is_symlink(), 'owned_state_path_changed')
                info = self.state.lstat()
                require((info.st_dev, info.st_ino) == self.state_identity, 'owned_state_replaced')
                shutil.rmtree(self.state)
            except Exception:
                failures.append('owned_state_cleanup_failed')
        try:
            available()
            free = True
        except OSError:
            free = False
        self.tokens.clear()
        self.report.update(owned_processes_stopped=processes_stopped, owned_state_removed=not self.state.exists(),
            port_rebindable_after_cleanup=free, cleanup_errors=failures,
            children=[{'role': child.label, 'exit_code': child.process.poll()} for child in self.children],
            completed_at_utc=datetime.now(timezone.utc).isoformat())
        if not (processes_stopped and not self.state.exists() and free and not failures):
            self.report.update(status='failed', failure_code='cleanup_failed')
        elif self.report['status'] == 'passed':
            self.checks.append('owned_A3_processes_private_state_and_port_cleaned_without_touching_demos')
        self.report['check_count'] = len(self.checks)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--bundle', type=Path, default=Path('artifacts/airline-interview-20261118'))
    args = parser.parse_args(argv)
    output = args.output if args.output.is_absolute() else ROOT / args.output
    bundle = args.bundle if args.bundle.is_absolute() else ROOT / args.bundle
    require(output.parent == ROOT / 'evidence' and output.name.startswith('airline-a18-')
        and not output.exists() and not output.is_symlink() and output.parent.resolve() == output.parent,
        'new_A18_evidence_directory_required')
    require(bundle.parent == ROOT / 'artifacts' and bundle.name.startswith('airline-interview-')
        and bundle.parent.resolve() == bundle.parent and not bundle.is_symlink(), 'explicit_offline_bundle_required')
    available()
    os.environ.clear()
    os.environ.update(environment())
    os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(ROOT / 'runtime/browser-cache')
    os.environ['FONTCONFIG_FILE'] = str(ROOT / 'runtime/browser-fonts/fonts.conf')
    output.mkdir(mode=0o700)
    replay = Replay(output, bundle)
    try:
        replay.execute()
    except Exception as error:
        replay.report.update(status='failed', failed_stage=replay.stage,
            failure_code=str(error) if type(error) is ReplayError else 'local_operation_failed')
    finally:
        replay.cleanup()
        replay.write('report.json', replay.report)
    print(json.dumps({'status': replay.report['status'], 'checks': len(replay.checks), 'provider_calls': 0}))
    return 0 if replay.report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
