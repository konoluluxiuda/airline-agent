#!/usr/bin/env python3
"""A12 test-only real PG/API/Worker deployment replay, new local state only.

Uses cached PG programs and fixtures. No download, old runtime/config/key,
provider request, remote DB, publication, transaction confirmation or submit.
"""
from __future__ import annotations

from datetime import datetime, timezone
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / '.venv-airline-agent/bin/python'
CLI = ROOT / 'scripts/airline_postgres_web.py'
FAULT = ROOT / 'scripts/airline_postgres_fault_worker.py'
FLAGS = ['--postgres', '--agent-fixture', '--policy-index']


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


probe = module('a12_pg_resource_helpers', ROOT / 'scripts/airline_postgres_probe.py')
local = module('a12_http_process_helpers', ROOT / 'scripts/airline_queue_replay.py')
require = local.require
INTENT = local.INTENT


def environment():
    result = probe.environment()
    result.update(PYTHONUNBUFFERED='1', LANGCHAIN_TRACING_V2='false',
                  LANGCHAIN_TRACING='false', LANGSMITH_TRACING='false')
    return result


class Cluster(probe.LocalPostgres):
    def __init__(self):
        super().__init__()
        self.tag = uuid4().hex[:8]
        self.state = ROOT / 'runtime' / ('airline-a12-db-' + self.tag)
        self.env = environment()

    def start(self):
        probe.configure_driver()
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        self.state.mkdir(mode=0o700)
        self.owns_state = True
        private_socket = self.state / 'socket'
        private_socket.mkdir(mode=0o700)
        password = secrets.token_urlsafe(32)
        password_file = self.state / 'bootstrap-password'
        with os.fdopen(os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
            handle.write(password + '\n')
        self.command('initdb', '-D', self.state / 'data', '-U', 'a12_bootstrap',
                     '--encoding=UTF8', '--locale=C.UTF-8', '--auth-local=scram-sha-256',
                     '--auth-host=reject', '--pwfile=' + str(password_file))
        password_file.unlink()
        with (self.state / 'data/postgresql.conf').open('a') as handle:
            handle.write("\nlisten_addresses = ''\nport = 18212\n"
                "unix_socket_directories = '" + str(private_socket) + "'\n"
                "unix_socket_permissions = 0700\nmax_connections = 20\n"
                "shared_buffers = '32MB'\nwork_mem = '2MB'\nmaintenance_work_mem = '16MB'\n"
                "max_wal_size = '64MB'\nmin_wal_size = '32MB'\njit = off\n"
                "fsync = on\nsynchronous_commit = on\nlog_statement = 'none'\n")
        self.command('pg_ctl', '-D', self.state / 'data', '-l', self.state / 'postgres.log', '-w', 'start')
        self.started = True
        endpoint = {'host': str(private_socket), 'port': 18212}
        self.admin_dsn = make_conninfo(**endpoint, user='a12_bootstrap', password=password, dbname='postgres')
        self.setup_role, self.app_role = 'airline_setup_' + self.tag, 'airline_runtime_' + self.tag
        self.database = 'airline_a12_' + self.tag
        setup_password, app_password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with psycopg.connect(self.admin_dsn, autocommit=True) as connection:
            for role, secret in ((self.setup_role, setup_password), (self.app_role, app_password)):
                connection.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                    'NOBYPASSRLS NOREPLICATION PASSWORD {}').format(sql.Identifier(role), sql.Literal(secret)))
            connection.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(sql.Identifier(self.database), sql.Identifier(self.setup_role)))
            connection.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(self.database)))
            connection.execute(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(self.database), sql.Identifier(self.app_role)))
        self.setup_dsn = make_conninfo(**endpoint, user=self.setup_role, password=setup_password, dbname=self.database)
        self.dsn = make_conninfo(**endpoint, user=self.app_role, password=app_password, dbname=self.database)
        with psycopg.connect(self.setup_dsn) as connection:
            connection.execute('REVOKE ALL ON SCHEMA public FROM PUBLIC')
        self.app_config, self.setup_config = self.state / 'application.json', self.state / 'provision.json'
        self.business_schema, self.queue_schema = 'airline_a12_' + uuid4().hex, 'airline_q_a12_' + uuid4().hex
        probe.private_json(self.app_config, {'format_version': 1, 'dsn': self.dsn,
            'business_schema': self.business_schema, 'queue_schema': self.queue_schema})
        probe.private_json(self.setup_config, {'format_version': 1, 'dsn': self.setup_dsn})
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()


