"""Durable local task coordination, independent of the Onyx decision loop."""
from contextlib import contextmanager
import json
from uuid import uuid4

from .guard import Ledger, Rejected
from .knowledge import AccessDenied, Principal
from .postgres import PostgresLedger, PostgresWorkflow
from .observability import attempt_id, opaque, reason, trace_id


def now(db):
    return float(db.execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())').fetchone()[0])


def event(db, task, kind, reason=''):
    db.execute('''INSERT INTO task_event(task_id,owner_version,run_id,kind,reason,created)
        VALUES(?,?,?,?,?,?)''', (task['id'], task['owner_version'], task['run_id'], kind, reason, now(db)))


def close_task(db, task, state, reason):
    """Caller owns the workspace lock. Terminal tasks are never reopened here."""
    if task['state'] not in {'queued', 'running'}:
        return
    db.execute('UPDATE task SET state=?,reason=? WHERE id=?', (state, reason, task['id']))
    if task['run_id']:
        db.execute('UPDATE task_attempt SET state=?,finished=? WHERE task_id=? AND owner_version=?',
                   (state, now(db), task['id'], task['owner_version']))
        if state != 'succeeded':
            db.execute("UPDATE run SET state=? WHERE id=? AND state='running'", (state, task['run_id']))
    if state != 'succeeded':
        db.execute('''UPDATE support_request s SET state=? FROM request q
            WHERE s.id=q.id AND s.id=? AND q.revision=?
            AND s.state IN ('queued','running')
            AND (s.current_run=? OR (s.current_run IS NULL AND s.state='queued'))''',
                   (state, task['request_id'], task['revision'], task['run_id']))
    event(db, task, state, reason)


def assert_claim(db, claim, *, terminal=False):
    db.lock_workspace(claim['workspace'])
    member = db.execute('''SELECT 1 FROM members m JOIN workflow_role r
        ON r.user_id=m.user_id AND r.workspace=m.workspace
        WHERE m.user_id=? AND m.workspace=? AND m.active=1''',
        (claim['user_id'], claim['workspace'])).fetchone()
    if member is None:
        raise Rejected('worker_identity_revoked')
    task = db.execute('SELECT * FROM task WHERE id=?', (claim['task_id'],)).fetchone()
    if (task is None or task['owner'] != claim['owner'] or task['owner_version'] != claim['owner_version']
            or task['run_id'] != claim['run_id'] or task['workspace'] != claim['workspace']
            or task['user_id'] != claim['user_id']):
        raise Rejected('stale_worker_owner')
    if task['state'] != 'running':
        if terminal and task['state'] in {'succeeded', 'failed'} and task['lease_until'] > now(db):
            return task  # permit final audit/read only; _active still requires a running run
        raise Rejected('task_not_running')
    if task['lease_until'] <= now(db):
        raise Rejected('worker_lease_expired')
    return task


class QueueLedger(PostgresLedger):
    def _active(self, db, run, workspace):
        db.lock_workspace(workspace)
        if db.execute('SELECT 1 FROM task WHERE run_id=?', (run,)).fetchone():
            raise Rejected('worker_claim_required')
        return super()._active(db, run, workspace)


class FencedLedger(PostgresLedger):
    def __init__(self, database, claim):
        super().__init__(database)
        self.claim = claim

    @contextmanager
    def transaction(self, *, workspace=None):
        if workspace is not None and workspace != self.claim['workspace']:
            raise Rejected('scope')
        with self.database.transaction(workspace=self.claim['workspace']) as db:
            assert_claim(db, self.claim, terminal=True)
            yield db

    def _active(self, db, run, workspace):
        if run != self.claim['run_id'] or workspace != self.claim['workspace']:
            raise Rejected('stale_worker_owner')
        assert_claim(db, self.claim)
        return Ledger._active(self, db, run, workspace)


