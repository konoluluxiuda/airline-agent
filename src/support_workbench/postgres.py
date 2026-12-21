"""Independent PostgreSQL storage, sharing the business contract with SQLite.

Short transactions serialize per workspace; model/tool execution holds no lock.
Identity changes take an exclusive database gate, ordinary transactions share it.
This is a conservative migration boundary, not a high-throughput queue or RLS.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re

from .guard import Ledger, Rejected
from .knowledge import KnowledgeStore
from .workflow import Workflow
from .querying import normalize_query

ROOT = Path(__file__).resolve().parents[2]
IDENTITY_GATE = (194401, 1)  # two-int keys don't overlap bigint workspace keys


class Row(dict):
    """Only the name/positional access used by the shared repositories."""
    def __getitem__(self, key):
        return tuple(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


def row_factory(cursor):
    names = [c.name for c in cursor.description] if cursor.description else []
    return lambda values: Row(zip(names, values))


class Connection:
    def __init__(self, raw, schema):
        self.raw, self.schema, self.workspace = raw, schema, None

    def execute(self, query, parameters=()):
        # Internal repository SQL only. No user text is ever interpolated here.
        # This adapts placeholders; DDL and FTS have explicit PostgreSQL versions.
        return self.raw.execute(query.replace('?', '%s'), parameters or None)

    def lock_workspace(self, workspace):
        if self.workspace == workspace:
            return
        if self.workspace is not None:
            raise Rejected('transaction_scope_change')
        key = int.from_bytes(hashlib.sha256(json.dumps([self.schema, workspace]).encode()).digest()[:8],
                             'big', signed=True)
        self.raw.execute('SELECT pg_advisory_xact_lock(%s)', (key,))
        self.workspace = workspace


class PostgresDatabase:
    def __init__(self, config_file):
        path = Path(config_file).resolve()
        if not path.is_relative_to(ROOT / 'runtime') or path.stat().st_mode & 0o077:
            raise ValueError('private_project_config_required')
        config = json.loads(path.read_text())
        if set(config) != {'host', 'port', 'dbname', 'user', 'password', 'schema'}:
            raise ValueError('invalid_postgres_configuration')
        # This first adapter only permits this project's Unix socket, never a
        # remote service or an implicit libpq credential/port from the environment.
        host = Path(config['host']).resolve()
        if not host.is_relative_to(ROOT / 'runtime') or not host.is_dir() or config['port'] != 5432:
            raise ValueError('project_unix_socket_required')
        for key in ('dbname', 'user', 'schema'):
            if not re.fullmatch(r'support_[a-z0-9_]{1,48}', config[key]):
                raise ValueError('invalid_project_identifier')
        if not isinstance(config['password'], str) or len(config['password']) < 24:
            raise ValueError('invalid_project_password')
        self.schema = config.pop('schema')
        self._config = config

    @contextmanager
    def transaction(self, *, workspace=None, identity_write=False):
        import psycopg
        from psycopg import sql
        try:
            # Context closes the connection and rolls back on every exception.
            with psycopg.connect(**self._config, connect_timeout=3, row_factory=row_factory,
                                 options='-c search_path= -c statement_timeout=5000 -c lock_timeout=2000 '
                                         '-c idle_in_transaction_session_timeout=5000') as raw:
                raw.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(self.schema)))
                fn = 'pg_advisory_xact_lock' if identity_write else 'pg_advisory_xact_lock_shared'
                raw.execute(f'SELECT {fn}(%s,%s)', IDENTITY_GATE)
                db = Connection(raw, self.schema)
                if workspace is not None:
                    db.lock_workspace(workspace)
                yield db
        except (psycopg.errors.LockNotAvailable, psycopg.errors.QueryCanceled,
                psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
            raise Rejected('storage_busy_no_automatic_retry') from None
        except psycopg.OperationalError:
            # Never retry an ambiguous commit, nor expose credentials/raw SQL text.
            raise Rejected('storage_unavailable_outcome_may_be_unknown') from None

    def migrate(self):
        from psycopg import sql
        migrations = sorted(Path(__file__).with_name('migrations').glob('[0-9][0-9][0-9]_*.sql'))
        expected = {i: (p.read_text(), hashlib.sha256(p.read_bytes()).hexdigest())
                    for i, p in enumerate(migrations, 1)}
        with self.transaction(identity_write=True) as db:
            db.raw.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(self.schema)))
            db.execute('CREATE TABLE IF NOT EXISTS schema_migration(version INTEGER PRIMARY KEY, sha256 TEXT NOT NULL)')
            rows = db.execute('SELECT * FROM schema_migration ORDER BY version').fetchall()
            if any(r['version'] != i or i not in expected or r['sha256'] != expected[i][1]
                   for i, r in enumerate(rows, 1)):
                raise Rejected('migration_history_mismatch')
            for version, (body, digest) in expected.items():
                if version > len(rows):
                    db.raw.execute(body)
                    db.execute('INSERT INTO schema_migration VALUES(?,?)', (version, digest))


class PostgresLedger(Ledger):
    def __init__(self, database):
        self.database = database

    def transaction(self, *, workspace=None):
        return self.database.transaction(workspace=workspace)

    def _active(self, db, run, workspace):
        db.lock_workspace(workspace)
        return super()._active(db, run, workspace)


class PostgresKnowledgeStore(KnowledgeStore):
    def __init__(self, database):
        self.database = database

    def connection(self, *, write=False):
        return self.database.transaction()

    def shares_database(self, ledger):
        other = getattr(ledger, 'database', None)
        return (isinstance(other, PostgresDatabase) and other.schema == self.database.schema
                and other._config == self.database._config)

    def provision(self, user_id, workspace, role='reader'):
        with self.database.transaction(identity_write=True) as db:
            db.execute('INSERT INTO members VALUES(?,?,?,1) ON CONFLICT(user_id) DO UPDATE SET workspace=excluded.workspace,role=excluded.role,active=1',
                       (user_id, workspace, role))

    def revoke_member(self, user_id):
        with self.database.transaction(identity_write=True) as db:
            db.execute('UPDATE members SET active=0 WHERE user_id=?', (user_id,))

    @staticmethod
    def _member(db, principal, *, write=False, expected_workspace=None):
        member = KnowledgeStore._member(db, principal, write=write, expected_workspace=expected_workspace)
        # Identity gate held since BEGIN: membership cannot change between this
        # lookup and the workspace lock, or during the delivery transaction.
        db.lock_workspace(member['workspace'])
        return member

    def _insert_evidence(self, db, values):
        db.execute('INSERT INTO evidence(id,workspace,source_key,version,title,body,digest,provenance) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING', values)

    def search(self, principal, *, query, version, limit=5, expected_workspace=None):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 2048:
            raise ValueError('invalid_query')
        if not isinstance(version, str) or not 1 <= len(version) <= 64:
            raise ValueError('invalid_version')
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError('invalid_limit')
        processing = normalize_query(query)
        terms = processing['terms']
        with self.connection() as db:
            member = self._member(db, principal, expected_workspace=expected_workspace)
            rows = db.execute('''SELECT e.* FROM evidence e JOIN visible v
                ON v.evidence_id=e.id AND v.workspace=e.workspace
                WHERE e.workspace=? AND e.version=?
                  AND e.search_terms @@ plainto_tsquery('simple'::regconfig, ?)
                ORDER BY e.id LIMIT ?''', (member['workspace'], version, ' '.join(terms), limit)).fetchall() if terms else []
            hits = [self._projection(row) for row in rows]
        return {'status': 'ok' if hits else 'empty', 'version': version, 'hits': hits,
                'retriever': 'postgres-simple-fts-mixed-and-stable-id-v2', 'query_processing': processing}


class PostgresWorkflow(Workflow):
    def __init__(self, database):
        # Migrations are explicit bootstrap work, not performed on each request.
        self.knowledge = PostgresKnowledgeStore(database)
        self.ledger = PostgresLedger(database)
