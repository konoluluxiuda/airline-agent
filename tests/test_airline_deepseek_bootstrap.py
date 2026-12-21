"""A5 bootstrap gates using disposable local state and synthetic key strings.

No existing credentials, provider key/environment, socket listener, model,
network or paid transport is used. Key-reader cases create only dummy bytes.
"""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from support_workbench.airline import bootstrap
from support_workbench.airline.provider_store import ProviderBudgetStore


class DeepSeekBootstrap(unittest.TestCase):
    @staticmethod
    def synthetic_key():
        return 'sk-' + hashlib.sha256(b'isolated bootstrap synthetic key validation only').hexdigest()

    @classmethod
    def setUpClass(cls):
        cls.sources = bootstrap.validate_sources()
        spec = importlib.util.spec_from_file_location(
            'airline_deepseek_bootstrap_cli_test', PROJECT / 'scripts/airline_deepseek_web.py')
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='airline-a5-bootstrap-test-')
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name) / 'Support Workbench ?'
        self.project.mkdir(mode=0o700)
        self.runtime = self.project / 'runtime'
        self.path = self.runtime / 'airline-a5-isolated-test'
        for obj, field, value in ((self.cli, 'ROOT', self.project),
                                  (bootstrap, 'PROJECT_ROOT', self.project),
                                  (bootstrap, 'RUNTIME_ROOT', self.runtime)):
            context = patch.object(obj, field, value)
            context.start()
            self.addCleanup(context.stop)
        context = patch.object(bootstrap, 'validate_sources', return_value=self.sources)
        context.start()
        self.addCleanup(context.stop)

    def invoke(self, *flags):
        output, error = io.StringIO(), io.StringIO()
        with (redirect_stdout(output), redirect_stderr(error),
              patch.object(self.cli, 'read_provider_key', side_effect=AssertionError('key read forbidden')),
              patch.object(self.cli, 'bind_listener', side_effect=AssertionError('socket bind forbidden'))):
            try:
                result = self.cli.main(['--state', str(self.path), *flags])
            finally:
                self.last_stderr = error.getvalue()
        return result, output.getvalue(), error.getvalue()

    def prepare(self):
        result, output, _ = self.invoke('--prepare')
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output)['status'], 'prepared')
        return bootstrap.load_state(self.path)

    def snapshot(self):
        return {str(item.relative_to(self.path)): (item.stat().st_mode & 0o777,
                item.stat().st_mtime_ns, item.stat().st_ctime_ns,
                hashlib.sha256(item.read_bytes()).hexdigest())
                for item in self.path.iterdir() if item.is_file()}

    def expect_exit(self, flags, text):
        with self.assertRaises(SystemExit) as raised:
            self.invoke(*flags)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(text, self.last_stderr)

    def test_prepare_creates_private_independent_zero_attempt_ledgers(self):
        state = self.prepare()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o700)
        for item in self.path.iterdir():
            self.assertEqual(item.stat().st_mode & 0o777, 0o600)
        marker = json.loads((self.path / self.cli.MARKER).read_text())
        self.assertEqual(marker['provider'], 'deepseek')
        self.assertEqual(marker['model'], 'deepseek-flash')
        self.assertFalse(marker['live_calls_enabled_on_prepare'])
        self.assertEqual(marker['workspace'], state.workspace)
        self.assertEqual(marker['financial_limits'], self.cli.PROVIDER_CONFIG)
        self.assertEqual(marker['reservation_per_attempt_microusd'], 315802)
        self.assertEqual(marker['policy_index']['source_sha256'], bootstrap.POLICY_SHA256)
        budget = ProviderBudgetStore.check(self.path / self.cli.PROVIDER_DB,
                                           workspace=state.workspace, **self.cli.PROVIDER_CONFIG)
        self.assertEqual(budget['attempts_reserved'], 0)
        self.assertEqual(budget['charged_microusd'], 0)
        self.assertFalse(budget['spending_authorized_by_store'])

    def test_check_is_read_only_and_does_not_construct_any_store(self):
        self.prepare()
        before = self.snapshot()
        with (patch.object(ProviderBudgetStore, '__init__', side_effect=AssertionError('no constructor')),
              patch('support_workbench.airline.agent_store.AgentStore.__init__', side_effect=AssertionError('no constructor'))):
            result, output, _ = self.invoke('--check')
        payload = json.loads(output)
        self.assertEqual(result, 0)
        self.assertEqual(payload['status'], 'checked')
        self.assertFalse(payload['live_calls_enabled'])
        self.assertFalse(payload['provider_key_read'])
        self.assertEqual(payload['provider_calls'], 0)
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.path / 'deepseek-host.lock').exists())

    def test_check_retains_unknown_attempt_and_its_conservative_cost(self):
        state = self.prepare()
        store = ProviderBudgetStore(self.path / self.cli.PROVIDER_DB,
                                    workspace=state.workspace, **self.cli.PROVIDER_CONFIG)
        attempt = store.reserve('synthetic-actor', 'synthetic-request', 'synthetic-run', 'synthetic-dispatch')
        store.mark_unknown(attempt['attempt_id'], 'synthetic_unknown')
        before = self.snapshot()
        _, output, _ = self.invoke('--check')
        budget = json.loads(output)['provider_budget']
        self.assertEqual(budget['attempts_reserved'], 1)
        self.assertEqual(budget['unknown_attempts'], 1)
        self.assertEqual(budget['charged_microusd'], 315802)
        self.assertEqual(before, self.snapshot())

    def test_repeated_prepare_refuses_without_resetting_state(self):
        self.prepare()
        before = self.snapshot()
        self.expect_exit(['--prepare'], 'state_already_exists_init_refused')
        self.assertEqual(before, self.snapshot())

    def test_check_missing_runtime_does_not_create_state(self):
        self.expect_exit(['--check'], 'state_runtime_parent_missing')
        self.assertFalse(self.runtime.exists())

    def test_missing_agent_and_provider_ledgers_are_never_recreated(self):
        self.prepare()
        for name in (self.cli.AGENT_DB, self.cli.PROVIDER_DB):
            with self.subTest(ledger=name):
                path = self.path / name
                original = path.read_bytes()
                path.unlink()
                before = self.snapshot()
                self.expect_exit(['--check'], 'agent_database_missing_or_invalid' if name == self.cli.AGENT_DB
                                 else 'provider_store_unavailable')
                self.assertFalse(path.exists())
                self.assertEqual(before, self.snapshot())
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, 'wb') as handle:
                    handle.write(original)

    def test_marker_binds_model_finances_index_and_instance(self):
        self.prepare()
        path = self.path / self.cli.MARKER
        original = json.loads(path.read_text())
        for field, value in [('model', 'another-model'), ('instance_id', '0' * 32),
                             ('financial_limits', {'max_attempts': 999}),
                             ('policy_index', {})]:
            with self.subTest(field=field):
                path.write_text(json.dumps(original | {field: value}))
                before = self.snapshot()
                self.expect_exit(['--check'], 'deepseek_marker_mismatch')
                self.assertEqual(before, self.snapshot())
        path.write_text(json.dumps(original))

    def test_old_state_prefix_rejected_before_state_or_key_access(self):
        for name in ('airline-demo', 'airline-a1-test', 'airline-a3-test', 'airline-a5-'):
            with self.subTest(name=name), patch.object(self, 'path', self.runtime / name):
                self.expect_exit(['--prepare'], 'new_airline_a5_state_required')
                self.assertFalse(self.runtime.exists())

    def test_runtime_symlink_is_rejected_without_following_it(self):
        target = self.project / 'unrelated'
        target.mkdir(mode=0o700)
        self.runtime.symlink_to(target, target_is_directory=True)
        self.expect_exit(['--prepare'], 'state_symlink_or_parent_not_allowed')
        self.assertEqual(list(target.iterdir()), [])

    def test_read_only_check_rejects_changed_or_foreign_agent_schema(self):
        self.prepare()
        path = self.path / self.cli.AGENT_DB
        connection = sqlite3.connect(path)
        try:
            connection.execute('CREATE TABLE unexpected_scope(x TEXT)')
            connection.commit()
        finally:
            connection.close()
        before = self.snapshot()
        self.expect_exit(['--check'], 'agent_database_schema_mismatch')
        self.assertEqual(before, self.snapshot())

    def test_nonempty_agent_wal_refused_without_sidecar_changes(self):
        self.prepare()
        path = self.path / (self.cli.AGENT_DB + '-wal')
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(b'pending uncheckpointed bytes')
        before = self.snapshot()
        self.expect_exit(['--check'], 'storage_state_busy')
        self.assertEqual(before, self.snapshot())

    def test_serve_requires_live_flag_and_prior_demo_ports_are_reserved(self):
        self.expect_exit(['--port', '18204'], 'requires explicit --enable-live')
        for port in (18195, 18198, 18201, 7896, 3037):
            with self.subTest(port=port):
                self.expect_exit(['--port', str(port), '--enable-live'], 'port')
        self.assertFalse(self.runtime.exists())

    def test_prepare_and_check_reject_live_or_key_flags_without_reading(self):
        for mode in ('--prepare', '--check'):
            for flag in (['--enable-live'], ['--key-file', str(self.path / 'dummy.txt')]):
                with self.subTest(mode=mode, flag=flag[0]):
                    self.expect_exit([mode, *flag], 'apply only to explicit --port')
        self.assertFalse(self.runtime.exists())

    def test_action_protocol_is_live_only_and_rejected_before_state_or_key_access(self):
        with (patch.object(self.cli, 'proposed_state') as proposed,
              patch.object(self.cli, 'checked_state') as checked):
            for mode in ('--prepare', '--check'):
                for protocol in ('native', 'single_action_json'):
                    with self.subTest(mode=mode, protocol=protocol):
                        self.expect_exit([mode, '--action-protocol', protocol],
                                         'applies only to explicit --port live startup')
            proposed.assert_not_called()
            checked.assert_not_called()
        self.assertFalse(self.runtime.exists())

    def test_invalid_protocol_value_is_sanitized_before_state_or_key_access(self):
        self.expect_exit(['--port', '18204', '--enable-live', '--action-protocol',
                          'synthetic-private-argument'], 'arguments invalid')
        self.assertNotIn('synthetic-private-argument', self.last_stderr)
        self.assertFalse(self.runtime.exists())

    def test_live_protocol_selection_reaches_controller_and_starting_output_without_real_service(self):
        state = self.prepare()
        before = self.snapshot()
        for selected, expected in ((None, 'native'), ('native', 'native'),
                                   ('single_action_json', 'single_action_json')):
            with self.subTest(protocol=selected):
                output, error = io.StringIO(), io.StringIO()
                listener, controller = Mock(), Mock()
                agent_store = Mock()
                agent_store.recover.return_value = {'recovered': 0}
                with (redirect_stdout(output), redirect_stderr(error),
                      patch.object(self.cli, 'checked_state', return_value=(state, {})),
                      patch.object(self.cli, '_host_lock', return_value=None),
                      patch.object(self.cli, 'read_provider_key', return_value=self.synthetic_key()) as key,
                      patch.object(self.cli, 'bind_listener', return_value=listener) as bind,
                      patch('support_workbench.airline.repository.SQLiteRepository'),
                      patch('support_workbench.airline.service.AirlineService'),
                      patch('support_workbench.airline.agent_store.AgentStore', return_value=agent_store),
                      patch('support_workbench.airline.provider_store.ProviderBudgetStore') as provider_store,
                      patch('support_workbench.airline.deepseek_runtime.DeepSeekController', return_value=controller) as factory,
                      patch('support_workbench.airline.api.create_app'),
                      patch('uvicorn.Config'), patch('uvicorn.Server') as server):
                    flags = ['--state', str(self.path), '--port', '18204', '--enable-live']
                    if selected is not None:
                        flags += ['--action-protocol', selected]
                    self.assertEqual(self.cli.main(flags), 0)
                    self.assertEqual(factory.call_args.kwargs['action_protocol'], expected)
                    self.assertTrue(factory.call_args.kwargs['live_enabled'])
                    self.assertEqual(provider_store.call_args.kwargs,
                                     {'workspace': state.workspace, **self.cli.PROVIDER_CONFIG})
                    key.assert_called_once_with(state, None)
                    bind.assert_called_once_with(18204)
                    server.return_value.run.assert_called_once_with(sockets=[listener])
                starting = json.loads(output.getvalue())
                self.assertEqual(starting['status'], 'starting')
                self.assertEqual(starting['action_protocol'], expected)
                self.assertEqual(starting['financial_limits'], self.cli.PROVIDER_CONFIG)
                self.assertNotIn(self.synthetic_key(), output.getvalue() + error.getvalue())
                self.assertEqual(error.getvalue(), '')
                listener.close.assert_called_once()
                controller.close.assert_called_once()
        self.assertEqual(before, self.snapshot(), 'protocol selection must not modify activation or any ledger')

    def test_key_values_cannot_be_supplied_as_cli_arguments(self):
        self.expect_exit(['--prepare', '--api-key', 'synthetic-not-a-real-key'], 'arguments invalid')
        self.assertNotIn('synthetic-not-a-real-key', self.last_stderr)
        self.expect_exit(['--port', 'synthetic-not-a-real-key'], 'arguments invalid')
        self.assertNotIn('synthetic-not-a-real-key', self.last_stderr)
        self.assertFalse(self.runtime.exists())

    def test_key_reader_uses_only_explicit_synthetic_env_mapping(self):
        state = self.prepare()
        key = self.cli.read_provider_key(state, environ={'DEEPSEEK_API_KEY': self.synthetic_key()})
        self.assertTrue(isinstance(key, str) and len(key) > 8)
        with self.assertRaises(bootstrap.SetupError):
            self.cli.read_provider_key(state, environ={})

    def test_key_validation_matches_adapter_ascii_limit_and_rejects_placeholders(self):
        maximum = (self.synthetic_key() * 8)[:512]
        self.assertEqual(len(self.cli._validate_key(maximum)), 512)
        for value in (maximum + 'z', 'sk-non-ascii-中文', 'sk-line\nbreak', '{{DEEPSEEK_API_KEY}}',
                      '${DEEPSEEK_API_KEY}', '<YOUR-KEY>', 'your_api_key', 'sk-your-key-here',
                      'REPLACE_ME', 'placeholder', 'sk-...', 'sk-xxxxxxxx', 'dummy', 'none'):
            with self.subTest(kind='synthetic_invalid_key'):
                with self.assertRaises(bootstrap.SetupError) as raised:
                    self.cli._validate_key(value)
                self.assertIn(str(raised.exception), {'dedicated_provider_key_invalid',
                                                      'dedicated_provider_key_placeholder'})

    def test_key_file_requires_current_state_private_small_regular_file(self):
        state = self.prepare()
        path = self.path / 'synthetic-key-reader-test.txt'
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write((self.synthetic_key() + '\n').encode())
        self.assertTrue(len(self.cli.read_provider_key(state, path)) > 8)
        os.chmod(path, 0o644)
        with self.assertRaises(bootstrap.SetupError):
            self.cli.read_provider_key(state, path)
        os.chmod(path, 0o600)
        alias = self.path / 'synthetic-alias.txt'
        alias.symlink_to(path)
        with self.assertRaises(bootstrap.SetupError):
            self.cli.read_provider_key(state, alias)
        alias.unlink()
        os.link(path, alias)
        with self.assertRaises(bootstrap.SetupError):
            self.cli.read_provider_key(state, path)
        alias.unlink()
        path.write_bytes(b'x' * (self.cli.MAX_KEY_FILE_BYTES + 1))
        with self.assertRaises(bootstrap.SetupError):
            self.cli.read_provider_key(state, path)
        outside = self.project / 'must-not-read.txt'
        with self.assertRaises(bootstrap.SetupError):
            self.cli.read_provider_key(state, outside)


