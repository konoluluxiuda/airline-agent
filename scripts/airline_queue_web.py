#!/usr/bin/env python3
"""A9 local SQLite durable queue, explicit fixture and independent state only.

Commands: init; api --port PORT; worker --once or --loop. All require explicit
--sqlite-reference --agent-fixture --policy-index and runtime/airline-a9-NEW.
No real model, provider key, download or automatic lost-work replay is used.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import sys
import threading
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from support_workbench.airline.agent_store import AgentStoreError
from support_workbench.airline.bootstrap import (
    SetupError, _private_bytes, _private_write, bind_listener, initialize_state,
    load_state, state_path, validate_port,
)

MARKER = 'queue-agent-state.json'
QUEUE_DB = 'airline-queue.sqlite3'
MODE = 'langchain-langgraph-rag-fixture-durable-queue'
RESERVED_AIRLINE_PORTS = frozenset({18195, 18197, 18198, 18200, 18201, 18204, 18205})


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        # argparse's default may echo an invalid supplied value or unknown flag.
        self.print_usage(sys.stderr)
        self.exit(2, 'airline queue arguments invalid; use --help\n')


def activation_marker(state, index):
    return {
        'format_version': 1, 'workspace': state.workspace,
        'instance_id': state.metadata['instance_id'], 'queue_database': QUEUE_DB,
        'runtime_mode': MODE, 'queue_backend': 'sqlite-local-multiprocess',
        'framework': {'langchain': '1.3.14', 'langgraph': '1.2.10'},
        'real_model_configured': False, 'automatic_lost_work_retry': False,
        'runtime_policy_index_active': True, 'policy_index': index.metadata(),
    }


def api_lock(state):
    descriptor = os.open(state.path / 'queue-api.lock',
                         os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    info = os.fstat(descriptor)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
        os.close(descriptor)
        raise SetupError('queue_api_lock_must_be_private')
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        raise SetupError('queue_api_already_running') from None
    return descriptor


def main(argv=None):
    parser = SafeArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('init', 'api', 'worker'))
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--sqlite-reference', action='store_true')
    parser.add_argument('--agent-fixture', action='store_true')
    parser.add_argument('--policy-index', action='store_true')
    parser.add_argument('--port', type=int)
    worker_mode = parser.add_mutually_exclusive_group()
    worker_mode.add_argument('--once', action='store_true')
    worker_mode.add_argument('--loop', action='store_true')
    parser.add_argument('--worker-id')
    parser.add_argument('--lease-seconds', type=float, default=10)
    parser.add_argument('--poll-seconds', type=float, default=1)
    args = parser.parse_args(argv)
    if not args.sqlite_reference or not args.agent_fixture or not args.policy_index:
        parser.error('explicit --sqlite-reference --agent-fixture --policy-index are required')
    if (args.command == 'api') != (args.port is not None):
        parser.error('only api requires an explicit --port')
    if (args.command == 'worker') != (args.once or args.loop):
        parser.error('worker requires --once or --loop; other commands accept neither')
    if args.worker_id is not None and (args.command != 'worker' or
            re.fullmatch(r'[A-Za-z0-9._:-]{1,64}', args.worker_id) is None):
        parser.error('worker-id must be a safe local worker label')
    if (not math.isfinite(args.lease_seconds) or not 1 <= args.lease_seconds <= 30
            or not math.isfinite(args.poll_seconds) or not .1 <= args.poll_seconds <= 10):
        parser.error('lease-seconds must be 1..30 and poll-seconds 0.1..10')
    controller = listener = lock_fd = None
    previous_signals = {}
    try:
        proposed = args.state if args.state.is_absolute() else ROOT / args.state
        if proposed.parent != ROOT / 'runtime' or not proposed.name.startswith('airline-a9-'):
            raise SetupError('new_airline_a9_state_required')
        if args.command == 'api':
            validate_port(args.port)
            if args.port in RESERVED_AIRLINE_PORTS:
                raise SetupError('prior_airline_demo_port_reserved')
        target = proposed if args.command == 'init' else state_path(proposed, must_exist=True)
        from importlib.metadata import version
        if version('langchain') != '1.3.14' or version('langgraph') != '1.2.10':
            raise SetupError('fixed_framework_environment_required')
        from support_workbench.airline.policy_index import PolicyIndex
        from support_workbench.airline_queue import QueueStore
        index = PolicyIndex.load()
        if args.command == 'init':
            state = initialize_state(target)
            QueueStore(state.path / QUEUE_DB)
            _private_write(state.path / MARKER,
                           (json.dumps(activation_marker(state, index), sort_keys=True, indent=2) + '\n').encode())
            print(json.dumps({'status': 'initialized', 'state': str(state.path), 'runtime_mode': MODE,
                              'queue_database': QUEUE_DB, 'real_model_configured': False,
                              'provider_calls': 0, 'credentials_file': str(state.path / 'credentials.json')}))
            return 0

        # load_state only reads this explicitly named A9 instance and validates
        # the business DB. A missing marker/ledger is rejected before any ctor.
        state = load_state(target)
        if json.loads(_private_bytes(state.path / MARKER)) != activation_marker(state, index):
            raise SetupError('queue_marker_mismatch')
        if not _private_bytes(state.path / QUEUE_DB).startswith(b'SQLite format 3\x00'):
            raise SetupError('queue_database_missing_or_invalid')
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline_queue_runtime import QueuedAgentController, run_once
        repository = SQLiteRepository(state.path / 'airline.sqlite3')
        repository.initialize()
        service = AirlineService(repository, workspace=state.workspace)
        store = QueueStore(state.path / QUEUE_DB)
        controller = QueuedAgentController(service, store, policy_index=index)
        if args.command == 'api':
            lock_fd = api_lock(state)
            listener = bind_listener(args.port)
            from support_workbench.airline.api import create_app
            import uvicorn
            app = create_app(service, state.token_hashes, agent=controller)
            print(json.dumps({'status': 'starting', 'url': 'http://127.0.0.1:' + str(args.port),
                              'runtime_mode': MODE, 'state': str(state.path),
                              'api_dispatches_graph': False, 'real_model_configured': False}), flush=True)
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port,
                                                   access_log=False, log_level='warning'))
            server.run(sockets=[listener])
            return 0

        worker_id = args.worker_id or 'worker-' + str(os.getpid()) + '-' + uuid4().hex[:8]
        stop = threading.Event()
        if threading.current_thread() is threading.main_thread():
            for name in (signal.SIGTERM, signal.SIGINT):
                previous_signals[name] = signal.getsignal(name)
                signal.signal(name, lambda _signal, _frame: stop.set())
        if args.loop:
            print(json.dumps({'status': 'worker-ready', 'provider_calls': 0,
                              'execution_mode': MODE}), flush=True)
        while not stop.is_set():
            job = run_once(controller, worker_id, lease_seconds=args.lease_seconds)
            if job is not None or args.once:
                print(json.dumps({'status': 'processed' if job else 'idle', 'job': job,
                                  'provider_calls': 0}), flush=True)
            if args.once:
                break
            if job is None:
                stop.wait(args.poll_seconds)
        return 0
    except SetupError as error:
        parser.exit(2, 'airline queue setup failed: ' + str(error) + '\n')
    except AgentStoreError as error:
        parser.exit(2, 'airline queue rejected: ' + error.code + '\n')
    except ImportError:
        parser.exit(2, 'use the prepared isolated .venv-airline-agent environment\n')
    except Exception:
        parser.exit(2, 'airline queue operation unavailable; inspect this instance before retry\n')
    finally:
        for name, previous in previous_signals.items():
            signal.signal(name, previous)
        if controller is not None:
            controller.close()
        if listener is not None:
            listener.close()
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == '__main__':
    raise SystemExit(main())
