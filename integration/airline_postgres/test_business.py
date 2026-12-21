"""Run the existing airline business acceptance contract on real PostgreSQL.

Explicit opt-in: AIRLINE_A11_CONFIG names this stage's new private JSON with
``dsn`` and ``business_schema``. No default configuration, credential discovery,
SQLite fallback, mocked PostgreSQL, skipped tests, server or model is provided.
Every test strictly creates and later drops only its own random test schema.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import stat
import sys
import unittest
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'tests'))

# Keep the imported TestCase inside a module, so unittest does not discover the
# original SQLite class as another class belonging to this integration module.
import test_airline_business as contracts
from support_workbench.airline.repository import PostgresRepository
from support_workbench.airline.service import AirlineService


def private_config():
    """Read only the explicitly selected private file; never expose its DSN."""
    selected = os.environ.get('AIRLINE_A11_CONFIG')
    if not selected:
        raise RuntimeError('AIRLINE_A11_CONFIG_required')
    descriptor = None
    try:
        path = Path(selected)
        if not path.is_absolute() or any(parent.is_symlink() for parent in (path, *path.parents)):
            raise RuntimeError('airline_a11_private_config_required')
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or not 1 <= info.st_size <= 16_384):
            raise RuntimeError('airline_a11_private_config_required')
        with os.fdopen(descriptor, 'rb') as handle:
            descriptor = None
            body = handle.read(16_385)
        config = json.loads(body)
        dsn, schema = config['dsn'], config['business_schema']
        if (type(dsn) is not str or not 1 <= len(dsn) <= 4096 or not dsn.strip() or '\x00' in dsn
                or type(schema) is not str or re.fullmatch(r'airline_[a-z0-9_]{1,48}', schema) is None):
            raise RuntimeError('airline_a11_config_invalid')
        return {'dsn': dsn, 'business_schema': schema}
    except RuntimeError:
        raise
    except (OSError, TypeError, ValueError, KeyError, UnicodeError):
        raise RuntimeError('airline_a11_config_unavailable_or_invalid') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


class PostgresAirlineBusinessAcceptance(contracts.AirlineBusinessAcceptance):
    """Same source-derived/synthetic contract, actual PG transactions per test."""

    @classmethod
    def setUpClass(cls):
        # Missing setup is a failure, not a skip or a passing SQLite substitute.
        cls._config = private_config()
        super().setUpClass()

    def setUp(self):
        self.schema = 'airline_test_' + uuid4().hex
        self._dsn = self._config['dsn']
        self._schema_created = False
        self._create_schema()
        self.addCleanup(self._drop_schema)
        self.repository = PostgresRepository(self._dsn, self.schema)
        self.now = 1_800_000_000.0
        self.service = AirlineService(self.repository, clock=lambda: self.now)
        self.service.seed_snapshot(copy.deepcopy(self.source_subset), self.policy, self.actors)

    def _create_schema(self):
        try:
            import psycopg
            from psycopg import sql
            with psycopg.connect(self._dsn, connect_timeout=3,
                    options='-c statement_timeout=5000 -c lock_timeout=2000') as connection:
                # No IF NOT EXISTS: collision/failure must never authorize a
                # later cleanup to delete a schema that this test did not make.
                connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(self.schema)))
            self._schema_created = True
        except ImportError:
            raise RuntimeError('airline_a11_postgres_driver_required') from None
        except Exception:
            raise RuntimeError('airline_a11_test_schema_create_failed') from None

    def _drop_schema(self):
        if not self._schema_created:
            return
        if re.fullmatch(r'airline_test_[a-f0-9]{32}', self.schema) is None:
            raise RuntimeError('airline_a11_cleanup_scope_invalid')
        try:
            import psycopg
            from psycopg import sql
            with psycopg.connect(self._dsn, connect_timeout=3,
                    options='-c statement_timeout=5000 -c lock_timeout=2000') as connection:
                connection.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(self.schema)))
            self._schema_created = False
        except Exception:
            # Cleanup remains a failing test and never logs conninfo or DSN.
            raise RuntimeError('airline_a11_test_schema_cleanup_failed') from None

    def test_committed_receipt_and_replay_survive_repository_reopen(self):
        _, quote = self.confirmed()
        receipt = self.submit(quote, 'persistent-operation')
        reopened_repository = PostgresRepository(self._dsn, self.schema)
        reopened_repository.initialize()
        reopened = AirlineService(reopened_repository, clock=lambda: self.now)
        self.assertEqual(reopened.get_receipt(self.actor(), receipt['receipt_id']), receipt)
        replay = self.submit(quote, 'persistent-operation', reopened)
        self.assertEqual(replay['receipt_id'], receipt['receipt_id'])
        self.assertTrue(replay['replayed'])


if __name__ == '__main__':
    unittest.main()
