#!/usr/bin/env python3
"""A12 test-only faults for an explicitly named, new PostgreSQL fixture state.

This helper uses only load_state's runtime app connection. It neither provisions
a database nor reads a provision configuration. Production worker CLI has no
fault switches. Crash modes stop after durable claim/reservation facts; the
entered-fixture mode waits inside the actual first local fixture callback.
"""
from __future__ import annotations

import argparse
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
MODES = ('claim-crash', 'reserved-model-crash', 'reserved-tool-crash', 'entered-fixture')
_STATE_NAME = re.compile(r'airline-a12-[A-Za-z0-9][A-Za-z0-9_-]{0,51}\Z')
_SIGNAL_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z')
_RESERVED = {'state.json', 'credentials.json', 'postgres-agent-state.json',
             'runtime-config.json', 'provision-config.json', 'queue-api.lock',
             'license.tau2-bench', 'postgres.log', 'deepseek.key'}
_TERMINALS = {'proposal_ready', 'needs_info', 'completed', 'failed', 'limit', 'cancelled', 'unknown'}
_EVENTS = {'claim-crash': 'claimed', 'reserved-model-crash': 'model_reserved',
           'reserved-tool-crash': 'tool_reserved', 'entered-fixture': 'fixture_entered'}
_ERRORS = {'a12_application_state_required', 'signal_path_invalid', 'signal_already_exists',
           'release_file_required', 'private_signal_required', 'private_state_required',
           'fixed_framework_required', 'invalid_ready_event', 'release_timeout',
           'fault_flags_required', 'invalid_lease_seconds', 'no_queued_run',
           'model_dispatch_not_prepared', 'invalid_worker_result', 'fault_worker_unavailable'}


class FaultWorkerError(RuntimeError):
    def __init__(self, code):
        self.code = code if type(code) is str and code in _ERRORS else 'fault_worker_unavailable'
        super().__init__(self.code)


class SafeParser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, 'postgres fault worker arguments invalid; use --help\n')


def _require(condition, code):
    if not condition:
        raise FaultWorkerError(code)


def _paths(args):
    state = args.state if args.state.is_absolute() else ROOT / args.state
    _require(state.parent == ROOT / 'runtime' and _STATE_NAME.fullmatch(state.name) is not None
             and not state.name.startswith('airline-a12-db-'), 'a12_application_state_required')

    def child(value):
        if value is None:
            return None
        path = value if value.is_absolute() else (state / value if len(value.parts) == 1 else ROOT / value)
        _require(path.parent == state and _SIGNAL_NAME.fullmatch(path.name) is not None
                 and path.name.lower() not in _RESERVED
                 and not path.name.lower().endswith(('.key', '.db', '.sqlite', '.sqlite3')),
                 'signal_path_invalid')
        _require(not path.exists() and not path.is_symlink(), 'signal_already_exists')
        return path

    ready, release = child(args.ready_file), child(args.release_file)
    _require(ready != release, 'signal_path_invalid')
    _require(args.mode == 'entered-fixture' or release is None, 'signal_path_invalid')
    _require(args.mode != 'entered-fixture' or release is not None, 'release_file_required')
    return state, ready, release


def _state_descriptor(path):
    """Pin the private directory; never follow a replaced signal symlink."""
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0)
                         | getattr(os, 'O_NOFOLLOW', 0))
    info = os.fstat(descriptor)
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        os.close(descriptor)
        raise FaultWorkerError('private_state_required')
    return descriptor


def _instance(path):
    _require(version('langchain') == '1.3.14' and version('langgraph') == '1.2.10',
             'fixed_framework_required')
    from support_workbench.airline.policy_index import PolicyIndex
    from support_workbench.airline_postgres_state import load_state
    index = PolicyIndex.load()
    state = load_state(path, index=index)
    _require(state.path == path, 'a12_application_state_required')
    return state, index


def _ready(path, mode, claim, *, lease_until=None):
    run_id, generation = claim.get('run_id'), claim.get('generation')
    until = claim.get('lease_until') if lease_until is None else lease_until
    _require(mode in MODES and type(run_id) is str
             and re.fullmatch(r'[0-9a-f]{32}', run_id) is not None
             and type(generation) is int and 1 <= generation <= 3
             and type(until) in (int, float) and math.isfinite(until) and until > 0,
             'invalid_ready_event')
    kind = ('model' if mode in {'reserved-model-crash', 'entered-fixture'} else
            'tool' if mode == 'reserved-tool-crash' else None)
    body = (json.dumps({'mode': mode, 'event': _EVENTS[mode], 'run_id': run_id,
                        'generation': generation, 'lease_until': until,
                        'dispatch_kind': kind, 'provider_calls': 0}, sort_keys=True) + '\n').encode()
    directory = _state_descriptor(path.parent)
    try:
        descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, 'O_NOFOLLOW', 0), 0o600, dir_fd=directory)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.close(directory)


