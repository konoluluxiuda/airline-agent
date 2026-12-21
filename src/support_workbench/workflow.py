"""Shared business rules. This constructor uses a single SQLite database.

PostgresWorkflow supplies the same interface with independent PostgreSQL storage.

No provider selection, task queue, automatic retries, or external ticket writes.
Roles are provisioned by the host and are separate from corpus editor privileges.
"""
import hashlib
import json
import time
from uuid import uuid4

from .guard import Ledger, Rejected
from .knowledge import AccessDenied, EvidenceUnavailable, KnowledgeStore
from .knowledge_tools import KnowledgeAccess


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def bounded(value, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise Rejected('invalid_text')
    return value


class Workflow:
    def __init__(self, path):
        self.knowledge = KnowledgeStore(path)
        self.ledger = Ledger(path)
        with self.ledger.transaction() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS workflow_role (
                    user_id TEXT NOT NULL, workspace TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('support','reviewer')),
                    PRIMARY KEY(user_id,workspace));
                CREATE TABLE IF NOT EXISTS support_request (
                    id TEXT PRIMARY KEY, version TEXT NOT NULL, state TEXT NOT NULL,
                    current_run TEXT, current_draft INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS support_message (
                    seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL,
                    revision INTEGER NOT NULL, author TEXT NOT NULL,
                    kind TEXT NOT NULL, text TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS run_context (
                    run_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    version TEXT NOT NULL, context TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS draft (
                    request_id TEXT NOT NULL, number INTEGER NOT NULL,
                    revision INTEGER NOT NULL, run_id TEXT NOT NULL,
                    author TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
                    PRIMARY KEY(request_id,number));
                CREATE TABLE IF NOT EXISTS ticket (
                    id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                    draft_number INTEGER NOT NULL, digest TEXT NOT NULL,
                    body TEXT NOT NULL, reviewer TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS confirmation (
                    workspace TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                    payload TEXT NOT NULL, ticket_id TEXT NOT NULL,
                    PRIMARY KEY(workspace,idempotency_key));
                CREATE TABLE IF NOT EXISTS workflow_event (
                    seq INTEGER PRIMARY KEY, request_id TEXT NOT NULL,
                    revision INTEGER NOT NULL, run_id TEXT, kind TEXT NOT NULL,
                    actor TEXT NOT NULL, created REAL NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runtime_audit (
                    run_id TEXT PRIMARY KEY, native_run_id TEXT NOT NULL,
                    idle INTEGER NOT NULL, snapshot TEXT NOT NULL);
            ''')

    def provision_role(self, principal, role):
        """Trusted bootstrap only. Never exposed to the model or HTTP clients."""
        if role not in {'support', 'reviewer'}:
            raise ValueError('invalid_role')
        with self.ledger.transaction() as db:
            member = self.knowledge._member(db, principal)
            db.execute('INSERT INTO workflow_role VALUES(?,?,?) ON CONFLICT(user_id,workspace) DO UPDATE SET role=excluded.role',
                       (principal.user_id, member['workspace'], role))

    def _member(self, db, principal, *, reviewer=False):
        member = self.knowledge._member(db, principal)
        role = db.execute('SELECT role FROM workflow_role WHERE user_id=? AND workspace=?',
                          (principal.user_id, member['workspace'])).fetchone()
        if role is None or (reviewer and role['role'] != 'reviewer'):
            raise AccessDenied('access_denied')
        return member

    def profile(self, principal):
        with self.ledger.transaction() as db:
            member = self._member(db, principal)
            role = db.execute('SELECT role FROM workflow_role WHERE user_id=? AND workspace=?',
                              (principal.user_id, member['workspace'])).fetchone()[0]
            return {'user_id': principal.user_id, 'workspace': member['workspace'], 'role': role}

    def list_requests(self, principal):
        """Small local inbox, latest 50 only. No model work on list/refresh."""
        with self.ledger.transaction() as db:
            member = self._member(db, principal)
            rows = db.execute('''SELECT q.id,q.revision,s.state,s.current_run,
                s.version,q.models,q.tools,
                (SELECT text FROM support_message m WHERE m.request_id=q.id
                 AND m.kind='user' ORDER BY m.seq LIMIT 1) AS title,
                (SELECT MAX(created) FROM workflow_event e WHERE e.request_id=q.id) AS updated
                FROM request q JOIN support_request s ON s.id=q.id
                WHERE q.workspace=? ORDER BY updated DESC,q.id LIMIT 50''', (member['workspace'],)).fetchall()
            result = []
            for row in rows:
                self._expire(db, row)
                state = db.execute('SELECT state FROM support_request WHERE id=?', (row['id'],)).fetchone()[0]
                result.append({**dict(row), 'state': state, 'title': row['title'][:160]})
            return result

    def evidence(self, principal, request_id, evidence_id):
        with self.ledger.transaction() as db:
            row = self._request(db, principal, request_id)
            evidence = self.knowledge._read(db, row['workspace'], row['version'], evidence_id)
            return self.knowledge._projection(evidence, full=True)

    def _request(self, db, principal, request_id, revision=None, *, reviewer=False):
        member = self._member(db, principal, reviewer=reviewer)
        row = db.execute('''SELECT q.*,s.version,s.state,s.current_run,s.current_draft
            FROM request q JOIN support_request s ON s.id=q.id
            WHERE q.id=? AND q.workspace=?''', (request_id, member['workspace'])).fetchone()
        if row is None:
            raise AccessDenied('access_denied')
        if revision is not None and row['revision'] != revision:
            raise Rejected('stale_revision')
        return row

    @staticmethod
    def _event(db, row, kind, actor, detail=None, run_id=None):
        db.execute('INSERT INTO workflow_event(request_id,revision,run_id,kind,actor,created,detail) VALUES(?,?,?,?,?,?,?)',
                   (row['id'], row['revision'], run_id, kind, actor, time.time(), encoded(detail or {})))

    def create(self, principal, text, version):
        with self.ledger.transaction() as db:
            request_id = self._create(db, principal, text, version)
        return self.get(principal, request_id)

    def _create(self, db, principal, text, version):
        bounded(text, 12000); bounded(version, 64)
        request_id = str(uuid4())
        member = self._member(db, principal)
        db.execute('INSERT INTO request(id,workspace,revision) VALUES(?,?,1)', (request_id, member['workspace']))
        db.execute("INSERT INTO support_request(id,version,state) VALUES(?,?,'open')", (request_id, version))
        db.execute("INSERT INTO support_message(request_id,revision,author,kind,text) VALUES(?,1,?,'user',?)", (request_id, principal.user_id, text))
        self._event(db, {'id': request_id, 'revision': 1}, 'created', principal.user_id)
        return request_id

    def _revision_changed(self, db, request_id):
        pass

    def _run_finished(self, db, run_id):
        pass

    def supplement(self, principal, request_id, revision, text, version=None):
        bounded(text, 12000)
        if version is not None:
            bounded(version, 64)
        with self.ledger.transaction() as db:
            row = self._request(db, principal, request_id, revision)
            if row['state'] == 'confirmed':
                raise Rejected('already_confirmed')
            size = db.execute('SELECT COALESCE(SUM(length(text)),0) FROM support_message WHERE request_id=?', (request_id,)).fetchone()[0]
            if size + len(text) > 24000:
                raise Rejected('context_limit')
            db.execute("UPDATE run SET state='cancelled' WHERE request_id=? AND state='running'", (request_id,))
            db.execute('UPDATE request SET revision=revision+1 WHERE id=?', (request_id,))
            db.execute("UPDATE support_request SET state='open',version=?,current_run=NULL WHERE id=?", (version or row['version'], request_id))
            db.execute("INSERT INTO support_message(request_id,revision,author,kind,text) VALUES(?,?,?,'user',?)", (request_id, revision + 1, principal.user_id, text))
            self._event(db, {'id': request_id, 'revision': revision + 1}, 'supplemented', principal.user_id,
                        {'previous_run': row['current_run']})
            self._revision_changed(db, request_id)
        return self.get(principal, request_id)

    def _expire(self, db, row):
        if row['state'] != 'running':
            return
        run = db.execute('SELECT * FROM run WHERE id=?', (row['current_run'],)).fetchone()
        if run['deadline'] <= time.time():
            db.execute("UPDATE run SET state='failed' WHERE id=? AND state='running'", (run['id'],))
            db.execute("UPDATE support_request SET state='failed' WHERE id=?", (row['id'],))
            self._event(db, row, 'deadline_expired', 'host', {'retry': 'explicit_only'}, run['id'])
            self._run_finished(db, run['id'])

    def start(self, principal, request_id, revision):
        """Explicit new attempt. No replay of an uncertain previous dispatch."""
        with self.ledger.transaction() as db:
            return self._start(db, principal, request_id, revision)

    def _start(self, db, principal, request_id, revision, *, allowed_states=('open', 'failed', 'cancelled', 'limit')):
        row = self._request(db, principal, request_id, revision)
        self._expire(db, row)
        row = self._request(db, principal, request_id, revision)
        if row['state'] not in allowed_states:
            raise Rejected('request_not_ready')
        if row['models'] >= 12 or row['tools'] >= 18:
            raise Rejected('request_budget')
        messages = [dict(m) for m in db.execute('SELECT revision,kind,text FROM support_message WHERE request_id=? ORDER BY seq', (request_id,))]
        context = {'request_id': request_id, 'revision': revision, 'version': row['version'], 'messages': messages}
        run_id = str(uuid4())
        db.execute("INSERT INTO run(id,request_id,revision,state,deadline) VALUES(?,?,?,'running',?)", (run_id, request_id, revision, time.time() + 60))
        db.execute('INSERT INTO run_context VALUES(?,?,?,?)', (run_id, principal.user_id, row['version'], encoded(context)))
        db.execute("UPDATE support_request SET state='running',current_run=? WHERE id=?", (run_id, request_id))
        self._event(db, row, 'run_started', principal.user_id, run_id=run_id)
        return {'run_id': run_id, 'workspace': row['workspace'], 'context': context}

    def authorize_run(self, principal, run_id):
        with self.ledger.transaction() as db:
            member = self._member(db, principal)
            run = self.ledger._active(db, run_id, member['workspace'])
            ctx = db.execute('SELECT * FROM run_context WHERE run_id=?', (run_id,)).fetchone()
            if ctx is None or ctx['user_id'] != principal.user_id:
                raise AccessDenied('access_denied')
            return dict(run), dict(ctx)

    def access(self, principal, run_id):
        run, ctx = self.authorize_run(principal, run_id)
        return KnowledgeAccess(self.knowledge, principal, ctx['version'], self.ledger, run_id, run['workspace'])

    def _citations(self, db, row, run_id, body):
        if (not isinstance(body, dict) or set(body) != {'text', 'citations'}
                or not isinstance(body['citations'], list)
                or not 1 <= len(body['citations']) <= 10
                or not all(isinstance(e, str) for e in body['citations'])):
            raise Rejected('invalid_draft')
        bounded(body['text'], 20000)
        observed = set()
        for receipt in db.execute("SELECT result FROM dispatch WHERE run_id=? AND kind='tools' AND status='completed'", (run_id,)):
            result = json.loads(receipt['result'])
            observed.update(h['evidence_id'] for h in result.get('hits', []))
            if 'evidence' in result:
                observed.add(result['evidence']['evidence_id'])
        if not set(body['citations']).issubset(observed):
            raise EvidenceUnavailable('unobserved_citation')
        for eid in body['citations']:
            self.knowledge._read(db, row['workspace'], row['version'], eid)

    def _draft(self, db, row, run_id, body, author):
        self._citations(db, row, run_id, body)
        number = row['current_draft'] + 1
        digest = hashlib.sha256(encoded({'revision': row['revision'], 'number': number, 'body': body}).encode()).hexdigest()
        db.execute('INSERT INTO draft VALUES(?,?,?,?,?,?,?)', (row['id'], number, row['revision'], run_id, author, encoded(body), digest))
        db.execute("UPDATE support_request SET state='draft',current_draft=? WHERE id=?", (number, row['id']))
        self._event(db, row, 'draft_saved', author, {'number': number, 'digest': digest}, run_id)

    def publish(self, principal, run_id, action):
        """Model actions can prepare a draft or finish; never approve or create tickets."""
        if not isinstance(action, dict):
            raise Rejected('invalid_action')
        kind = action.get('action')
        fields = {'clarify': {'action', 'question'}, 'draft': {'action', 'text', 'citations'},
                  'insufficient_evidence': {'action', 'reason'}}
        if kind not in fields or set(action) != fields[kind]:
            raise Rejected('invalid_action')
        with self.ledger.transaction() as db:
            member = self._member(db, principal)
            run = self.ledger._active(db, run_id, member['workspace'])
            ctx = db.execute('SELECT user_id FROM run_context WHERE run_id=?', (run_id,)).fetchone()
            if ctx['user_id'] != principal.user_id:
                raise AccessDenied('access_denied')
            row = self._request(db, principal, run['request_id'], run['revision'])
            if row['current_run'] != run_id:
                raise Rejected('stale_attempt')
            if kind == 'draft':
                self._draft(db, row, run_id, {k: action[k] for k in ('text', 'citations')}, 'model')
            else:
                text = bounded(action['question' if kind == 'clarify' else 'reason'], 2000)
                state = 'needs_info' if kind == 'clarify' else 'insufficient_evidence'
                db.execute('UPDATE support_request SET state=? WHERE id=?', (state, row['id']))
                db.execute('INSERT INTO support_message(request_id,revision,author,kind,text) VALUES(?,?,?,?,?)', (row['id'], row['revision'], 'model', kind, text))
                self._event(db, row, state, 'model', run_id=run_id)
            db.execute('UPDATE run SET state=? WHERE id=?', ('needs_info' if kind == 'clarify' else 'completed', run_id))
            self._run_finished(db, run_id)
        return self.get(principal, run['request_id'])

    def terminate(self, principal, run_id, state, reason):
        """Can close an expired attempt; cannot overwrite a newer attempt/revision."""
        if state not in {'failed', 'cancelled', 'limit'}:
            raise Rejected('invalid_state')
        with self.ledger.transaction() as db:
            member = self._member(db, principal)
            run = db.execute('SELECT r.* FROM run r JOIN request q ON q.id=r.request_id WHERE r.id=? AND q.workspace=?', (run_id, member['workspace'])).fetchone()
            if run is None:
                raise AccessDenied('access_denied')
            row = self._request(db, principal, run['request_id'])
            if run['state'] != 'running':
                return
            db.execute('UPDATE run SET state=? WHERE id=?', (state, run_id))
            if row['current_run'] == run_id and row['revision'] == run['revision']:
                db.execute('UPDATE support_request SET state=? WHERE id=?', (state, row['id']))
            self._event(db, {**dict(row), 'revision': run['revision']}, 'run_' + state, principal.user_id,
                        {'reason': bounded(reason, 100)}, run_id)
            self._run_finished(db, run_id)

    def edit_draft(self, principal, request_id, revision, number, body):
        with self.ledger.transaction() as db:
            row = self._request(db, principal, request_id, revision)
            if row['state'] != 'draft' or row['current_draft'] != number:
                raise Rejected('stale_draft')
            draft = db.execute('SELECT * FROM draft WHERE request_id=? AND number=?', (request_id, number)).fetchone()
            self._draft(db, row, draft['run_id'], body, principal.user_id)
        return self.get(principal, request_id)

    def confirm(self, principal, request_id, revision, number, digest, idempotency_key):
        bounded(idempotency_key, 128); bounded(digest, 64)
        payload = encoded({'request_id': request_id, 'revision': revision, 'number': number, 'digest': digest})
        with self.ledger.transaction() as db:
            row = self._request(db, principal, request_id, revision, reviewer=True)
            prior = db.execute('SELECT * FROM confirmation WHERE workspace=? AND idempotency_key=?', (row['workspace'], idempotency_key)).fetchone()
            if prior is not None and prior['payload'] != payload:
                raise Rejected('idempotency_conflict')
            draft = db.execute('SELECT * FROM draft WHERE request_id=? AND number=?', (request_id, number)).fetchone()
            if (row['state'] not in {'draft', 'confirmed'} or row['current_draft'] != number
                    or draft is None or draft['revision'] != revision or draft['digest'] != digest):
                raise Rejected('stale_draft')
            self._citations(db, row, draft['run_id'], json.loads(draft['body']))
            ticket = db.execute('SELECT * FROM ticket WHERE request_id=?', (request_id,)).fetchone()
            if ticket is None:
                ticket_id = str(uuid4())
                db.execute('INSERT INTO ticket VALUES(?,?,?,?,?,?,?)', (ticket_id, request_id, number, digest, draft['body'], principal.user_id, time.time()))
                db.execute("UPDATE support_request SET state='confirmed' WHERE id=?", (request_id,))
                self._event(db, row, 'ticket_confirmed', principal.user_id, {'ticket_id': ticket_id, 'number': number, 'digest': digest}, draft['run_id'])
            else:
                ticket_id = ticket['id']
            db.execute('INSERT INTO confirmation VALUES(?,?,?,?) ON CONFLICT(workspace,idempotency_key) DO NOTHING', (row['workspace'], idempotency_key, payload, ticket_id))
            return {'ticket_id': ticket_id, 'request_id': request_id, 'draft_number': number, 'digest': digest}

    def get(self, principal, request_id):
        """Refresh recovers persisted facts. It never launches a model or retries work."""
        with self.ledger.transaction() as db:
            row = self._request(db, principal, request_id)
            self._expire(db, row)
            row = self._request(db, principal, request_id)
            result = dict(row)
            result['messages'] = [dict(m) for m in db.execute('SELECT revision,author,kind,text FROM support_message WHERE request_id=? ORDER BY seq', (request_id,))]
            result['runs'] = [dict(r) for r in db.execute('SELECT id,revision,state,models,tools,deadline FROM run WHERE request_id=? ORDER BY rowid', (request_id,))]
            result['events'] = [dict(e) for e in db.execute('SELECT * FROM workflow_event WHERE request_id=? ORDER BY seq', (request_id,))]
            result['draft'] = None
            if row['state'] in {'draft', 'confirmed'}:
                draft = dict(db.execute('SELECT * FROM draft WHERE request_id=? AND number=?', (request_id, row['current_draft'])).fetchone())
                body = json.loads(draft.pop('body'))
                try:
                    self._citations(db, row, draft['run_id'], body)
                    result['draft'] = {**draft, **body, 'available': True}
                except EvidenceUnavailable:
                    result['draft'] = {'number': draft['number'], 'available': False}
            ticket = db.execute('SELECT id,draft_number,digest,reviewer,created FROM ticket WHERE request_id=?', (request_id,)).fetchone()
            result['ticket'] = dict(ticket) if ticket else None
            self._extend_view(db, result)
            return result

    def _extend_view(self, db, result):
        """Backend-specific facts collected under the same authorized transaction."""
        pass
