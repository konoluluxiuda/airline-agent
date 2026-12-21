import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

from contracts import MixedQueryContracts, ROOT
from support_workbench.guard import Ledger
from support_workbench.knowledge import KnowledgeStore
from support_workbench.postgres import PostgresDatabase, PostgresKnowledgeStore, PostgresLedger

sys.path.insert(0, str(ROOT / 'scripts'))
from run_postgres_probe import private_json


class SQLiteQueries(MixedQueryContracts, unittest.TestCase):
    backend = 'sqlite'

    def open_resources(self):
        temporary = tempfile.TemporaryDirectory(prefix='support-query-')
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / 'state.sqlite'
        return KnowledgeStore(path), Ledger(path)


class PostgresQueries(MixedQueryContracts, unittest.TestCase):
    backend = 'postgres'

    def open_resources(self):
        original = Path(os.environ['SUPPORT_TEST_POSTGRES_CONFIG'])
        config = json.loads(original.read_text())
        config['schema'] = 'support_query_' + uuid4().hex
        path = original.parent / (config['schema'] + '.json')
        private_json(path, config)
        self.addCleanup(path.unlink)
        database = PostgresDatabase(path)
        database.migrate()
        return PostgresKnowledgeStore(database), PostgresLedger(database)
