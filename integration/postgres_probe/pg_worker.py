"""Real separate-process database competitor; no model or environment keys."""
import json
import os
import sys
from support_workbench.guard import Rejected
from support_workbench.knowledge import Principal
from support_workbench.postgres import PostgresDatabase, PostgresWorkflow


def main():
    workflow = PostgresWorkflow(PostgresDatabase(sys.argv[1]))
    print('ready', flush=True)
    task = json.loads(sys.stdin.readline())
    try:
        if task['operation'] == 'reserve':
            workflow.ledger.reserve(task['run_id'], 'alpha', task['dispatch_id'], 'models')
            result = {'status': 'reserved'}
        elif task['operation'] == 'confirm':
            result = workflow.confirm(Principal('reviewer'), **task['arguments'])
        elif task['operation'] == 'crash':
            a = workflow.start(Principal('support'), task['request_id'], 1)
            workflow.access(Principal('support'), a['run_id']).search(query='TestClient lifespan', version='0.123.2')
            workflow.ledger.reserve(a['run_id'], 'alpha', 'unknown-provider', 'models')
            os._exit(17)
        else:
            raise ValueError('unknown_worker_operation')
    except Rejected as exc:
        result = {'status': 'rejected', 'reason': str(exc)}
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
