"""A12 CLI boundaries with owned files and mocked service/PG/network edges.

This is not API/worker deployment acceptance. No database, provider, existing
runtime or listening socket is opened. Real flock checks use only owned files.
"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from support_workbench.airline.bootstrap import SetupError
from support_workbench.airline.agent_store import AgentStoreError
from support_workbench.airline.repository import StorageUnavailable
from support_workbench.airline.policy_index import PolicyIndex
import support_workbench.airline_postgres_state as pgstate


PRIVATE_BAIT = 'private_dsn_actor_password_must_not_be_echoed'
APP_DSN = ('host=127.0.0.1 port=55432 dbname=airline '
           'user=airline_app password=synthetic_app_password')


class AirlinePostgresWebBoundaries(unittest.TestCase):
    FLAGS = ('--postgres', '--agent-fixture', '--policy-index')

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            'airline_a12_web_boundary_cli', PROJECT / 'scripts/airline_postgres_web.py')
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='airline-a12-web-boundary-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'project'
        self.root.mkdir(mode=0o700)
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir(mode=0o700)
        self.path = self.runtime / 'airline-a12-cli-test'
        self.config_path = self.root / 'app-config.json'
        self.provision_path = self.root / 'provision-config.json'
        self.config = {'format_version': 1, 'dsn': APP_DSN,
                       'business_schema': 'airline_a12_test', 'queue_schema': 'airline_q_a12_test'}
        self.state = pgstate.PostgresState(self.path, 'airline-a12-' + 'a' * 32,
            {'instance_id': 'a' * 32}, {'synthetic_private_token_hash': 'synthetic-actor'},
            self.config, Mock(), Mock())
        self.index = Mock()
        self.index.metadata.return_value = {'synthetic_index_fixture': True}
        self.owned_fds = []
        self.addCleanup(self.close_owned_fds)
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        self.contexts.enter_context(patch.object(self.cli, 'ROOT', self.root))
        self.contexts.enter_context(patch.object(pgstate, 'PROJECT_ROOT', self.root))
        self.contexts.enter_context(patch.object(pgstate, 'RUNTIME_ROOT', self.runtime))
        self.contexts.enter_context(patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}, clear=True))
        self.contexts.enter_context(patch.object(socket, 'socket',
            side_effect=AssertionError('postgres_web_network_forbidden')))
        self.contexts.enter_context(patch.object(socket, 'create_connection',
            side_effect=AssertionError('postgres_web_network_forbidden')))

    def close_owned_fds(self):
        for descriptor, identity in self.owned_fds:
            try:
                info = os.fstat(descriptor)
            except OSError:
                continue
            if (info.st_dev, info.st_ino) == identity:
                os.close(descriptor)

    def owned_lock(self, _state):
        path = self.root / ('owned-lock-' + str(len(self.owned_fds)))
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        info = os.fstat(descriptor)
        self.owned_fds.append((descriptor, (info.st_dev, info.st_ino)))
        return descriptor

    def invoke(self, command, *extra, flags=None, path=None, init_configs=True,
               job=None, load_error=None, worker_error=None, server_error=None,
               framework_error=None, close_error=None, listener_close_error=None):
        selected = self.path if path is None else path
        if command != 'init' and selected == self.path:
            self.path.mkdir(mode=0o700, exist_ok=True)
        argv = [command, '--state', str(selected),
                *(self.FLAGS if flags is None else flags)]
        if command == 'init' and init_configs:
            argv += ['--config', str(self.config_path), '--provision-config', str(self.provision_path)]
        argv += list(extra)
        output, error = io.StringIO(), io.StringIO()
        with ExitStack() as stack:
            framework = stack.enter_context(patch.object(self.cli, '_framework', side_effect=framework_error))
            index = stack.enter_context(patch.object(PolicyIndex, 'load', return_value=self.index))
            initialize = stack.enter_context(patch.object(self.cli, 'initialize_state', return_value=self.state))
            load = stack.enter_context(patch.object(self.cli, 'load_state',
                                                   return_value=self.state, side_effect=load_error))
            path_check = stack.enter_context(patch.object(self.cli, 'state_path', wraps=pgstate.state_path))
            service = stack.enter_context(patch('support_workbench.airline.service.AirlineService',
                return_value=SimpleNamespace(workspace=self.state.workspace)))
            controller = stack.enter_context(patch('support_workbench.airline_postgres.PostgresQueuedAgentController'))
            controller.return_value.close.side_effect = close_error
            worker = stack.enter_context(patch('support_workbench.airline_queue_runtime.run_once',
                                               return_value=job, side_effect=worker_error))
            application = stack.enter_context(patch('support_workbench.airline.api.create_app'))
            server = stack.enter_context(patch('uvicorn.Server'))
            server.return_value.run.side_effect = server_error
            listener = Mock()
            listener.close.side_effect = listener_close_error
            bind = stack.enter_context(patch.object(self.cli, 'bind_listener', return_value=listener))
            lock = stack.enter_context(patch.object(self.cli, 'api_lock', side_effect=self.owned_lock))
            prior = {signal.SIGTERM: object(), signal.SIGINT: object()}
            stack.enter_context(patch.object(self.cli.signal, 'getsignal', side_effect=prior.__getitem__))
            signals = stack.enter_context(patch.object(self.cli.signal, 'signal'))
            self.boundaries = SimpleNamespace(framework=framework, index=index, initialize=initialize,
                load=load, path_check=path_check, service=service, controller=controller,
                worker=worker, application=application, server=server, listener=listener,
                bind=bind, lock=lock, prior=prior, signals=signals)
            with redirect_stdout(output), redirect_stderr(error):
                try:
                    return self.cli.main(argv)
                finally:
                    self.stdout, self.stderr = output.getvalue(), error.getvalue()

    def expect_exit(self, command, *extra, **kwargs):
        with self.assertRaises(SystemExit) as raised:
            self.invoke(command, *extra, **kwargs)
        self.assertEqual(raised.exception.code, 2)
        self.assertNotIn(PRIVATE_BAIT, self.stdout + self.stderr)
        self.assertNotIn('synthetic_app_password', self.stdout + self.stderr)

    def test_all_storage_fixture_and_policy_flags_are_required_before_state_access(self):
        for flags in ((), self.FLAGS[:2], self.FLAGS[1:], self.FLAGS[::2]):
            with self.subTest(flags=flags):
                self.expect_exit('init', flags=flags)
                self.assertIn('arguments invalid', self.stderr)
                self.boundaries.path_check.assert_not_called()
                self.boundaries.initialize.assert_not_called()
                self.boundaries.load.assert_not_called()
                self.boundaries.framework.assert_not_called()

    def test_only_init_accepts_the_two_external_configuration_paths(self):
        for extra in ((), ('--config', str(self.config_path)),
                      ('--provision-config', str(self.provision_path))):
            with self.subTest(init_configuration_count=len(extra)):
                self.expect_exit('init', *extra, init_configs=False)
                self.boundaries.path_check.assert_not_called()
                self.boundaries.initialize.assert_not_called()
        for command, mode in (('api', ('--port', '18220')), ('worker', ('--once',))):
            for flag in ('--config', '--provision-config'):
                with self.subTest(command=command, rejected_flag=flag):
                    self.expect_exit(command, *mode, flag, '/' + PRIVATE_BAIT)
                    self.boundaries.path_check.assert_not_called()
                    self.boundaries.load.assert_not_called()

    def test_arguments_are_safe_and_never_echo_invalid_values_or_unknown_flags(self):
        cases = (('api', '--port', PRIVATE_BAIT),
                 ('init', '--unknown-' + PRIVATE_BAIT),
                 ('worker', '--once', '--worker-id', PRIVATE_BAIT + ' invalid'),
                 ('worker', '--once', '--lease-seconds', 'nan'),
                 ('worker', '--once', '--lease-seconds', '31'),
                 ('worker', '--once', '--poll-seconds', '0'),
                 ('api',), ('worker',), ('init', '--once'))
        for command, *extra in cases:
            with self.subTest(command=command, argument_count=len(extra)):
                self.expect_exit(command, *extra)
                self.assertIn('arguments invalid', self.stderr)
                self.boundaries.path_check.assert_not_called()
                self.boundaries.initialize.assert_not_called()
                self.boundaries.load.assert_not_called()

    def test_prior_state_modes_and_reserved_ports_are_rejected_before_load(self):
        for path in (self.runtime / 'airline-a1-old', self.runtime / 'airline-a5-old',
                     self.runtime / 'airline-a9-old', self.root / 'airline-a12-outside',
                     self.runtime / 'airline-a12-a' / '..' / 'airline-a12-b'):
            with self.subTest(path_name=path.name):
                self.expect_exit('api', '--port', '18220', path=path)
                self.boundaries.load.assert_not_called()
                self.boundaries.bind.assert_not_called()
        for port in (7896, 3037, 18195, 18201, 18204, 18205, 18210):
            with self.subTest(port=port):
                self.expect_exit('api', '--port', str(port))
                self.boundaries.load.assert_not_called()
                self.boundaries.bind.assert_not_called()

    def test_init_passes_only_explicit_configs_and_never_constructs_runtime(self):
        self.assertEqual(self.invoke('init'), 0)
        self.boundaries.initialize.assert_called_once_with(
            self.path, self.config_path, self.provision_path, index=self.index)
        self.boundaries.load.assert_not_called()
        self.boundaries.service.assert_not_called()
        self.boundaries.controller.assert_not_called()
        self.boundaries.worker.assert_not_called()
        self.boundaries.bind.assert_not_called()
        result = json.loads(self.stdout)
        self.assertEqual(result['storage_mode'], 'postgresql')
        self.assertEqual(result['provider_calls'], 0)
        self.assertIs(result['real_model_configured'], False)
        self.assertNotIn(APP_DSN, self.stdout)
        self.assertNotIn('synthetic_private_token_hash', self.stdout)

    def test_api_uses_loaded_pg_objects_and_closes_its_owned_resources(self):
        self.assertEqual(self.invoke('api', '--port', '18220'), 0)
        self.boundaries.load.assert_called_once_with(self.path, index=self.index)
        self.boundaries.initialize.assert_not_called()
        self.boundaries.service.assert_called_once_with(self.state.repository, workspace=self.state.workspace)
        self.boundaries.controller.assert_called_once_with(
            self.boundaries.service.return_value, self.state.store, policy_index=self.index)
        self.boundaries.application.assert_called_once_with(self.boundaries.service.return_value,
            self.state.token_hashes, agent=self.boundaries.controller.return_value)
        self.boundaries.server.return_value.run.assert_called_once_with(sockets=[self.boundaries.listener])
        self.boundaries.worker.assert_not_called()
        self.boundaries.controller.return_value.close.assert_called_once()
        self.boundaries.listener.close.assert_called_once()
        with self.assertRaises(OSError):
            os.fstat(self.owned_fds[-1][0])
        self.assertNotIn(APP_DSN, self.stdout)
        self.assertNotIn('synthetic_private_token_hash', self.stdout)
        self.assertIs(json.loads(self.stdout)['api_dispatches_graph'], False)

    def test_api_must_not_bind_the_database_port(self):
        self.expect_exit('api', '--port', '55432')
        self.boundaries.load.assert_called_once()
        self.boundaries.controller.assert_not_called()
        self.boundaries.lock.assert_not_called()
        self.boundaries.bind.assert_not_called()

    def test_worker_once_has_no_listener_or_api_and_restores_signal_handlers(self):
        job = {'run_id': 'synthetic-run', 'state': 'needs_info',
               'queue': {'state': 'finished', 'generation': 1, 'attempts': 1, 'lease_until': None}}
        self.assertEqual(self.invoke('worker', '--once', '--worker-id', 'fixture-worker', job=job), 0)
        self.boundaries.worker.assert_called_once_with(self.boundaries.controller.return_value,
                                                       'fixture-worker', lease_seconds=10)
        self.boundaries.bind.assert_not_called()
        self.boundaries.lock.assert_not_called()
        self.boundaries.server.assert_not_called()
        self.boundaries.application.assert_not_called()
        self.boundaries.controller.return_value.close.assert_called_once()
        for name, previous in self.boundaries.prior.items():
            self.boundaries.signals.assert_any_call(name, previous)
        self.assertEqual(json.loads(self.stdout), {'status': 'processed', 'job': job, 'provider_calls': 0})

    def test_backend_errors_use_finite_messages_even_if_error_code_contains_private_text(self):
        errors = ((SetupError(PRIVATE_BAIT), 'setup rejected'),
                  (AgentStoreError(PRIVATE_BAIT), 'queue rejected'),
                  (StorageUnavailable(PRIVATE_BAIT), 'storage unavailable'),
                  (ImportError(PRIVATE_BAIT), 'isolated airline framework'),
                  (RuntimeError(PRIVATE_BAIT), 'operation unavailable'))
        for error, message in errors:
            with self.subTest(error_type=type(error).__name__):
                self.expect_exit('worker', '--once', load_error=error)
                self.assertIn(message, self.stderr)
                self.boundaries.controller.assert_not_called()
                self.boundaries.worker.assert_not_called()

    def test_failed_server_and_cleanup_still_close_listener_and_owned_lock(self):
        self.expect_exit('api', '--port', '18220', server_error=RuntimeError(PRIVATE_BAIT),
                         close_error=RuntimeError(PRIVATE_BAIT),
                         listener_close_error=RuntimeError(PRIVATE_BAIT))
        self.assertIn('operation unavailable', self.stderr)
        self.boundaries.controller.return_value.close.assert_called_once()
        self.boundaries.listener.close.assert_called_once()
        with self.assertRaises(OSError):
            os.fstat(self.owned_fds[-1][0])

    def test_failed_worker_restores_signals_and_closes_controller_without_replay(self):
        self.expect_exit('worker', '--once', worker_error=RuntimeError(PRIVATE_BAIT))
        self.boundaries.worker.assert_called_once()
        self.boundaries.controller.return_value.close.assert_called_once()
        for name, previous in self.boundaries.prior.items():
            self.boundaries.signals.assert_any_call(name, previous)
        self.boundaries.bind.assert_not_called()

    def test_wrong_framework_stops_before_source_index_or_database_helpers(self):
        self.expect_exit('worker', '--once', framework_error=SetupError(PRIVATE_BAIT))
        self.boundaries.index.assert_not_called()
        self.boundaries.initialize.assert_not_called()
        self.boundaries.load.assert_not_called()
        self.boundaries.controller.assert_not_called()

    def test_api_lock_is_exclusive_and_releases_for_another_process_handle(self):
        self.path.mkdir(mode=0o700)
        first = self.cli.api_lock(self.state)
        try:
            self.assertEqual(os.fstat(first).st_mode & 0o777, 0o600)
            with self.assertRaises(SetupError):
                self.cli.api_lock(self.state)
        finally:
            os.close(first)
        reopened = self.cli.api_lock(self.state)
        os.close(reopened)

    def test_api_lock_refuses_nonprivate_hardlinked_and_symlink_files(self):
        self.path.mkdir(mode=0o700)
        lock = self.path / 'postgres-api.lock'
        descriptor = self.cli.api_lock(self.state)
        os.close(descriptor)
        lock.chmod(0o644)
        with self.assertRaises(SetupError):
            self.cli.api_lock(self.state)
        lock.chmod(0o600)
        hardlink = self.root / 'other-lock-link'
        os.link(lock, hardlink)
        with self.assertRaises(SetupError):
            self.cli.api_lock(self.state)
        hardlink.unlink()
        lock.unlink()
        other = self.root / 'other-private-file'
        other.write_bytes(b'owned-fixture-only')
        other.chmod(0o600)
        lock.symlink_to(other)
        with self.assertRaises(SetupError):
            self.cli.api_lock(self.state)
        self.assertEqual(other.read_bytes(), b'owned-fixture-only')


if __name__ == '__main__':
    unittest.main()
