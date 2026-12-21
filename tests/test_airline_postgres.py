"""A11 server-free PostgreSQL adapter boundaries, not database acceptance.

Only synthetic connection strings and isolated fake connection failures are
used here. Actual PostgreSQL locking, clocks and process concurrency belong to
the separate integration suite; these tests must never contact a server.
"""
from contextlib import contextmanager
import builtins
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from support_workbench.airline.agent_store import AgentStoreError
import support_workbench.airline_postgres as postgres


DSN = 'host=/tmp/airline-a11-boundary-never-connect port=55432 dbname=airline user=airline'
SCHEMA = 'airline_q_boundary'
BAIT = 'password=private_password_bait actor=private_actor_bait host=/private/path_bait'


@contextmanager
def offline_only():
    """Refuse sockets and accidental reads of any application instance/secret."""
    originals = builtins.open, io.open

    def opened(original, file, *args, **kwargs):
        if not isinstance(file, int):
            path = Path(os.fsdecode(os.fspath(file))).absolute()
            if ('runtime' in path.parts or path.name in {'credentials.json', '.env'}
                    or path.name.startswith('.env.') or path.suffix == '.key'):
                raise AssertionError('postgres_boundary_forbidden_instance_or_secret')
        return original(file, *args, **kwargs)

    with patch.object(builtins, 'open', lambda f, *a, **k: opened(originals[0], f, *a, **k)), \
         patch.object(io, 'open', lambda f, *a, **k: opened(originals[1], f, *a, **k)), \
         patch.object(socket, 'socket', side_effect=AssertionError('postgres_boundary_network_forbidden')), \
         patch.object(socket, 'create_connection', side_effect=AssertionError('postgres_boundary_network_forbidden')):
        yield


class DriverFailure(Exception):
    def __init__(self, message=BAIT, *, sqlstate=None):
        self.sqlstate = sqlstate
        super().__init__(message)


