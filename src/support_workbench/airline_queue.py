"""A9 local durable queue, atomically sharing a NEW airline Agent ledger.

The frozen A2/A7 store is unchanged. This opt-in schema adds queue ownership to
the same SQLite transaction as run/budget/dispatch changes. Only untouched jobs
can be reclaimed: there is no graph checkpoint and dispatched work never reruns.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import math
import os
import re
import sqlite3
import stat
import threading
import time
from uuid import uuid4

from .airline.agent_store import (
    AgentStore, AgentStoreError, RESULT_BYTES, _EXPECTED_SQL, _SCHEMA_SHA,
    _id, _json, _normalized_sql, _reject, _revision,
)

CAPACITY = 64
MAX_CLAIMS = 3
_QUEUE_SCHEMA = """
CREATE TABLE airline_queue_schema(version INTEGER PRIMARY KEY,sha256 TEXT NOT NULL);
CREATE TABLE airline_queue_jobs (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT,
 workspace TEXT NOT NULL, run_id TEXT NOT NULL, actor_id TEXT NOT NULL,
 request_id TEXT NOT NULL, revision INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','leased','finished','cancelled','unknown','failed')),
 generation INTEGER NOT NULL DEFAULT 0 CHECK(generation>=0),
 attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
 worker_id TEXT, token TEXT, lease_until REAL,
 UNIQUE(workspace,run_id),
 FOREIGN KEY(workspace,run_id) REFERENCES airline_agent_runs(workspace,run_id)
);
CREATE INDEX airline_queue_ready ON airline_queue_jobs(workspace,state,sequence)
"""
_QUEUE_SHA = hashlib.sha256(_QUEUE_SCHEMA.encode()).hexdigest()
_EXPECTED = dict(_EXPECTED_SQL)
for _statement in _QUEUE_SCHEMA.split(';'):
    if _statement.strip():
        _name = re.match(r'CREATE(?: UNIQUE)? (?:TABLE|INDEX) ([a-z_]+)', _statement.strip())[1]
        _EXPECTED[_name] = _normalized_sql(_statement)


def _lease_seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 1 <= value <= 30:
        _reject('invalid_argument')
    return float(value)


class QueueStore(AgentStore):
    """Private A9 file only; ordinary AgentStore rejects this extended schema."""

    def __init__(self, path, *, clock=time.time):
        self._claims = threading.local()
        super().__init__(path, clock=clock)

    def _initialize(self):
        # O_EXCL in the frozen initializer creates the base ledger. If process
        # loss interrupts this one-time extension, reopening fails closed.
        fresh = not self.path.exists() and not self.path.is_symlink()
        if fresh:
            super()._initialize()
        raw = None
        try:
            info = self.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or self.path.is_symlink()
                    or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077
                    or info.st_nlink != 1 or self.path.parent.is_symlink()):
                _reject('private_store_required')
            raw = self._connect()
            raw.execute('BEGIN IMMEDIATE')
            if fresh:
                for statement in _QUEUE_SCHEMA.split(';'):
                    if statement.strip():
                        raw.execute(statement)
                raw.execute('INSERT INTO airline_queue_schema VALUES(1,?)', (_QUEUE_SHA,))
            actual = {r['name']: _normalized_sql(r['sql']) for r in raw.execute(
                "SELECT name,sql FROM sqlite_schema WHERE type IN ('table','index','trigger','view') "
                "AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL")}
            if actual != _EXPECTED:
                _reject('store_schema_mismatch')
            if ([tuple(r) for r in raw.execute('SELECT version,sha256 FROM airline_agent_schema')]
                    != [(1, _SCHEMA_SHA)] or
                    [tuple(r) for r in raw.execute('SELECT version,sha256 FROM airline_queue_schema')]
                    != [(1, _QUEUE_SHA)]):
                _reject('store_schema_mismatch')
            if ([tuple(r) for r in raw.execute('PRAGMA quick_check')] != [('ok',)]
                    or raw.execute('PRAGMA foreign_key_check').fetchone() is not None):
                _reject('store_unavailable')
            raw.commit()
        except AgentStoreError:
            if raw is not None:
                raw.rollback()
            raise
        except sqlite3.Error as error:
            if raw is not None:
                raw.rollback()
            raise self._sqlite_error(error) from None
        except OSError:
            _reject('store_unavailable')
        finally:
            if raw is not None:
                raw.close()

    def _event(self, raw, run, event, at, data):
        super()._event(raw, run, event, at, data)
        if event == 'run_started':
            # An unresolved old tool may have written a quote. A new revision
            # invokes the existing business CAS gate before a new quote write.
            unresolved = raw.execute(
                "SELECT 1 FROM airline_agent_runs r JOIN airline_agent_dispatches d "
                "ON r.workspace=d.workspace AND r.run_id=d.run_id "
                "WHERE r.workspace=? AND r.request_id=? AND r.revision=? "
                "AND d.kind='tool' AND d.state='reserved_unknown' LIMIT 1",
                (run['workspace'], run['request_id'], run['revision'])).fetchone()
            if unresolved:
                _reject('unresolved_tool_dispatch')
            count = raw.execute("SELECT count(*) FROM airline_queue_jobs WHERE workspace=? "
                                "AND state IN ('queued','leased')", (run['workspace'],)).fetchone()[0]
            if count >= CAPACITY:
                _reject('queue_full')
            raw.execute("INSERT INTO airline_queue_jobs(workspace,run_id,actor_id,request_id,revision,state) "
                        "VALUES(?,?,?,?,?,'queued')", (run['workspace'], run['run_id'], run['actor_id'],
                                                     run['request_id'], run['revision']))
        elif event == 'run_finished':
            state = data['state']
            job_state = state if state in {'cancelled', 'unknown', 'failed'} else 'finished'
            # Keep the last opaque token to identify/discard a late completion;
            # a terminal job can never regain ownership or dispatch again.
            raw.execute('UPDATE airline_queue_jobs SET state=?,lease_until=NULL WHERE workspace=? AND run_id=?',
                        (job_state, run['workspace'], run['run_id']))

    def _projection(self, raw, run, *, created=False):
        result = super()._projection(raw, run, created=created)
        job = raw.execute('SELECT state,generation,attempts,lease_until FROM airline_queue_jobs '
                          'WHERE workspace=? AND run_id=?', (run['workspace'], run['run_id'])).fetchone()
        if job is None:
            _reject('store_schema_mismatch')
        result['queue'] = dict(job)
        return result

    def current_claim(self):
        return deepcopy(getattr(self._claims, 'value', None))

    @contextmanager
    def bound(self, claim):
        if type(claim) is not dict:
            _reject('worker_lease_required')
        for name in ('workspace', 'actor_id', 'request_id', 'run_id', 'worker_id', 'token'):
            _id(claim.get(name))
        _revision(claim.get('revision'))
        if type(claim.get('generation')) is not int or claim['generation'] < 1:
            _reject('invalid_argument')
        previous = getattr(self._claims, 'value', None)
        self._claims.value = deepcopy(claim)
        try:
            yield
        finally:
            self._claims.value = previous

    def _lease_row(self, raw, run, at, *, allow_terminal=False, claim=None):
        claim = self.current_claim() if claim is None else claim
        if claim is None:
            _reject('worker_lease_required')
        job = raw.execute('SELECT * FROM airline_queue_jobs WHERE workspace=? AND run_id=?',
                          (run['workspace'], run['run_id'])).fetchone()
        if job is None or any(claim.get(k) != job[k] for k in
                ('workspace', 'run_id', 'actor_id', 'request_id', 'revision', 'worker_id', 'token', 'generation')):
            _reject('lease_lost')
        if not (allow_terminal and run['state'] != 'running'):
            if job['state'] != 'leased' or job['lease_until'] is None or at >= job['lease_until']:
                _reject('lease_lost')
        return job

    def _active(self, raw, run, at):
        run, request = super()._active(raw, run, at)
        self._lease_row(raw, run, at)
        return run, request

    def complete(self, workspace, actor_id, run_id, dispatch_id, result):
        workspace, actor_id, run_id, dispatch_id = map(_id, (workspace, actor_id, run_id, dispatch_id))
        encoded, digest, size = _json(result, RESULT_BYTES, 'result_too_large')
        with self._transaction() as raw:
            at = self._now()
            run = self._run(raw, workspace, actor_id, run_id)
            self._lease_row(raw, run, at, allow_terminal=True)
            run = self._expire(raw, run, at)
            dispatch = raw.execute('SELECT * FROM airline_agent_dispatches WHERE workspace=? AND run_id=? AND dispatch_id=?',
                                   (workspace, run_id, dispatch_id)).fetchone()
            if dispatch is None:
                _reject('dispatch_mismatch', persist=run['state'] != 'running')
            if run['state'] != 'running':
                raw.execute('UPDATE airline_agent_dispatches SET discarded_at=?,discard_reason=?,discard_count=discard_count+1 '
                            'WHERE workspace=? AND dispatch_id=?', (at, run['state'], workspace, dispatch_id))
                self._event(raw, run, 'response_discarded', at, {'dispatch_id': dispatch_id, 'reason': run['state']})
                _reject('run_not_active', persist=True)
            self._active(raw, run, at)
            if dispatch['state'] == 'completed':
                if dispatch['result_sha256'] != digest:
                    _reject('dispatch_mismatch')
            else:
                raw.execute("UPDATE airline_agent_dispatches SET state='completed',completed_at=?,result_json=?,"
                            "result_sha256=?,result_bytes=? WHERE workspace=? AND dispatch_id=?",
                            (at, encoded, digest, size, workspace, dispatch_id))
                self._event(raw, run, 'dispatch_completed', at, {'dispatch_id': dispatch_id, 'kind': dispatch['kind'], 'result_bytes': size})
            return self._projection(raw, run)

    @contextmanager
    def effect_guard(self):
        """Short local quote transaction only. Never hold across model/graph I/O."""
        claim = self.current_claim()
        if claim is None:
            _reject('worker_lease_required')
        with self._transaction() as raw:
            run = self._run(raw, claim['workspace'], claim['actor_id'], claim['run_id'])
            self._active(raw, run, self._now())
            yield

    def _reap(self, raw, workspace, at):
        counts = {'requeued': 0, 'unknown': 0, 'failed': 0, 'expired': 0}
        jobs = raw.execute("SELECT * FROM airline_queue_jobs WHERE workspace=? AND state IN ('queued','leased') "
                           'ORDER BY sequence', (workspace,)).fetchall()
        for job in jobs:
            run = self._run(raw, workspace, job['actor_id'], job['run_id'])
            latest = self._expire(raw, run, at)
            if latest['state'] != 'running':
                counts['expired'] += 1
                continue
            if job['state'] != 'leased' or at < job['lease_until']:
                continue
            dispatched = raw.execute('SELECT count(*) FROM airline_agent_dispatches WHERE workspace=? AND run_id=?',
                                     (workspace, run['run_id'])).fetchone()[0]
            if dispatched or job['attempts'] >= MAX_CLAIMS:
                state = 'unknown' if self._pending(raw, run) else 'failed'
                self._terminate(raw, run, state, 'worker_lease_expired' if dispatched else 'queue_claim_limit', at)
                counts[state] += 1
            else:
                raw.execute("UPDATE airline_queue_jobs SET state='queued',worker_id=NULL,token=NULL,lease_until=NULL "
                            'WHERE workspace=? AND run_id=?', (workspace, run['run_id']))
                self._event(raw, run, 'queue_requeued', at, {'generation': job['generation']})
                counts['requeued'] += 1
        return counts

    def reap(self, workspace):
        workspace = _id(workspace)
        with self._transaction() as raw:
            return self._reap(raw, workspace, self._now())

    def claim(self, workspace, worker_id, lease_seconds=10):
        workspace, worker_id = map(_id, (workspace, worker_id))
        duration = _lease_seconds(lease_seconds)
        with self._transaction() as raw:
            at = self._now()
            self._reap(raw, workspace, at)
            job = raw.execute("SELECT * FROM airline_queue_jobs WHERE workspace=? AND state='queued' ORDER BY sequence LIMIT 1",
                              (workspace,)).fetchone()
            if job is None:
                return None
            run = self._run(raw, workspace, job['actor_id'], job['run_id'])
            token, until = uuid4().hex, min(at + duration, run['deadline_at'])
            raw.execute("UPDATE airline_queue_jobs SET state='leased',generation=generation+1,attempts=attempts+1,"
                        'worker_id=?,token=?,lease_until=? WHERE workspace=? AND run_id=?',
                        (worker_id, token, until, workspace, job['run_id']))
            self._event(raw, run, 'queue_claimed', at, {'generation': job['generation'] + 1, 'lease_until': until})
            return {'workspace': workspace, 'actor_id': job['actor_id'], 'request_id': job['request_id'],
                    'revision': job['revision'], 'run_id': job['run_id'], 'worker_id': worker_id,
                    'token': token, 'generation': job['generation'] + 1, 'lease_until': until}

    def heartbeat(self, claim, lease_seconds=10):
        duration = _lease_seconds(lease_seconds)
        with self.bound(claim), self._transaction() as raw:
            at = self._now()
            run = self._run(raw, claim['workspace'], claim['actor_id'], claim['run_id'])
            self._active(raw, run, at)
            until = min(at + duration, run['deadline_at'])
            raw.execute('UPDATE airline_queue_jobs SET lease_until=? WHERE workspace=? AND run_id=?',
                        (until, claim['workspace'], claim['run_id']))
            result = deepcopy(claim)
            result['lease_until'] = until
            return result

    def recover(self, workspace):
        # Ordinary startup recovery would kill OTHER live workers. Explicit
        # lease expiry is the only A9 recovery authority.
        _reject('queue_reap_required')

    def stats(self, workspace):
        workspace = _id(workspace)
        with self._transaction() as raw:
            rows = raw.execute('SELECT state,count(*) AS n FROM airline_queue_jobs WHERE workspace=? GROUP BY state',
                               (workspace,)).fetchall()
            return {'capacity': CAPACITY, 'max_claims': MAX_CLAIMS,
                    'states': {row['state']: row['n'] for row in rows}}