def _wait_release(path):
    """Accept a later private, exclusive host signal without reading its body."""
    deadline, waiter = time.monotonic() + 20, threading.Event()
    directory = _state_descriptor(path.parent)
    try:
        while True:
            descriptor = None
            try:
                # O_NONBLOCK also prevents a malicious FIFO from blocking open.
                descriptor = os.open(path.name, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
                                     | getattr(os, 'O_NONBLOCK', 0), dir_fd=directory)
                info = os.fstat(descriptor)
                _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                         and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                         'private_signal_required')
                return
            except FileNotFoundError:
                pass
            except OSError:
                raise FaultWorkerError('private_signal_required') from None
            finally:
                if descriptor is not None:
                    os.close(descriptor)
            remaining = deadline - time.monotonic()
            _require(remaining > 0, 'release_timeout')
            waiter.wait(min(.05, remaining))
    finally:
        os.close(directory)


def main(argv=None):
    parser = SafeParser(prog='airline_postgres_fault_worker.py', description=__doc__)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--mode', choices=MODES, required=True)
    parser.add_argument('--lease-seconds', type=float, default=2)
    parser.add_argument('--ready-file', type=Path, required=True)
    parser.add_argument('--release-file', type=Path)
    parser.add_argument('--agent-fixture', action='store_true')
    parser.add_argument('--fault-injection', action='store_true')
    args = parser.parse_args(argv)
    controller = None
    try:
        _require(args.agent_fixture and args.fault_injection, 'fault_flags_required')
        _require(math.isfinite(args.lease_seconds) and 1 <= args.lease_seconds <= 30,
                 'invalid_lease_seconds')
        path, ready, release = _paths(args)
        # load_state validates the named A12 app state/config and opens existing
        # ledgers. Neither the helper nor the loader provisions a missing schema.
        for name in ('LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING', 'LANGCHAIN_TRACING'):
            os.environ[name] = 'false'
        state, index = _instance(path)
        store, worker = state.store, 'a12-fault-' + str(os.getpid())
        if args.mode != 'entered-fixture':
            claim = store.claim(state.workspace, worker, lease_seconds=args.lease_seconds)
            _require(claim is not None, 'no_queued_run')
            if args.mode != 'claim-crash':
                kind = 'model' if args.mode == 'reserved-model-crash' else 'tool'
                with store.bound(claim):
                    store.reserve(state.workspace, claim['actor_id'], claim['run_id'], kind)
            _ready(ready, args.mode, claim)
            os._exit(17)

        from support_workbench.airline.agent_runtime import RagFeedbackFixture
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline_postgres import PostgresQueuedAgentController
        from support_workbench.airline_queue_runtime import run_once

        class WaitingFixture(RagFeedbackFixture):
            def __init__(self):
                super().__init__()
                self.first = True

            def __call__(self, messages, definitions):
                if self.first:
                    self.first = False
                    claim = store.current_claim()
                    _require(claim is not None, 'model_dispatch_not_prepared')
                    run = store.get(state.workspace, claim['actor_id'], claim['run_id'])
                    _require(sum(d['kind'] == 'model' and d['state'] == 'reserved_unknown'
                                 for d in run['dispatches']) == 1
                             and any(d['kind'] == 'tool' and d['state'] == 'completed'
                                     for d in run['dispatches']), 'model_dispatch_not_prepared')
                    _ready(ready, args.mode, claim, lease_until=run['queue']['lease_until'])
                    _wait_release(release)
                return super().__call__(messages, definitions)

        service = AirlineService(state.repository, workspace=state.workspace)
        controller = PostgresQueuedAgentController(service, store, policy_index=index,
                                                   model_factory=WaitingFixture)
        result = run_once(controller, worker, lease_seconds=args.lease_seconds)
        _require(result is not None, 'no_queued_run')
        _require(result['state'] in _TERMINALS, 'invalid_worker_result')
        print(json.dumps({'status': 'finished', 'state': result['state'],
                          'run_id': result['run_id'], 'provider_calls': 0}), flush=True)
        return 0
    except FaultWorkerError as error:
        print(json.dumps({'status': 'rejected', 'code': error.code, 'provider_calls': 0}), flush=True)
        return 2
    except KeyboardInterrupt:
        print('{"status":"rejected","code":"interrupted","provider_calls":0}', flush=True)
        return 130
    except Exception:
        print('{"status":"rejected","code":"fault_worker_unavailable","provider_calls":0}', flush=True)
        return 2
    finally:
        if controller is not None:
            try:
                controller.close(wait=True)
            except Exception:
                pass


if __name__ == '__main__':
    raise SystemExit(main())