class DeepSeekPageCapabilities(unittest.TestCase):
    def test_closed_real_mode_queries_and_fixture_wording(self):
        node = PROJECT / '.venv-airline-agent/lib/python3.13/site-packages/playwright/driver/node'
        if not node.is_file():
            self.skipTest('existing project Playwright node unavailable')
        # A tiny DOM is enough for pure rendering/control functions. fetch is
        # deliberately absent; no page action or model endpoint is called.
        program = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(process.argv[1], 'utf8');
const ids = [...html.matchAll(/id="([^"]+)"/g)].map(m => m[1]);
class El {
  constructor() { this.textContent = ''; this.children = []; this.value = ''; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; this.textContent = ''; }
  addEventListener() {}
}
const els = Object.fromEntries(ids.map(id => [id, new El()]));
const context = vm.createContext({document: {getElementById(id) { if (id === 'demoAccount') return null; assert(els[id]); return els[id]; }, createElement() { return new El(); }}, setTimeout, clearTimeout});
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), context);
vm.runInContext(`state.session={role:'traveler'}; state.request={request_id:'r',revision:1,state:'open'};
state.agentCaps={enabled:true,mode:'deepseek',provider:'deepseek',model:'deepseek-flash',real_model_configured:true,live_calls_enabled:false,framework:'langchain-langgraph'};
renderAgentMode(); controls();`, context);
assert(els.startAgent.disabled); assert(!els.findAgent.disabled);
assert(!els.agentControls.disabled); assert(els.agentFixtureHelp.hidden);
assert(els.agentDisclosure.textContent.includes('尚未启用'));
vm.runInContext(`state.agentCaps.live_calls_enabled=true; renderAgentMode(); controls();`, context);
assert(!els.startAgent.disabled); assert(els.startAgent.textContent.includes('可能计费'));
vm.runInContext(`state.agentCaps={enabled:true,mode:'fixture',framework:'langchain-langgraph'}; renderAgentMode(); controls();`, context);
assert(!els.startAgent.disabled); assert(!els.agentFixtureHelp.hidden);
assert(els.agentDisclosure.textContent.includes('单独改签报价使用本地模型替身'));
assert(els.runtimeFooter.textContent.includes('本地模型替身'));
vm.runInContext(`state.agentCaps.aftersales_real_model_configured=true; renderAgentMode();`, context);
assert(els.runtimeFooter.textContent.includes('退改比较使用 DeepSeek'));
assert(els.agentDisclosure.textContent.includes('单独改签报价使用本地模型替身'));
assert.equal(els.startAgent.textContent, '手动启动替身 Agent');
vm.runInContext(`state.agentCaps={enabled:false}; renderAgentMode(); controls();`, context);
assert(els.startAgent.disabled); assert(els.agentControls.disabled);
console.log('closed_real_fixture_disabled_branches_passed');
'''
        result = subprocess.run([str(node), '-e', program, str(PROJECT / 'web/airline/index.html'),
                                 str(PROJECT / 'web/airline/app.js')], check=False, capture_output=True,
                                text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
