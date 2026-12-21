"""Synthetic failure injection for the same coordinator/child implementation."""
import json
import os
import signal
import sys
import time
from support_workbench.knowledge import Principal
from support_workbench.postgres import PostgresDatabase
from support_workbench.tasks import QueuedWorkflow
from support_workbench.worker import run_once


def before_dispatch(config, claim):
    while True:
        time.sleep(1)


def after_dispatch(config, claim):
    workflow = QueuedWorkflow(PostgresDatabase(config), claim)
    workflow.ledger.reserve(claim['run_id'], claim['workspace'], 'unknown-fault', 'models')
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    while True:
        time.sleep(1)


if __name__ == '__main__':
    scenario, config, duration = sys.argv[1:]
    target = before_dispatch if scenario == 'before' else after_dispatch
    run_once(config, 'fault-worker-' + str(os.getpid()), target=target, timeout=float(duration),
             emit=lambda e: print(json.dumps(e), flush=True))