class AirlinePostgresBoundaries(unittest.TestCase):
    def setUp(self):
        guard = offline_only()
        guard.__enter__()
        self.addCleanup(guard.__exit__, None, None, None)

    def assert_invalid_before_driver(self, code, *, dsn=DSN, schema=SCHEMA, create=False):
        with patch.object(postgres, '_load_driver', side_effect=AssertionError('driver_must_not_load')) as load:
            with self.assertRaises(AgentStoreError) as raised:
                postgres.PostgresQueueStore(dsn, schema, create=create)
        self.assertEqual(raised.exception.code, code)
        load.assert_not_called()

    def assert_safe_failure(self, error, code):
        self.assertEqual(error.code, code)
        self.assertEqual(str(error), code)
        rendered = ''.join(traceback.format_exception(error))
        for marker in ('private_password_bait', 'private_actor_bait', '/private/path_bait'):
            self.assertNotIn(marker, rendered)
            self.assertNotIn(marker, repr(error))

    def test_import_is_available_without_loading_postgres_driver(self):
        program = '''import builtins, sys
sys.modules['psycopg'] = None
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'psycopg' or name.startswith('psycopg.'):
        raise AssertionError('eager_driver_import')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import support_workbench.airline_postgres
print('lazy_import_ok')
'''
        result = subprocess.run([sys.executable, '-B', '-c', program], cwd=ROOT,
                                env={'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(ROOT / 'src'),
                                     'PYTHONDONTWRITEBYTECODE': '1'},
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'lazy_import_ok')

    def test_schema_is_strict_and_rejected_before_driver_or_connection(self):
        values = (None, False, 7, b'airline_q_valid', '', 'airline_q_', 'public',
                  'airline_q_Upper', 'airline_q_has-dash', 'airline_q_ok.other',
                  'airline_q_x; DROP SCHEMA public', 'airline_q_ok\n',
                  'airline_q_' + 'x' * 41)
        for value in values:
            with self.subTest(schema=value):
                self.assert_invalid_before_driver('invalid_airline_queue_schema', schema=value)

    def test_dsn_requires_explicit_text_before_driver(self):
        values = (None, False, 7, b'host=/tmp/unused', {}, [], '', '   ',
                  'host=/tmp/unused\x00password=private_password_bait')
        for value in values:
            with self.subTest(dsn=type(value).__name__):
                self.assert_invalid_before_driver('explicit_postgres_dsn_required', dsn=value)

    def test_create_requires_real_bool_before_driver(self):
        for value in (None, 0, 1, 'true', 'false', [], {}):
            with self.subTest(create=repr(value)):
                self.assert_invalid_before_driver('invalid_create_flag', create=value)

    def test_missing_driver_is_safe_and_does_not_fall_back_to_another_store(self):
        with patch.dict(sys.modules, {'psycopg': None}):
            with self.assertRaises(AgentStoreError) as raised:
                postgres.PostgresQueueStore(DSN, SCHEMA)
        self.assert_safe_failure(raised.exception, 'postgres_driver_unavailable')

    def test_connect_failure_is_redacted_and_never_retried(self):
        driver = SimpleNamespace(Error=DriverFailure,
                                 connect=Mock(side_effect=DriverFailure()))
        with patch.object(postgres, '_load_driver', return_value=driver):
            with self.assertRaises(AgentStoreError) as raised:
                postgres.PostgresQueueStore(DSN, SCHEMA)
        self.assert_safe_failure(raised.exception, 'store_unavailable')
        self.assertEqual(driver.connect.call_count, 1)

    def test_retryable_sqlstates_are_reported_busy_without_automatic_retry(self):
        for sqlstate in ('55P03', '40P01', '40001'):
            with self.subTest(sqlstate=sqlstate):
                driver = SimpleNamespace(Error=DriverFailure,
                                         connect=Mock(side_effect=DriverFailure(sqlstate=sqlstate)))
                with patch.object(postgres, '_load_driver', return_value=driver):
                    with self.assertRaises(AgentStoreError) as raised:
                        postgres.PostgresQueueStore(DSN, SCHEMA)
                self.assert_safe_failure(raised.exception, 'store_busy')
                self.assertEqual(driver.connect.call_count, 1)

    def test_row_bridge_preserves_value_iteration_and_named_safe_projection(self):
        row = postgres._PGRow(('models', 'state', 'finished_at'), (2, 'leased', None))
        self.assertEqual(row[0], 2)
        self.assertEqual(row['state'], 'leased')
        self.assertIsNone(row[2])
        self.assertEqual(tuple(row), (2, 'leased', None))
        self.assertEqual(list(row.keys()), ['models', 'state', 'finished_at'])
        projected = dict(row)
        self.assertEqual(projected, {'models': 2, 'state': 'leased', 'finished_at': None})
        projected['models'] = 99
        self.assertEqual(row['models'], 2)
        with self.assertRaises((KeyError, IndexError)):
            row['not_a_column']

    def test_parameter_bridge_never_interpolates_user_values_into_sql(self):
        raw_cursor = SimpleNamespace(description=[SimpleNamespace(name='models')],
                                     fetchone=Mock(return_value=(2,)))
        raw = SimpleNamespace(execute=Mock(return_value=raw_cursor))
        cursor = postgres._PGConnection(raw).execute(
            'SELECT models FROM airline_agent_runs WHERE request_id=?', (BAIT,))
        sql, values = raw.execute.call_args.args
        self.assertNotIn(BAIT, sql)
        self.assertIn('request_id=%s', sql)
        self.assertEqual(tuple(values), (BAIT,))
        self.assertEqual(cursor.fetchone()['models'], 2)

    def test_schema_open_never_creates_missing_schema_or_replaces_existing_one(self):
        for exists, create, code in ((False, False, 'store_schema_missing'),
                                     (True, True, 'store_schema_exists')):
            with self.subTest(exists=exists, create=create):
                cursor = SimpleNamespace(description=[SimpleNamespace(name='exists')],
                                         fetchone=Mock(return_value=(1,) if exists else None))
                raw = SimpleNamespace(execute=Mock(return_value=cursor), commit=Mock(),
                                      rollback=Mock(), close=Mock())
                driver = SimpleNamespace(Error=DriverFailure, connect=Mock(return_value=raw))
                with patch.object(postgres, '_load_driver', return_value=driver):
                    with self.assertRaises(AgentStoreError) as raised:
                        postgres.PostgresQueueStore(DSN, SCHEMA, create=create)
                self.assert_safe_failure(raised.exception, code)
                driver.connect.assert_called_once()
                raw.commit.assert_not_called()
                raw.rollback.assert_called_once()
                raw.close.assert_called_once()
                self.assertTrue(all(call.args[0].lstrip().upper().startswith('SELECT ')
                                    for call in raw.execute.call_args_list))

    def test_unknown_commit_failure_closes_connection_clears_context_and_never_retries(self):
        # Skip only startup catalog I/O; transaction control is the real adapter.
        # No fake SQL engine or business state is used in this boundary check.
        with patch.object(postgres.PostgresQueueStore, '_initialize_postgres', return_value=None):
            store = postgres.PostgresQueueStore(DSN, SCHEMA)
        store._initialized = True
        cursor = SimpleNamespace(description=())
        raw = SimpleNamespace(execute=Mock(return_value=cursor),
                              commit=Mock(side_effect=DriverFailure()),
                              rollback=Mock(), close=Mock())
        driver = SimpleNamespace(Error=DriverFailure, connect=Mock(return_value=raw))
        with patch.object(postgres, '_load_driver', return_value=driver), \
             patch.object(store, '_validate_schema', return_value='synthetic_catalog'):
            with self.assertRaises(AgentStoreError) as raised:
                with store._transaction() as connection:
                    self.assertIsNotNone(store._pg_local.raw)
                    connection.execute('SELECT 1')
        self.assert_safe_failure(raised.exception, 'store_unavailable')
        driver.connect.assert_called_once()
        raw.commit.assert_called_once()
        self.assertGreaterEqual(raw.rollback.call_count, 1)
        raw.close.assert_called_once()
        self.assertIsNone(store._pg_local.raw)

    def test_controller_rejects_non_postgres_store_before_parent_initialization(self):
        invalid_stores = (None, object(), object.__new__(postgres.QueueStore),
                          SimpleNamespace(schema=SCHEMA, clock=lambda: 0))
        with patch.object(postgres.QueuedAgentController, '__init__',
                          side_effect=AssertionError('parent_controller_must_not_initialize')) as parent, \
             patch.object(postgres, '_load_driver',
                          side_effect=AssertionError('driver_must_not_load')) as driver, \
             patch.object(builtins, 'open', side_effect=AssertionError('file_access_forbidden')), \
             patch.object(io, 'open', side_effect=AssertionError('file_access_forbidden')):
            for store in invalid_stores:
                with self.subTest(store_type=type(store).__name__):
                    with self.assertRaises(AgentStoreError) as raised:
                        postgres.PostgresQueuedAgentController(object(), store)
                    self.assertEqual(raised.exception.code, 'postgres_queue_store_required')
                    self.assertEqual(str(raised.exception), 'postgres_queue_store_required')
        parent.assert_not_called()
        driver.assert_not_called()


if __name__ == '__main__':
    unittest.main()
