#!/usr/bin/env python3
"""A17 explicitly selected query profile in a fresh fixture-only instance.

The profile is immutable for the lifetime of the state directory. To disable
the glossary, initialize a separate raw_bm25 instance; never reset an existing
request ledger. No provider, embedding model or external service is configured.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from support_workbench.airline.bootstrap import (
    SetupError, _private_bytes, _private_write, bind_listener, initialize_state,
    load_state, state_path, validate_port,
)

MARKER = 'candidate-agent-state.json'
AGENT_DB = 'airline-agent.sqlite3'
PROFILES = ('raw_bm25', 'bilingual_glossary_v0')
RUNTIME_MODE = 'langchain-langgraph-query-profile-fixture'


def marker_for(state, index):
    return {'format_version': 1, 'workspace': state.workspace,
        'instance_id': state.metadata['instance_id'], 'agent_database': AGENT_DB,
        'runtime_mode': RUNTIME_MODE, 'framework': {'langchain': '1.3.14', 'langgraph': '1.2.10'},
        'query_profile': index.profile, 'profile_change_requires_new_state': True,
        'real_model_configured': False, 'runtime_policy_index_active': True,
        'policy_index': index.metadata(), 'fixture_purpose': 'search_observed_readback_only'}


def create_candidate_app(service, token_hashes, controller):
    """Reuse authenticated business boundaries with an instance-specific UI."""
    from fastapi.responses import FileResponse
    from support_workbench.airline.api import create_app
    app = create_app(service, token_hashes, agent=controller)
    # Only this newly constructed app's three public UI routes are replaced.
    # Existing apps, their files and all API authentication remain untouched.
    replaced = {'/', '/assets/app.js', '/assets/app.css'}
    app.router.routes[:] = [route for route in app.router.routes
                           if getattr(route, 'path', None) not in replaced]
    web = ROOT / 'web/airline-candidate'

    @app.get('/', include_in_schema=False)
    def page():
        return FileResponse(web / 'index.html')

    @app.get('/assets/app.js', include_in_schema=False)
    def javascript():
        return FileResponse(web / 'app.js', media_type='text/javascript')

    @app.get('/assets/app.css', include_in_schema=False)
    def stylesheet():
        return FileResponse(web / 'app.css', media_type='text/css')

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--sqlite-reference', action='store_true')
    parser.add_argument('--agent-fixture', action='store_true')
    parser.add_argument('--policy-index', action='store_true')
    parser.add_argument('--query-profile', choices=PROFILES, required=True)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument('--init', action='store_true')
    operation.add_argument('--check', action='store_true')
    parser.add_argument('--port', type=int)
    args = parser.parse_args(argv)
    if not (args.sqlite_reference and args.agent_fixture and args.policy_index):
        parser.error('explicit --sqlite-reference --agent-fixture --policy-index are required')
    if (args.init or args.check) == (args.port is not None):
        parser.error('choose --init/--check without port, or startup with explicit --port')
    listener, descriptor, controller = None, None, None
    try:
        proposed = args.state if args.state.is_absolute() else ROOT / args.state
        if (proposed.parent != ROOT / 'runtime'
                or re.fullmatch(r'airline-a17-[A-Za-z0-9][A-Za-z0-9_-]{0,51}', proposed.name) is None):
            raise SetupError('new_airline_a17_state_required')
        if args.port is not None:
            validate_port(args.port)
            if args.port in {18195, 18198, 18201}:
                raise SetupError('prior_airline_demo_port_reserved')
        from importlib.metadata import version
        if version('langchain') != '1.3.14' or version('langgraph') != '1.2.10':
            raise SetupError('fixed_framework_environment_required')
        from support_workbench.airline.candidate_policy import CandidatePolicyIndex
        from support_workbench.airline.agent_store import AgentStore
        index = CandidatePolicyIndex.load(profile=args.query_profile)
        if args.init:
            state = initialize_state(proposed)
            AgentStore(state.path / AGENT_DB)
            _private_write(state.path / MARKER, (json.dumps(marker_for(state, index),
                sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2) + '\n').encode())
            print(json.dumps({'status': 'initialized', 'runtime_mode': RUNTIME_MODE,
                'query_profile': args.query_profile, 'state': str(state.path),
                'credentials_file': str(state.path / 'credentials.json'),
                'storage_mode': 'sqlite-reference', 'model_provider_calls': 0}))
            return 0
        target = state_path(args.state)
        state = load_state(target)
        marker = json.loads(_private_bytes(state.path / MARKER))
        if json.dumps(marker, sort_keys=True) != json.dumps(marker_for(state, index), sort_keys=True):
            raise SetupError('candidate_marker_mismatch')
        if not _private_bytes(state.path / AGENT_DB).startswith(b'SQLite format 3\x00'):
            raise SetupError('agent_database_missing_or_invalid')
        if args.check:
            print(json.dumps({'status': 'checked', 'read_only': True, 'runtime_mode': RUNTIME_MODE,
                'query_profile': args.query_profile, 'state': str(state.path), 'model_provider_calls': 0}))
            return 0
        descriptor = os.open(state.path / 'agent-host.lock',
            os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise SetupError('agent_host_lock_must_be_private')
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError('agent_instance_already_running') from None
        listener = bind_listener(args.port)
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline.candidate_runtime import CandidateAgentController
        import uvicorn
        repo = SQLiteRepository(state.path / 'airline.sqlite3')
        repo.initialize()
        service = AirlineService(repo, workspace=state.workspace)
        store = AgentStore(state.path / AGENT_DB)
        recovered = store.recover(state.workspace)
        controller = CandidateAgentController(service, store, policy_index=index)
        app = create_candidate_app(service, state.token_hashes, controller)
        print(json.dumps({'status': 'starting', 'runtime_mode': RUNTIME_MODE,
            'query_profile': args.query_profile, 'url': 'http://127.0.0.1:' + str(args.port),
            'state': str(state.path), 'recovered_runs': recovered['recovered'],
            'real_model_configured': False}), flush=True)
        uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port,
            access_log=False, log_level='warning')).run(sockets=[listener])
        return 0
    except SetupError as error:
        parser.exit(2, 'airline candidate setup failed: ' + str(error) + '\n')
    except ImportError:
        parser.exit(2, 'use the prepared isolated .venv-airline-agent environment\n')
    except Exception:
        parser.exit(2, 'airline candidate operation failed; inspect this instance before retry\n')
    finally:
        try:
            if controller is not None:
                controller.close(wait=True)
        finally:
            try:
                if listener is not None:
                    listener.close()
            finally:
                if descriptor is not None:
                    os.close(descriptor)


if __name__ == '__main__':
    raise SystemExit(main())