class Child(local.Child):
    def __init__(self, label, args):
        self.label, self.lines, self.errors = label, [], []
        self.process = subprocess.Popen([str(PYTHON), *map(str, args)], cwd=ROOT,
            env=environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True)
        self.readers = []
        for stream, target in ((self.process.stdout, self.lines), (self.process.stderr, self.errors)):
            reader = threading.Thread(target=self._drain, args=(stream, target), daemon=True)
            reader.start()
            self.readers.append(reader)

    def stop(self, *, hard=False):
        try:
            super().stop(hard=hard)
        finally:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait(timeout=5)

    def summary(self):
        result = super().summary()
        # The source CLI only emits stable safe codes; never retain raw stderr.
        result['safe_error_codes'] = []
        return result


class Replay(local.Replay):
    def __init__(self, output, port):
        super().__init__(output, port)
        self.state = ROOT / 'runtime' / ('airline-a12-app-' + uuid4().hex[:12])
        self.cluster = Cluster()
        self.state_owned = False
        self.report.update(stage='A12_actual_postgresql_deployment',
            mode='real-postgresql-production-cli-loopback-http-worker-processes-fixture',
            new_state=str(self.state.relative_to(ROOT)),
            limitations=['Single host and Unix-socket PostgreSQL, not multi-machine failover.',
                'Fixture graph only; no new real-model quality evidence or RAG improvement.',
                'Business quote and queue feedback use separate transactions.',
                'No graph checkpoint or automatic replay after a dispatch.',
                'Queue uses schema-wide advisory locks; no throughput claim.',
                'Agent leases use DB time; business quote expiry still uses host service clock.',
                'No airline OS/container egress or resource sandbox.'])

    def spawn(self, label, args):
        child = Child(label, args)
        self.children.append(child)
        return child

    def cli(self, command, *extra):
        return [CLI, command, '--state', self.state, *FLAGS, *extra]

    def start_api(self):
        self.api = self.spawn('api', self.cli('api', '--port', self.port))
        def ready():
            require(self.api.process.poll() is None, 'api_start_failed')
            try:
                result = self.http('GET', '/agent-capabilities', actor=None)
            except (ConnectionError, OSError):
                return False
            return result.get('execution_mode') == 'durable-queue-postgresql' and not result.get('real_model_configured')
        self.wait_for(ready, seconds=20, code='api_readiness_timeout')

    def sql(self, statement, parameters=None, *, setup=False, fetch=True):
        import psycopg
        with psycopg.connect(self.cluster.setup_dsn if setup else self.cluster.dsn) as connection:
            cursor = connection.execute(statement, parameters)
            return cursor.fetchall() if fetch else None

    def protected(self):
        from psycopg import sql
        result = {}
        for kind in ('reservation', 'profile', 'flight', 'confirmation', 'receipt', 'ledger', 'policy'):
            rows = self.sql(sql.SQL('SELECT entity_id,owner_id,version,data_json FROM {}.airline_entities '
                'WHERE workspace=%s AND kind=%s ORDER BY entity_id').format(sql.Identifier(self.cluster.business_schema)),
                (self.metadata['workspace'], kind))
            result[kind] = {'rows': len(rows), 'sha256': local.digest(json.dumps(rows, separators=(',', ':')).encode())}
        for table in ('airline_members', 'airline_operations'):
            rows = self.sql(sql.SQL('SELECT * FROM {}.{} WHERE workspace=%s ORDER BY 1,2').format(
                sql.Identifier(self.cluster.business_schema), sql.Identifier(table)), (self.metadata['workspace'],))
            result[table] = {'rows': len(rows), 'sha256': local.digest(json.dumps(rows, separators=(',', ':')).encode())}
        return result

    def audit_rows(self):
        from psycopg import sql
        return {row[0]: row for row in self.sql(sql.SQL('SELECT event_id,event,data_json,created_at_ns '
            'FROM {}.airline_audit WHERE workspace=%s ORDER BY event_id').format(sql.Identifier(self.cluster.business_schema)),
            (self.metadata['workspace'],))}

    def fault(self, mode, label):
        ready, release = label + '-ready.json', label + '-release'
        args = [FAULT, '--state', self.state, '--mode', mode, '--ready-file', ready,
                '--agent-fixture', '--fault-injection', '--lease-seconds', '2']
        if mode == 'entered-fixture':
            args += ['--release-file', release]
        child = self.spawn(label, args)
        marker = [None]
        def exists():
            try:
                marker[0] = json.loads((self.state / ready).read_text())
                return marker[0].get('provider_calls') == 0
            except (FileNotFoundError, ValueError):
                require(child.process.poll() is None, 'fault_helper_early_exit')
                return False
        self.wait_for(exists, seconds=15, code='fault_ready_timeout')
        return child, marker[0], self.state / release

    def release(self, path):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
            handle.write('release\n')

    def expire_lease(self, run):
        from psycopg import sql
        began = time.monotonic()
        query = sql.SQL('SELECT lease_until,extract(epoch FROM clock_timestamp()) FROM {}.airline_queue_jobs '
                        'WHERE workspace=%s AND run_id=%s').format(sql.Identifier(self.cluster.queue_schema))
        while True:
            until, now = self.sql(query, (self.metadata['workspace'], run['run_id']))[0]
            require(until is not None, 'lease_not_active')
            if float(now) >= until + .02:
                return {'real_lease_wait_seconds': round(time.monotonic() - began, 3)}
            require(time.monotonic() - began < 10, 'lease_wait_timeout')
            time.sleep(.03)

    def permissions(self):
        import psycopg
        from psycopg import sql
        q, b = sql.Identifier(self.cluster.queue_schema), sql.Identifier(self.cluster.business_schema)
        role = self.sql('SELECT rolsuper,rolcreatedb,rolcreaterole,rolbypassrls,rolreplication FROM pg_roles WHERE rolname=current_user')[0]
        self.record('runtime_role_has_no_privileged_role_flags', not any(role))
        statements = [sql.SQL('CREATE SCHEMA airline_a12_forbidden'),
            sql.SQL('CREATE TABLE {}.forbidden(id INTEGER)').format(q),
            sql.SQL('CREATE TEMP TABLE forbidden(id INTEGER)'),
            sql.SQL('ALTER TABLE {}.airline_queue_jobs ADD COLUMN forbidden INTEGER').format(q),
            sql.SQL('DROP TABLE {}.airline_queue_jobs').format(q),
            sql.SQL('TRUNCATE {}.airline_agent_requests').format(q),
            sql.SQL('UPDATE {}.airline_agent_schema SET sha256=sha256').format(q),
            sql.SQL('UPDATE {}.airline_queue_schema SET sha256=sha256').format(q),
            sql.SQL('UPDATE {}.airline_pg_queue_schema SET ddl_sha256=ddl_sha256').format(q),
            sql.SQL('UPDATE {}.airline_schema_migrations SET sha256=sha256').format(b),
            sql.SQL('UPDATE {}.airline_members SET active=active').format(b),
            sql.SQL('ALTER FUNCTION {}.airline_member_for_update(TEXT,TEXT) RENAME TO forbidden').format(b),
            sql.SQL('DELETE FROM {}.airline_agent_requests').format(q),
            sql.SQL('SET ROLE {}').format(sql.Identifier(self.cluster.setup_role)),
            sql.SQL("SELECT pg_read_file('/etc/passwd')")]
        for statement in statements:
            try:
                self.sql(statement, fetch=False)
            except psycopg.errors.InsufficientPrivilege:
                continue
            raise local.ReplayError('runtime_privilege_boundary_failed')
        self.report['permission_rejections'] = len(statements)
        self.record('runtime_cannot_ddl_truncate_delete_modify_metadata_members_or_assume_setup')
        function = self.sql("SELECT p.prosecdef,p.proconfig,p.proowner=(SELECT oid FROM pg_roles WHERE rolname=current_user),"
            "has_function_privilege(current_user,p.oid,'EXECUTE'),"
            "EXISTS(SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee=0 AND a.privilege_type='EXECUTE') "
            "FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
            "WHERE n.nspname=%s AND p.proname='airline_member_for_update'", (self.cluster.business_schema,))
        require(len(function) == 1 and function[0][0] is True and
                function[0][1] == ['search_path=pg_catalog'] and function[0][2:] == (False,True,False),
                'member_lock_function_privileges_invalid')
        self.record('member_lock_function_owner_execute_and_search_path_are_restricted')

    def membership_lock(self):
        from concurrent.futures import ThreadPoolExecutor
        import psycopg
        from psycopg import sql
        from support_workbench.airline_postgres_state import RuntimePostgresRepository
        repository = RuntimePostgresRepository(self.cluster.dsn,self.cluster.business_schema,
            expected_catalog=self.metadata['business_catalog_sha256'])
        repository.initialize()
        actor = self.metadata['accounts']['traveler-charge']['actor_id']
        update = sql.SQL('UPDATE {}.airline_members SET active=%s WHERE workspace=%s AND actor_id=%s').format(
            sql.Identifier(self.cluster.business_schema))
        application = 'a12-revoke-proof-' + self.cluster.tag
        def revoke():
            with psycopg.connect(self.cluster.setup_dsn,application_name=application,connect_timeout=3,
                    options='-c lock_timeout=4000 -c statement_timeout=5000') as connection:
                connection.execute(update,(0,self.metadata['workspace'],actor))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with repository.transaction(self.metadata['workspace'],write=True) as tx:
                member = tx.member(actor)
                require(member['active'] is True, 'member_lock_fixture_invalid')
                pending = pool.submit(revoke)
                self.wait_for(lambda: self.sql("SELECT EXISTS(SELECT 1 FROM pg_stat_activity "
                    "WHERE application_name=%s AND wait_event_type='Lock')",(application,),setup=True)[0][0],
                    seconds=2,code='membership_revocation_did_not_wait_for_lock')
                require(not pending.done(),'membership_revocation_bypassed_lock')
            pending.result(timeout=5)
        self.sql(update,(1,self.metadata['workspace'],actor),setup=True,fetch=False)
        self.record('runtime_member_read_lock_blocks_setup_revocation_until_commit')

    def execute(self):
        self.stage = 'new-cluster-and-production-init'
        self.cluster.start()
        from psycopg import sql
        require(not self.state.exists(), 'new_state_collision')
        init = self.spawn('init', self.cli('init', '--config', self.cluster.app_config,
                                        '--provision-config', self.cluster.setup_config))
        init.wait(timeout=60)
        self.state_owned = self.state.is_dir()
        self.metadata = json.loads((self.state / 'postgres-agent-state.json').read_text())
        credentials = json.loads((self.state / 'credentials.json').read_text())
        self.tokens = {name: value['token'] for name,value in credentials['accounts'].items()}
        self.record('production_init_full_public_seed_without_sqlite',
            not list(self.state.glob('*.sqlite*')) and self.metadata['seed_counts']['flight_instances'] == 9000)
        before = self.protected()
        require(before['profile']['rows'] == 500 and before['reservation']['rows'] == 2000 and
                before['flight']['rows'] == 9000 and before['airline_members']['rows'] == 5, 'full_pg_seed_invalid')
        initial_audit = self.audit_rows()
        self.permissions()
        self.membership_lock()
        duplicate = self.spawn('duplicate-init', self.cli('init', '--config', self.cluster.app_config,
                                                       '--provision-config', self.cluster.setup_config))
        duplicate.wait(expected=(2,))
        self.record('duplicate_init_refuses_existing_state_and_preserves_data', before == self.protected())
        # Only runtime-config.json remains with the application. Remove setup
        # and external application files before starting any API or Worker.
        self.cluster.setup_config.unlink()
        self.cluster.app_config.unlink()
        self.record('provision_config_removed_before_any_api_or_worker')

        self.stage = 'http-auth-and-restart-persistence'
        self.start_api()
        self.http('GET', '/session', actor=None, expected=401)
        self.http('GET', '/session', actor='invalid', expected=401)
        self.http('POST', '/requests', {'reservation_id':'0BMOWC','text':INTENT}, actor='viewer', expected=403)
        request = self.request()
        self.http('POST', '/requests/' + request['request_id'] + '/agent-runs',
                  {'revision':1,'start_key':'viewer'}, actor='viewer', expected=403)
        self.http('POST', '/requests/' + request['request_id'] + '/agent-runs',
                  {'revision':1,'start_key':'other-owner'}, actor='traveler-refund', expected=403)
        run = self.start(request, 'restart-queued')
        self.http('GET', '/agent-runs/' + run['run_id'], actor='traveler-refund', expected=403)
        self.record('real_http_auth_viewer_cross_owner_and_queue_only', run['model_calls'] == run['tool_calls'] == 0)
        require(self.start(request, 'restart-queued')['run_id'] == run['run_id'], 'idempotency_not_preserved')
        self.api.stop()
        self.start_api()
        saved = self.get(run)
        self.record('api_restart_preserves_queued_run_and_original_deadline',
                    saved['run_id'] == run['run_id'] and saved['deadline_at'] == run['deadline_at'])
        self.cluster.restart()
        self.record('actual_postgres_restart_preserves_live_api_queued_state', self.get(run)['run_id'] == run['run_id'])
        self.once('restart-worker')
        self.cases.append({'case':'api_and_pg_restart_then_worker', **self.verify_quote(self.terminal(run))})

        self.stage = 'two-independent-workers'
        workers = [self.spawn('worker-' + str(i), self.cli('worker', '--loop', '--worker-id', 'worker-' + str(i),
                         '--poll-seconds', '.1')) for i in (1,2)]
        for worker in workers:
            self.wait_for(lambda w=worker: any(x.get('status') == 'worker-ready' for x in w.messages()),
                          seconds=20, code='worker_readiness_timeout')
        self.record('two_production_pg_workers_ready_without_provision_config',
                    all(w.process.poll() is None for w in workers))
        batch = [self.start(self.request(), 'parallel-' + str(i)) for i in range(4)]
        for item in batch:
            saved = self.terminal(item)
            self.cases.append({'case':'parallel', **self.verify_quote(saved)})
            require(saved['queue']['attempts'] == saved['queue']['generation'] == 1, 'duplicate_claim')
        processed = lambda w: any(x.get('status') == 'processed' for x in w.messages())
        self.wait_for(lambda: any(processed(w) for w in workers), seconds=2)
        for i, idle in enumerate([w for w in workers if not processed(w)]):
            for peer in workers:
                if processed(peer): peer.stop()
            extra = self.start(self.request(), 'explicit-idle-worker-' + str(i))
            self.cases.append({'case':'worker_after_peer_stop', **self.verify_quote(self.terminal(extra))})
            self.wait_for(lambda w=idle: processed(w), seconds=2)
        self.record('both_workers_deliver_actual_feedback_graph_single_claim', all(processed(w) for w in workers))
        for worker in workers: worker.stop()

        self.stage = 'queued-cancel-revision-and-clarification'
        cancelled = self.start(self.request(), 'cancelled')
        self.http('POST', '/agent-runs/' + cancelled['run_id'] + '/cancel', {})
        self.record('queued_cancel_never_dispatches', self.once('cancel-worker')['status'] == 'idle' and
                    self.get(cancelled)['model_calls'] == 0)
        request = self.request('flight change policy HAT008 economy gift_card_1617909')
        first = self.start(request, 'missing-date')
        self.once('missing-date-worker')
        first = self.terminal(first)
        require(first['state'] == 'needs_info', 'fixture_clarification_missing')
        supplemented = self.http('POST', '/requests/' + request['request_id'] + '/supplements', {'revision':1,'text':'2024-05-16'})
        second = self.start(supplemented, 'with-date')
        self.once('with-date-worker')
        second = self.terminal(second)
        self.cases.append({'case':'fixture_supplement', **self.verify_quote(second)})
        self.record('supplement_uses_new_run_revision_with_accumulated_budget', second['revision'] == 2 and
            second['request_model_calls'] == first['model_calls'] + 4 and second['request_tool_calls'] == first['tool_calls'] + 4)

        self.stage = 'revoked-member-new-worker-startup'
        request = self.request()
        revoked = self.start(request, 'revoked')
        owner = self.metadata['accounts']['traveler-charge']['actor_id']
        member_update = sql.SQL('UPDATE {}.airline_members SET active=%s WHERE workspace=%s AND actor_id=%s').format(sql.Identifier(self.cluster.business_schema))
        self.sql(member_update, (0,self.metadata['workspace'],owner), setup=True, fetch=False)
        self.once('revoked-new-worker')
        denied = self.sql(sql.SQL('SELECT state,models,tools FROM {}.airline_agent_runs WHERE run_id=%s').format(sql.Identifier(self.cluster.queue_schema)), (revoked['run_id'],))[0]
        self.http('GET', '/agent-runs/' + revoked['run_id'], expected=403)
        self.record('worker_starts_after_membership_revocation_and_cancels_zero_dispatch', denied == ('cancelled',0,0))
        self.sql(member_update, (1,self.metadata['workspace'],owner), setup=True, fetch=False)

        for mode in ('claim-crash','reserved-model-crash','reserved-tool-crash'):
            self.stage = 'hard-exit-' + mode
            run = self.start(self.request(), 'crash-' + mode)
            child, marker, _ = self.fault(mode, mode)
            require(marker['run_id'] == run['run_id'], 'fault_claim_wrong_run')
            child.wait(expected=(17,))
            wait = self.expire_lease(run)
            outcome = self.once('reaper-' + mode)
            saved = self.get(run)
            if mode == 'claim-crash':
                self.cases.append({'case':mode, **wait, **self.verify_quote(saved)})
                self.record('zero_dispatch_crash_only_reclaims_same_run_with_original_deadline',
                    saved['deadline_at'] == run['deadline_at'] and saved['queue']['generation'] == 2)
            else:
                kind = 'model' if mode == 'reserved-model-crash' else 'tool'
                self.record(mode + '_becomes_unknown_without_replay', outcome['status'] == 'idle' and
                    saved['state'] == 'unknown' and saved[kind + '_calls'] == 1)
                self.cases.append({'case':mode, **wait, 'state':saved['state'], 'charged_kind':kind})
                if kind == 'tool':
                    rejected = self.start({'request_id':run['request_id'],'revision':1}, 'same-revision-retry', expected=409)
                    self.record('unknown_tool_blocks_new_start_key_same_revision', rejected.get('detail') == 'unresolved_tool_dispatch')

        self.stage = 'entered-fixture-cancel-and-late-return'
        run = self.start(self.request(), 'cancel-entered')
        blocked, marker, release = self.fault('entered-fixture','cancel-entered')
        require(marker['run_id'] == run['run_id'], 'entered_wrong_run')
        self.http('POST', '/agent-runs/' + run['run_id'] + '/cancel', {})
        self.release(release)
        blocked.wait()
        saved = self.get(run)
        self.record('cancelled_entered_fixture_late_result_never_delivers', saved['state'] == 'cancelled' and
            saved['model_calls'] == 1 and saved['tool_calls'] == 1 and saved['action'] is None)

        self.stage = 'entered-fixture-kill-lease-and-server-restart'
        run = self.start(self.request(), 'kill-entered')
        blocked, marker, _ = self.fault('entered-fixture','kill-entered')
        blocked.stop(hard=True)
        wait = self.expire_lease(run)
        self.cluster.restart()
        self.record('killed_entered_fixture_unknown_survives_pg_restart', self.once('killed-reaper')['status'] == 'idle' and
            self.get(run)['state'] == 'unknown')
        self.cases.append({'case':'killed_entered_fixture', **wait, 'state':'unknown'})

        self.stage = 'protected-data-and-audit'
        self.record('seven_protected_kinds_members_operations_unchanged', self.protected() == before)
        final_audit = self.audit_rows()
        require(all(final_audit.get(key) == value for key,value in initial_audit.items()), 'existing_audit_changed')
        new = {key:value for key,value in final_audit.items() if key not in initial_audit}
        require(len(new) == len(self.quotes), 'audit_quote_count_mismatch')
        verified = set()
        for event in new.values():
            require(event[1] == 'proposal_created', 'unexpected_booking_audit')
            data = json.loads(event[2])
            quote_id = data['quote_id']
            require(quote_id in self.quotes and quote_id not in verified, 'audit_quote_binding_invalid')
            require(data['request_id'] == self.quotes[quote_id]['request_id'] and
                    data['revision'] == self.quotes[quote_id]['revision'], 'audit_request_revision_binding_invalid')
            verified.add(quote_id)
        self.report['business_integrity'] = {'protected':before,'new_proposal_audits':len(new),
            'verified_unique_quotes':len(self.quotes),'confirmation_or_submission':False}
        self.record('all_new_audits_bind_unique_verified_unsubmitted_quotes')

        self.stage = 'runtime-schema-loss-fails-closed'
        # Final destructive check is confined to this newly owned test DB.
        self.sql(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(self.cluster.queue_schema)), setup=True, fetch=False)
        denied = self.spawn('missing-ledger-worker', self.cli('worker','--once'))
        denied.wait(expected=(2,))
        exists = self.sql('SELECT count(*) FROM pg_namespace WHERE nspname=%s', (self.cluster.queue_schema,))[0][0]
        self.record('missing_queue_schema_is_not_automatically_recreated', exists == 0)

    def cleanup(self, success, *, retain=False):
        self.tokens.clear()
        errors = []
        for child in reversed(self.children):
            try:
                child.stop()
            except Exception:
                errors.append('application_child_stop_failed')
        stopped = all(child.process.poll() is not None for child in self.children)
        if not retain and self.state_owned and stopped:
            try:
                shutil.rmtree(self.state)
            except OSError:
                errors.append('owned_application_state_remove_failed')
        try:
            if retain:
                self.cluster.close(retain=True)
            else:
                self.cluster.close()
        except Exception:
            errors.append('owned_database_stop_failed')
        port_released = False
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            try:
                sock.bind(('127.0.0.1', self.port))
                port_released = True
            except OSError:
                pass
        self.report['children'] = [child.summary() for child in self.children]
        self.report['cleanup_failures'] = errors
        self.report['cleanup'] = {'all_owned_application_children_stopped': stopped,
                                  'pg_stopped_confirmed': self.cluster.stop_confirmed,
                                  'loopback_port_released': port_released}
        if retain:
            self.report['cleanup'].update(application_state_retained=self.state.is_dir(),
                                          pg_private_state_retained=self.cluster.state.is_dir())
        else:
            self.report['cleanup'].update(application_state_removed=not self.state.exists(),
                                          pg_private_state_removed=self.cluster.cleaned)
        self.report['local_database_cost'] = {'samples':len(self.cluster.samples),
            'max_rss_sum_bytes':max((x['rss_sum_bytes'] for x in self.cluster.samples), default=0),
            'measurement':'100ms parent/direct-child RSS sum, shared pages can be counted more than once'}
        require(not errors and all(self.report['cleanup'].values()), 'owned_resource_cleanup_incomplete')


