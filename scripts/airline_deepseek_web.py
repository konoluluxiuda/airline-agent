#!/usr/bin/env python3
"""Prepare/check an independent A5 instance; live serving is explicitly gated.

  .venv-airline-agent/bin/python scripts/airline_deepseek_web.py --state runtime/airline-a5-NEW --prepare
  .venv-airline-agent/bin/python scripts/airline_deepseek_web.py --state runtime/airline-a5-NEW --check

Preparation/check never read a provider key, construct a provider, or use the
network. Serving requires BOTH --port (for example 18204) and --enable-live.
Only then is a key read from --key-file (a private direct child of this state)
or DEEPSEEK_API_KEY. No key value is accepted on the command line or printed.
Financial limits are configuration ceilings, not permission to spend money.
"""
from __future__ import annotations

import argparse
import fcntl
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from support_workbench.airline.bootstrap import (
    SetupError, _private_bytes, _private_write, bind_listener, initialize_state,
    load_state, state_path, validate_port,
)
from support_workbench.airline.provider_store import ProviderBudgetError


MARKER = 'deepseek-agent-state.json'
AGENT_DB = 'airline-deepseek-agent.sqlite3'
PROVIDER_DB = 'airline-provider-budget.sqlite3'
MODEL = 'deepseek-flash'
PROVIDER_CONFIG = {'max_attempts': 8, 'max_cost_microusd': 3_000_000,
                   'model': MODEL, 'max_output_tokens': 1024}
FRAMEWORK = {'langchain': '1.3.14', 'langgraph': '1.2.10'}
RESERVED_DEMOS = frozenset({18195, 18198, 18201})
MAX_KEY_LENGTH = 512
MAX_KEY_FILE_BYTES = MAX_KEY_LENGTH + 2  # Optional final CRLF in a private file.


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unknown arguments and invalid option values.
        # A mistakenly pasted key must not be copied into console/log output.
        self.print_usage(sys.stderr)
        self.exit(2, 'airline deepseek arguments invalid; never pass provider key values on the command line\n')


def _json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + '\n').encode()


def proposed_state(value):
    """Reject old directories before reading any state file or provider key."""
    proposed = value if value.is_absolute() else ROOT / value
    if (proposed.parent != ROOT / 'runtime'
            or re.fullmatch(r'airline-a5-[A-Za-z0-9][A-Za-z0-9_-]{0,60}', proposed.name) is None):
        raise SetupError('new_airline_a5_state_required')
    return proposed


def activation_marker(state, index):
    return {'format_version': 1, 'workspace': state.workspace,
            'instance_id': state.metadata['instance_id'],
            'runtime_mode': 'langchain-langgraph-deepseek',
            'provider': 'deepseek', 'model': MODEL,
            'agent_database': AGENT_DB, 'provider_database': PROVIDER_DB,
            'framework': FRAMEWORK, 'financial_limits': PROVIDER_CONFIG,
            'pricing_snapshot_date': '2026-11-15',
            'reservation_per_attempt_microusd': 315802,
            'real_model_configured': True,
            'live_calls_enabled_on_prepare': False,
            'runtime_policy_index_active': True, 'policy_index': index.metadata()}


def _database_signature(path):
    """Only read stable checkpointed ledgers; do not create SQLite sidecars."""
    result = []
    for suffix in ('', '-wal', '-shm', '-journal'):
        item = Path(str(path) + suffix)
        try:
            info = item.lstat()
        except FileNotFoundError:
            if not suffix:
                raise SetupError('agent_database_missing_or_invalid') from None
            result.append((suffix, None))
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise SetupError('agent_database_must_be_private')
        if suffix in {'-wal', '-journal'} and info.st_size:
            raise SetupError('storage_state_busy')
        result.append((suffix, info.st_dev, info.st_ino, info.st_size,
                       info.st_mtime_ns, info.st_ctime_ns))
    return tuple(result)


