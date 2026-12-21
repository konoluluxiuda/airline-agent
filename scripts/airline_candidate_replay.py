#!/usr/bin/env python3
"""A17 fresh-state CLI/loopback HTTP replay of an opt-in policy candidate.

Only the two states created by this invocation are read and removed. Source
questions are public development inputs, never review expectations. All model
actions are an explicit deterministic fixture, not quality or autonomous-agent
acceptance. No provider configuration, remote request or booking submission.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from copy import deepcopy
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / '.venv-airline-agent/bin/python'
CLI = ROOT / 'scripts/airline_candidate_web.py'
FLAGS = ['--sqlite-reference', '--agent-fixture', '--policy-index']
PROFILES = ('raw_bm25', 'bilingual_glossary_v0')
ENGLISH = 'If the flights are changed, which gift card or credit card can be used for payment or refund?'
CHINESE = '我想改签，请说明付款方式规则。'
RISK_IDS = ('AIR-RAG-A16-007', 'AIR-RAG-A16-011', 'AIR-RAG-A16-019',
            'AIR-RAG-A16-021', 'AIR-RAG-A16-023')
TERMINAL = frozenset({'completed', 'needs_info', 'failed', 'limit', 'cancelled', 'unknown', 'proposal_ready'})


class ReplayError(RuntimeError):
    """Finite scenario codes only; never expose exception strings or secrets."""


def require(condition, code):
    if not condition:
        raise ReplayError(code)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + '\n').encode()


def digest(body):
    return hashlib.sha256(body).hexdigest()


def binding(path):
    require(path.is_file() and not path.is_symlink(), 'source_file_invalid')
    body = path.read_bytes()
    return {'bytes': len(body), 'sha256': digest(body)}


def write_new(path, value):
    body = value if type(value) is bytes else encoded(value)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())


def environment():
    # Child processes never inherit unrelated keys, HOME, proxies or project
    # settings. Only their own freshly generated credentials are opened later.
    result = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL', 'TZ') if key in os.environ}
    result.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1',
                  LANGCHAIN_TRACING_V2='false', LANGCHAIN_TRACING='false', LANGSMITH_TRACING='false')
    return result


def available(port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Match the actual CLI's bind policy, including TIME_WAIT handling.
        # SO_REUSEPORT is deliberately absent: an active listener still fails.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', port))
    finally:
        listener.close()


class Child:
    def __init__(self, label, args):
        self.label, self.stdout, self.stderr = label, [], []
        self.process = subprocess.Popen([str(PYTHON), *map(str, args)], cwd=ROOT,
            env=environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.readers = []
        for stream, target in ((self.process.stdout, self.stdout), (self.process.stderr, self.stderr)):
            reader = threading.Thread(target=self.drain, args=(stream, target), daemon=True)
            reader.start()
            self.readers.append(reader)

    @staticmethod
    def drain(stream, target):
        try:
            for line in stream:
                if len(target) < 100:
                    target.append(line[:16384])
        finally:
            stream.close()

    def wait(self, *, expected=0, timeout=25):
        try:
            code = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ReplayError('owned_child_timeout') from None
        for reader in self.readers:
            reader.join(timeout=2)
        require(code == expected, 'owned_child_exit_unexpected')

    def stop(self):
        if self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            except ProcessLookupError:
                pass
        for reader in self.readers:
            reader.join(timeout=2)

    def summary(self):
        # No stdout/stderr text is copied to evidence, even for failed children.
        return {'role': self.label, 'exit_code': self.process.poll(),
                'stdout_lines': len(self.stdout), 'stderr_present': bool(self.stderr)}


def source_paths():
    paths = [Path(__file__), CLI,
        ROOT / 'src/support_workbench/airline/candidate_policy.py',
        ROOT / 'src/support_workbench/airline/candidate_runtime.py',
        ROOT / 'src/support_workbench/airline/agent_runtime.py',
        ROOT / 'src/support_workbench/airline/agent_graph.py',
        ROOT / 'src/support_workbench/airline/agent_store.py',
        ROOT / 'src/support_workbench/airline/api.py',
        ROOT / 'src/support_workbench/airline/service.py',
        ROOT / 'src/support_workbench/airline/repository.py',
        ROOT / 'src/support_workbench/airline/contracts.py',
        ROOT / 'src/support_workbench/airline/bootstrap.py',
        ROOT / 'src/support_workbench/airline/policy_index.py',
        ROOT / 'src/support_workbench/airline/tools.py',
        ROOT / 'experiments/airline_rag/bilingual_query.py',
        ROOT / 'experiments/airline_rag/bilingual_glossary_v0.json',
        ROOT / 'web/airline-candidate/index.html',
        ROOT / 'web/airline-candidate/app.js',
        ROOT / 'web/airline-candidate/app.css',
        ROOT / 'requirements/airline-agent.lock',
        ROOT / 'data/candidates/airline-rag-a16/development/inputs.jsonl']
    paths += [ROOT / 'data/candidates/airline-rag-v1' / name for name in
        ('manifest.json', 'source/policy.md', 'source/LICENSE', 'corpus/parents.jsonl', 'corpus/children.jsonl')]
    return paths


class Instance:
    def __init__(self, replay, profile, port):
        self.replay, self.profile, self.port = replay, profile, port
        self.state = ROOT / 'runtime' / ('airline-a17-replay-' + uuid4().hex)
        self.owned, self.api = False, None
        self.state_identity = None
        self.tokens, self.metadata = {}, {}

    def args(self, *extra, profile=None):
        return [CLI, *FLAGS, '--query-profile', profile or self.profile,
                '--state', self.state, *extra]

    def child(self, label, *extra, profile=None):
        child = Child(self.profile + ':' + label, self.args(*extra, profile=profile))
        self.replay.children.append(child)
        return child

    def initialize(self):
        require(not self.state.exists() and not self.state.is_symlink(), 'new_state_collision')
        child = self.child('init', '--init')
        child.wait()
        require(self.state.is_dir() and not self.state.is_symlink(), 'state_not_created')
        credentials = json.loads((self.state / 'credentials.json').read_bytes())
        self.tokens = {alias: account['token'] for alias, account in credentials['accounts'].items()}
        self.metadata = json.loads((self.state / 'state.json').read_bytes())
        marker = json.loads((self.state / 'candidate-agent-state.json').read_bytes())
        require(self.metadata['seed_counts'] == {'profiles': 500, 'reservations': 2000,
            'flight_instances': 9000, 'members': 5, 'policies': 1}, 'full_public_seed_not_used')
        require(marker.get('instance_id') == self.metadata.get('instance_id') == credentials.get('instance_id')
            and marker.get('workspace') == self.metadata.get('workspace') == credentials.get('workspace')
            and marker.get('query_profile') == self.profile, 'new_instance_marker_mismatch')
        # Ownership is acquired only after successful exclusive initialization.
        # An ambiguous partial init or collision is retained, never removed.
        info = self.state.lstat()
        self.state_identity = (info.st_dev, info.st_ino)
        self.owned = True
        return marker

    def http(self, method, path, body=None, *, actor='traveler-charge', expected=200, text=False):
        require(path.startswith('/') and not path.startswith('//'), 'loopback_path_invalid')
        headers = {'Content-Type': 'application/json'}
        if actor is not None:
            headers['Authorization'] = 'Bearer ' + self.tokens[actor]
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            value = response.read(1_000_001)
            require(response.status == expected, 'http_status_unexpected')
            require(len(value) <= 1_000_000, 'http_response_too_large')
            return value.decode() if text else json.loads(value)
        finally:
            connection.close()

    def start_api(self):
        self.api = self.child('api', '--port', self.port)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            require(self.api.process.poll() is None, 'api_start_failed')
            try:
                capability = self.http('GET', '/agent-capabilities', actor=None)
                if capability.get('enabled') is True and capability.get('real_model_configured') is False:
                    return capability
            except (OSError, ConnectionError, http.client.HTTPException):
                pass
            time.sleep(.05)
        raise ReplayError('api_readiness_timeout')

    def stop_api(self):
        if self.api is not None:
            self.api.stop()

    def request(self, query):
        return self.http('POST', '/requests', {'reservation_id': '0BMOWC', 'text': query})

    def start(self, request, key):
        return self.http('POST', '/requests/' + request['request_id'] + '/agent-runs',
            {'revision': request['revision'], 'start_key': key})

    def terminal(self, run):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            value = self.http('GET', '/agent-runs/' + run['run_id'])
            if value['state'] in TERMINAL:
                return value
            time.sleep(.025)
        raise ReplayError('graph_terminal_timeout')

    def search(self, request, query, *, revision=None, actor='traveler-charge', expected=200):
        return self.http('POST', '/requests/' + request['request_id'] + '/policy-search',
            {'revision': revision or request['revision'], 'query': query, 'limit': 3}, actor=actor, expected=expected)

    def read(self, request, evidence_id, *, revision=None, actor='traveler-charge', expected=200):
        return self.http('POST', '/requests/' + request['request_id'] + '/policy-read',
            {'revision': revision or request['revision'], 'evidence_id': evidence_id}, actor=actor, expected=expected)

    def protected(self):
        raw = sqlite3.connect((self.state / 'airline.sqlite3').as_uri() + '?mode=ro', uri=True)
        try:
            raw.execute('BEGIN')
            result = {}
            for kind in ('reservation', 'profile', 'flight', 'quote', 'confirmation', 'receipt', 'ledger', 'policy'):
                rows = raw.execute('SELECT entity_id,owner_id,version,data_json FROM airline_entities '
                    'WHERE workspace=? AND kind=? ORDER BY entity_id', (self.metadata['workspace'], kind)).fetchall()
                result[kind] = {'rows': len(rows), 'sha256': digest(encoded(rows))}
            for table in ('airline_members', 'airline_operations'):
                rows = raw.execute('SELECT * FROM ' + table + ' WHERE workspace=? ORDER BY 1,2',
                    (self.metadata['workspace'],)).fetchall()
                result[table] = {'rows': len(rows), 'sha256': digest(encoded(rows))}
            return result
        finally:
            raw.close()

    def ledger(self):
        raw = sqlite3.connect((self.state / 'airline-agent.sqlite3').as_uri() + '?mode=ro', uri=True)
        try:
            return {table: {'rows': len(rows), 'sha256': digest(encoded(rows))}
                for table in ('airline_agent_requests', 'airline_agent_runs', 'airline_agent_dispatches', 'airline_agent_events')
                for rows in [raw.execute('SELECT * FROM ' + table + ' ORDER BY 1,2').fetchall()]}
        finally:
            raw.close()

    def clean(self):
        self.stop_api()
        if self.owned and self.state.parent == ROOT / 'runtime' and self.state.name.startswith('airline-a17-replay-'):
            require(not self.state.is_symlink(), 'owned_state_replaced_by_symlink')
            if self.state.exists():
                info = self.state.lstat()
                require((info.st_dev, info.st_ino) == self.state_identity, 'owned_state_directory_replaced')
                shutil.rmtree(self.state)
        self.tokens.clear()


def run_facts(run):
    return {key: deepcopy(run[key]) for key in ('run_id', 'revision', 'state', 'started_at',
        'deadline_at', 'finished_at', 'counters', 'limits', 'dispatches', 'action', 'transcript',
        'candidate_profile', 'candidate_pipeline', 'mechanism_only')}


def safe_run(run):
    value = run_facts(run)
    for message in value['transcript'] or []:
        if message.get('role') == 'tool' and message.get('name') == 'read_reservation':
            body = message.get('content')
            message['content'] = {'tool': 'read_reservation', 'status': body.get('status'),
                'data_omitted': 'public simulated reservation; not needed in evidence',
                'original_content_sha256': digest(encoded(body))}
    return value


class Replay:
    def __init__(self, output, ports):
        self.output, self.ports = output, ports
        self.children, self.instances, self.checks = [], [], []
        self.stage = 'preflight'
        self.report = {'stage': 'A17_actual_candidate_cli_loopback', 'status': 'running',
            'mode': 'actual-langchain-langgraph-with-deterministic-policy-readback-fixture',
            'provider_calls': 0, 'external_network_calls': 0, 'booking_submissions': 0,
            'embedding_reranker_calls': 0, 'model_quality_score': None,
            'review_expectations_read': False, 'old_runtime_or_keys_read': False,
            'provider_environment_inherited': False, 'production_default_changed': False,
            'checks': self.checks, 'ports': list(ports), 'profiles': list(PROFILES),
            'started_at_utc': datetime.now(timezone.utc).isoformat(),
            'limitations': ['Fixture decisions verify mechanisms, not model quality or autonomous policy judgment.',
                'One host, full public simulated seed and SQLite reference; no PG, real airline or live inventory.',
                'Two immutable profiles in separate fresh instances; no in-place profile migration.',
                'A16 known operation, missing-chapter and unsupported-source risks remain visible.',
                'Host delivery verification can recompute local retrieval; this is not a new model or tool dispatch.',
                'No graph checkpoint, distributed failover or replay of unknown dispatched actions.']}

    def record(self, name, condition=True):
        require(condition, name)
        self.checks.append(name)

    def canonical(self):
        records = {}
        for kind in ('parents', 'children'):
            for line in (ROOT / 'data/candidates/airline-rag-v1/corpus' / (kind + '.jsonl')).read_text().splitlines():
                value = json.loads(line)
                # PolicyIndex's canonical read adds only this fixed domain
                # field to the frozen corpus record; never use candidate data
                # itself as the expected readback value.
                records[value['evidence_id']] = {**value, 'domain': 'airline'}
        return records

    def graph_trace(self, run, query, canonical, *, empty=False):
        tools = [m for m in run['transcript'] if m.get('role') == 'tool']
        names = [m['name'] for m in tools]
        require(names == (['read_reservation', 'search_policy'] if empty else
            ['read_reservation', 'search_policy', 'read_policy']), 'graph_feedback_sequence_invalid')
        require(run['counters']['models'] == (2 if empty else 3)
            and run['counters']['tools'] == (2 if empty else 3), 'graph_budget_count_invalid')
        assistant = [m for m in run['transcript'] if m.get('role') == 'assistant' and m.get('tool_calls')]
        search_call = next(c for m in assistant for c in m['tool_calls'] if c['name'] == 'search_policy')
        require(search_call['arguments']['query'] == query, 'saved_query_not_forwarded_verbatim')
        search = tools[1]['content']
        if empty:
            require(run['state'] == 'needs_info' and search['status'] == 'empty'
                and search['data']['hits'] == [] and search['data']['parents'] == [], 'raw_empty_feedback_invalid')
            return
        require(run['state'] == 'completed' and run['action']['type'] == 'answer', 'fixture_must_end_without_proposal')
        parents = search['data']['parents']
        require(parents and all(canonical[p['evidence_id']] == p for p in parents), 'graph_parent_not_canonical')
        read_call = next(c for m in assistant for c in m['tool_calls'] if c['name'] == 'read_policy')
        require(read_call['arguments']['evidence_id'] == parents[0]['evidence_id'], 'fixture_read_not_based_on_search_feedback')
        read_data = tools[2]['content']['data']
        actual = read_data.get('evidence', read_data)
        require(tools[2]['content']['status'] == 'ok' and actual == canonical[parents[0]['evidence_id']],
            'graph_readback_not_canonical')
        require(all(d['state'] == 'completed' for d in run['dispatches']), 'graph_dispatch_not_completed')

    def browser_flow(self, instance, canonical):
        # Existing browser/font caches are shared prepared tooling, never an
        # old application state or credentials. Nothing is installed/downloaded.
        from playwright.sync_api import expect, sync_playwright
        base = 'http://127.0.0.1:' + str(instance.port)
        errors, external, starts = [], [], []
        with sync_playwright() as playwright:
            browser_environment = environment()
            browser_environment.update(PLAYWRIGHT_BROWSERS_PATH=str(ROOT / 'runtime/browser-cache'),
                FONTCONFIG_FILE=str(ROOT / 'runtime/browser-fonts/fonts.conf'))
            browser = playwright.chromium.launch(headless=True, env=browser_environment)
            try:
                page = browser.new_page(viewport={'width': 1440, 'height': 1100})
                page.on('pageerror', lambda error: errors.append(type(error).__name__))
                def observe(request):
                    if not request.url.startswith(base + '/'):
                        external.append('unexpected_non_loopback_request')
                    if request.method == 'POST' and re.search(r'/requests/[^/]+/agent-runs$', request.url):
                        starts.append('graph_start')
                page.on('request', observe)
                page.route('**/*', lambda route: route.continue_()
                    if route.request.url.startswith(base + '/') else route.abort('blockedbyclient'))
                page.goto(base, wait_until='networkidle')
                expect(page.locator('#capabilities')).to_contain_text(instance.profile)
                expect(page.locator('#profile')).to_contain_text('本实例固定')
                expect(page.locator('body')).to_contain_text('本地替身')
                page.locator('#token').fill(instance.tokens['traveler-charge'])
                page.locator('#connect button').click()
                expect(page.locator('#reservation')).to_be_enabled()
                page.locator('#token').fill('')
                expect(page.locator('#token')).to_have_value('')
                page.locator('#reservation').select_option('0BMOWC')
                page.locator('#request-text').fill(CHINESE)
                page.locator('#create').click()
                expect(page.locator('#request-info')).to_contain_text('修订 1')
                with page.expect_response(re.compile('/policy-search$')) as observed:
                    page.locator('#search').click()
                first_search = observed.value.json()
                require(not starts, 'ui_manual_search_started_graph')
                if instance.profile == 'raw_bm25':
                    require(first_search['hits'] == [], 'ui_raw_chinese_not_empty')
                    page.locator('#query').fill(ENGLISH)
                    with page.expect_response(re.compile('/policy-search$')) as observed:
                        page.locator('#search').click()
                    search = observed.value.json()
                else:
                    search = first_search
                require(search['parents'], 'ui_manual_evidence_missing')
                evidence_id = search['parents'][0]['evidence_id']
                expect(page.locator('#evidence-id')).to_have_value(evidence_id)
                with page.expect_response(re.compile('/policy-read$')) as observed:
                    page.locator('#read').click()
                read = observed.value.json()['evidence']
                require(read == canonical[evidence_id] and not starts, 'ui_read_not_canonical_or_started_graph')
                page.locator('#run').click()
                deadline, final = time.monotonic() + 15, None
                while time.monotonic() < deadline:
                    try:
                        value = json.loads(page.locator('#run-result').inner_text())
                    except ValueError:
                        value = {}
                    if value.get('state') in TERMINAL:
                        final = value
                        break
                    page.wait_for_timeout(50)
                require(final is not None and len(starts) == 1, 'ui_run_missing_or_duplicate_graph_start')
                self.graph_trace(final, CHINESE, canonical, empty=instance.profile == 'raw_bm25')
                expect(page.locator('#run')).to_be_enabled()
                require(not errors and not external, 'ui_browser_error_or_external_request')
                require(page.evaluate('localStorage.length === 0 && sessionStorage.length === 0'),
                    'ui_credential_storage_unexpected')
                screenshot = self.output / ('ui-' + instance.profile + '.png')
                page.screenshot(path=str(screenshot), full_page=True)
                return {'profile': instance.profile, 'run': safe_run(final),
                    'manual_chinese_status': first_search['status'],
                    'manual_read_evidence_id': evidence_id, 'manual_read_canonical': True,
                    'graph_start_posts': len(starts), 'token_input_empty_before_screenshot': True,
                    'browser_storage_empty': True, 'browser_errors': errors,
                    'external_browser_requests': external, 'screenshot': screenshot.name,
                    'screenshot_binding': binding(screenshot), 'quality_score': None}
            finally:
                browser.close()

    def execute(self):
        self.stage = 'ports-and-sources'
        for port in self.ports:
            available(port)
        self.record('both_new_loopback_ports_available_before_any_state_or_service')
        sources = {str(p.relative_to(ROOT)): binding(p) for p in source_paths()}
        write_new(self.output / 'source-snapshot.json', sources)
        canonical = self.canonical()
        inputs = {row['case_id']: row['input'] for row in
            (json.loads(line) for line in (ROOT / 'data/candidates/airline-rag-a16/development/inputs.jsonl').read_text().splitlines())}
        require(set(RISK_IDS) <= set(inputs), 'public_risk_questions_missing')
        manual, runs, risks, protected, profiles, browser_results, restores = {}, {}, [], {}, {}, {}, {}
        for profile, port in zip(PROFILES, self.ports):
            self.stage = 'initialize-' + profile
            instance = Instance(self, profile, port)
            self.instances.append(instance)
            marker = instance.initialize()
            protected[profile] = {'before': instance.protected()}
            capability = instance.start_api()
            profiles[profile] = {'capabilities': capability, 'marker': marker}
            html = instance.http('GET', '/', actor=None, text=True)
            require('候选检索与证据回读' in html and '本地替身' in html, 'candidate_ui_fixture_missing')
            require(capability.get('real_model_configured') is False and capability.get('mode') == 'fixture',
                'candidate_capability_not_fixture')
            require(capability.get('query_profile') == profile == marker.get('query_profile')
                and capability.get('candidate_profile') == profile and capability.get('mechanism_only') is True,
                'candidate_capability_profile_mismatch')

            self.stage = 'manual-policy-' + profile
            request = instance.request(ENGLISH)
            initial = instance.http('GET', '/requests/' + request['request_id'] + '/agent-runs/current')
            english = instance.search(request, ENGLISH)
            chinese = instance.search(request, CHINESE)
            require(english['hits'] and english['parents'], 'english_policy_search_empty')
            first = english['parents'][0]
            actual = instance.read(request, first['evidence_id'])['evidence']
            require(actual == first == canonical[first['evidence_id']], 'manual_readback_not_canonical')
            require(initial['run'] is None and instance.http('GET', '/requests/' + request['request_id'] + '/agent-runs/current')['run'] is None,
                'manual_policy_started_graph')
            require(all(value['rows'] == 0 for value in instance.ledger().values()), 'manual_policy_consumed_dispatch_budget')
            require(instance.read(request, 'unknown-local-evidence', expected=409)['detail'] == 'evidence_not_observed',
                'unknown_manual_evidence_not_rejected')
            for alias in ('traveler-refund', 'operator', 'viewer'):
                require(instance.search(request, ENGLISH, actor=alias, expected=403)['detail'] == 'access_denied',
                    'foreign_policy_search_not_rejected')
                require(instance.read(request, first['evidence_id'], actor=alias, expected=403)['detail'] == 'access_denied',
                    'foreign_policy_read_not_rejected')
            manual[profile] = {'request_id': request['request_id'], 'english': english,
                'chinese': chinese, 'canonical_read': actual}

            self.stage = 'graph-feedback-' + profile
            graph_request = instance.request(ENGLISH)
            key = 'a17-english-' + profile
            run = instance.terminal(instance.start(graph_request, key))
            self.graph_trace(run, ENGLISH, canonical)
            require(run['counters']['total_models'] == 3 and run['counters']['total_tools'] == 3,
                'initial_request_totals_invalid')
            require(instance.start(graph_request, key)['run_id'] == run['run_id'], 'idempotent_start_changed_run')
            foreign = instance.http('GET', '/agent-runs/' + run['run_id'], actor='traveler-refund', expected=403)
            require(foreign['detail'] == 'access_denied', 'foreign_graph_read_not_rejected')
            chinese_request = instance.request(CHINESE)
            chinese_run = instance.terminal(instance.start(chinese_request, 'a17-chinese-' + profile))
            self.graph_trace(chinese_run, CHINESE, canonical, empty=profile == 'raw_bm25')
            runs[profile] = {'english': safe_run(run), 'chinese': safe_run(chinese_run)}

            self.stage = 'risk-observations-' + profile
            for case_id in RISK_IDS:
                risk_request = instance.request(inputs[case_id])
                result = instance.search(risk_request, inputs[case_id])
                risks.append({'profile': profile, 'case_id': case_id, 'input': inputs[case_id],
                    'search': result, 'interpretation': 'ranking observation only; no answer, routing or source-applicability judgment',
                    'quality_score': None})

            self.stage = 'restart-and-budget-' + profile
            before = run_facts(instance.http('GET', '/agent-runs/' + run['run_id']))
            ledger_before = instance.ledger()
            instance.stop_api()
            instance.start_api()
            after = run_facts(instance.http('GET', '/agent-runs/' + run['run_id']))
            require(before == after and ledger_before == instance.ledger(), 'restart_changed_delivery_or_budget_ledger')
            require(instance.read(request, first['evidence_id'], expected=409)['detail'] == 'evidence_not_observed',
                'restart_reused_manual_seen_evidence')
            require(instance.start(graph_request, key)['run_id'] == run['run_id'] and instance.ledger() == ledger_before,
                'restart_idempotent_start_redispatched')
            supplemented = instance.http('POST', '/requests/' + graph_request['request_id'] + '/supplements',
                {'revision': 1, 'text': 'Please keep the same policy question; no booking or quote.'})
            require(supplemented['revision'] == 2, 'supplement_revision_not_advanced')
            stale = instance.http('GET', '/agent-runs/' + run['run_id'])
            require(stale.get('stale') is True and stale['action'] is None and stale['transcript'] == [],
                'old_revision_delivery_not_suppressed')
            require(instance.search(supplemented, ENGLISH, revision=1, expected=409)['detail'] == 'stale_revision',
                'stale_revision_search_not_rejected')
            require(instance.read(supplemented, first['evidence_id'], revision=1, expected=409)['detail'] == 'stale_revision',
                'stale_revision_read_not_rejected')
            saved = instance.http('GET', '/requests/' + graph_request['request_id'])['text']
            next_run = instance.terminal(instance.start(supplemented, 'a17-revision2-' + profile))
            self.graph_trace(next_run, saved, canonical)
            require(next_run['counters'] == {'models': 3, 'tools': 3, 'total_models': 6, 'total_tools': 6},
                'revision_reset_request_budget')
            runs[profile]['revision2'] = safe_run(next_run)
            restores[profile] = {'terminal_run_restored_exactly': True, 'ledger_before_restart': ledger_before,
                'idempotent_start_no_dispatch': True, 'old_revision_suppressed': True,
                'revision2_counters': next_run['counters'], 'original_deadline_unchanged': before['deadline_at'] == after['deadline_at']}

            self.stage = 'actual-browser-forms-' + profile
            browser_results[profile] = self.browser_flow(instance, canonical)

            self.stage = 'profile-switch-rejection-' + profile
            instance.stop_api()
            before_switch = {'protected': instance.protected(), 'ledger': instance.ledger(),
                'marker': binding(instance.state / 'candidate-agent-state.json')}
            other = PROFILES[1] if profile == PROFILES[0] else PROFILES[0]
            refusal = instance.child('wrong-profile', '--port', port, profile=other)
            refusal.wait(expected=2)
            require(before_switch == {'protected': instance.protected(), 'ledger': instance.ledger(),
                'marker': binding(instance.state / 'candidate-agent-state.json')}, 'profile_refusal_modified_state')
            protected[profile]['after'] = instance.protected()
            require(protected[profile]['before'] == protected[profile]['after'], 'protected_business_entities_changed')

        self.stage = 'cross-profile-assertions'
        left, right = (manual[p] for p in PROFILES)
        require(left['chinese']['hits'] == [] and left['chinese']['parents'] == []
            and right['chinese']['hits'] and right['chinese']['parents'], 'chinese_mechanism_difference_missing')
        for field in ('hits', 'parents', 'omitted_parent_ids', 'context_characters', 'policy_version', 'source_sha256', 'index_version', 'retriever'):
            require(left['english'][field] == right['english'][field], 'english_retrieval_changed_between_profiles')
        require(self.instances[0].metadata['instance_id'] != self.instances[1].metadata['instance_id']
            and self.instances[0].metadata['workspace'] != self.instances[1].metadata['workspace']
            and set(self.instances[0].tokens.values()).isdisjoint(self.instances[1].tokens.values()), 'instances_not_independent')
        self.record('two_new_profiles_have_full_seed_separate_state_and_credentials')
        self.record('manual_search_and_read_start_no_graph_or_model_dispatch')
        self.record('unknown_evidence_and_foreign_owner_or_role_policy_and_run_access_rejected')
        self.record('english_query_ranking_scores_and_expanded_parent_content_unchanged')
        self.record('chinese_raw_empty_candidate_nonempty_observation_is_not_quality')
        self.record('actual_graph_uses_saved_query_and_search_feedback_to_select_readback')
        self.record('actual_policy_readback_equals_canonical_first_delivered_parent')
        self.record('normal_fixture_runs_use_three_models_and_three_tools_including_preparation')
        self.record('raw_chinese_empty_feedback_ends_needs_info_with_two_models_two_tools')
        self.record('process_restart_preserves_run_deadline_dispatches_delivery_and_full_ledger')
        self.record('restart_idempotent_start_returns_existing_run_without_redispatch')
        self.record('process_restart_requires_new_manual_search_for_observed_evidence')
        self.record('new_revision_suppresses_old_delivery_and_rejects_stale_policy_access')
        self.record('revision_two_keeps_request_totals_six_models_six_tools')
        self.record('changing_profile_at_startup_rejected_without_marker_or_database_change')
        self.record('no_quotes_confirmations_or_submissions_and_all_protected_entity_kinds_members_operations_unchanged')
        self.record('browser_actual_login_selects_own_order_and_clears_token_input')
        self.record('browser_profile_and_fixture_disclosure_match_the_bound_instance')
        self.record('browser_request_and_manual_search_forms_do_not_start_graph')
        self.record('browser_observed_evidence_read_form_returns_exact_canonical_parent')
        self.record('browser_one_explicit_run_click_observes_three_three_or_raw_empty_two_two')
        self.record('browser_has_no_page_errors_external_requests_or_persistent_token_storage')
        self.record('frozen_source_inputs_glossary_and_old_production_files_unchanged',
            all(binding(ROOT / rel) == value for rel, value in sources.items()))
        # Credentials exist only in Instance.tokens and child-local private files.
        artifacts = {'capabilities.json': profiles, 'manual-policy.json': manual,
            'graph-runs.json': runs, 'risk-observations.json': risks,
            'protected-business.json': protected, 'restart-budget.json': restores,
            'browser-forms.json': browser_results}
        for name, value in artifacts.items():
            body = encoded(value)
            require(not any(token.encode() in body for instance in self.instances for token in instance.tokens.values()),
                'credential_found_in_projection')
            write_new(self.output / name, body)
        self.report.update(status='passed', execution_completed=True, fixture_graph_runs=8,
            new_state_paths=[str(i.state.relative_to(ROOT)) for i in self.instances],
            artifacts={name: binding(self.output / name) for name in artifacts},
            source_bindings=sources, quality_score=None)

    def cleanup(self):
        failures = []
        for child in reversed(self.children):
            try:
                child.stop()
            except Exception:
                failures.append('owned_child_cleanup_failed')
        for instance in self.instances:
            try:
                instance.clean()
            except Exception:
                failures.append('owned_state_cleanup_failed')
        states_removed = all(not i.state.exists() for i in self.instances)
        processes_stopped = all(c.process.poll() is not None for c in self.children)
        ports_free = True
        for port in self.ports:
            try:
                available(port)
            except OSError:
                ports_free = False
        self.report.update(owned_states_removed=states_removed, owned_processes_stopped=processes_stopped,
            ports_rebindable_after_cleanup=ports_free, children=[c.summary() for c in self.children],
            cleanup_errors=failures, completed_at_utc=datetime.now(timezone.utc).isoformat())
        if not (states_removed and processes_stopped and ports_free and not failures):
            self.report['status'] = 'failed'
            self.report['failure_code'] = 'cleanup_failed'
        elif self.report['status'] == 'passed':
            self.checks.append('owned_processes_ports_and_private_states_cleaned_without_touching_old_instances')
        self.report['check_count'] = len(self.checks)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--raw-port', type=int, default=18217)
    parser.add_argument('--candidate-port', type=int, default=18218)
    args = parser.parse_args(argv)
    output = args.output if args.output.is_absolute() else ROOT / args.output
    require(output.parent == ROOT / 'evidence' and output.name.startswith('airline-a17-')
        and not output.exists() and not output.is_symlink() and output.parent.resolve() == output.parent,
        'new_a17_evidence_directory_required')
    ports = (args.raw_port, args.candidate_port)
    require(len(set(ports)) == 2 and all(type(p) is int and 18217 <= p <= 18229 for p in ports), 'new_candidate_ports_required')
    # Clear ambient configuration before starting either API or browser driver.
    clean_environment = environment()
    os.environ.clear()
    os.environ.update(clean_environment)
    os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(ROOT / 'runtime/browser-cache')
    os.environ['FONTCONFIG_FILE'] = str(ROOT / 'runtime/browser-fonts/fonts.conf')
    output.mkdir(mode=0o700)
    replay = Replay(output, ports)
    try:
        replay.execute()
    except Exception as error:
        # No raw error, child log, HTTP headers or credentials are persisted.
        replay.report.update(status='failed', failed_stage=replay.stage,
            failure_type=type(error).__name__, failure_code=str(error) if type(error) is ReplayError else 'local_operation_failed')
    finally:
        replay.cleanup()
        write_new(output / 'report.json', replay.report)
    print(json.dumps({'status': replay.report['status'], 'checks': len(replay.checks),
        'provider_calls': 0, 'owned_states_removed': replay.report['owned_states_removed']}))
    return 0 if replay.report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