def snapshot(output):
    files = [Path(__file__), CLI, FAULT, ROOT/'src/support_workbench/airline_postgres_state.py',
        ROOT/'src/support_workbench/airline_postgres.py', ROOT/'src/support_workbench/airline_queue.py',
        ROOT/'src/support_workbench/airline_queue_runtime.py', ROOT/'scripts/airline_postgres_probe.py',
        ROOT/'scripts/airline_queue_replay.py', ROOT/'requirements/airline-agent.lock']
    files += sorted((ROOT/'src/support_workbench/airline').glob('*.py'))
    hashes = {}
    for source in files:
        relative = source.relative_to(ROOT); destination = output/'executed-source'/relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source,destination);hashes[str(relative)]=local.digest(source.read_bytes())
    (output/'source-snapshot.json').write_text(json.dumps(hashes,indent=2)+'\n')
    return hashes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18213)
    args = parser.parse_args(argv)
    output = args.output.absolute()
    if output.parent != ROOT/'evidence' or output.exists() or output.is_symlink() or args.port != 18213:
        parser.error('new_direct_project_evidence_and_dedicated_port_18213_required')
    # Validate the API port before any database/state setup.
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        listener.bind(('127.0.0.1', args.port))
    output.mkdir()
    hashes = snapshot(output)
    replay = Replay(output,args.port)
    began = time.monotonic()
    try:
        replay.execute()
        replay.report['status'] = 'passed'
    except Exception as error:
        replay.report['status'] = 'failed'
        replay.report['failed_stage'] = replay.stage
        replay.report['error_type'] = type(error).__name__
        if isinstance(error,local.ReplayError):
            replay.report['safe_error_code'] = str(error)
    finally:
        try:
            replay.cleanup(replay.report['status']=='passed')
        except Exception:
            replay.report['status']='failed'; replay.report['cleanup_error']='owned_resource_cleanup_failed'
        replay.report['sources_unchanged_during_execution'] = all(local.digest((ROOT/p).read_bytes())==h for p,h in hashes.items())
        if not replay.report['sources_unchanged_during_execution']: replay.report['status']='failed'
        replay.report['seconds']=round(time.monotonic()-began,3)
        (output/'report.json').write_text(json.dumps(replay.report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'status':replay.report['status'],'checks':len(replay.checks),'provider_calls':0,
                      'report':str(output/'report.json')}))
    return 0 if replay.report['status']=='passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
