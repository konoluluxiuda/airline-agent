"""Persist provider dispatch intent before touching a separate budget ledger."""

from uuid import uuid4

from .service import require


def initialize_aftersales_provider_runs(repository, workspace):
    with repository.transaction(workspace, write=True) as tx:
        tx._execute("""CREATE TABLE IF NOT EXISTS airline_aftersales_dispatches (
            workspace TEXT NOT NULL,
            run_id TEXT NOT NULL,
            model_step INTEGER NOT NULL CHECK(model_step BETWEEN 1 AND 5),
            dispatch_id TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL CHECK(state IN ('pending','reserved','received','rejected','unknown','blocked','stopped')),
            attempt_id TEXT,
            PRIMARY KEY(workspace, run_id, model_step),
            FOREIGN KEY(workspace, run_id) REFERENCES airline_aftersales_runs(workspace, entity_id)
        )""")


def list_dispatches(tx, run_id):
    rows = tx._execute("""SELECT dispatch_id, model_step, state, attempt_id
        FROM airline_aftersales_dispatches WHERE workspace=? AND run_id=? ORDER BY model_step""",
                       (tx.workspace, run_id)).fetchall()
    return [dict(row) for row in rows]


def reserve_dispatch(tx, run_id, step):
    tx._check(write=True)
    dispatch_id = uuid4().hex
    tx._execute("""INSERT INTO airline_aftersales_dispatches
        (workspace,run_id,model_step,dispatch_id,state) VALUES(?,?,?,?,'pending')""",
                (tx.workspace, run_id, step, dispatch_id))
    return dispatch_id


def advance_dispatch(tx, dispatch_id, expected, state, *, attempt_id=None):
    tx._check(write=True)
    changed = tx._execute("""UPDATE airline_aftersales_dispatches SET state=?,attempt_id=COALESCE(?,attempt_id)
        WHERE workspace=? AND dispatch_id=? AND state=?""",
                         (state, attempt_id, tx.workspace, dispatch_id, expected)).rowcount
    require(changed == 1, "aftersales_provider_unknown", 503)
