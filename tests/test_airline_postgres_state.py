"""A12 private-file and configuration boundaries, without any PG connection.

Every file belongs to this test's temporary project. Public source seeding and
database acceptance are separate checks; no old instance, key or service is used.
"""
from contextlib import ExitStack, contextmanager
import builtins
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from support_workbench.airline.bootstrap import SetupError
import support_workbench.airline_postgres_state as state


APP_DSN = ('host=127.0.0.1 port=55432 dbname=airline '
           'user=airline_app password=synthetic_app_password')
PROVISION_DSN = ('host=127.0.0.1 port=55432 dbname=airline '
                 'user=airline_provision password=synthetic_provision_password')
PRIVATE_BAIT = 'private_config_value_must_never_be_echoed'


class AirlinePostgresStateBoundaries(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='airline-a12-state-boundary-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'project'
        self.root.mkdir(mode=0o700)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        self.path = self.runtime / 'airline-a12-test'
        self.config = {'format_version': 1, 'dsn': APP_DSN,
                       'business_schema': 'airline_a12_test',
                       'queue_schema': 'airline_q_a12_test'}
        self.config_path = self.root / 'app-config.json'
        self.provision_path = self.root / 'provision-config.json'
        self.write_json(self.config_path, self.config)
        self.write_json(self.provision_path, {'format_version': 1, 'dsn': PROVISION_DSN})
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        self.contexts.enter_context(patch.object(state, 'PROJECT_ROOT', self.root))
        self.contexts.enter_context(patch.object(state, 'RUNTIME_ROOT', self.runtime))
        # Never inherit libpq configuration, provider values or a home directory.
        self.contexts.enter_context(patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}, clear=True))
        self.contexts.enter_context(patch.object(socket, 'socket',
                                               side_effect=AssertionError('postgres_state_network_forbidden')))
        self.contexts.enter_context(patch.object(socket, 'create_connection',
                                               side_effect=AssertionError('postgres_state_network_forbidden')))
        original_builtin, original_io = builtins.open, io.open

        def opened(original, file, *args, **kwargs):
            if not isinstance(file, int):
                p = Path(os.fsdecode(os.fspath(file))).absolute()
                if not p.is_relative_to(Path(self.temporary.name)) and (
                        'runtime' in p.parts or p.name in {'credentials.json', '.env'}
                        or p.name.startswith('.env.') or p.suffix == '.key'):
                    raise AssertionError('postgres_state_forbidden_old_instance_or_key')
            return original(file, *args, **kwargs)

        self.contexts.enter_context(patch.object(builtins, 'open',
            lambda f, *a, **k: opened(original_builtin, f, *a, **k)))
        self.contexts.enter_context(patch.object(io, 'open',
            lambda f, *a, **k: opened(original_io, f, *a, **k)))

    @staticmethod
    def write_json(path, value):
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'w') as output:
            json.dump(value, output)

    def rejected(self, operation):
        with self.assertRaises(SetupError) as raised:
            operation()
        self.assertNotIn(PRIVATE_BAIT, str(raised.exception))
        self.assertNotIn('synthetic_app_password', str(raised.exception))
        self.assertNotIn('synthetic_provision_password', str(raised.exception))
        return str(raised.exception)

    @contextmanager
    def synthetic_database(self, *, provision_error=None):
        """Replace connection boundaries only; private state files remain real."""
        db = {'reservations': {order: {'user_id': 'synthetic-owner-' + alias}
                               for alias, order in state.DEMO_ORDERS.items()}}
        policy, license_bytes = 'synthetic public policy fixture', b'synthetic public license fixture'
        provenance = {'synthetic_public_source_fixture': True}
        index = Mock()
        index.metadata.return_value = {'synthetic_index_fixture': True}
        tx = Mock()
        tx.get.return_value = {'data': {'active': True, 'policy_version': state.POLICY_VERSION,
                                       'sha256': state.POLICY_SHA256, 'text': policy}}

        @contextmanager
        def transaction(_workspace):
            yield tx

        repository = Mock()
        repository.transaction.side_effect = transaction
        store = Mock()
        store._catalog_sha256 = 'c' * 64
        catalogs = {'business_catalog_sha256': 'b' * 64, 'queue_catalog_sha256': 'c' * 64}
        with ExitStack() as stack:
            stack.enter_context(patch.object(state, 'validate_sources',
                return_value=(db, policy, license_bytes, provenance)))
            stack.enter_context(patch.object(state, 'SOURCE_FILES', {
                **state.SOURCE_FILES,
                'license': {**state.SOURCE_FILES['license'],
                            'sha256': hashlib.sha256(license_bytes).hexdigest()}}))
            provision = stack.enter_context(patch.object(state, 'provision_database',
                return_value=catalogs, side_effect=provision_error))
            roles = stack.enter_context(patch.object(state, 'validate_runtime_role'))
            repository_ctor = stack.enter_context(patch.object(state, 'RuntimePostgresRepository',
                return_value=repository))
            store_ctor = stack.enter_context(patch.object(state, 'PostgresQueueStore', return_value=store))
            yield SimpleNamespace(index=index, provision=provision, roles=roles,
                                  repository=repository, repository_ctor=repository_ctor,
                                  store=store, store_ctor=store_ctor, tx=tx)

    def initialize(self, boundaries):
        return state.initialize_state(self.path, self.config_path, self.provision_path,
                                      index=boundaries.index)

    def snapshot(self):
        return {p.name: (p.stat().st_mode & 0o777, p.stat().st_mtime_ns,
                         hashlib.sha256(p.read_bytes()).hexdigest())
                for p in self.path.iterdir() if p.is_file()}

    def test_only_explicit_five_field_dsn_is_accepted_and_purely_parsed(self):
        parsed = state.validate_dsn(APP_DSN)
        self.assertEqual(parsed, {'host': '127.0.0.1', 'port': '55432', 'dbname': 'airline',
                                  'user': 'airline_app', 'password': 'synthetic_app_password'})
        self.assertEqual(state.validate_dsn(APP_DSN.replace('127.0.0.1', str(self.root)))['host'],
                         str(self.root))

    def test_libpq_quoting_and_backslash_values_do_not_become_extra_keys(self):
        value = (r"host=127.0.0.1 port=55432 dbname=airline user=airline_app "
                 r"password='quoted \' and \\ value'")
        self.assertEqual(state.validate_dsn(value)['password'], "quoted ' and \\ value")

    def test_dsn_rejects_implicit_external_duplicate_and_remote_settings(self):
        invalid = (None, False, {}, b'host=127.0.0.1', '',
                   'postgresql://user:password@127.0.0.1/airline',
                   APP_DSN.replace('host=127.0.0.1 ', ''),
                   APP_DSN.replace(' password=synthetic_app_password', ''),
                   APP_DSN + ' user=other', APP_DSN + ' service=' + PRIVATE_BAIT,
                   APP_DSN + ' passfile=/' + PRIVATE_BAIT,
                   APP_DSN + ' options=-csearch_path=public',
                   APP_DSN.replace('127.0.0.1', 'localhost'),
                   APP_DSN.replace('127.0.0.1', '192.0.2.10'),
                   APP_DSN.replace('127.0.0.1', 'relative/socket'),
                   APP_DSN.replace('55432', '7896'),
                   APP_DSN.replace('55432', '65536'),
                   APP_DSN + '\x00' + PRIVATE_BAIT)
        for value in invalid:
            with self.subTest(value_type=type(value).__name__):
                self.rejected(lambda value=value: state.validate_dsn(value))

    def test_libpq_environment_defaults_are_rejected_without_reading_files(self):
        for name in ('PGHOST', 'PGPASSWORD', 'PGSERVICE', 'PGSERVICEFILE', 'PGPASSFILE'):
            with self.subTest(environment_name=name), patch.dict(os.environ, {name: PRIVATE_BAIT}):
                self.assertEqual(self.rejected(lambda: state.validate_dsn(APP_DSN)),
                                 'postgres_environment_not_allowed')

    def test_app_and_provision_configs_have_distinct_strict_shapes(self):
        config = state.read_config(self.config_path)
        self.assertEqual(config['business_schema'], 'airline_a12_test')
        self.assertEqual(config['queue_schema'], 'airline_q_a12_test')
        self.assertEqual(state.read_config(self.provision_path, provision=True)['dsn'], PROVISION_DSN)
        self.rejected(lambda: state.read_config(self.config_path, provision=True))
        self.rejected(lambda: state.read_config(self.provision_path))

    def test_config_type_schema_and_unknown_keys_fail_closed(self):
        invalid = ([], None, self.config | {'format_version': True},
                   self.config | {'format_version': 2}, self.config | {'dsn': {}},
                   self.config | {'business_schema': 'public'},
                   self.config | {'business_schema': 'airline_a12_'},
                   self.config | {'business_schema': 'airline_a12_' + 'x' * 33},
                   self.config | {'queue_schema': 'airline_q_old'},
                   self.config | {'unexpected': PRIVATE_BAIT})
        for number, value in enumerate(invalid):
            with self.subTest(case=number):
                path = self.root / ('bad-' + str(number) + '.json')
                self.write_json(path, value)
                self.rejected(lambda path=path: state.read_config(path))

    def test_private_config_rejects_public_mode_leaf_symlink_and_hardlink(self):
        self.config_path.chmod(0o640)
        self.rejected(lambda: state.read_config(self.config_path))
        self.config_path.chmod(0o600)
        link = self.root / 'symlink-config.json'
        link.symlink_to(self.config_path)
        self.rejected(lambda: state.read_config(link))
        hardlink = self.root / 'hardlink-config.json'
        os.link(self.config_path, hardlink)
        self.rejected(lambda: state.read_config(hardlink))
        self.rejected(lambda: state.read_config(self.config_path))

    def test_private_config_rejects_symlink_in_any_parent(self):
        actual = self.root / 'real-config-dir'
        actual.mkdir(mode=0o700)
        self.write_json(actual / 'app.json', self.config)
        alias = self.root / 'config-dir-alias'
        alias.symlink_to(actual, target_is_directory=True)
        self.rejected(lambda: state.read_config(alias / 'app.json'))

    def test_missing_directory_and_invalid_json_errors_do_not_echo_contents(self):
        self.rejected(lambda: state.read_config(self.root / 'missing.json'))
        self.rejected(lambda: state.read_config(self.root))
        path = self.root / 'malformed.json'
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'w') as output:
            output.write('{"private": "' + PRIVATE_BAIT)
        self.rejected(lambda: state.read_config(path))

    def test_state_path_refuses_prior_modes_traversal_and_non_direct_children(self):
        values = (self.runtime / 'airline-a1-old', self.runtime / 'airline-a5-old',
                  self.runtime / 'airline-a9-old', self.runtime / 'support-old',
                  self.root / 'airline-a12-outside',
                  self.runtime / 'airline-a12-a' / '..' / 'airline-a12-b',
                  self.path / 'nested', None)
        for value in values:
            with self.subTest(value_type=type(value).__name__):
                self.rejected(lambda value=value: state.state_path(value))
        self.assertEqual(state.state_path(self.path), self.path)

    def test_state_directory_must_be_private_and_not_a_symlink(self):
        self.path.mkdir(mode=0o755)
        self.rejected(lambda: state.state_path(self.path, must_exist=True))
        self.path.chmod(0o700)
        self.assertEqual(state.state_path(self.path, must_exist=True), self.path)
        alias = self.runtime / 'airline-a12-alias'
        alias.symlink_to(self.path, target_is_directory=True)
        self.rejected(lambda: state.state_path(alias, must_exist=True))

    def test_state_runtime_parent_is_not_created_implicitly(self):
        self.runtime.rmdir()
        self.rejected(lambda: state.state_path(self.path))
        self.assertFalse(self.runtime.exists())
        self.assertEqual(state.state_path(self.path, create_runtime=True), self.path)
        self.assertTrue(self.runtime.is_dir())
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o700)

    def test_state_repr_does_not_expose_config_or_authentication_hashes(self):
        value = state.PostgresState(self.path, 'synthetic-workspace', {'instance_id': 'a' * 32},
                                    {'private_token_hash_bait': 'synthetic-actor'},
                                    self.config | {'dsn': PRIVATE_BAIT})
        rendered = repr(value)
        self.assertNotIn(PRIVATE_BAIT, rendered)
        self.assertNotIn('private_token_hash_bait', rendered)
        self.assertNotIn('synthetic_app_password', rendered)

    def test_init_writes_only_new_private_state_and_never_persists_provision_secret(self):
        with self.synthetic_database() as boundaries:
            result = self.initialize(boundaries)
            self.assertEqual(result.path, self.path)
            self.assertEqual(set(self.snapshot()), {state.CONFIG_FILE, state.CREDENTIALS_FILE,
                                                   state.STATE_FILE, state.LICENSE_FILE})
            for path in self.path.iterdir():
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                body = path.read_text()
                self.assertNotIn('synthetic_provision_password', body)
                self.assertNotIn(self.provision_path.name, body)
            metadata = json.loads((self.path / state.STATE_FILE).read_text())
            self.assertNotIn('synthetic_app_password', json.dumps(metadata))
            self.assertEqual(metadata['config_sha256'],
                             hashlib.sha256((self.path / state.CONFIG_FILE).read_bytes()).hexdigest())
            self.assertIs(metadata['business_queue_atomic'], False)
            self.assertIs(metadata['real_model_configured'], False)
            boundaries.provision.assert_called_once()
            self.assertEqual(state.validate_dsn(boundaries.provision.call_args.args[0]['dsn'])['user'],
                             'airline_app')
            self.assertEqual(state.validate_dsn(boundaries.provision.call_args.args[1]['dsn'])['user'],
                             'airline_provision')

    def test_load_only_reads_selected_state_uses_app_identity_and_never_provisions(self):
        with self.synthetic_database() as boundaries:
            self.initialize(boundaries)
            before = self.snapshot()
            boundaries.provision.reset_mock()
            boundaries.roles.reset_mock()
            boundaries.repository_ctor.reset_mock()
            boundaries.store_ctor.reset_mock()
            boundaries.tx.get.reset_mock()
            with patch.object(state, '_private_bytes', wraps=state._private_bytes) as reads:
                result = state.load_state(self.path, index=boundaries.index)
            self.assertEqual(self.snapshot(), before)
            boundaries.provision.assert_not_called()
            boundaries.roles.assert_called_once()
            boundaries.repository.initialize.assert_called()
            self.assertEqual(boundaries.repository_ctor.call_args.args[:2],
                             (APP_DSN, self.config['business_schema']))
            self.assertEqual(boundaries.store_ctor.call_args.args,
                             (APP_DSN, self.config['queue_schema']))
            self.assertNotIn('create', boundaries.store_ctor.call_args.kwargs)
            boundaries.tx.get.assert_called_once_with('policy', 'active')
            self.assertEqual(set(Path(call.args[0]) for call in reads.call_args_list),
                             {self.path / name for name in (state.STATE_FILE, state.CONFIG_FILE,
                                                          state.CREDENTIALS_FILE, state.LICENSE_FILE)})
            self.assertIs(result.repository, boundaries.repository)
            self.assertIs(result.store, boundaries.store)

    def test_wrong_marker_scope_or_activation_is_rejected_before_database_access(self):
        with self.synthetic_database() as boundaries:
            self.initialize(boundaries)
            marker = self.path / state.STATE_FILE
            original = json.loads(marker.read_text())
            for name, value in (('kind', 'airline-a9-local'), ('workspace', 'another-workspace'),
                                ('storage_mode', 'sqlite-reference'),
                                ('runtime_mode', 'old-fixture'), ('policy_index', {}),
                                ('business_catalog_sha256', 'invalid')):
                with self.subTest(field=name):
                    marker.write_text(json.dumps(original | {name: value}))
                    before = self.snapshot()
                    boundaries.roles.reset_mock()
                    boundaries.repository_ctor.reset_mock()
                    boundaries.store_ctor.reset_mock()
                    self.rejected(lambda: state.load_state(self.path, index=boundaries.index))
                    boundaries.roles.assert_not_called()
                    boundaries.repository_ctor.assert_not_called()
                    boundaries.store_ctor.assert_not_called()
                    self.assertEqual(self.snapshot(), before)

    def test_changed_private_runtime_config_fails_hash_binding_before_database(self):
        with self.synthetic_database() as boundaries:
            self.initialize(boundaries)
            path = self.path / state.CONFIG_FILE
            config = json.loads(path.read_text())
            config['dsn'] = APP_DSN.replace('synthetic_app_password', 'different_synthetic_password')
            path.write_text(json.dumps(config))
            before = self.snapshot()
            boundaries.roles.reset_mock()
            boundaries.store_ctor.reset_mock()
            self.assertEqual(self.rejected(lambda: state.load_state(self.path, index=boundaries.index)),
                             'postgres_state_marker_mismatch')
            boundaries.roles.assert_not_called()
            boundaries.store_ctor.assert_not_called()
            self.assertEqual(self.snapshot(), before)

    def test_duplicate_authentication_tokens_cannot_merge_two_actors(self):
        with self.synthetic_database() as boundaries:
            self.initialize(boundaries)
            path = self.path / state.CREDENTIALS_FILE
            credentials = json.loads(path.read_text())
            accounts = list(credentials['accounts'].values())
            accounts[1]['token'] = accounts[0]['token']
            path.write_text(json.dumps(credentials))
            boundaries.roles.reset_mock()
            self.assertEqual(self.rejected(lambda: state.load_state(self.path, index=boundaries.index)),
                             'postgres_state_duplicate_token')
            boundaries.roles.assert_not_called()

    def test_failed_provision_has_no_ready_marker_and_cannot_reinitialize_partial_state(self):
        with self.synthetic_database(provision_error=SetupError('postgres_operation_unavailable')) as boundaries:
            self.assertEqual(self.rejected(lambda: self.initialize(boundaries)),
                             'postgres_operation_unavailable')
            self.assertTrue(self.path.is_dir())
            self.assertFalse((self.path / state.STATE_FILE).exists())
            before = self.snapshot()
            self.assertEqual(self.rejected(lambda: self.initialize(boundaries)),
                             'state_already_exists_init_refused')
            self.assertEqual(self.snapshot(), before)
            boundaries.provision.assert_called_once()
            boundaries.repository_ctor.assert_not_called()
            self.rejected(lambda: state.load_state(self.path, index=boundaries.index))
            self.assertEqual(self.snapshot(), before)

    def test_member_lock_adapter_only_maps_exact_internal_template_and_preserves_parameters(self):
        fixed = ('SELECT role,owner_id,active FROM airline_members '
                 'WHERE workspace=? AND actor_id=? FOR UPDATE')
        parameters = (PRIVATE_BAIT, 'synthetic-actor')
        delegated = Mock(return_value='synthetic-cursor')
        with patch.object(state.PostgresRepository, '_executor', return_value=delegated):
            execute = state.RuntimePostgresRepository._executor(object(), object())
        self.assertEqual(execute(fixed, parameters), 'synthetic-cursor')
        delegated.assert_called_once_with(
            'SELECT role,owner_id,active FROM ' + state.MEMBER_LOCK_FUNCTION + '(?,?)', parameters)
        self.assertNotIn(PRIVATE_BAIT, delegated.call_args.args[0])
        for query in (fixed + ' ', fixed.replace(' FOR UPDATE', ''),
                      fixed.lower(), 'SELECT data_json FROM airline_entities WHERE id=?'):
            with self.subTest(template_length=len(query)):
                delegated.reset_mock()
                execute(query, parameters)
                delegated.assert_called_once_with(query, parameters)


if __name__ == '__main__':
    unittest.main()
