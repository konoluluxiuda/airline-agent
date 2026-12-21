#!/usr/bin/env python3
"""A10-only process fault injection against an explicitly named fixture state.

This is not a general worker launcher. It never discovers other states or
imports a provider. Three modes deliberately os._exit(17) after durable facts;
blocked-model waits at the actual first fixture model dispatch with heartbeats.
"""
from __future__ import annotations

import argparse
import importlib.util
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
MODES = ('claim-only', 'reserve-model', 'reserve-tool', 'blocked-model')
_STATE_NAME = re.compile(r'airline-a9-a10-(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z')
_SIGNAL_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,80}\Z')
_RESERVED = {'state.json', 'credentials.json', 'queue-agent-state.json', 'airline.sqlite3',
             'airline-queue.sqlite3', 'queue-api.lock', 'license.tau2-bench', 'deepseek.key'}
_TERMINALS = {'proposal_ready', 'needs_info', 'completed', 'failed', 'limit', 'cancelled', 'unknown'}
_ERROR_CODES = {'a10_state_required', 'signal_path_invalid', 'release_file_required', 'ready_file_exists',
                'fixed_framework_required', 'queue_marker_invalid', 'private_file_required',
                'queue_database_invalid', 'private_file_unavailable', 'invalid_run_id', 'invalid_ready_event',
                'release_timeout', 'fault_flags_required', 'invalid_lease_seconds', 'no_queued_run',
                'model_dispatch_not_prepared', 'invalid_worker_result', 'fault_worker_unavailable'}


class FaultWorkerError(RuntimeError):
    def __init__(self, code):
        self.code = code if type(code) is str and code in _ERROR_CODES else 'fault_worker_unavailable'
        super().__init__(self.code)


class SafeParser(argparse.ArgumentParser):
    def error(self, _message):
        self.exit(2, 'fault worker arguments invalid; use --help\n')


def _require(condition, code):
    if not condition:
        raise FaultWorkerError(code)


def _paths(args):
    state = args.state if args.state.is_absolute() else ROOT / args.state
    _require(state.parent == ROOT / 'runtime' and _STATE_NAME.fullmatch(state.name) is not None,
             'a10_state_required')
    def child(value):
        if value is None: return None
        path = (state / value if len(value.parts) == 1 else ROOT / value) if not value.is_absolute() else value
        _require(path.parent == state and _SIGNAL_NAME.fullmatch(path.name) is not None
                 and path.name.lower() not in _RESERVED
                 and not path.name.lower().endswith(('.key', '.db', '.sqlite', '.sqlite3')),
                 'signal_path_invalid')
        return path
    ready, release = child(args.ready_file), child(args.release_file)
    _require(ready != release, 'signal_path_invalid')
    _require(args.mode != 'blocked-model' or release is not None, 'release_file_required')
    _require(not ready.exists() and not ready.is_symlink(), 'ready_file_exists')
    return state, ready, release


def _launcher():
    spec = importlib.util.spec_from_file_location('airline_a10_queue_launcher', ROOT / 'scripts/airline_queue_web.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _private_file(path, *, header=None):
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        info = os.fstat(descriptor)
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                 and not stat.S_IMODE(info.st_mode) & 0o077 and info.st_nlink == 1,
                 'private_file_required')
        if header is not None:
            _require(os.read(descriptor, len(header)) == header, 'queue_database_invalid')
    except OSError:
        raise FaultWorkerError('private_file_unavailable') from None
    finally:
        if descriptor is not None: os.close(descriptor)


def _instance(path):
    module = _launcher()
    _require(version('langchain') == '1.3.14' and version('langgraph') == '1.2.10',
             'fixed_framework_required')
    target = module.state_path(path, must_exist=True)
    state = module.load_state(target)  # Only this explicitly allowed A10 instance.
    _require(state.path == path, 'a10_state_required')
    from support_workbench.airline.policy_index import PolicyIndex
    index = PolicyIndex.load()
    _require(json.loads(module._private_bytes(state.path / module.MARKER))
             == module.activation_marker(state, index), 'queue_marker_invalid')
    _private_file(state.path / module.QUEUE_DB, header=b'SQLite format 3\x00')
    return module, state, index


def _ready(path, mode, run_id, event):
    _require(type(run_id) is str and re.fullmatch(r'[0-9a-f]{32}', run_id) is not None,
             'invalid_run_id')
    _require(mode in MODES and event in {'claimed', 'model_reserved', 'tool_reserved', 'model_blocked'},
             'invalid_ready_event')
    body = (json.dumps({'mode': mode, 'run_id': run_id, 'event': event}, sort_keys=True) + '\n').encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'wb') as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())


def _wait_release(path):
    deadline, waiter = time.monotonic() + 20, threading.Event()
    while True:
        if path.is_symlink():
            raise FaultWorkerError('private_file_required')
        if path.exists():
            _private_file(path)
            return
        remaining = deadline - time.monotonic()
        _require(remaining > 0, 'release_timeout')
        waiter.wait(min(.05, remaining))


def main(argv=None):
    parser = SafeParser(prog='airline_queue_fault_worker.py', description=__doc__)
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
        module, state, index = _instance(path)
        if release is not None and (release.exists() or release.is_symlink()):
            _private_file(release)
        # This opt-in fault process must never inherit framework telemetry.
        for name in ('LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING', 'LANGCHAIN_TRACING'):
            os.environ[name] = 'false'
        from support_workbench.airline_queue import QueueStore
        store = QueueStore(state.path / module.QUEUE_DB)
        worker = 'a10-fault-' + str(os.getpid())
        if args.mode != 'blocked-model':
            claim = store.claim(state.workspace, worker, lease_seconds=args.lease_seconds)
            _require(claim is not None, 'no_queued_run')
            event = 'claimed'
            if args.mode in {'reserve-model', 'reserve-tool'}:
                kind = 'model' if args.mode == 'reserve-model' else 'tool'
                with store.bound(claim):
                    store.reserve(state.workspace, claim['actor_id'], claim['run_id'], kind)
                event = kind + '_reserved'
            _ready(ready, args.mode, claim['run_id'], event)
            os._exit(17)

        from support_workbench.airline.agent_runtime import RagFeedbackFixture
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline_queue_runtime import QueuedAgentController, run_once

        class BlockingFixture(RagFeedbackFixture):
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
                    _ready(ready, args.mode, claim['run_id'], 'model_blocked')
                    _wait_release(release)
                return super().__call__(messages, definitions)

        repository = SQLiteRepository(state.path / 'airline.sqlite3')
        repository.initialize()
        service = AirlineService(repository, workspace=state.workspace)
        controller = QueuedAgentController(service, store, policy_index=index, model_factory=BlockingFixture)
        result = run_once(controller, worker, lease_seconds=args.lease_seconds)
        _require(result is not None, 'no_queued_run')
        _require(result['state'] in _TERMINALS, 'invalid_worker_result')
        print(json.dumps({'status': 'finished', 'code': result['state']}), flush=True)
        return 0
    except FaultWorkerError as error:
        print(json.dumps({'status': 'rejected', 'code': error.code}), flush=True)
        return 2
    except KeyboardInterrupt:
        print('{"status":"rejected","code":"interrupted"}', flush=True)
        return 130
    except Exception:
        print('{"status":"rejected","code":"fault_worker_unavailable"}', flush=True)
        return 2
    finally:
        if controller is not None:
            try: controller.close(wait=True)
            except Exception: pass


if __name__ == '__main__':
    raise SystemExit(main())
