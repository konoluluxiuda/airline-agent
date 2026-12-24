#!/usr/bin/env python3
"""A3 indexed local fixture Agent, using an independent new state only.

  .venv-airline-agent/bin/python scripts/airline_rag_web.py --sqlite-reference --agent-fixture --policy-index --state runtime/airline-a3-NEW --init
  .venv-airline-agent/bin/python scripts/airline_rag_web.py --sqlite-reference --agent-fixture --policy-index --state runtime/airline-a3-NEW --port 18201

No real provider, paid model, embedding, telemetry, A1/A2 state is used.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from support_workbench.airline.bootstrap import (
    SetupError, _private_bytes, _private_write, bind_listener, initialize_state,
    load_state, state_path, validate_port,
)


MARKER = 'rag-agent-state.json'
AGENT_DB = 'airline-agent.sqlite3'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--sqlite-reference', action='store_true')
    parser.add_argument('--agent-fixture', action='store_true')
    parser.add_argument('--policy-index', action='store_true')
    parser.add_argument('--init', action='store_true')
    parser.add_argument('--port', type=int)
    args = parser.parse_args(argv)
    if not args.sqlite_reference or not args.agent_fixture or not args.policy_index:
        parser.error('explicit --sqlite-reference --agent-fixture --policy-index are required')
    if args.init == (args.port is not None):
        parser.error('choose --init without port, or normal startup with explicit --port')
    listener, lock_fd, controller = None, None, None
    try:
        # Pure lexical validation before initialize_state, which alone owns
        # controlled creation of a missing runtime parent on a clean checkout.
        proposed = args.state if args.state.is_absolute() else ROOT / args.state
        if proposed.parent != ROOT / 'runtime' or not proposed.name.startswith('airline-a3-'):
            raise SetupError('new_airline_a3_state_required')
        if not args.init:
            validate_port(args.port)
            if args.port in {18195, 18198}:
                raise SetupError('prior_airline_demo_port_reserved')
        target = proposed if args.init else state_path(args.state)
        if not target.name.startswith('airline-a3-'):
            raise SetupError('new_airline_a3_state_required')
        # The new interpreter must provide the actual pinned framework. This
        # checks packages only; it never instantiates a provider or graph run.
        from importlib.metadata import version
        if version('langchain') != '1.3.14' or version('langgraph') != '1.2.10':
            raise SetupError('fixed_framework_environment_required')
        from support_workbench.airline.agent_store import AgentStore
        from support_workbench.airline.policy_index import PolicyIndex
        index = PolicyIndex.load()

        def activation_marker(state):
            return {
                'format_version': 1, 'workspace': state.workspace,
                'instance_id': state.metadata['instance_id'], 'agent_database': AGENT_DB,
                'runtime_mode': 'langchain-langgraph-rag-fixture',
                'framework': {'langchain': '1.3.14', 'langgraph': '1.2.10'},
                'real_model_configured': False,
                'runtime_policy_index_active': True,
                'policy_index': index.metadata(),
            }
        if args.init:
            state = initialize_state(target)
            AgentStore(state.path / AGENT_DB)
            _private_write(state.path / MARKER, (json.dumps(activation_marker(state),
                                                          sort_keys=True, indent=2) + '\n').encode())
            print(json.dumps({'status': 'initialized', 'runtime_mode': 'langchain-langgraph-rag-fixture',
                              'state': str(state.path), 'credentials_file': str(state.path / 'credentials.json'),
                              'source_commit': state.metadata['upstream_commit'],
                              'model_provider_calls': 0, 'storage_mode': 'sqlite-reference'}))
            return 0
        state = load_state(target)
        marker = json.loads(_private_bytes(state.path / MARKER))
        if marker != activation_marker(state):
            raise SetupError('agent_marker_mismatch')
        # No accidental recreation of a lost Agent ledger on normal startup.
        if not _private_bytes(state.path / AGENT_DB).startswith(b'SQLite format 3\x00'):
            raise SetupError('agent_database_missing_or_invalid')
        lock_fd = os.open(state.path / 'agent-host.lock', os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        info = os.fstat(lock_fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise SetupError('agent_host_lock_must_be_private')
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError('agent_instance_already_running') from None
        listener = bind_listener(args.port)

        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline.context_runtime import BudgetedAgentController, mount_session_routes
        from support_workbench.airline.api import create_app
        from support_workbench.airline.context_budget import ContextBudgetManager
        from support_workbench.airline.session_hub import SessionHub
        import uvicorn

        repo = SQLiteRepository(state.path / 'airline.sqlite3')
        repo.initialize()
        service = AirlineService(repo, workspace=state.workspace)
        store = AgentStore(state.path / AGENT_DB)
        recovered = store.recover(state.workspace)
        controller = BudgetedAgentController(
            service, store, policy_index=index, context_manager=ContextBudgetManager())
        app = create_app(service, state.token_hashes, agent=controller)
        mount_session_routes(app, session_hub=SessionHub(state.path / 'airline-sessions.sqlite3', service))
        print(json.dumps({'status': 'starting', 'runtime_mode': 'langchain-langgraph-rag-fixture',
                          'url': 'http://127.0.0.1:' + str(args.port), 'state': str(state.path),
                          'recovered_runs': recovered['recovered'], 'real_model_configured': False}), flush=True)
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port,
                                               access_log=False, log_level='warning'))
        server.run(sockets=[listener])
        return 0
    except SetupError as error:
        parser.exit(2, 'airline agent setup failed: ' + str(error) + '\n')
    except ImportError:
        parser.exit(2, 'use the prepared isolated .venv-airline-agent environment\n')
    except Exception:
        parser.exit(2, 'airline agent operation failed; inspect persistent local state before retry\n')
    finally:
        if controller is not None:
            controller.close()
        if listener is not None:
            listener.close()
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == '__main__':
    raise SystemExit(main())
