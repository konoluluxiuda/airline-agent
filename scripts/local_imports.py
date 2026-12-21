#!/usr/bin/env python3
"""Trusted operator worker/GC and authenticated local imports API.

Provision identities in the project's DB before serving. This does not launch
or alter the existing business stack or expose an arbitrary model tool.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import signal
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from support_workbench.imports import Imports, run_once
from support_workbench.objects import LocalObjects
from support_workbench.postgres import PostgresDatabase
from support_workbench.guard import Rejected


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('action', choices=['worker-once', 'worker', 'collect', 'serve'])
    cli.add_argument('--postgres-config', required=True)
    cli.add_argument('--objects', required=True)
    cli.add_argument('--parser-socket', type=Path, help='private operator-configured parser broker socket')
    cli.add_argument('--tokens', help='private JSON token -> host user mapping')
    cli.add_argument('--port', type=int, default=18185)
    args = cli.parse_args()
    database = PostgresDatabase(args.postgres_config)
    # Migration is an explicit operator step here, not triggered by requests.
    database.migrate()
    imports = Imports(database, LocalObjects(args.objects))
    if args.action == 'collect':
        print(json.dumps(imports.collect()))
    elif args.action == 'serve':
        if not 18185 <= args.port <= 18189 or not args.tokens:
            cli.error('independent port 18185..18189 and --tokens required')
        path = Path(args.tokens).resolve()
        root = Path(__file__).resolve().parents[1] / 'runtime'
        if not path.is_relative_to(root) or path.stat().st_mode & 0o077:
            raise ValueError('private_project_tokens_required')
        tokens = json.loads(path.read_text())
        if not isinstance(tokens, dict) or not tokens or not all(isinstance(k, str) and len(k) >= 32 and isinstance(v, str) for k, v in tokens.items()):
            raise ValueError('invalid_tokens')
        from support_workbench.knowledge_api import create_app
        import uvicorn
        app = create_app(imports.knowledge, {hashlib.sha256(k.encode()).hexdigest(): v for k, v in tokens.items()}, imports=imports)
        uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False, log_level='warning')
    else:
        def stop(*_):
            # Unwind parser finally blocks, including this job's container.
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, stop)
        owner = 'import-' + uuid4().hex
        while True:
            try:
                parse = None
                if args.parser_socket:
                    from support_workbench.parser_rpc import remote_parse
                    parse = lambda content, filename: remote_parse(args.parser_socket, content, filename=filename)
                outcome = run_once(imports, owner, parse=parse)
            except Rejected:
                outcome = {'state': 'storage_unavailable_inspect_durable_status'}
            if outcome['state'] != 'idle' or args.action == 'worker-once':
                print(json.dumps(outcome), flush=True)
            if args.action == 'worker-once':
                break
            time.sleep(.5)


if __name__ == '__main__':
    main()
