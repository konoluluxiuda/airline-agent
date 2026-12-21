"""SQLite review records stored within the caller's airline transaction."""

from .repository import StorageConflict, _json_data, _record


def initialize_review_tasks(repository, workspace):
    """Install the feature table when creating an opted-in local instance."""
    with repository.transaction(workspace, write=True) as tx:
        tx._execute("""CREATE TABLE IF NOT EXISTS airline_review_tasks (
            workspace TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind = 'review_task'),
            entity_id TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            version INTEGER NOT NULL CHECK (version >= 1),
            data_json TEXT NOT NULL,
            PRIMARY KEY (workspace, kind, entity_id)
        )""")
        tx._execute("""CREATE INDEX IF NOT EXISTS airline_review_tasks_owner_idx
            ON airline_review_tasks(workspace, kind, owner_id, entity_id)""")


class ReviewTaskStore:
    _SELECT = """SELECT entity_id,kind,owner_id,version,data_json FROM airline_review_tasks
                 WHERE workspace=? AND kind='review_task'"""

    def __init__(self, transaction):
        self.tx = transaction

    def get(self, task_id):
        self.tx._check()
        row = self.tx._execute(self._SELECT + " AND entity_id=?", (self.tx.workspace, task_id)).fetchone()
        return _record(row)

    def list(self, *, owner_id=None, after_id=None, limit):
        self.tx._check()
        query, params = self._SELECT, [self.tx.workspace]
        if owner_id is not None:
            query += " AND owner_id=?"
            params.append(owner_id)
        if after_id is not None:
            query += " AND entity_id>?"
            params.append(after_id)
        rows = self.tx._execute(query + " ORDER BY entity_id LIMIT ?", (*params, limit)).fetchall()
        return [_record(row) for row in rows]

    def insert(self, task_id, data, *, owner_id):
        self.tx._check(write=True)
        self.tx._execute("""INSERT INTO airline_review_tasks(workspace,kind,entity_id,owner_id,version,data_json)
            VALUES(?,'review_task',?,?,1,?)""", (self.tx.workspace, task_id, owner_id, _json_data(data)))
        return self.get(task_id)

    def update(self, task_id, data, version):
        self.tx._check(write=True)
        changed = self.tx._execute("""UPDATE airline_review_tasks SET data_json=?,version=version+1
            WHERE workspace=? AND kind='review_task' AND entity_id=? AND version=?""",
                                   (_json_data(data), self.tx.workspace, task_id, version)).rowcount
        if changed != 1:
            raise StorageConflict("review_task_version_conflict")
        return self.get(task_id)
