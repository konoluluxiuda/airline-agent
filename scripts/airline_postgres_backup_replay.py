#!/usr/bin/env python3
"""A13 isolated cold-backup/restore acceptance using cached PG and fixtures.

Only newly owned local clusters and application states are used. Private
backups/configurations never enter evidence. No download or provider request.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


a12 = module('a13_frozen_a12_helpers', ROOT / 'scripts/airline_postgres_replay.py')
require, digest = a12.require, a12.local.digest


class Replay(a12.Replay):
    def __init__(self, output, port):
        super().__init__(output, port)
        self.source_cluster = self.cluster
        self.source_state = self.state
        self.target_root = ROOT / 'runtime' / ('airline-a12-r13-' + uuid4().hex[:8])
        self.target_state = ROOT / 'runtime' / ('airline-a12-a13-app-' + uuid4().hex[:8])
        self.target_cluster = None
        self.backups, self.extra_owned, self.receipts = [], [], []
        self.target_owned = False
        self.target_root_owned = self.target_state_owned = False
        self.report.update(stage='A13_actual_postgresql_cold_backup_restore',
            mode='real-postgresql-cold-copy-offline-cutover-fixture',
            restore_pg_identifier=18214,
            limitations=[
                'One host and the cached PostgreSQL 16 binary; no cross-version or multi-machine recovery claim.',
                'Cold backup requires stopped PostgreSQL and stopped application processes.',
                'The source is retired before target activation; this is an offline cutover, not forked queues.',
                'Fixture graph proves engineering behavior; human_pending model quality remains null.',
                'Original deadlines include all backup downtime; expired work cannot receive a fresh budget.',
                'Reserved dispatches remain unknown and are never automatically replayed.',
                'Business quote and queue feedback still use separate transactions.',
                'Private backup hashes detect accidental mismatch, not malicious owner tampering.',
            ])
        self.report['human_review_status'] = 'human_pending'

    def new_backup_path(self):
        path = ROOT / 'runtime' / ('airline-a13-backup-' + uuid4().hex[:12])
        require(not path.exists() and not path.is_symlink(), 'backup_path_collision')
        self.backups.append(path)
        return path

    def fingerprints(self):
        """Read all 13 business/ledger tables and every sequence, without claims."""
        from psycopg import sql
        schemas = (self.cluster.business_schema, self.cluster.queue_schema)
        tables = self.sql("SELECT table_schema,table_name FROM information_schema.tables "
            "WHERE table_schema=ANY(%s) AND table_type='BASE TABLE' ORDER BY 1,2", (list(schemas),))
        require(len(tables) == 13, 'complete_thirteen_table_set_required')
        result = {'tables': {}, 'sequences': {}}
        for schema, table in tables:
            rows = self.sql(sql.SQL('SELECT row_to_json(t)::text FROM {}.{} t '
                'ORDER BY row_to_json(t)::text').format(sql.Identifier(schema), sql.Identifier(table)))
            result['tables'][table] = {'rows': len(rows),
                'sha256': digest(json.dumps(rows, separators=(',', ':')).encode())}
        sequences = self.sql('SELECT schemaname,sequencename FROM pg_sequences '
            'WHERE schemaname=ANY(%s) ORDER BY 1,2', (list(schemas),))
        require(len(sequences) >= 4, 'identity_sequences_missing')
        for schema, sequence in sequences:
            rows = self.sql(sql.SQL('SELECT last_value,is_called FROM {}.{}').format(
                sql.Identifier(schema), sql.Identifier(sequence)))
            result['sequences'][sequence] = {'sha256': digest(json.dumps(rows).encode())}
        return result

    def stop_applications(self):
        for child in reversed(self.children):
            child.stop()
        require(all(child.process.poll() is not None for child in self.children),
                'application_quiescence_unconfirmed')

    def stop_database(self):
        self.cluster.command('pg_ctl', '-D', self.cluster.state / 'data', '-m', 'fast', '-w', 'stop')
        self.cluster.started = False

    def start_database(self):
        self.cluster.command('pg_ctl', '-D', self.cluster.state / 'data', '-l',
                             self.cluster.state / 'postgres.log', '-w', 'start')
        self.cluster.started = True

    def backup(self):
        from support_workbench.airline_postgres_backup import cold_backup, verify_backup
        path = self.new_backup_path()
        cold_backup(self.cluster.state / 'data', self.state, path)
        manifest = verify_backup(path)
        require(type(manifest) is dict and type(manifest.get('backup_id')) is str,
                'backup_manifest_identity_missing')
        return path, manifest

    def reject(self, action, code):
        from support_workbench.airline_postgres_backup import BackupError
        try:
            action()
        except BackupError:
            self.record(code)
            return
        raise a12.local.ReplayError(code + '_was_accepted')

    def fault(self, mode, label):
        # Ten real DB-time seconds leave time for the three new worker
        # processes and cold copy; the original run deadline remains 60s.
        ready = label + '-ready.json'
        child = self.spawn(label, [a12.FAULT, '--state', self.state, '--mode', mode,
            '--ready-file', ready, '--agent-fixture', '--fault-injection', '--lease-seconds', '10'])
        marker = [None]
        def exists():
            try:
                marker[0] = json.loads((self.state / ready).read_text())
                return marker[0].get('provider_calls') == 0
            except (FileNotFoundError, ValueError):
                require(child.process.poll() is None, 'fault_helper_early_exit')
                return False
        self.wait_for(exists, seconds=15, code='fault_ready_timeout')
        child.wait(expected=(17,))
        (self.state / ready).unlink()
        return marker[0]

    def invalid_backups(self, backup):
        from support_workbench.airline_postgres_backup import verify_backup
        for label, filename, operation in (
            ('missing_file', 'credentials.json', 'remove'),
            ('corrupt_file', 'PG_VERSION', 'append'),
        ):
            copy = self.new_backup_path()
            shutil.copytree(backup, copy)
            target = copy / ('state' if filename == 'credentials.json' else 'pgdata') / filename
            require(target.is_file() and not target.is_symlink(), 'backup_layout_ambiguous')
            if operation == 'remove':
                target.unlink()
            else:
                with target.open('ab') as handle:
                    handle.write(b'\ncorrupt-test-only\n')
            self.reject(lambda p=copy: verify_backup(p), label + '_backup_is_rejected')

    def restore_target(self, backup):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from support_workbench.airline_postgres_backup import restore_backup
        from support_workbench.airline_postgres_state import load_state
        require(not self.target_root.exists() and not self.target_state.exists(), 'restore_target_collision')
        manifest = json.loads((backup / 'backup.json').read_text())
        backup_id = manifest['backup_id']
        receipt = ROOT / 'runtime' / ('.airline-a13-restore-' + backup_id + '.json')
        retired = [
            self.source_state.with_name(self.source_state.name + '.retired-' + backup_id),
            (self.source_cluster.state / 'data').with_name('data.retired-' + backup_id),
        ]
        require(not receipt.exists() and all(not path.exists() for path in retired),
                'restore_auxiliary_path_collision')
        try:
            result = restore_backup(backup, self.target_root, self.target_state, 18214)
        finally:
            # All four names were absent immediately before this isolated
            # offline mutation. The utility never starts a PostgreSQL process.
            self.target_root_owned, self.target_state_owned = self.target_root.is_dir(), self.target_state.is_dir()
            self.target_owned = self.target_root_owned and self.target_state_owned
            if receipt.is_file():
                self.receipts.append(receipt)
            self.extra_owned.extend(path for path in retired if path.is_dir())
        require(self.target_owned and type(result) is dict, 'restore_target_not_created')
        target = a12.probe.LocalPostgres()
        target.state, target.env, target.owns_state = self.target_root, a12.environment(), True
        target.tag = self.source_cluster.tag
        for name in ('business_schema', 'queue_schema', 'database', 'setup_role', 'app_role'):
            setattr(target, name, getattr(self.source_cluster, name))
        for name in ('dsn', 'setup_dsn', 'admin_dsn'):
            values = conninfo_to_dict(getattr(self.source_cluster, name))
            values.update(host=str(self.target_root / 'socket'), port='18214')
            setattr(target, name, make_conninfo(**values))
        self.cluster, self.target_cluster, self.state = target, target, self.target_state
        self.start_database()
        target.monitor = threading.Thread(target=target._monitor, daemon=True)
        target.monitor.start()
        loaded = load_state(self.state)
        self.record('restored_catalog_oids_acl_and_identity_validate_without_rebinding',
            loaded.workspace == self.metadata['workspace'] and
            loaded.metadata['business_catalog_sha256'] == self.metadata['business_catalog_sha256'] and
            loaded.metadata['queue_catalog_sha256'] == self.metadata['queue_catalog_sha256'])
        return loaded

    def execute(self):
        from support_workbench.airline_postgres_backup import cold_backup, restore_backup
        self.stage = 'fresh-full-seed-and-live-backup-rejection'
        self.cluster.start()
        require(not self.state.exists() and not self.state.is_symlink(), 'application_state_collision')
        init = self.spawn('a13-init', self.cli('init', '--config', self.cluster.app_config,
            '--provision-config', self.cluster.setup_config))
        init.wait(timeout=60)
        self.state_owned = self.state.is_dir()
        self.metadata = json.loads((self.state / 'postgres-agent-state.json').read_text())
        credentials = json.loads((self.state / 'credentials.json').read_text())
        self.tokens = {name: value['token'] for name, value in credentials['accounts'].items()}
        self.cluster.setup_config.unlink()
        self.cluster.app_config.unlink()
        protected = self.protected()
        require(protected['profile']['rows'] == 500 and protected['reservation']['rows'] == 2000 and
                protected['flight']['rows'] == 9000, 'full_seed_missing')
        live_backup = self.new_backup_path()
        self.reject(lambda: cold_backup(self.cluster.state / 'data', self.state, live_backup),
                    'running_postgres_cannot_be_backed_up')
        self.start_api()

        self.stage = 'fixture-business-and-cumulative-request-budget'
        completed = self.start(self.request(), 'a13-complete-before-backup')
        self.once('a13-complete-worker')
        completed = self.terminal(completed)
        self.cases.append({'case': 'proposal_before_backup', **self.verify_quote(completed)})
        request = self.request('flight change policy HAT008 economy gift_card_1617909')
        first = self.start(request, 'a13-before-supplement')
        self.once('a13-clarification-worker')
        first = self.terminal(first)
        require(first['state'] == 'needs_info', 'fixture_clarification_missing')
        supplemented = self.http('POST', '/requests/' + request['request_id'] + '/supplements',
            {'revision': 1, 'text': '2024-05-16'})
        revised = self.start(supplemented, 'a13-after-supplement')
        self.once('a13-supplement-worker')
        revised = self.terminal(revised)
        self.cases.append({'case': 'supplement_before_backup', **self.verify_quote(revised)})
        self.record('request_revision_accumulates_model_and_tool_budget_before_backup',
            revised['revision'] == 2 and
            revised['request_model_calls'] == first['model_calls'] + 4 and
            revised['request_tool_calls'] == first['tool_calls'] + 4)

        self.stage = 'stale-snapshot-refuses-source-resume'
        self.stop_applications()
        self.stop_database()
        stale, _ = self.backup()
        self.start_database()
        self.start_api()
        self.request('new source request after older snapshot')
        self.stop_applications()
        self.stop_database()
        self.reject(lambda: restore_backup(stale, self.target_root, self.target_state, 18214),
                    'old_snapshot_after_source_resume_cannot_restore')
        self.record('stale_snapshot_rejection_creates_no_target',
                    not self.target_root.exists() and not self.target_state.exists())
        self.start_database()
        self.start_api()

        self.stage = 'actual-worker-crashes-and-final-cold-backup'
        crashed = {}
        for mode in ('reserved-model-crash', 'reserved-tool-crash', 'claim-crash'):
            run = self.start(self.request(), 'a13-' + mode)
            marker = self.fault(mode, 'a13-' + mode)
            require(marker['run_id'] == run['run_id'], 'fault_claim_wrong_run')
            crashed[mode] = self.get(run)
        queued = self.start(self.request(), 'a13-never-claimed')
        cancelled = self.start(self.request(), 'a13-cancelled-before-backup')
        self.http('POST', '/agent-runs/' + cancelled['run_id'] + '/cancel', {})
        cancelled = self.get(cancelled)
        before = self.fingerprints()
        offline_began = time.monotonic()
        self.stop_applications()
        self.stop_database()
        backup, manifest = self.backup()
        self.invalid_backups(backup)
        self.record('private_backup_manifest_binds_database_and_application_state',
                    bool(manifest['backup_id']))

        self.stage = 'offline-restore-and-exact-preclaim-comparison'
        self.restore_target(backup)
        self.report['offline_relocation_until_runtime_validation_seconds'] = round(time.monotonic() - offline_began, 3)
        after = self.fingerprints()
        self.record('all_thirteen_tables_and_every_sequence_match_before_first_claim', before == after)
        self.report['exact_restore_fingerprints'] = after
        self.record('source_protected_business_data_survives_restoration', self.protected() == protected)
        old_worker = self.spawn('a13-retired-source-worker', [a12.CLI, 'worker', '--state',
            self.source_state, *a12.FLAGS, '--once'])
        old_worker.wait(expected=(2,))
        self.record('retired_source_application_cannot_execute')
        old_start = subprocess.run([str(a12.probe.BIN / 'pg_ctl'), '-D',
            str(self.source_cluster.state / 'data'), '-l', str(self.source_cluster.state / 'refused.log'),
            '-w', 'start'], cwd=ROOT, env=a12.environment(), capture_output=True, timeout=10)
        self.record('retired_source_pgdata_cannot_start', old_start.returncode != 0)
        self.reject(lambda: restore_backup(backup,
            ROOT / 'runtime' / ('airline-a12-r13-' + uuid4().hex[:8]),
            ROOT / 'runtime' / ('airline-a12-a13-app-' + uuid4().hex[:8]), 18214),
            'same_backup_cannot_restore_a_second_queue_fork')
        self.permissions()
        self.start_api()

        self.stage = 'restored-budgets-deadlines-and-unknown-dispatch-boundary'
        restored_revised = self.get(revised)
        self.record('restored_revision_and_cumulative_budget_are_not_reset',
            all(restored_revised[key] == revised[key] for key in
                ('run_id', 'request_id', 'revision', 'deadline_at', 'model_calls', 'tool_calls',
                 'request_model_calls', 'request_tool_calls')))
        self.record('restored_cancelled_run_never_dispatches', self.get(cancelled)['state'] == 'cancelled' and
                    self.get(cancelled)['model_calls'] == self.get(cancelled)['tool_calls'] == 0)
        for mode, run in crashed.items():
            restored = self.get(run)
            self.record(mode + '_identity_deadline_counters_and_dispatches_preserved',
                all(restored[key] == run[key] for key in ('run_id', 'deadline_at', 'model_calls',
                    'tool_calls', 'request_model_calls', 'request_tool_calls', 'dispatches')))
        # Wait on the restored database's clock; no lease or deadline is edited.
        for run in crashed.values():
            self.expire_lease(run)
        self.once('a13-restored-zero-dispatch-worker')
        recovered = self.get(crashed['claim-crash'])
        self.cases.append({'case': 'restored_zero_dispatch_claim', **self.verify_quote(recovered)})
        self.record('zero_dispatch_crash_recovers_same_run_original_deadline_generation_two',
            recovered['run_id'] == crashed['claim-crash']['run_id'] and
            recovered['deadline_at'] == crashed['claim-crash']['deadline_at'] and
            recovered['queue']['generation'] == 2)
        for mode, kind in (('reserved-model-crash', 'model'), ('reserved-tool-crash', 'tool')):
            saved = self.get(crashed[mode])
            self.record(mode + '_is_unknown_with_original_single_reservation_never_replayed',
                saved['state'] == 'unknown' and saved[kind + '_calls'] == 1 and
                len(saved['dispatches']) == 1 and saved['dispatches'][0]['state'] == 'reserved_unknown')
        tool_run = crashed['reserved-tool-crash']
        rejected = self.start({'request_id': tool_run['request_id'], 'revision': tool_run['revision']},
            'a13-same-revision-after-restore', expected=409)
        self.record('restored_unknown_tool_blocks_new_start_key_at_same_revision',
                    rejected.get('detail') == 'unresolved_tool_dispatch')
        self.once('a13-restored-never-claimed-worker')
        queued_saved = self.terminal(queued)
        self.cases.append({'case': 'restored_never_claimed', **self.verify_quote(queued_saved)})
        self.record('never_claimed_queue_preserves_run_deadline_and_first_generation',
            queued_saved['run_id'] == queued['run_id'] and queued_saved['deadline_at'] == queued['deadline_at'] and
            queued_saved['queue']['generation'] == 1)
        self.record('restored_queue_has_no_extra_work', self.once('a13-final-idle-worker')['status'] == 'idle')
        self.record('protected_business_kinds_members_and_operations_remain_unchanged', self.protected() == protected)
        self.report['business_integrity'] = {'protected': protected,
            'unique_unsubmitted_quotes': len(self.quotes), 'confirmation_or_submission': False}
        self.report['backup_id_sha256'] = digest(manifest['backup_id'].encode())
        self.report['private_backup_size'] = {'pgdata_bytes': manifest['pgdata']['total_bytes'],
            'pgdata_files': len(manifest['pgdata']['files']), 'private_application_files': len(manifest['state'])}

    def cleanup(self, success):
        self.tokens.clear()
        errors = []
        for child in reversed(self.children):
            try:
                child.stop()
            except Exception:
                errors.append('application_child_stop_failed')
        stopped = all(child.process.poll() is not None for child in self.children)
        for cluster in (self.target_cluster, self.source_cluster):
            if cluster is None:
                continue
            try:
                cluster.close()
            except Exception:
                errors.append('owned_database_stop_or_remove_failed')
        if stopped:
            for path in [*([self.source_state] if self.state_owned else []),
                         *([self.target_state] if self.target_state_owned else []),
                         *([self.target_root] if self.target_root_owned and self.target_cluster is None else []),
                         *self.extra_owned, *self.backups]:
                try:
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                except OSError:
                    errors.append('owned_private_state_remove_failed')
            for path in self.receipts:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    errors.append('owned_restore_receipt_remove_failed')
        port_released = False
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(('127.0.0.1', self.port))
                port_released = True
            except OSError:
                pass
        checks = {
            'all_owned_application_children_stopped': stopped,
            'source_database_stopped_and_removed': self.source_cluster.stop_confirmed and self.source_cluster.cleaned,
            'target_database_stopped_and_removed': self.target_cluster is None or
                (self.target_cluster.stop_confirmed and self.target_cluster.cleaned),
            'owned_application_states_and_backups_removed': all(not p.exists() for p in
                [*([self.source_state] if self.state_owned else []),
                 *([self.target_state] if self.target_state_owned else []),
                 *([self.target_root] if self.target_root_owned else []),
                 *self.extra_owned, *self.backups, *self.receipts]),
            'loopback_port_released': port_released,
        }
        self.report['children'] = [child.summary() for child in self.children]
        self.report['cleanup_failures'], self.report['cleanup'] = errors, checks
        self.report['local_database_cost'] = {'source_samples': len(self.source_cluster.samples),
            'target_samples': len(self.target_cluster.samples) if self.target_cluster else 0,
            'max_rss_sum_bytes': max((s['rss_sum_bytes'] for c in
                (self.source_cluster, self.target_cluster) if c is not None for s in c.samples), default=0),
            'measurement': '100ms PostgreSQL parent/direct-child RSS sum; shared pages may be counted multiple times'}
        require(not errors and all(checks.values()), 'owned_resource_cleanup_incomplete')


def snapshot(output):
    files = [Path(__file__), ROOT / 'src/support_workbench/airline_postgres_backup.py',
        ROOT / 'scripts/airline_postgres_backup.py',
        ROOT / 'scripts/airline_postgres_replay.py', a12.CLI, a12.FAULT,
        ROOT / 'src/support_workbench/airline_postgres_state.py',
        ROOT / 'src/support_workbench/airline_postgres.py', ROOT / 'src/support_workbench/airline_queue.py',
        ROOT / 'src/support_workbench/airline_queue_runtime.py', ROOT / 'scripts/airline_postgres_probe.py',
        ROOT / 'scripts/airline_queue_replay.py', ROOT / 'requirements/airline-agent.lock']
    files += sorted((ROOT / 'src/support_workbench/airline').glob('*.py'))
    hashes = {}
    for source in files:
        relative = source.relative_to(ROOT)
        destination = output / 'executed-source' / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        hashes[str(relative)] = digest(source.read_bytes())
    (output / 'source-snapshot.json').write_text(json.dumps(hashes, indent=2) + '\n')
    return hashes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18215)
    args = parser.parse_args(argv)
    output = args.output.absolute()
    if output.parent != ROOT / 'evidence' or output.exists() or output.is_symlink() or args.port != 18215:
        parser.error('new_direct_project_evidence_and_dedicated_port_18215_required')
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', args.port))
    a12.probe.configure_driver()
    output.mkdir()
    hashes = snapshot(output)
    replay = Replay(output, args.port)
    began = time.monotonic()
    try:
        replay.execute()
        replay.report['status'] = 'passed'
    except Exception as error:
        replay.report.update(status='failed', failed_stage=replay.stage, error_type=type(error).__name__)
        from support_workbench.airline_postgres_backup import BackupError
        if isinstance(error, (a12.local.ReplayError, BackupError)):
            replay.report['safe_error_code'] = str(error)
    finally:
        try:
            replay.cleanup(replay.report['status'] == 'passed')
        except Exception:
            replay.report.update(status='failed', cleanup_error='owned_resource_cleanup_failed')
        replay.report['sources_unchanged_during_execution'] = all(
            digest((ROOT / path).read_bytes()) == value for path, value in hashes.items())
        if not replay.report['sources_unchanged_during_execution']:
            replay.report['status'] = 'failed'
        replay.report['seconds'] = round(time.monotonic() - began, 3)
        (output / 'report.json').write_text(json.dumps(replay.report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': replay.report['status'], 'checks': len(replay.checks),
        'provider_calls': 0, 'report': str(output / 'report.json')}))
    return 0 if replay.report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