class QueuedWorkflow(PostgresWorkflow):
    def __init__(self, database, claim=None):
        super().__init__(database)
        self.ledger = FencedLedger(database, claim) if claim else QueueLedger(database)

    def _extend_view(self, db, result):
        tasks = []
        for row in db.execute('SELECT id,revision,state,attempts,reason FROM task WHERE request_id=? ORDER BY created,id', (result['id'],)).fetchall():
            task = dict(row)
            task['events'] = [dict(e) for e in db.execute('SELECT seq,kind,reason,created FROM task_event WHERE task_id=? ORDER BY seq', (task['id'],))]
            tasks.append(task)
        result['tasks'] = tasks

    def _revision_changed(self, db, request_id):
        for task in db.execute("SELECT * FROM task WHERE request_id=? AND state IN ('queued','running')", (request_id,)).fetchall():
            close_task(db, task, 'cancelled', 'request_revised')

    def _run_finished(self, db, run_id):
        task = db.execute('SELECT * FROM task WHERE run_id=?', (run_id,)).fetchone()
        if task is None:
            return
        state = db.execute('SELECT state FROM run WHERE id=?', (run_id,)).fetchone()[0]
        outcome = 'succeeded' if state in {'completed', 'needs_info'} else 'cancelled' if state == 'cancelled' else 'failed'
        close_task(db, task, outcome, 'run_' + state)


