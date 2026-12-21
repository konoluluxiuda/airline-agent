"""Loopback API for the explicitly enabled fixture queue deployment."""
import argparse
import hashlib
import json
from pathlib import Path

from support_workbench.postgres import PostgresDatabase
from support_workbench.tasks import TaskQueue
from support_workbench.workflow_api import create_app
from support_workbench.observability import observer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--postgres-config', required=True, type=Path)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--fixture', action='store_true')
    parser.add_argument('--imports', action='store_true')
    parser.add_argument('--container-listen', action='store_true')
    args = parser.parse_args()
    if not args.fixture or args.port in {7896, 7934, 3037, 3038, 18180} or not 1024 <= args.port <= 65535:
        parser.error('Explicit fixture and independent unprivileged port required')
    if args.container_listen and not Path('/.dockerenv').exists():
        parser.error('container listener requires container runtime')
    database = PostgresDatabase(args.postgres_config)
    credentials = args.postgres_config.parent / 'access.json'
    if credentials.stat().st_mode & 0o077:
        raise ValueError('private_credentials_required')
    tokens = json.loads(credentials.read_text())
    hashes = {hashlib.sha256(token.encode()).hexdigest(): user for user, token in tokens.items()}
    queue = TaskQueue(database)
    imports = None
    if args.imports:
        from support_workbench.imports import Imports
        from support_workbench.objects import LocalObjects
        imports = Imports(database, LocalObjects(args.postgres_config.parent / 'objects'))
    app = create_app(queue.workflow, hashes, task_queue=queue, runtime_mode='fixture',
                     imports=imports,
                     event_sink=lambda event: print(json.dumps(event), flush=True))
    import uvicorn
    uvicorn.run(app, host='0.0.0.0' if args.container_listen else '127.0.0.1', port=args.port, access_log=False, log_level='warning')
    observer().drain(.1)


if __name__ == '__main__':
    main()
