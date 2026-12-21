#!/usr/bin/env python3
"""Actual A10 CLI/API/Worker replay using only a fresh simulated fixture state.

Full public seed, loopback HTTP, owned subprocesses and real lease time. No
provider, inherited API keys, old instance, remote network, or transaction submit.
Output contains projections only. Successful replay removes its own private state.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / '.venv-airline-agent/bin/python'
CLI = ROOT / 'scripts/airline_queue_web.py'
FAULT = ROOT / 'scripts/airline_queue_fault_worker.py'
FLAGS = ['--sqlite-reference', '--agent-fixture', '--policy-index']
INTENT = 'flight change policy 2024-05-16 HAT008 economy gift_card_1617909'
SAFE_ERROR_CODES = frozenset({
    'unresolved_tool_dispatch', 'lease_lost', 'worker_busy', 'agent_unavailable',
    'store_busy', 'store_unavailable', 'storage_state_busy', 'queue_marker_mismatch',
    'queue_database_missing_or_invalid', 'queue_reap_required', 'fault_worker_unavailable',
    'no_queued_run', 'release_timeout', 'model_dispatch_not_prepared', 'a10_state_required',
    'signal_path_invalid', 'private_file_required', 'fixed_framework_required',
    'queue_marker_invalid', 'private_file_unavailable', 'queue_database_invalid',
    'new_airline_a9_state_required', 'queue_api_already_running', 'ready_file_exists',
    'private_store_required', 'store_schema_mismatch', 'invalid_argument',
})


class ReplayError(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise ReplayError(code)


def digest(body):
    return hashlib.sha256(body).hexdigest()


def environment():
    # Do not copy provider keys or other project configuration into children.
    result = {k: os.environ[k] for k in ('PATH', 'LANG', 'LC_ALL', 'TZ') if k in os.environ}
    result.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1',
                  LANGCHAIN_TRACING_V2='false', LANGCHAIN_TRACING='false', LANGSMITH_TRACING='false')
    return result


class Child:
    def __init__(self, label, args):
        self.label, self.lines, self.errors = label, [], []
        self.process = subprocess.Popen([str(PYTHON), *map(str, args)], cwd=ROOT,
                                        env=environment(), stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True)
        self.readers = []
        for stream, target in ((self.process.stdout, self.lines), (self.process.stderr, self.errors)):
            thread = threading.Thread(target=self._drain, args=(stream, target), daemon=True)
            thread.start()
            self.readers.append(thread)

    @staticmethod
    def _drain(stream, target):
        try:
            for line in stream:
                if len(target) < 1000:
                    target.append(line[:16384])
        finally:
            stream.close()

    def wait(self, timeout=15, expected=(0,)):
        try:
            code = self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ReplayError('child_timeout') from None
        for reader in self.readers:
            reader.join(timeout=2)
        require(code in expected, 'child_exit_unexpected')
        return code

    def stop(self, *, hard=False):
        if self.process.poll() is None:
            # A fault case may have suspended this OWNED child.
            try:
                self.process.send_signal(signal.SIGCONT)
                self.process.kill() if hard else self.process.terminate()
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
                self.process.wait(timeout=5)
        for reader in self.readers:
            reader.join(timeout=2)

    def messages(self):
        values = []
        for line in list(self.lines):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if type(value) is dict:
                values.append(value)
        return values

    def summary(self):
        codes = []
        for line in self.errors:
            match = re.fullmatch(r'airline queue (?:setup failed|rejected): ([a-z0-9_]+)\s*', line)
            if match and match[1] in SAFE_ERROR_CODES:
                codes.append(match[1])
        for message in self.messages():
            code = message.get('code')
            if message.get('status') == 'rejected' and type(code) is str and code in SAFE_ERROR_CODES:
                codes.append(code)
        return {'role': self.label, 'exit_code': self.process.poll(),
                'ready_events': sum(m.get('status') == 'worker-ready' for m in self.messages()),
                'processed_jobs': sum(m.get('status') == 'processed' for m in self.messages()),
                'idle_events': sum(m.get('status') == 'idle' for m in self.messages()),
                'stderr_present': bool(self.errors), 'safe_error_codes': codes}


class Replay:
    def __init__(self, output, port):
        self.output, self.port = output, port
        self.state = ROOT / 'runtime' / ('airline-a9-a10-' + uuid4().hex)
        self.children, self.checks, self.cases = [], [], []
        self.tokens, self.api, self.metadata, self.quotes = {}, None, None, {}
        self.stage = 'preflight'
        self.report = {
            'stage': 'A10_actual_local_deployment', 'status': 'running',
            'mode': 'real-cli-loopback-http-and-local-worker-processes-with-explicit-fixture',
            'provider_calls': 0, 'real_airline_transactions': 0,
            'checks': self.checks, 'cases': self.cases,
            'loopback_port': port, 'new_state': str(self.state.relative_to(ROOT)),
            'old_runtime_or_keys_read': False, 'inherited_provider_environment': False,
            'remote_network_or_publication': False,
            'limitations': [
                'Actual full-seed CLI deployment on one host with SQLite, not PG or multi-machine.',
                'Actual graph and tools use a deterministic local fixture; no new real-model evidence.',
                'Fault helper is explicitly test-only; production CLI is not modified to crash or block.',
                'No durable graph checkpoint or safe replay of dispatched work.',
                'A committed independent business quote is not rolled back by losing a queue lease.',
                'Checks are engineering scenarios, not independent model-quality examples.',
            ],
            'model_quality_score': None,
            'execution_started_at_utc': datetime.now(timezone.utc).isoformat(),
        }

    def record(self, name, condition=True):
        require(condition, name)
        self.checks.append(name)

    def spawn(self, label, args):
        child = Child(label, args)
        self.children.append(child)
        return child

    def cli(self, command, *extra):
        return [CLI, command, '--state', self.state, *FLAGS, *extra]

    def once(self, label='worker-once'):
        child = self.spawn(label, self.cli('worker', '--once', '--worker-id', label))
        child.wait()
        values = child.messages()
        require(len(values) == 1 and values[0].get('status') in {'idle', 'processed'}, 'once_output_invalid')
        return values[0]

    def http(self, method, path, body=None, *, actor='traveler-charge', expected=200):
        require(path.startswith('/') and not path.startswith('//'), 'http_path_invalid')
        headers = {'Content-Type': 'application/json'}
        if actor is not None:
            token = 'invalid-local-token' if actor == 'invalid' else self.tokens[actor]
            headers['Authorization'] = 'Bearer ' + token
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=3)
        try:
            connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            raw = response.read(1_000_001)
            require(response.status == expected, 'http_status_unexpected')
            require(len(raw) <= 1_000_000, 'http_response_too_large')
            return json.loads(raw)
        finally:
            connection.close()

    def wait_for(self, predicate, *, seconds=12, code='condition_timeout'):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.05)
        raise ReplayError(code)

    def start_api(self):
        self.api = self.spawn('api', self.cli('api', '--port', str(self.port)))
        def ready():
            require(self.api.process.poll() is None, 'api_start_failed')
            try:
                value = self.http('GET', '/agent-capabilities', actor=None)
            except (ConnectionError, OSError, http.client.HTTPException):
                return False
            return value.get('execution_mode') == 'durable-queue' and value.get('real_model_configured') is False
        self.wait_for(ready, code='api_readiness_timeout')

    def request(self, text=INTENT):
        return self.http('POST', '/requests', {'reservation_id': '0BMOWC', 'text': text})

    def start(self, request, key, revision=None, expected=200):
        return self.http('POST', '/requests/' + request['request_id'] + '/agent-runs',
                         {'revision': revision or request['revision'], 'start_key': key}, expected=expected)

    def get(self, run):
        return self.http('GET', '/agent-runs/' + run['run_id'])

    def terminal(self, run):
        latest = [None]
        def done():
            latest[0] = self.get(run)
            return latest[0]['state'] != 'running'
        self.wait_for(done, code='run_terminal_timeout')
        return latest[0]

    def verify_quote(self, run):
        require(run['state'] == 'proposal_ready' and run['model_calls'] == run['tool_calls'] == 4,
                'quote_graph_counts_invalid')
        names = [m['name'] for m in run['transcript'] if m['role'] == 'tool']
        require(names == ['read_reservation', 'search_policy', 'search_flights', 'quote_change'],
                'actual_feedback_chain_invalid')
        require(sum(e['event'] == 'queue_claimed' for e in run['events']) == run['queue']['attempts'],
                'queue_claim_events_invalid')
        quote = self.http('GET', '/quotes/' + run['action']['quote_id'])
        require(quote['proposal']['delta_cents'] == 4200 and quote['status'] == 'awaiting_confirmation',
                'quote_amount_or_state_invalid')
        require(quote['request_id'] == run['request_id'] and quote['proposal']['request_revision'] == run['revision'],
                'quote_request_association_invalid')
        self.quotes[quote['quote_id']] = {'request_id': run['request_id'], 'quote_id': quote['quote_id'],
                                          'revision': run['revision']}
        require(run['action']['host_policy_evidence']['parents'], 'actual_policy_evidence_missing')
        return {'state': run['state'], 'models': 4, 'tools_including_host_preparation': 4,
                'feedback_tools': names, 'delta_cents': 4200, 'currency': 'BENCHMARK_DOLLARS',
                'queue_generation': run['queue']['generation'], 'claims': run['queue']['attempts'],
                'submitted': False}

    def protected(self):
        kinds = ('reservation', 'profile', 'flight', 'confirmation', 'receipt', 'ledger', 'policy')
        uri = (self.state / 'airline.sqlite3').as_uri() + '?mode=ro'
        raw = sqlite3.connect(uri, uri=True, isolation_level=None)
        try:
            raw.execute('BEGIN')
            result = {}
            for kind in kinds:
                rows = raw.execute('SELECT entity_id,owner_id,version,data_json FROM airline_entities '
                                   'WHERE workspace=? AND kind=? ORDER BY entity_id',
                                   (self.metadata['workspace'], kind)).fetchall()
                result[kind] = {'rows': len(rows), 'sha256': digest(json.dumps(rows, separators=(',', ':')).encode())}
            for table in ('airline_members', 'airline_operations'):
                rows = raw.execute('SELECT * FROM ' + table + ' WHERE workspace=? ORDER BY 1,2',
                                   (self.metadata['workspace'],)).fetchall()
                result[table] = {'rows': len(rows), 'sha256': digest(json.dumps(rows, separators=(',', ':')).encode())}
            return result
        finally:
            raw.close()

    def audit_rows(self):
        raw = sqlite3.connect((self.state / 'airline.sqlite3').as_uri() + '?mode=ro', uri=True)
        try:
            return {row[0]: row for row in raw.execute(
                'SELECT event_id,event,data_json,created_at_ns FROM airline_audit WHERE workspace=? ORDER BY event_id',
                (self.metadata['workspace'],))}
        finally:
            raw.close()

    def fault(self, mode, label):
        ready = self.state / (label + '-ready.json')
        release = self.state / (label + '-release')
        args = [FAULT, '--state', self.state, '--mode', mode, '--lease-seconds', '2',
                '--ready-file', ready, '--agent-fixture', '--fault-injection']
        if mode == 'blocked-model':
            args += ['--release-file', release]
        child = self.spawn(label, args)
        parsed = [None]
        def is_ready():
            if ready.exists():
                try:
                    marker = json.loads(ready.read_text())
                except (OSError, ValueError):
                    require(child.process.poll() is None, 'fault_ready_incomplete_after_exit')
                    return False
                require(set(marker) == {'mode', 'run_id', 'event'} and marker['mode'] == mode, 'fault_ready_invalid')
                parsed[0] = marker
                return True
            require(child.process.poll() is None, 'fault_helper_failed_before_ready')
            return False
        self.wait_for(is_ready, code='fault_ready_timeout')
        return child, parsed[0], release

    def expire_lease(self, run):
        value = self.get(run)
        until = value['queue']['lease_until']
        require(type(until) in (int, float), 'lease_expiry_missing')
        started = time.monotonic()
        self.wait_for(lambda: time.time() >= until + .05, seconds=5, code='wall_clock_lease_timeout')
        return {'wall_seconds_waited': round(time.monotonic() - started, 3), 'clock': 'actual_time_time_no_override'}

    def execute(self):
        require(not self.state.exists() and not self.state.is_symlink(), 'fresh_state_required')
        # Check this new port without taking over or stopping any existing listener.
        probe = socket.socket()
        try:
            probe.bind(('127.0.0.1', self.port))
        finally:
            probe.close()
        self.stage = 'actual-full-seed-init'
        init = self.spawn('initializer', self.cli('init'))
        init.wait(timeout=30)
        require(any(m.get('status') == 'initialized' for m in init.messages()), 'initialization_not_reported')
        self.metadata = json.loads((self.state / 'state.json').read_text())
        credentials = json.loads((self.state / 'credentials.json').read_text())
        self.tokens = {alias: value['token'] for alias, value in credentials['accounts'].items()}
        self.record('actual_cli_initializes_full_public_seed', self.metadata['seed_counts'] == {
            'profiles': 500, 'reservations': 2000, 'flight_instances': 9000, 'members': 5, 'policies': 1})
        before = self.protected()
        audit_before = self.audit_rows()
        self.start_api()
        caps = self.http('GET', '/agent-capabilities', actor=None)
        self.record('actual_api_explicit_fixture_and_enqueue_only', caps['mode'] == 'fixture'
                    and caps['api_dispatches_graph'] is False and caps['real_model_configured'] is False)
        self.http('GET', '/session', actor=None, expected=401)
        self.http('GET', '/session', actor='invalid', expected=401)
        self.http('POST', '/requests', {'reservation_id': '0BMOWC', 'text': INTENT}, actor='viewer', expected=403)
        self.record('real_http_missing_invalid_token_and_viewer_write_denied')

        self.stage = 'queued-api-restart'
        request = self.request()
        run = self.start(request, 'queued-before-api-restart')
        duplicate = self.start(request, 'queued-before-api-restart')
        self.record('without_worker_start_is_queued_zero_dispatch', run['queue']['state'] == 'queued'
                    and run['model_calls'] == run['tool_calls'] == 0)
        self.record('http_same_start_key_is_one_run', run['run_id'] == duplicate['run_id'] and not duplicate['created'])
        self.http('GET', '/requests/' + request['request_id'], actor='traveler-refund', expected=403)
        self.http('GET', '/agent-runs/' + run['run_id'], actor='traveler-refund', expected=403)
        self.record('real_http_cross_owner_request_and_run_denied')
        self.api.stop()
        self.start_api()
        saved = self.get(run)
        replay = self.start(request, 'queued-before-api-restart')
        current = self.http('GET', '/requests/' + request['request_id'] + '/agent-runs/current')['run']
        self.record('api_process_restart_preserves_same_queued_run_deadline_and_budget',
                    all(r['run_id'] == run['run_id'] and r['deadline_at'] == run['deadline_at']
                        and r['queue']['state'] == 'queued' and r['model_calls'] == r['tool_calls'] == 0
                        for r in (saved, replay, current)))
        self.once('restart-worker')
        self.cases.append({'case': 'api_restart_then_worker', **self.verify_quote(self.terminal(run))})
        self.record('actual_worker_cli_executes_restarted_queue_graph')

        self.stage = 'two-real-loop-workers'
        workers = [self.spawn('loop-worker-' + str(i), self.cli('worker', '--loop', '--worker-id',
                    'loop-worker-' + str(i), '--poll-seconds', '.1')) for i in (1, 2)]
        for worker in workers:
            self.wait_for(lambda w=worker: any(m.get('status') == 'worker-ready' for m in w.messages()),
                          code='worker_readiness_timeout')
        self.record('two_independent_production_workers_ready_before_enqueue',
                    len({w.process.pid for w in workers}) == 2 and all(w.process.poll() is None for w in workers))
        batch = [self.start(self.request(), 'parallel-' + str(i)) for i in range(4)]
        finals = [self.terminal(r) for r in batch]
        for value in finals:
            projection = self.verify_quote(value)
            require(value['queue']['attempts'] == value['queue']['generation'] == 1, 'parallel_duplicate_claim')
            self.cases.append({'case': 'parallel_worker_proposal', **projection})
        def processed(worker):
            return any(m.get('status') == 'processed' for m in worker.messages())
        # Fair scheduling is not a queue safety guarantee. If the batch all
        # lands on one ready worker, stop that worker after terminal results
        # and explicitly exercise the other process, rather than claim fairness.
        self.wait_for(lambda: any(processed(w) for w in workers), seconds=2,
                      code='worker_processed_output_missing')
        idle_workers = [w for w in workers if not processed(w)]
        if idle_workers:
            for worker in workers:
                if processed(worker):
                    worker.stop()
            for index, worker in enumerate(idle_workers):
                extra = self.start(self.request(), 'explicit-worker-coverage-' + str(index))
                self.cases.append({'case': 'worker_coverage_after_peer_stop',
                                   **self.verify_quote(self.terminal(extra))})
                self.wait_for(lambda w=worker: processed(w), code='second_worker_processing_not_observed')
        self.record('both_worker_processes_deliver_at_least_one_job', all(processed(w) for w in workers))
        self.record('four_jobs_single_claim_and_actual_feedback_chain')
        for worker in workers:
            worker.stop()
        self.record('own_loop_workers_stop_cleanly', all(w.process.returncode == 0 for w in workers))

        self.stage = 'queued-cancel-and-revision'
        request = self.request()
        cancelled = self.start(request, 'queued-cancel')
        self.http('POST', '/agent-runs/' + cancelled['run_id'] + '/cancel', {})
        require(self.once('cancel-idle-worker')['status'] == 'idle', 'cancelled_job_was_claimed')
        value = self.get(cancelled)
        self.record('queued_http_cancel_never_dispatches', value['state'] == 'cancelled'
                    and value['model_calls'] == value['tool_calls'] == 0)
        request = self.request()
        old = self.start(request, 'old-revision')
        new_request = self.http('POST', '/requests/' + request['request_id'] + '/supplements',
                                {'revision': 1, 'text': 'Please retain the same target flight.'})
        new = self.start(new_request, 'new-revision')
        self.once('revision-worker')
        old_saved, new_saved = self.get(old), self.terminal(new)
        self.record('queued_supplement_cancels_old_revision_without_dispatch', old_saved['state'] == 'cancelled'
                    and old_saved['model_calls'] == old_saved['tool_calls'] == 0 and old_saved.get('stale') is True)
        self.cases.append({'case': 'explicit_new_revision', **self.verify_quote(new_saved)})

        self.stage = 'needs-info-new-revision'
        request = self.request('flight change policy HAT008 economy gift_card_1617909')
        first = self.start(request, 'missing-date')
        self.once('clarification-worker')
        first = self.terminal(first)
        self.record('actual_fixture_graph_delivers_missing_date', first['state'] == 'needs_info')
        supplemented = self.http('POST', '/requests/' + request['request_id'] + '/supplements',
                                  {'revision': 1, 'text': '2024-05-16'})
        second = self.start(supplemented, 'date-provided')
        self.once('supplement-worker')
        second = self.terminal(second)
        self.cases.append({'case': 'fixture_supplement_new_run', **self.verify_quote(second)})
        self.record('fixture_supplement_uses_new_revision_and_accumulated_budget',
                    second['revision'] == 2 and second['request_model_calls'] == first['model_calls'] + 4
                    and second['request_tool_calls'] == first['tool_calls'] + 4)

        for mode in ('claim-only', 'reserve-model', 'reserve-tool'):
            self.stage = 'real-clock-crash-' + mode
            request = self.request()
            run = self.start(request, 'crash-' + mode)
            child, marker, _release = self.fault(mode, mode)
            require(marker['run_id'] == run['run_id'], 'fault_claim_wrong_run')
            child.wait(expected=(17,))
            wait = self.expire_lease(run)
            outcome = self.once('reaper-' + mode)
            value = self.get(run)
            if mode == 'claim-only':
                projection = self.verify_quote(value)
                self.record('actual_hard_exit_zero_dispatch_reclaimed_without_deadline_reset',
                            value['run_id'] == run['run_id'] and value['deadline_at'] == run['deadline_at']
                            and value['queue']['generation'] == value['queue']['attempts'] == 2)
                self.cases.append({'case': mode, 'helper_exit': 17, **wait, **projection})
            else:
                require(outcome['status'] == 'idle', 'unknown_dispatch_was_replayed')
                require(value['state'] == 'unknown' and value['queue']['attempts'] == 1
                        and len(value['dispatches']) == 1 and value['dispatches'][0]['state'] == 'reserved_unknown',
                        'unknown_dispatch_facts_invalid')
                require(self.once('second-reaper-' + mode)['status'] == 'idle', 'unknown_dispatch_reclaimed_again')
                same = self.start(request, 'crash-' + mode)
                self.record('actual_hard_exit_' + mode + '_unknown_and_never_replayed',
                            same['run_id'] == run['run_id'] and self.get(run)['counters'] == value['counters'])
                self.cases.append({'case': mode, 'helper_exit': 17, **wait, 'state': value['state'],
                                   'models': value['model_calls'], 'tools': value['tool_calls'], 'attempts': 1,
                                   'callback_invoked': False})
                if mode == 'reserve-tool':
                    denial = self.start(request, 'different-key-same-revision', expected=409)
                    self.record('actual_http_unknown_tool_blocks_same_revision_new_key',
                                denial.get('detail') == 'unresolved_tool_dispatch')
                    revised = self.http('POST', '/requests/' + request['request_id'] + '/supplements',
                                        {'revision': 1, 'text': 'Please retry under this explicit new revision.'})
                    fresh = self.start(revised, 'after-unknown-new-revision')
                    self.once('new-revision-after-unknown')
                    fresh = self.terminal(fresh)
                    self.verify_quote(fresh)
                    self.record('explicit_revision_after_unknown_preserves_request_budget',
                                fresh['request_tool_calls'] == 5 and fresh['request_model_calls'] == 4)

        for action in ('cancel', 'lease-pause', 'kill'):
            self.stage = 'blocked-model-' + action
            request = self.request()
            run = self.start(request, 'blocked-' + action)
            child, marker, release = self.fault('blocked-model', 'blocked-' + action)
            require(marker['run_id'] == run['run_id'], 'blocked_model_wrong_run')
            value = self.get(run)
            require(value['model_calls'] == value['tool_calls'] == 1, 'blocked_dispatch_counts_invalid')
            if action == 'cancel':
                self.http('POST', '/agent-runs/' + run['run_id'] + '/cancel', {})
                release.touch(mode=0o600, exist_ok=False)
                child.wait()
                saved = self.get(run)
                self.record('actual_http_cancel_fences_late_fixture_callback', saved['state'] == 'cancelled'
                            and saved['action'] is None and saved['model_calls'] == saved['tool_calls'] == 1
                            and any(d['discard_count'] > 0 for d in saved['dispatches']))
            elif action == 'lease-pause':
                child.process.send_signal(signal.SIGSTOP)
                wait = self.expire_lease(run)
                require(self.once('paused-reaper')['status'] == 'idle', 'paused_model_was_replayed')
                child.process.send_signal(signal.SIGCONT)
                release.touch(mode=0o600, exist_ok=False)
                child.wait()
                saved = self.get(run)
                self.record('real_sigstop_expiry_and_sigcont_late_callback_are_fenced', saved['state'] == 'unknown'
                            and saved['action'] is None and saved['model_calls'] == saved['tool_calls'] == 1
                            and any(d['discard_count'] > 0 for d in saved['dispatches']))
                self.cases.append({'case': 'blocked_fixture_pause_resume', **wait,
                                   'state': saved['state'], 'late_result_discarded': True})
            else:
                initial_until = value['queue']['lease_until']
                self.wait_for(lambda: self.get(run)['queue']['lease_until'] > initial_until + 1,
                              seconds=5, code='actual_heartbeat_not_observed')
                self.record('actual_blocked_worker_renews_lease')
                self.api.stop()
                self.start_api()
                live = self.get(run)
                self.record('actual_api_restart_does_not_recover_or_cancel_live_worker',
                            live['state'] == 'running' and live['queue']['state'] == 'leased'
                            and child.process.poll() is None)
                child.stop(hard=True)
                require(child.process.returncode == -signal.SIGKILL, 'worker_not_actually_killed')
                wait = self.expire_lease(run)
                require(self.once('killed-reaper')['status'] == 'idle', 'killed_model_was_replayed')
                saved = self.get(run)
                self.record('actual_sigkill_inflight_fixture_model_is_unknown_without_replay',
                            saved['state'] == 'unknown' and saved['action'] is None
                            and saved['model_calls'] == saved['tool_calls'] == 1)
                self.cases.append({'case': 'blocked_fixture_sigkill', **wait, 'state': saved['state'],
                                   'signal': 'SIGKILL', 'callback_was_entered': True})
            current_request = self.http('GET', '/requests/' + request['request_id'])
            self.record('blocked_' + action + '_never_creates_quote', current_request['quote_id'] is None)

        self.stage = 'protected-business-and-cleanup'
        self.api.stop()
        after = self.protected()
        self.record('all_seven_protected_entity_kinds_members_operations_unchanged', before == after)
        audit_after = self.audit_rows()
        self.record('preexisting_audit_rows_preserved', all(audit_after.get(k) == v for k, v in audit_before.items()))
        additions = [r for k, r in audit_after.items() if k not in audit_before]
        seen = set()
        for _event_id, event, body, _at in additions:
            data = json.loads(body)
            require(event == 'proposal_created' and set(data) == {'request_id', 'quote_id', 'revision'}
                    and data == self.quotes.get(data['quote_id']) and data['quote_id'] not in seen,
                    'unexpected_audit_change')
            seen.add(data['quote_id'])
        self.record('audit_additions_only_verified_unique_proposal_created', seen == set(self.quotes))
        self.report['business_protection'] = {'scope': list(before), 'before': before, 'after': after,
                                               'request_and_quote_changes_intentional': True,
            'audit': {'preexisting_rows': len(audit_before), 'preserved': True,
                      'new_events': {'proposal_created': len(additions)},
                      'all_new_events_bound_to_verified_quote_request_revision': True}}
        self.report['seed_counts'] = self.metadata['seed_counts']

    def cleanup(self, success):
        errors = []
        for child in reversed(self.children):
            try:
                child.stop()
            except Exception:
                errors.append(child.label)
        self.tokens.clear()
        self.report['processes'] = [c.summary() for c in self.children]
        stopped = all(c.process.poll() is not None for c in self.children)
        self.report['all_owned_processes_stopped'] = stopped
        self.report['cleanup_failed_roles'] = errors
        if stopped:
            self.record('all_owned_subprocesses_stopped')
        available = False
        if self.api is not None:
            probe = socket.socket()
            try:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(('127.0.0.1', self.port))
                available = True
            finally:
                probe.close()
        self.report['own_api_port_released'] = available
        if self.api is not None:
            self.record('own_api_port_released', available)
        if success and stopped and available and not errors:
            require(self.state.parent == ROOT / 'runtime' and self.state.name.startswith('airline-a9-a10-')
                    and not self.state.is_symlink(), 'cleanup_scope_invalid')
            shutil.rmtree(self.state)
        self.report['new_private_state_removed'] = not self.state.exists()
        require(stopped and not errors, 'owned_process_cleanup_incomplete')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--agent-fixture', action='store_true')
    parser.add_argument('--fault-injection', action='store_true')
    args = parser.parse_args(argv)
    if not args.agent_fixture or not args.fault_injection:
        parser.error('explicit fixture and fault-injection switches required')
    sys.path.insert(0, str(ROOT / 'src'))
    from support_workbench.airline.bootstrap import validate_port
    validate_port(args.port)
    require(args.port not in {18195, 18197, 18198, 18200, 18201, 18204, 18205, 18208}, 'existing_demo_port_reserved')
    output = args.output if args.output.is_absolute() else ROOT / args.output
    require(output.parent == ROOT / 'evidence' and output.name.startswith('airline-a10-')
            and not output.exists() and not output.is_symlink(), 'new_evidence_directory_required')
    output.mkdir(mode=0o700)
    replay = Replay(output, args.port)
    sources = ['scripts/airline_queue_replay.py', 'scripts/airline_queue_fault_worker.py',
               'scripts/airline_queue_web.py', 'src/support_workbench/airline_queue.py',
               'src/support_workbench/airline_queue_runtime.py', 'requirements/airline-agent.lock']
    initial_sources = {p: digest((ROOT / p).read_bytes()) for p in sources}
    started = time.monotonic()
    success = False
    try:
        replay.execute()
        success = True
    except BaseException as error:
        replay.report.update(failed_stage=replay.stage,
                             error_code=str(error) if isinstance(error, ReplayError) else type(error).__name__)
    finally:
        try:
            replay.cleanup(success)
        except Exception as error:
            success = False
            replay.report['cleanup_error'] = str(error) if isinstance(error, ReplayError) else type(error).__name__
        final_sources = {p: digest((ROOT / p).read_bytes()) for p in sources}
        if final_sources != initial_sources:
            success = False
            replay.report['error_code'] = 'source_changed_during_replay'
        replay.report.update(status='passed' if success else 'failed', checks_passed=len(replay.checks),
                             seconds=round(time.monotonic() - started, 3),
                             execution_finished_at_utc=datetime.now(timezone.utc).isoformat())
        replay.report['source_sha256'] = initial_sources
        replay.report['source_unchanged_during_replay'] = final_sources == initial_sources
        with (output / 'report.json').open('x') as handle:
            json.dump(replay.report, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write('\n')
    print(json.dumps({'status': replay.report['status'], 'checks_passed': len(replay.checks),
                      'report': str((output / 'report.json').relative_to(ROOT)), 'provider_calls': 0,
                      'failed_stage': replay.report.get('failed_stage'), 'error_code': replay.report.get('error_code')}))
    return 0 if success else 1


if __name__ == '__main__':
    raise SystemExit(main())