class TaskQueue:
    # Limits are deployment policy, never caller/model parameters.
    max_running, max_waiting, max_attempts, lease_seconds = 2, 20, 3, 10

    def __init__(self, database):
        self.database = database
        self.workflow = QueuedWorkflow(database)

    def _coordinate(self, db):
        # Short schema-wide admission/claim gate; no lock held during execution.
        db.execute("SELECT pg_advisory_xact_lock(194402, hashtext(current_schema()))")

    def trace(self, principal, request_id):
        """Authorized metadata projection; never read prompt/result/snapshot bodies."""
        with self.database.transaction() as db:
            row = self.workflow._request(db, principal, request_id)
            result = {'request_id':request_id, 'trace_id':trace_id(request_id), 'revision':row['revision'],
                      'models':row['models'], 'tools':row['tools'], 'tasks':[], 'task_limit':50}
            tasks = db.execute('SELECT id,revision,state,created FROM task WHERE request_id=? ORDER BY created DESC,id DESC LIMIT 51', (request_id,)).fetchall()
            result['truncated'] = len(tasks)>50
            for task in reversed(tasks[:50]):
                item = {**dict(task), 'attempts':[], 'events':[]}
                for attempt in db.execute('SELECT * FROM task_attempt WHERE task_id=? ORDER BY owner_version', (task['id'],)).fetchall():
                    run_id = attempt['run_id']
                    audit = db.execute('SELECT idle FROM runtime_audit WHERE run_id=?', (run_id,)).fetchone()
                    a = {'attempt_id':attempt_id(task['id'],attempt['owner_version'],run_id),
                         'owner_version':attempt['owner_version'], 'run_id':run_id,
                         'worker_ref':opaque('worker',attempt['worker_id']), 'state':attempt['state'],
                         'started':attempt['started'], 'finished':attempt['finished'],
                         'snapshot_available':audit is not None, 'idle':bool(audit['idle']) if audit else None,
                         'dispatches':[]}
                    for dispatch in db.execute('SELECT id,kind,status FROM dispatch WHERE run_id=? ORDER BY rowid', (run_id,)):
                        a['dispatches'].append({'dispatch_ref':opaque('dispatch',run_id+':'+dispatch['id']),
                                               'kind':dispatch['kind'], 'status':dispatch['status']})
                    item['attempts'].append(a)
                for e in db.execute('SELECT seq,kind,reason,created FROM task_event WHERE task_id=? ORDER BY seq', (task['id'],)):
                    item['events'].append({'seq':e['seq'], 'kind':e['kind'], 'reason':reason(e['reason']), 'created':e['created']})
                result['tasks'].append(item)
            return result

    def metrics(self, principal):
        with self.database.transaction() as db:
            member = self.workflow._member(db, principal)
            workspace = member['workspace']
            tasks = {state:0 for state in ('queued','running','succeeded','failed','cancelled')}
            for row in db.execute('SELECT state,count(*) AS n FROM task WHERE workspace=? GROUP BY state', (workspace,)):
                tasks[row['state']] = row['n']
            dispatch = {kind:{state:0 for state in ('reserved_unknown','completed')} for kind in ('models','tools')}
            for row in db.execute('''SELECT d.kind,d.status,count(*) AS n FROM dispatch d JOIN run r ON r.id=d.run_id
                JOIN request q ON q.id=r.request_id WHERE q.workspace=? GROUP BY d.kind,d.status''', (workspace,)):
                dispatch[row['kind']][row['status']] = row['n']
            missing = db.execute('''SELECT count(*) FROM task_attempt a JOIN task t ON t.id=a.task_id
                LEFT JOIN runtime_audit u ON u.run_id=a.run_id
                WHERE t.workspace=? AND a.finished IS NOT NULL AND u.run_id IS NULL''', (workspace,)).fetchone()[0]
            return {'scope':'authenticated_workspace', 'as_of':now(db), 'tasks':tasks, 'dispatch':dispatch,
                    'finished_attempts_without_snapshot':missing}

    def _enqueue(self, db, principal, request_id, revision):
        row = self.workflow._request(db, principal, request_id, revision)
        task = db.execute("SELECT * FROM task WHERE request_id=? AND state IN ('queued','running')", (request_id,)).fetchone()
        if task:
            return task['id']
        if row['state'] not in {'open', 'failed', 'cancelled', 'limit'}:
            raise Rejected('request_not_ready')
        if row['models'] >= 12 or row['tools'] >= 18:
            raise Rejected('request_budget')
        if db.execute("SELECT count(*) FROM task WHERE state='queued'").fetchone()[0] >= self.max_waiting:
            raise Rejected('queue_full')
        task_id = str(uuid4())
        db.execute('''INSERT INTO task(id,request_id,revision,workspace,user_id,state,created)
            VALUES(?,?,?,?,?,'queued',?)''', (task_id, request_id, revision, row['workspace'], principal.user_id, now(db)))
        db.execute("UPDATE support_request SET state='queued',current_run=NULL WHERE id=?", (request_id,))
        event(db, db.execute('SELECT * FROM task WHERE id=?', (task_id,)).fetchone(), 'queued')
        return task_id

    def create_and_enqueue(self, principal, text, version):
        with self.database.transaction() as db:
            self._coordinate(db)
            request_id = self.workflow._create(db, principal, text, version)
            task_id = self._enqueue(db, principal, request_id, 1)
        return {'request_id': request_id, 'task_id': task_id}

    def enqueue(self, principal, request_id, revision):
        with self.database.transaction() as db:
            self._coordinate(db)
            return self._enqueue(db, principal, request_id, revision)

    def get(self, principal, task_id):
        with self.database.transaction() as db:
            member = self.workflow._member(db, principal)
            task = db.execute('SELECT * FROM task WHERE id=? AND workspace=?', (task_id, member['workspace'])).fetchone()
            if task is None:
                raise AccessDenied('access_denied')
            return {**dict(task), 'attempt_history': [dict(r) for r in db.execute(
                'SELECT * FROM task_attempt WHERE task_id=? ORDER BY owner_version', (task_id,))],
                'events': [dict(r) for r in db.execute('SELECT * FROM task_event WHERE task_id=? ORDER BY seq', (task_id,))]}

    def cancel(self, principal, task_id):
        with self.database.transaction() as db:
            member = self.workflow._member(db, principal)
            task = db.execute('SELECT * FROM task WHERE id=? AND workspace=?', (task_id, member['workspace'])).fetchone()
            if task is None:
                raise AccessDenied('access_denied')
            close_task(db, task, 'cancelled', 'user_cancelled')

    def recover_one(self):
        with self.database.transaction() as db:
            self._coordinate(db)
            candidate = db.execute("SELECT id,workspace FROM task WHERE state='running' AND lease_until<=? ORDER BY created,id LIMIT 1", (now(db),)).fetchone()
            if not candidate:
                return False
            db.lock_workspace(candidate['workspace'])
            task = db.execute("SELECT * FROM task WHERE id=? AND state='running' AND lease_until<=? FOR UPDATE SKIP LOCKED", (candidate['id'], now(db))).fetchone()
            if task is None:
                return False
            row = db.execute('SELECT revision FROM request WHERE id=?', (task['request_id'],)).fetchone()
            member = db.execute('SELECT * FROM members WHERE user_id=?', (task['user_id'],)).fetchone()
            eligible = member and member['active'] and member['workspace'] == task['workspace'] and row['revision'] == task['revision']
            dispatched = db.execute('SELECT count(*) FROM dispatch WHERE run_id=?', (task['run_id'],)).fetchone()[0]
            close_task(db, task, 'failed' if eligible else 'cancelled', 'lease_expired_after_dispatch' if dispatched else 'lease_expired_before_dispatch')
            waiting = db.execute("SELECT count(*) FROM task WHERE state='queued'").fetchone()[0]
            if eligible and not dispatched and task['attempts'] < self.max_attempts and waiting < self.max_waiting:
                db.execute("UPDATE task SET state='queued',owner=NULL,lease_until=NULL,reason='safe_requeue' WHERE id=?", (task['id'],))
                db.execute("UPDATE support_request SET state='queued',current_run=NULL WHERE id=?", (task['request_id'],))
                event(db, task, 'requeued', 'no_dispatch_record')
            elif eligible and not dispatched:
                event(db, task, 'recovery_stopped', 'attempt_limit' if task['attempts'] >= self.max_attempts else 'queue_full')
            return True

    def claim(self, worker_id):
        if not isinstance(worker_id, str) or not 1 <= len(worker_id) <= 128:
            raise ValueError('invalid_worker_id')
        with self.database.transaction() as db:
            self._coordinate(db)
            if db.execute("SELECT count(*) FROM task WHERE state='running'").fetchone()[0] >= self.max_running:
                return None
            candidate = db.execute("SELECT id,workspace FROM task WHERE state='queued' ORDER BY created,id LIMIT 1").fetchone()
            if not candidate:
                return None
            db.lock_workspace(candidate['workspace'])
            task = db.execute("SELECT * FROM task WHERE id=? AND state='queued' FOR UPDATE SKIP LOCKED", (candidate['id'],)).fetchone()
            if task is None:
                return None
            try:
                attempt = self.workflow._start(db, Principal(task['user_id']), task['request_id'], task['revision'], allowed_states=('queued',))
            except (AccessDenied, Rejected) as exc:
                close_task(db, task, 'cancelled', type(exc).__name__)
                return None
            version = task['owner_version'] + 1
            timestamp = now(db)
            db.execute('''UPDATE task SET state='running',owner=?,owner_version=?,attempts=attempts+1,
                run_id=?,lease_until=?,reason='' WHERE id=?''', (worker_id, version, attempt['run_id'], timestamp + self.lease_seconds, task['id']))
            db.execute('INSERT INTO task_attempt VALUES(?,?,?,?,?,?,NULL)',
                       (task['id'], version, attempt['run_id'], worker_id, 'running', timestamp))
            event(db, {**dict(task), 'owner_version': version, 'run_id': attempt['run_id']}, 'claimed')
            return {'task_id': task['id'], 'owner': worker_id, 'owner_version': version,
                    'user_id': task['user_id'], **attempt}

    def heartbeat(self, claim):
        with self.database.transaction(workspace=claim['workspace']) as db:
            task = assert_claim(db, claim, terminal=True)
            if task['state'] != 'running':
                return task['state']
            deadline = db.execute('SELECT deadline FROM run WHERE id=?', (claim['run_id'],)).fetchone()[0]
            if deadline <= now(db):
                raise Rejected('deadline')
            db.execute('UPDATE task SET lease_until=? WHERE id=?', (min(now(db) + self.lease_seconds, deadline), task['id']))
            return 'running'

    def fail_claim(self, claim, reason):
        if reason not in {'child_exit', 'worker_timeout', 'worker_shutdown'}:
            raise ValueError('invalid_failure_reason')
        with self.database.transaction(workspace=claim['workspace']) as db:
            task = assert_claim(db, claim, terminal=True)
            close_task(db, task, 'failed', reason)