def check_agent_database(path, workspace):
    """Validate the existing pinned AgentStore schema without initializing it."""
    from support_workbench.airline import agent_store
    before = _database_signature(path)
    connection = None
    try:
        connection = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1',
                                     uri=True, timeout=2, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')
        tables = {row['name'] for row in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if tables != agent_store._TABLES:
            raise SetupError('agent_database_schema_mismatch')
        history = [tuple(row) for row in connection.execute(
            'SELECT version,sha256 FROM airline_agent_schema ORDER BY version')]
        actual = {row['name']: agent_store._normalized_sql(row['sql']) for row in connection.execute(
            "SELECT name,sql FROM sqlite_schema WHERE type IN ('table','index') AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL")}
        if history != [(1, agent_store._SCHEMA_SHA)] or actual != agent_store._EXPECTED_SQL:
            raise SetupError('agent_database_schema_mismatch')
        if ([tuple(row) for row in connection.execute('PRAGMA quick_check')] != [('ok',)]
                or connection.execute('PRAGMA foreign_key_check').fetchone() is not None):
            raise SetupError('agent_database_integrity_failed')
        for table in ('airline_agent_requests', 'airline_agent_runs',
                      'airline_agent_dispatches', 'airline_agent_events'):
            if connection.execute('SELECT 1 FROM ' + table + ' WHERE workspace<>? LIMIT 1',
                                  (workspace,)).fetchone() is not None:
                raise SetupError('agent_database_workspace_mismatch')
        connection.rollback()
    except sqlite3.Error:
        raise SetupError('agent_database_missing_or_invalid') from None
    finally:
        if connection is not None:
            connection.close()
    if _database_signature(path) != before:
        raise SetupError('storage_state_busy')


def checked_state(target, index):
    from support_workbench.airline.provider_store import ProviderBudgetStore
    state = load_state(target)
    try:
        marker = json.loads(_private_bytes(state.path / MARKER))
    except (ValueError, TypeError):
        raise SetupError('deepseek_marker_invalid') from None
    if marker != activation_marker(state, index):
        raise SetupError('deepseek_marker_mismatch')
    check_agent_database(state.path / AGENT_DB, state.workspace)
    # This classmethod refuses missing/corrupt ledgers instead of reconstructing
    # a budget. It does not invoke the ProviderBudgetStore constructor.
    budget = ProviderBudgetStore.check(state.path / PROVIDER_DB,
                                       workspace=state.workspace, **PROVIDER_CONFIG)
    return state, budget


def _validate_key(value):
    if type(value) is not str:
        raise SetupError('dedicated_provider_key_required')
    key = value.strip(' \t\r\n')
    if not 1 <= len(key) <= MAX_KEY_LENGTH or any(not 33 <= ord(char) <= 126 for char in key):
        raise SetupError('dedicated_provider_key_invalid')
    normalized = key.casefold().replace('-', '_')
    body = normalized.removeprefix('sk_')
    if ('{{' in key or '}}' in key or '${' in key
            or key.startswith('<') and key.endswith('>')
            or any(token in normalized for token in ('placeholder', 'your_api', 'your_key', 'your_deepseek',
                                                     'replace_me', 'replace_with', 'insert_key', 'not_a_real'))
            or body in {'api_key', 'deepseek_api_key', 'changeme', 'change_me', 'secret', 'dummy',
                        'test', 'none', 'null', 'example', 'key_here'}
            or re.fullmatch(r'[x.*_]{3,}', body) is not None):
        raise SetupError('dedicated_provider_key_placeholder')
    return key


def read_provider_key(state, key_file=None, *, environ=None):
    """Only the explicit live path calls this; never include values in errors."""
    if key_file is None:
        return _validate_key((os.environ if environ is None else environ).get('DEEPSEEK_API_KEY'))
    proposed = key_file if key_file.is_absolute() else ROOT / key_file
    if proposed.parent != state.path:
        raise SetupError('key_file_must_belong_to_current_a5_state')
    state_path(state.path, must_exist=True)
    descriptor = None
    try:
        descriptor = os.open(proposed, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not 1 <= info.st_size <= MAX_KEY_FILE_BYTES):
            raise SetupError('key_file_must_be_private_small_regular_and_owned')
        with os.fdopen(descriptor, 'rb') as handle:
            descriptor = None
            raw = handle.read(MAX_KEY_FILE_BYTES + 1)
            after = os.fstat(handle.fileno())
        if len(raw) != info.st_size or (info.st_ino, info.st_size, info.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise SetupError('key_file_changed')
        return _validate_key(raw.decode('ascii'))
    except (OSError, UnicodeError):
        raise SetupError('dedicated_provider_key_unavailable') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _host_lock(path):
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_nlink != 1):
            raise SetupError('agent_host_lock_must_be_private')
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SetupError('agent_instance_already_running') from None
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def main(argv=None):
    parser = SafeParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--state', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', action='store_true')
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--port', type=int)
    parser.add_argument('--enable-live', action='store_true')
    parser.add_argument('--key-file', type=Path)
    parser.add_argument('--action-protocol', choices=('native', 'single_action_json'),
                        help='live startup only; default native')
    args = parser.parse_args(argv)
    if args.port is None and args.action_protocol is not None:
        parser.exit(2, '--action-protocol applies only to explicit --port live startup\n')
    if args.port is None and (args.enable_live or args.key_file is not None):
        parser.exit(2, '--enable-live and --key-file apply only to explicit --port startup\n')
    if args.port is not None and not args.enable_live:
        parser.exit(2, 'live serving requires explicit --enable-live; prepare/check do not enable paid calls\n')
    listener, lock_fd, controller = None, None, None
    try:
        target = proposed_state(args.state)
        if args.port is not None:
            validate_port(args.port)
            if args.port in RESERVED_DEMOS:
                raise SetupError('prior_airline_demo_port_reserved')
        if any(version(name) != expected for name, expected in FRAMEWORK.items()):
            raise SetupError('fixed_framework_environment_required')
        from support_workbench.airline.policy_index import PolicyIndex
        from support_workbench.airline.provider_store import ProviderBudgetStore
        index = PolicyIndex.load()
        if args.prepare:
            from support_workbench.airline.agent_store import AgentStore
            state = initialize_state(target)
            AgentStore(state.path / AGENT_DB)
            ProviderBudgetStore(state.path / PROVIDER_DB, workspace=state.workspace, **PROVIDER_CONFIG)
            _private_write(state.path / MARKER, _json(activation_marker(state, index)))
            print(json.dumps({'status': 'prepared', 'state': str(state.path),
                              'runtime_mode': 'langchain-langgraph-deepseek',
                              'model': MODEL, 'live_calls_enabled': False,
                              'credentials_file': str(state.path / 'credentials.json'),
                              'financial_limits': PROVIDER_CONFIG,
                              'provider_calls': 0, 'provider_key_read': False,
                              'policy_index': index.metadata()}, ensure_ascii=False))
            return 0
        # --check performs no lock creation, constructor, migration, recovery,
        # provider import, socket bind or key/environment lookup.
        if args.port is not None:
            validated = state_path(target, must_exist=True)
            lock_fd = _host_lock(validated / 'deepseek-host.lock')
        state, budget = checked_state(target, index)
        if args.check:
            print(json.dumps({'status': 'checked', 'state': str(state.path), 'model': MODEL,
                              'live_calls_enabled': False, 'provider_calls': 0,
                              'provider_key_read': False, 'provider_budget': budget}, ensure_ascii=False))
            return 0
        api_key = read_provider_key(state, args.key_file)
        listener = bind_listener(args.port)
        from support_workbench.airline.repository import SQLiteRepository
        from support_workbench.airline.service import AirlineService
        from support_workbench.airline.agent_store import AgentStore
        from support_workbench.airline.deepseek_runtime import DeepSeekController
        from support_workbench.airline.api import create_app
        import uvicorn
        repository = SQLiteRepository(state.path / 'airline.sqlite3')
        repository.initialize()
        service = AirlineService(repository, workspace=state.workspace)
        store = AgentStore(state.path / AGENT_DB)
        recovered = store.recover(state.workspace)
        provider_store = ProviderBudgetStore(state.path / PROVIDER_DB,
                                              workspace=state.workspace, **PROVIDER_CONFIG)
        controller = DeepSeekController(service, store, provider_store, api_key=api_key,
                                        live_enabled=True, policy_index=index,
                                        action_protocol=args.action_protocol or 'native')
        del api_key
        app = create_app(service, state.token_hashes, agent=controller)
        print(json.dumps({'status': 'starting', 'url': 'http://127.0.0.1:' + str(args.port),
                          'state': str(state.path), 'model': MODEL, 'live_calls_enabled': True,
                          'action_protocol': args.action_protocol or 'native',
                          'recovered_runs': recovered['recovered'],
                          'financial_limits': PROVIDER_CONFIG}), flush=True)
        uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port,
                                     access_log=False, log_level='warning')).run(sockets=[listener])
        return 0
    except SetupError as error:
        parser.exit(2, 'airline deepseek setup failed: ' + str(error) + '\n')
    except ImportError:
        parser.exit(2, 'use the prepared isolated .venv-airline-agent environment\n')
    except ProviderBudgetError as error:
        parser.exit(2, 'airline deepseek ledger check failed: ' + error.code + '\n')
    except Exception:
        # Raw SDK, key, SQLite and configuration exceptions never reach stdout.
        parser.exit(2, 'airline deepseek operation failed; inspect persistent local state before retry\n')
    finally:
        if controller is not None:
            try:
                controller.close()
            except Exception:
                pass
        if listener is not None:
            listener.close()
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == '__main__':
    raise SystemExit(main())
