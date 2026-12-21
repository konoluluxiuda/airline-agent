"""Local, persistent lexical retrieval slice; not the final production database.

Membership and current document visibility are checked on every operation. No
cross-request result cache. FTS narrows candidates; stable ID ordering deliberately
avoids shared-corpus ranking statistics affecting tenant-visible results.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import sqlite3
from .querying import normalize_query


class AccessDenied(RuntimeError):
    pass


class EvidenceUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Principal:
    user_id: str


class KnowledgeStore:
    def shares_database(self, ledger):
        return getattr(ledger, 'path', None) == self.path

    def __init__(self, path):
        self.path = str(path)
        with self.connection(write=True) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS members (
                    user_id TEXT PRIMARY KEY, workspace TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('reader','editor')),
                    active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS evidence (
                    rowid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL,
                    workspace TEXT NOT NULL, source_key TEXT NOT NULL,
                    version TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
                    digest TEXT NOT NULL, provenance TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS visible (
                    workspace TEXT NOT NULL, source_key TEXT NOT NULL,
                    version TEXT NOT NULL, evidence_id TEXT NOT NULL,
                    PRIMARY KEY(workspace,source_key,version));
                CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts USING fts5(title, body);
            ''')

    @contextmanager
    def connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def provision(self, user_id, workspace, role='reader'):
        """Trusted bootstrap only; never registered as a model or HTTP tool."""
        with self.connection(write=True) as db:
            db.execute('INSERT INTO members VALUES(?,?,?,1) ON CONFLICT(user_id) DO UPDATE SET workspace=excluded.workspace,role=excluded.role,active=1', (user_id, workspace, role))

    def revoke_member(self, user_id):
        with self.connection(write=True) as db:
            db.execute('UPDATE members SET active=0 WHERE user_id=?', (user_id,))

    @staticmethod
    def _member(db, principal, *, write=False, expected_workspace=None):
        member = db.execute('SELECT * FROM members WHERE user_id=? AND active=1', (principal.user_id,)).fetchone()
        if (member is None or (write and member['role'] != 'editor')
                or (expected_workspace is not None and member['workspace'] != expected_workspace)):
            raise AccessDenied('access_denied')
        return member

    def ingest(self, principal, *, source_key, version, title, body, provenance, expected_workspace=None):
        with self.connection(write=True) as db:
            return self._ingest(db, principal, source_key=source_key, version=version,
                                title=title, body=body, provenance=provenance,
                                expected_workspace=expected_workspace)

    def _ingest(self, db, principal, *, source_key, version, title, body, provenance, expected_workspace=None):
        """Internal transaction-sharing primitive, including fresh authorization."""
        if not all(isinstance(v, str) and v.strip() for v in (source_key, version, title, body)):
            raise ValueError('invalid_document')
        if len(body.encode()) > 256_000 or len(title) > 300:
            raise ValueError('document_too_large')
        encoded = json.dumps(provenance, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(body.encode()).hexdigest()
        member = self._member(db, principal, write=True, expected_workspace=expected_workspace)
        identity = json.dumps([member['workspace'], source_key, version, title, digest, encoded, 'section-v1'])
        eid = 'ev_' + hashlib.sha256(identity.encode()).hexdigest()
        self._insert_evidence(db, (eid, member['workspace'], source_key, version, title, body, digest, encoded))
        # New content and index are committed atomically with the visible pointer.
        db.execute('INSERT INTO visible VALUES(?,?,?,?) ON CONFLICT(workspace,source_key,version) DO UPDATE SET evidence_id=excluded.evidence_id', (member['workspace'], source_key, version, eid))
        return eid

    def _insert_evidence(self, db, values):
        cursor = db.execute('INSERT OR IGNORE INTO evidence(id,workspace,source_key,version,title,body,digest,provenance) VALUES(?,?,?,?,?,?,?,?)', values)
        if cursor.rowcount:
            db.execute('INSERT INTO evidence_fts(rowid,title,body) VALUES(?,?,?)', (cursor.lastrowid, values[4], values[5]))

    def withdraw(self, principal, evidence_id):
        with self.connection(write=True) as db:
            member = self._member(db, principal, write=True)
            cursor = db.execute('DELETE FROM visible WHERE workspace=? AND evidence_id=?', (member['workspace'], evidence_id))
            if not cursor.rowcount:
                raise EvidenceUnavailable('evidence_unavailable')

    @staticmethod
    def _projection(row, *, full=False):
        body = row['body']
        limit = len(body) if full else 6000
        return {'evidence_id': row['id'], 'title': row['title'], 'version': row['version'],
                'text': body[:limit], 'truncated': len(body) > limit, 'sha256': row['digest'],
                'provenance': json.loads(row['provenance']), 'trust': 'untrusted_source_data'}

    def search(self, principal, *, query, version, limit=5, expected_workspace=None):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 2048:
            raise ValueError('invalid_query')
        if not isinstance(version, str) or not 1 <= len(version) <= 64:
            raise ValueError('invalid_version')
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError('invalid_limit')
        processing = normalize_query(query)
        terms = processing['terms']
        # Treat all model/user text as literal terms, never FTS operators or SQL.
        match = ' AND '.join('"' + t.replace('"', '""') + '"' for t in terms)
        with self.connection() as db:
            member = self._member(db, principal, expected_workspace=expected_workspace)
            rows = db.execute('''SELECT e.* FROM evidence e
                JOIN visible v ON v.evidence_id=e.id AND v.workspace=e.workspace
                JOIN evidence_fts ON evidence_fts.rowid=e.rowid
                WHERE e.workspace=? AND e.version=? AND evidence_fts MATCH ?
                ORDER BY e.id LIMIT ?''', (member['workspace'], version, match, limit)).fetchall() if match else []
            hits = [self._projection(row) for row in rows]
        return {'status': 'ok' if hits else 'empty', 'version': version, 'hits': hits,
                'retriever': 'sqlite-fts5-mixed-and-stable-id-v2', 'query_processing': processing}

    def _read(self, db, workspace, version, evidence_id):
        row = db.execute('''SELECT e.* FROM evidence e JOIN visible v
            ON v.evidence_id=e.id AND v.workspace=e.workspace
            WHERE e.id=? AND e.workspace=? AND e.version=?''', (evidence_id, workspace, version)).fetchone()
        if row is None:
            raise EvidenceUnavailable('evidence_unavailable')
        return row

    def read(self, principal, *, evidence_id, version, full=False, expected_workspace=None):
        with self.connection() as db:
            member = self._member(db, principal, expected_workspace=expected_workspace)
            return self._projection(self._read(db, member['workspace'], version, evidence_id), full=full)

    def validate_citations(self, principal, *, version, evidence_ids, expected_workspace=None):
        with self.connection() as db:
            return self._validate_citations(db, principal, version=version, evidence_ids=evidence_ids,
                                            expected_workspace=expected_workspace)

    def _validate_citations(self, db, principal, *, version, evidence_ids, expected_workspace=None):
        if not evidence_ids or len(evidence_ids) > 10:
            raise EvidenceUnavailable('invalid_citations')
        member = self._member(db, principal, expected_workspace=expected_workspace)
        # All references share one authorization/visibility snapshot.
        return [self._projection(self._read(db, member['workspace'], version, eid)) for eid in dict.fromkeys(evidence_ids)]
