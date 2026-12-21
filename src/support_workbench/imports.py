"""Durable document imports. Pure parsing retries never replay Agent dispatches."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from .guard import Rejected
from .knowledge import AccessDenied, EvidenceUnavailable, Principal
from .postgres import PostgresKnowledgeStore
from . import parsing

COORDINATOR = (194401, 2)
MAX_ATTEMPTS = 3
LEASE_SECONDS = 45


def now(db):
    return float(db.execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())').fetchone()[0])


def parser_config():
    return json.dumps({'parser': 'utf8-literal-v1', 'image': parsing.IMAGE,
                       'parser_sha256': hashlib.sha256(parsing.PARSER.read_bytes()).hexdigest()}, sort_keys=True)


def fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Imports:
    def __init__(self, database, objects):
        self.database, self.objects = database, objects
        self.knowledge = PostgresKnowledgeStore(database)
        objects.bind(json.dumps([database._config['host'], database._config['dbname'], database.schema]))

    @contextmanager
    def transaction(self):
        with self.database.transaction() as db:
            # Always coordinator -> workspace; never hold either during parsing.
            db.execute('SELECT pg_advisory_xact_lock(?,?)', COORDINATOR)
            yield db

    def submit(self, principal, *, content, filename, source_key, version, title, idempotency_key):
        if (not isinstance(content, bytes) or not 1 <= len(content) <= 256000
                or not isinstance(filename, str) or not 1 <= len(filename) <= 200
                or any(c in filename for c in '/\\\x00') or any(ord(c) < 32 for c in filename)
                or Path(filename).suffix.lower() not in {'.txt', '.md'}):
            raise ValueError('invalid_import')
        for value, limit in [(filename, 200), (source_key, 200), (version, 64), (title, 300), (idempotency_key, 128)]:
            if (not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or len(value) > limit
                    or any(ord(c) < 32 for c in value)):
                raise ValueError('invalid_import')
            # Reject strings PostgreSQL cannot encode before writing any object.
            value.encode('utf-8')
        digest = hashlib.sha256(content).hexdigest()
        config = parser_config()
        with self.transaction() as db:
            workspace = self.knowledge._member(db, principal, write=True)['workspace']
            signature = fingerprint(workspace, source_key, version, title, digest, config)
            key_hash = fingerprint(idempotency_key)
            previous = db.execute('SELECT * FROM import_submission WHERE workspace=? AND key_hash=?',
                                  (workspace, key_hash)).fetchone()
            if previous:
                if previous['fingerprint'] != signature:
                    raise Rejected('idempotency_conflict')
                return self._view(db, self._job(db, principal, previous['job_id']))
            if db.execute('SELECT COUNT(*) FROM import_submission WHERE workspace=?', (workspace,)).fetchone()[0] >= 1000:
                raise Rejected('import_history_limit')
            document = db.execute('SELECT * FROM import_document WHERE workspace=? AND source_key=? AND version=?',
                                  (workspace, source_key, version)).fetchone()
            existing = db.execute('SELECT * FROM import_job WHERE id=?', (document['desired_job'],)).fetchone() if document else None
            reusable = existing and (existing['state'] in {'queued', 'running'} or (
                existing['state'] == 'succeeded' and self._view(db, existing)['current']))
            if reusable and existing['fingerprint'] == signature:
                job_id = existing['id']
            else:
                if db.execute("SELECT COUNT(*) FROM import_job WHERE state IN ('queued','running')").fetchone()[0] >= 20:
                    raise Rejected('import_queue_full')
                # A conservative per-workspace retained-content quota counts
                # each job, even if physical bytes are deduplicated.
                retained = db.execute('SELECT COALESCE(SUM(size),0) FROM import_job WHERE workspace=? AND released=0', (workspace,)).fetchone()[0]
                if retained + len(content) > 10 * 1024 * 1024:
                    raise Rejected('import_storage_quota')
                object_key = self.objects.put(workspace, content)
                if existing and existing['state'] in {'queued', 'running'}:
                    self._close(db, existing, 'cancelled', 'superseded')
                generation = document['generation'] + 1 if document else 1
                job_id = str(uuid4())
                db.execute('''INSERT INTO import_job(id,workspace,user_id,source_key,version,title,filename,
                    generation,fingerprint,object_key,raw_sha256,size,parser_config,state,not_before,created)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'queued',?,?)''',
                    (job_id, workspace, principal.user_id, source_key, version, title, filename, generation,
                     signature, object_key, digest, len(content), config, now(db), now(db)))
                db.execute('''INSERT INTO import_document(workspace,source_key,version,generation,desired_job)
                    VALUES(?,?,?,?,?) ON CONFLICT(workspace,source_key,version) DO UPDATE
                    SET generation=excluded.generation,desired_job=excluded.desired_job''',
                    (workspace, source_key, version, generation, job_id))
            db.execute('INSERT INTO import_submission VALUES(?,?,?,?)', (workspace, key_hash, signature, job_id))
            return self._view(db, self._job(db, principal, job_id))

    def _job(self, db, principal, job_id, *, write=False):
        workspace = self.knowledge._member(db, principal, write=write)['workspace']
        row = db.execute('SELECT * FROM import_job WHERE id=? AND workspace=?', (job_id, workspace)).fetchone()
        if row is None:
            raise EvidenceUnavailable('import_unavailable')
        return row

    def _view(self, db, row):
        document = db.execute('SELECT * FROM import_document WHERE workspace=? AND source_key=? AND version=?',
                              (row['workspace'], row['source_key'], row['version'])).fetchone()
        result = {k: row[k] for k in ['id', 'source_key', 'version', 'title', 'generation', 'state', 'reason',
                                      'attempts', 'created', 'evidence_id', 'raw_sha256', 'size']}
        result['current'] = bool(document['current_job'] == row['id'] and db.execute(
            'SELECT 1 FROM visible WHERE workspace=? AND evidence_id=?',
            (row['workspace'], row['evidence_id'])).fetchone())
        result['document_generation'] = document['generation']
        result['raw_retained'] = row['released'] == 0
        result['attempt_history'] = [dict(r) for r in db.execute('''SELECT owner_version,state,reason,started,finished
            FROM import_attempt WHERE job_id=? ORDER BY owner_version''', (row['id'],)).fetchall()]
        return result

    def get(self, principal, job_id):
        with self.database.transaction() as db:
            return self._view(db, self._job(db, principal, job_id))

    def list(self, principal, *, before=None, source_job=None):
        """Latest 50 imports, with an authorized keyset cursor and source history."""
        with self.database.transaction() as db:
            workspace = self.knowledge._member(db, principal)['workspace']
            clauses, args = ['workspace=?'], [workspace]
            if source_job:
                source = self._job(db, principal, source_job)
                clauses.append('source_key=?'); args.append(source['source_key'])
            if before:
                cursor = self._job(db, principal, before)
                clauses.append('(created<? OR (created=? AND id<?))')
                args.extend([cursor['created'], cursor['created'], cursor['id']])
            rows = db.execute('SELECT * FROM import_job WHERE ' + ' AND '.join(clauses) +
                              ' ORDER BY created DESC,id DESC LIMIT 51', tuple(args)).fetchall()
            return {'items': [self._view(db, row) for row in rows[:50]],
                    'next_before': rows[49]['id'] if len(rows) > 50 else None}

    @staticmethod
    def _close(db, row, state, reason):
        db.execute('UPDATE import_job SET state=?,reason=?,lease_until=NULL WHERE id=?', (state, reason, row['id']))
        db.execute('''UPDATE import_attempt SET state=?,reason=?,finished=?
            WHERE job_id=? AND owner_version=? AND finished IS NULL''',
            (state, reason, now(db), row['id'], row['owner_version']))

    def _recover(self, db):
        rows = db.execute("SELECT * FROM import_job WHERE state='running' AND lease_until<=?", (now(db),)).fetchall()
        for row in rows:
            state = 'queued' if row['attempts'] < MAX_ATTEMPTS else 'failed'
            self._close(db, row, state, 'lease_expired')
            db.execute('UPDATE import_job SET not_before=? WHERE id=?', (now(db) + 2 ** row['attempts'], row['id']))

    def claim(self, owner):
        if not isinstance(owner, str) or not 1 <= len(owner) <= 128:
            raise ValueError('invalid_worker')
        with self.transaction() as db:
            self._recover(db)
            if db.execute("SELECT 1 FROM import_job WHERE state='running'").fetchone():
                return None  # one global parser slot for this initial local backend
            # Drop invalid candidates in the same short transaction before claiming.
            for row in db.execute("SELECT * FROM import_job WHERE state='queued' AND not_before<=? ORDER BY created,id", (now(db),)).fetchall():
                member = db.execute("SELECT 1 FROM members WHERE user_id=? AND workspace=? AND active=1 AND role='editor'",
                                    (row['user_id'], row['workspace'])).fetchone()
                if not member:
                    self._close(db, row, 'failed', 'permission_revoked')
                    continue
                db.lock_workspace(row['workspace'])
                number = row['owner_version'] + 1
                db.execute('''UPDATE import_job SET state='running',reason='',owner=?,owner_version=?,
                    attempts=attempts+1,lease_until=? WHERE id=?''', (owner, number, now(db) + LEASE_SECONDS, row['id']))
                db.execute("INSERT INTO import_attempt(job_id,owner_version,state,started) VALUES(?,?,'running',?)",
                           (row['id'], number, now(db)))
                return dict(db.execute('SELECT * FROM import_job WHERE id=?', (row['id'],)).fetchone())
        return None

    def _assert_claim(self, db, claim):
        self.knowledge._member(db, Principal(claim['user_id']), write=True, expected_workspace=claim['workspace'])
        row = db.execute('SELECT * FROM import_job WHERE id=?', (claim['id'],)).fetchone()
        if (row is None or row['state'] != 'running' or row['owner'] != claim['owner']
                or row['owner_version'] != claim['owner_version'] or row['lease_until'] <= now(db)):
            raise Rejected('stale_import_owner')
        document = db.execute('SELECT * FROM import_document WHERE workspace=? AND source_key=? AND version=?',
                              (row['workspace'], row['source_key'], row['version'])).fetchone()
        if document['generation'] != row['generation'] or document['desired_job'] != row['id']:
            raise Rejected('stale_import_generation')
        return row

    def load(self, claim):
        with self.transaction() as db:
            row = self._assert_claim(db, claim)
            if row['parser_config'] != parser_config():
                raise Rejected('parser_version_changed')
            return self.objects.read(row['object_key'])

    def finish(self, claim, parsed):
        with self.transaction() as db:
            row = self._assert_claim(db, claim)
            actual = {k: parsed[k] for k in ('parser', 'image', 'parser_sha256')}
            if json.dumps(actual, sort_keys=True) != row['parser_config'] or parsed['raw_sha256'] != row['raw_sha256']:
                raise Rejected('parser_version_or_digest_mismatch')
            evidence_id = self.knowledge._ingest(db, Principal(row['user_id']), expected_workspace=row['workspace'],
                source_key=row['source_key'], version=row['version'], title=row['title'], body=parsed['body'],
                provenance={k: v for k, v in parsed.items() if k != 'body'})
            db.execute('UPDATE import_job SET evidence_id=? WHERE id=?', (evidence_id, row['id']))
            self._close(db, row, 'succeeded', '')
            db.execute('UPDATE import_document SET current_job=? WHERE workspace=? AND source_key=? AND version=?',
                       (row['id'], row['workspace'], row['source_key'], row['version']))
            return evidence_id

    def fail(self, claim, reason, *, retry=False):
        allowed = {'parser_busy', 'parser_infrastructure_unavailable', 'parser_timeout', 'parser_output_limit',
                   'parser_resource_or_execution_failure', 'invalid_text', 'invalid_parser_result',
                   'object_store_unavailable', 'object_integrity_failure', 'parser_version_changed',
                   'parser_version_or_digest_mismatch', 'permission_revoked', 'execution_failed'}
        reason = reason if reason in allowed else 'execution_failed'
        with self.transaction() as db:
            row = db.execute('SELECT * FROM import_job WHERE id=?', (claim['id'],)).fetchone()
            if (row is None or row['state'] != 'running' or row['owner'] != claim['owner']
                    or row['owner_version'] != claim['owner_version'] or row['lease_until'] <= now(db)):
                return False
            db.lock_workspace(row['workspace'])
            state = 'queued' if retry and row['attempts'] < MAX_ATTEMPTS else 'failed'
            self._close(db, row, state, reason)
            db.execute('UPDATE import_job SET not_before=? WHERE id=?', (now(db) + 2 ** row['attempts'], row['id']))
            return True

    def cancel(self, principal, job_id):
        with self.transaction() as db:
            row = self._job(db, principal, job_id, write=True)
            if row['state'] in {'queued', 'running'}:
                self._close(db, row, 'cancelled', 'user_cancelled')
            return self._view(db, self._job(db, principal, job_id))

    def withdraw(self, principal, job_id, expected_generation):
        with self.transaction() as db:
            row = self._job(db, principal, job_id, write=True)
            doc = db.execute('SELECT * FROM import_document WHERE workspace=? AND source_key=? AND version=?',
                             (row['workspace'], row['source_key'], row['version'])).fetchone()
            if type(expected_generation) is not int or doc['generation'] != expected_generation:
                raise Rejected('import_generation_conflict')
            for job in db.execute("SELECT * FROM import_job WHERE workspace=? AND source_key=? AND version=? AND state IN ('queued','running')",
                                  (row['workspace'], row['source_key'], row['version'])).fetchall():
                self._close(db, job, 'cancelled', 'withdrawn')
            scope = (row['workspace'], row['source_key'], row['version'])
            db.execute('DELETE FROM visible WHERE workspace=? AND source_key=? AND version=?', scope)
            db.execute('UPDATE import_document SET generation=generation+1,desired_job=NULL,current_job=NULL WHERE workspace=? AND source_key=? AND version=?', scope)
            db.execute('UPDATE import_job SET released=1 WHERE workspace=? AND source_key=? AND version=?', scope)
            return {'state': 'withdrawn', 'generation': expected_generation + 1}

    def download(self, principal, job_id):
        with self.database.transaction() as db:
            row = self._job(db, principal, job_id)
            doc = db.execute('SELECT current_job FROM import_document WHERE workspace=? AND source_key=? AND version=?',
                             (row['workspace'], row['source_key'], row['version'])).fetchone()
            if row['released'] or row['state'] != 'succeeded' or doc['current_job'] != row['id']:
                raise EvidenceUnavailable('original_unavailable')
            self.knowledge._read(db, row['workspace'], row['version'], row['evidence_id'])
            # Auth and full bounded read share the same transaction. Withdrawal
            # waits for this read, then all subsequent downloads are rejected.
            return self.objects.read(row['object_key'])

    def collect(self):
        """Trusted maintenance only. Never a model tool or public API."""
        removed = 0
        with self.transaction() as db:
            for key in self.objects.keys():
                if not db.execute('SELECT 1 FROM import_job WHERE object_key=? AND released=0 LIMIT 1', (key,)).fetchone():
                    self.objects.delete(key)
                    removed += 1
            self.objects.clear_pending()
        return {'removed_objects': removed}


def run_once(imports, owner, *, parse=None):
    claim = imports.claim(owner)
    if claim is None:
        return {'state': 'idle'}
    try:
        raw = imports.load(claim)
        parsed = (parse or parsing.parse_document)(raw, filename=claim['filename'])
        imports.finish(claim, parsed)
        return {'id': claim['id'], 'state': 'succeeded'}
    except SystemExit:
        # Operator shutdown abandons pure parsing, never an Agent dispatch.
        try: imports.fail(claim, 'parser_infrastructure_unavailable', retry=True)
        except Rejected: pass  # already committed or ownership changed
        raise
    except AccessDenied:
        imports.fail(claim, 'permission_revoked')
    except (parsing.ParseRejected, Rejected) as error:
        imports.fail(claim, str(error), retry=str(error) in {'parser_busy', 'parser_infrastructure_unavailable', 'object_store_unavailable'})
    except (ValueError, KeyError, TypeError):
        imports.fail(claim, 'execution_failed')
    return {'id': claim['id'], 'state': 'inspect_durable_status'}
