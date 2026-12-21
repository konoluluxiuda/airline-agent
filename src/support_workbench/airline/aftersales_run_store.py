"""Versioned, actor-scoped records for the local read-only comparison loop."""

from .repository import _json_data, _record


def initialize_aftersales_runs(repository, workspace):
    with repository.transaction(workspace, write=True) as tx:
        tx._execute("""CREATE TABLE IF NOT EXISTS airline_aftersales_runs (
            workspace TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            version INTEGER NOT NULL CHECK(version >= 1),
            data_json TEXT NOT NULL,
            PRIMARY KEY(workspace, entity_id)
        )""")


class AftersalesRunStore:
    def __init__(self, tx):
        self.tx = tx

    def get(self, run_id):
        self.tx._check()
        row = self.tx._execute("""SELECT entity_id,owner_id,version,data_json,'aftersales_run' AS kind
            FROM airline_aftersales_runs WHERE workspace=? AND entity_id=?""",
                               (self.tx.workspace, run_id)).fetchone()
        return _record(row)

    def check(self):
        self.tx._check()
        self.tx._execute("SELECT data_json FROM airline_aftersales_runs LIMIT 0")

    def insert(self, run_id, owner_id, data):
        self.tx._check(write=True)
        self.tx._execute("""INSERT INTO airline_aftersales_runs
            (workspace,entity_id,owner_id,version,data_json) VALUES(?,?,?,1,?)""",
                         (self.tx.workspace, run_id, owner_id, _json_data(data)))

    def update(self, run_id, record, version):
        self.tx._check(write=True)
        result = self.tx._execute("""UPDATE airline_aftersales_runs SET data_json=?,version=version+1
            WHERE workspace=? AND entity_id=? AND version=?""",
                                  (_json_data(record), self.tx.workspace, run_id, version))
        return result.rowcount == 1
