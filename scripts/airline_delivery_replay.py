#!/usr/bin/env python3
"""Verify a standalone historical-record bundle with an offline file browser.

Reads only the five exported bundle files, this script, the public producer and
its HTML template. Chromium/font caches are infrastructure, not business state.
No runtime discovery, credential/key reads, server, provider or network calls.
The injection fixture is rendered from a deepcopy and removed after checking.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', str(ROOT / 'runtime/browser-cache'))
os.environ.setdefault('FONTCONFIG_FILE', str(ROOT / 'runtime/browser-fonts/fonts.conf'))

from playwright.sync_api import sync_playwright

from support_workbench.airline_delivery import render_html

ASSETS = {'index.html', 'records.json', 'README.txt', 'LICENSE.tau2-bench'}
FILES = ASSETS | {'manifest.json'}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checked_path(value, top):
    path = value if value.is_absolute() else ROOT / value
    if '..' in path.parts or not path.is_relative_to(ROOT / top):
        raise ValueError('path_outside_expected_directory')
    current = path
    while current != ROOT:
        if current.is_symlink():
            raise ValueError('symlink_path_not_allowed')
        current = current.parent
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, default=Path('artifacts/airline-records-20261116'))
    parser.add_argument('--out', type=Path,
                        default=Path('evidence/airline-delivery-offline-20261116/browser'))
    args = parser.parse_args()
    bundle = checked_path(args.bundle, 'artifacts')
    output = checked_path(args.out, 'evidence')
    if output.exists():
        parser.error('output must be a new directory')
    output.mkdir(parents=True, exist_ok=False)
    checks, page_errors, console_errors, external_requests, file_requests = [], [], [], [], []
    report = {
        'status': 'failed', 'mode': 'offline-file-historical-record-browser',
        'bundle': str(bundle.relative_to(ROOT)), 'checks': checks,
        'provider_calls': 0, 'server_ports_started': 0,
        'business_runtime_or_credentials_read': False,
        'page_errors': page_errors, 'console_errors': console_errors,
        'external_requests': external_requests,
        'limitations': [
            'Browser acceptance checks presentation and local bundle consistency, not provider authenticity.',
            'Historical development cases and A7 test snapshot do not establish model success rate.',
            'Injection checking uses a modified in-memory copy, never the official historical bundle.',
        ],
    }

    def record(name, condition=True):
        if not condition:
            raise AssertionError(name)
        checks.append(name)

    try:
        report['stage'] = 'bundle-integrity'
        record('bundle_has_exactly_five_regular_files',
               {p.name for p in bundle.iterdir()} == FILES
               and all((bundle / name).is_file() and not (bundle / name).is_symlink()
                       for name in FILES))
        before = {name: sha(bundle / name) for name in sorted(FILES)}
        manifest = json.loads((bundle / 'manifest.json').read_text())
        records = json.loads((bundle / 'records.json').read_text())
        record('all_exported_asset_hashes_match_manifest',
               set(manifest['asset_sha256']) == ASSETS
               and all(before[name] == digest for name, digest in manifest['asset_sha256'].items()))
        record('manifest_explicitly_excludes_credentials_and_raw_traces',
               manifest['mode'] == 'read_only_historical_records'
               and manifest['contains_runtime_credentials_or_raw_traces'] is False
               and manifest['provider_calls_by_export'] == 0)
        producer = ROOT / 'src/support_workbench/airline_delivery.py'
        template = ROOT / 'src/support_workbench/airline_delivery_view.html'
        report['source_sha256'] = {
            'scripts/airline_delivery_replay.py': sha(Path(__file__)),
            'src/support_workbench/airline_delivery.py': sha(producer),
            'src/support_workbench/airline_delivery_view.html': sha(template),
        }
        record('current_producer_and_template_match_export_snapshot', all(
            manifest['source_sha256'][name] == digest
            for name, digest in report['source_sha256'].items()
            if name != 'scripts/airline_delivery_replay.py'))
        report['bundle_sha256'] = before
        record('two_actual_projected_cases_and_exhausted_eight_call_snapshot',
               records['schema_version'] == 1
               and [c['id'] for c in records['cases']] == ['PROTO-002', 'CLARIFY-001']
               and records['snapshot'] == {
                   'real_calls': 8, 'protocol_rejections': 3, 'estimated_cost_usd': '0.004011',
                   'attempts_remaining': 0, 'core_tests': 342, 'core_tests_stage': 'A7'})
        proposal, clarification = records['cases']
        record('historical_failures_remain_three_unknown_records',
               [r['case_id'] for r in records['failed_history']] == ['LIVE-001', 'LIVE-002', 'PROTO-001']
               and all(r['state'] == 'unknown' for r in records['failed_history']))

        with tempfile.TemporaryDirectory(prefix='airline-delivery-injection-') as temporary:
            injected_path = Path(temporary) / 'injected.html'
            injected = deepcopy(records)
            attack = '</script><script>window.__airline_injected=1</script><img src="https://invalid.example/marker" onerror="window.__airline_injected=2">'
            injected['cases'][0]['user_request'] += '\n' + attack
            injected['cases'][0]['steps'][-1]['message'] += '\n' + attack
            policy_step = next(s for s in injected['cases'][0]['steps'] if s['policy_evidence'])
            policy_step['policy_evidence'][0]['text'] += '\n' + attack
            injected_path.write_text(render_html(injected))
            permitted_files = {(bundle / 'index.html').as_uri(), injected_path.as_uri()}
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True, args=[
                    '--disable-background-networking', '--disable-component-update',
                    '--host-resolver-rules=MAP * ~NOTFOUND',
                ])
                context = browser.new_context(viewport={'width': 1440, 'height': 1100}, offline=True)
                page = context.new_page()
                page.on('pageerror', lambda error: page_errors.append(type(error).__name__))
                page.on('console', lambda message: console_errors.append(message.type)
                        if message.type == 'error' else None)

                def request_seen(request):
                    if request.url in permitted_files:
                        file_requests.append(Path(urlsplit(request.url).path).name)
                    else:
                        external_requests.append({'scheme': urlsplit(request.url).scheme,
                                                  'method': request.method})

                def route_request(route):
                    if route.request.url in permitted_files:
                        route.continue_()
                    else:
                        route.abort('blockedbyclient')

                page.on('request', request_seen)
                context.route('**/*', route_request)
                report['stage'] = 'actual-proposal-page'
                page.goto((bundle / 'index.html').as_uri(), wait_until='load')
                record('actual_bundle_opens_without_service', page.locator('#recordsView').is_visible()
                       and page.locator('#recordError').is_hidden())
                record('readonly_banner_and_only_case_navigation_buttons',
                       page.locator('.readonly').inner_text() == '真实模型历史记录｜只读'
                       and page.locator('button').count() == 2
                       and page.locator('button:not([role="tab"]),form,input,textarea,select').count() == 0)
                record('two_cases_have_real_titles', page.locator('[role="tab"]').count() == 2
                       and all(c['title'] in page.locator('#caseTabs').inner_text() for c in records['cases']))
                record('proposal_displays_one_host_plus_four_model_rounds',
                       page.locator('#caseTimeline .step').count() == 5
                       and page.locator('#caseTimeline .step-host').count() == 1
                       and page.locator('#caseTimeline .step:not(.step-host) .step-kicker').all_text_contents()
                       == ['模型第 1 轮', '模型第 2 轮', '模型第 3 轮', '模型第 4 轮'])
                for disclosure in page.locator('#caseTimeline details').all():
                    disclosure.locator('summary').click()
                record('all_four_actual_tool_feedback_disclosures_open',
                       page.locator('#caseTimeline details[open]').count() == 4)
                policies = [e for s in proposal['steps'] for e in s['policy_evidence']]
                for disclosure in page.locator('#caseEvidence details').all():
                    disclosure.locator('summary').click()
                record('policy_original_text_and_source_anchors_expand',
                       len(policies) == 3 and page.locator('#caseEvidence details[open]').count() == 3
                       and page.locator('#caseEvidence .evidence-text').all_text_contents()
                       == [e['text'] for e in policies]
                       and all(e['version'] in page.locator('#caseEvidence').inner_text()
                               and e['lines'] in page.locator('#caseEvidence').inner_text() for e in policies))
                quote = page.locator('#caseQuote')
                record('per_person_prices_and_whole_party_totals_have_distinct_units',
                       quote.locator('.money-amount').all_text_contents() == ['159.00', '180.00']
                       and quote.locator('.money-label').all_text_contents()[:2]
                       == ['原票价 / 每人', '目标票价 / 每人']
                       and '2 人' in quote.inner_text() and '318.00 模拟美元' in quote.inner_text()
                       and '360.00 模拟美元' in quote.inner_text()
                       and quote.locator('.delta-box .money-label').inner_text() == '整单需补差'
                       and quote.locator('.delta-amount').inner_text().startswith('42.00'))
                record('quote_is_expired_unconfirmed_and_model_wording_is_preserved',
                       '历史报价已过期' in quote.inner_text() and '结构化票价以宿主报价为准' in quote.inner_text()
                       and page.locator('#caseTimeline .step-message p').text_content()
                       == proposal['steps'][-1]['message'])
                record('cost_budget_and_test_snapshot_are_qualified',
                       page.locator('#metricCalls').inner_text() == '8'
                       and '3 次协议拒绝，不是成功计数' in page.locator('#metricCallsNote').inner_text()
                       and page.locator('#metricCost').inner_text() == '$0.004011'
                       and page.locator('#metricBudget').inner_text() == '调用额度已用尽'
                       and '归档剩余额度 0' in page.locator('#metricBudgetNote').inner_text()
                       and page.locator('#testSnapshot').inner_text() == 'A7 核心测试快照 342 项 · 不代表模型正确率')
                matrix = page.locator('#engineeringRows tr')
                distributed = matrix.filter(has=page.locator('td:first-child', has_text='分布式'))
                record('six_engineering_rows_preserve_incomplete_distributed_status',
                       matrix.count() == 6 and distributed.count() == 1
                       and '尚未完成' in distributed.inner_text() and '多机容错未完成' in distributed.inner_text())
                failures = page.locator('#failedHistory .failure-item')
                record('three_failed_histories_keep_unknown_state_and_original_reasons',
                       failures.count() == 3
                       and all('结果无法确认' in failures.nth(i).inner_text()
                               and r['reason'] in failures.nth(i).inner_text()
                               for i, r in enumerate(records['failed_history'])))
                record('desktop_1440_has_no_horizontal_overflow',
                       page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                page.screenshot(path=str(output / 'desktop.png'), full_page=True)
                page.set_viewport_size({'width': 390, 'height': 844})
                record('mobile_390_has_no_horizontal_overflow',
                       page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                page.screenshot(path=str(output / 'mobile.png'), full_page=True)

                report['stage'] = 'actual-clarification-page'
                page.set_viewport_size({'width': 1440, 'height': 1100})
                page.locator('#case-tab-1').click()
                record('clarification_displays_host_plus_one_round_with_no_quote',
                       page.locator('#caseState').inner_text() == '已请求补充条件'
                       and page.locator('#caseTimeline .step').count() == 2
                       and page.locator('#caseTimeline .step-host').count() == 1
                       and page.locator('#caseTimeline .step-message p').text_content()
                       == clarification['steps'][-1]['message']
                       and '未形成报价方案' in page.locator('#caseQuote').inner_text()
                       and page.locator('#caseQuote .money-amount').count() == 0
                       and page.locator('#caseEvidence details').count() == 0
                       and '模型选择工具0 次' in page.locator('#caseFacts').inner_text())
                page.screenshot(path=str(output / 'clarification.png'), full_page=True)
                page.locator('#case-tab-1').press('Home')
                record('keyboard_case_navigation_restores_proposal',
                       page.locator('#case-tab-0').get_attribute('aria-selected') == 'true'
                       and page.locator('#caseQuote .money-amount').count() == 2)

                report['stage'] = 'injection-copy-page'
                page.goto(injected_path.as_uri(), wait_until='load')
                for disclosure in page.locator('#caseEvidence details').all():
                    disclosure.locator('summary').click()
                record('malicious_script_text_is_literal_in_request_model_and_policy',
                       attack in page.locator('#caseRequest').text_content()
                       and attack in page.locator('#caseTimeline .step-message p').text_content()
                       and attack in page.locator('#caseEvidence .evidence-text').first.text_content()
                       and page.evaluate('window.__airline_injected === undefined')
                       and page.locator('img').count() == 0
                       and page.locator('script').count() == 2)
                page.screenshot(path=str(output / 'injection-copy.png'), full_page=True)
                record('no_browser_page_or_console_errors', not page_errors and not console_errors)
                record('no_external_requests_or_resource_fetches', not external_requests
                       and page.evaluate('performance.getEntriesByType("resource").length') == 0)
                context.close()
                browser.close()
            report['temporary_injection_file_removed'] = False
        report['temporary_injection_file_removed'] = not injected_path.exists()
        record('temporary_injection_copy_removed', report['temporary_injection_file_removed'])
        record('formal_bundle_unchanged_after_browser_and_injection_checks',
               before == {name: sha(bundle / name) for name in sorted(FILES)})
        report.update(status='passed', stage='complete', checks_passed=len(checks),
                      file_navigation_count=len(file_requests), model_quality_score=None)
    except Exception as error:
        report['error_type'] = type(error).__name__
        report['checks_passed'] = len(checks)
        raise
    finally:
        with (output / 'report.json').open('x') as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write('\n')
    print(json.dumps({'status': report['status'], 'checks_passed': len(checks),
                      'provider_calls': 0, 'external_requests': len(external_requests),
                      'output': str(output.relative_to(ROOT))}, ensure_ascii=False))


if __name__ == '__main__':
    main()
