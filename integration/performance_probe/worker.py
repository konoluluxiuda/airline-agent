"""Benchmark-only transport delay; original Agent, queue and worker unchanged."""
import json
import signal
from pathlib import Path
import sys
import time
from uuid import uuid4
from support_workbench.guard import Rejected
from support_workbench.worker import run_once


def delayed_attempt(config_file, claim):
    from support_workbench.tasks import QueuedWorkflow
    from support_workbench.postgres import PostgresDatabase
    from support_workbench.knowledge import Principal
    from support_workbench.workflow_runtime import WorkflowRuntime
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / 'integration/onyx_probe'), str(root / 'integration/workflow_probe')]
    from fixture import FakeLLM
    from business_policy import policy
    def delayed_policy(request, context):
        time.sleep(.100)
        return policy(request, context)
    workflow = QueuedWorkflow(PostgresDatabase(config_file), claim)
    WorkflowRuntime(workflow, lambda: FakeLLM(delayed_policy)).execute_attempt(Principal(claim['user_id']), claim)


def main():
    if len(sys.argv) != 3 or sys.argv[2] != '--fixture-100ms':
        raise SystemExit('Explicit benchmark fixture required')
    def stop(*_): raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    worker_id = 'bench-worker-' + uuid4().hex
    while True:
        try:
            run_once(sys.argv[1], worker_id, target=delayed_attempt,
                     emit=lambda event: print(json.dumps(event), flush=True))
        except Rejected as exc:
            print(json.dumps({'owner':worker_id, 'event':'storage_or_claim_rejected', 'reason':str(exc)}), flush=True)
        time.sleep(.5)


if __name__ == '__main__':
    main()
