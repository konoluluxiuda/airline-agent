"""Independent fixed-evidence delivery checks; no state, database or network.

Source records are public simulated cases. Counterexamples change in-memory
reads only; historical evidence and application sources are never rewritten.
"""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import builtins
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
A5 = ROOT / 'evidence/airline-a5-protocol-20261116'
A7 = ROOT / 'evidence/airline-a7-clarification-20261116'


@contextmanager
def offline_io(*, deny_writes=False, replacements=None):
    """Block every state/key/DB open and socket, including pathlib entrypoints."""
    replacements = {} if replacements is None else {Path(p).resolve(): value for p, value in replacements.items()}
    original = {name: getattr(Path, name) for name in ('open', 'read_text', 'read_bytes', 'write_text', 'write_bytes', 'mkdir')}
    builtin_open, io_open, os_open = builtins.open, io.open, os.open
    reads, writes = [], []

    def guard(file, mode='r'):
        if isinstance(file, int):
            return None
        path = Path(os.fsdecode(os.fspath(file))).resolve()
        name = path.name.lower()
        if ('runtime' in path.parts or name in {'credentials.json', 'deepseek.key', '.env'}
                or name.startswith('.env.') or name.endswith(('.key', '.db', '.sqlite', '.sqlite3'))):
            raise AssertionError('delivery_forbidden_state_key_or_database_open')
        writing = any(item in mode for item in ('w', 'a', 'x', '+'))
        if writing:
            if deny_writes:
                raise AssertionError('delivery_check_must_not_write')
            writes.append(path)
        else:
            reads.append(path)
        return path

    def content(path, mode):
        if path not in replacements or any(item in mode for item in ('w', 'a', 'x', '+')):
            return None
        value = replacements[path]
        if isinstance(value, str):
            value = value.encode('utf-8')
        return io.BytesIO(value) if 'b' in mode else io.StringIO(value.decode('utf-8'))

    def path_open(path, mode='r', *args, **kwargs):
        key = guard(path, mode)
        injected = content(key, mode)
        return injected if injected is not None else original['open'](path, mode, *args, **kwargs)

    def read_text(path, *args, **kwargs):
        key = guard(path)
        injected = content(key, 'r')
        return injected.read() if injected is not None else original['read_text'](path, *args, **kwargs)

    def read_bytes(path, *args, **kwargs):
        key = guard(path, 'rb')
        injected = content(key, 'rb')
        return injected.read() if injected is not None else original['read_bytes'](path, *args, **kwargs)

    def write_text(path, *args, **kwargs):
        guard(path, 'w')
        return original['write_text'](path, *args, **kwargs)

    def write_bytes(path, *args, **kwargs):
        guard(path, 'wb')
        return original['write_bytes'](path, *args, **kwargs)

    def mkdir(path, *args, **kwargs):
        guard(path, 'x')
        return original['mkdir'](path, *args, **kwargs)

    def opened(which, file, mode='r', *args, **kwargs):
        key = guard(file, mode)
        injected = content(key, mode)
        return injected if injected is not None else which(file, mode, *args, **kwargs)

    def raw_open(file, flags, *args, **kwargs):
        mode = 'w' if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND) else 'r'
        guard(file, mode)
        return os_open(file, flags, *args, **kwargs)

    with ExitStack() as stack:
        for name, replacement in [('open', path_open), ('read_text', read_text), ('read_bytes', read_bytes),
                                  ('write_text', write_text), ('write_bytes', write_bytes), ('mkdir', mkdir)]:
            stack.enter_context(patch.object(Path, name, replacement))
        stack.enter_context(patch.object(builtins, 'open', lambda file, mode='r', *a, **k: opened(builtin_open, file, mode, *a, **k)))
        stack.enter_context(patch.object(io, 'open', lambda file, mode='r', *a, **k: opened(io_open, file, mode, *a, **k)))
        stack.enter_context(patch.object(os, 'open', raw_open))
        stack.enter_context(patch.object(socket, 'socket', side_effect=AssertionError('delivery_network_forbidden')))
        stack.enter_context(patch.object(socket, 'create_connection', side_effect=AssertionError('delivery_network_forbidden')))
        stack.enter_context(patch.object(sqlite3, 'connect', side_effect=AssertionError('delivery_database_forbidden')))
        yield {'reads': reads, 'writes': writes}


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


class AirlineDelivery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with offline_io(deny_writes=True):
            cls.delivery = importlib.import_module('support_workbench.airline_delivery')
            cls.docs = {name: cls.delivery._read_json(name) for name in cls.delivery.JSON_INPUTS}
            cls.records = cls.delivery.load_records()

    def reject_documents(self, mutate):
        documents = deepcopy(self.docs)
        mutate(documents)
        with offline_io(deny_writes=True), patch.object(
                self.delivery, '_read_json', side_effect=lambda name: deepcopy(documents[name])):
            with self.assertRaises(self.delivery.DeliveryError) as raised:
                self.delivery.load_records()
        self.assertNotIn(str(ROOT), str(raised.exception))
        return str(raised.exception)

    def quote_edit(self, documents, edit):
        result = documents[self.delivery.A5 + 'PROTO-002-result.json']
        quote = result['observed_quote']
        edit(quote['proposal'])
        quote['digest'] = canonical_digest(quote['proposal'])
        for message in result['run']['transcript']:
            if message['role'] == 'tool' and message['name'] == 'quote_change':
                message['content']['data'] = deepcopy(quote)

    def test_io_guard_rejects_all_state_database_and_network_entrypoints(self):
        forbidden = ROOT / 'runtime/never-opened/deepseek.key'
        with offline_io():
            for read in (lambda: forbidden.open(), lambda: forbidden.read_text(),
                         lambda: forbidden.read_bytes(), lambda: builtins.open(forbidden),
                         lambda: io.open(forbidden), lambda: os.open(forbidden, os.O_RDONLY),
                         lambda: sqlite3.connect(':memory:'), lambda: socket.socket(),
                         lambda: socket.create_connection(('127.0.0.1', 9))):
                with self.subTest(entrypoint=read), self.assertRaises(AssertionError):
                    read()

    def test_real_check_is_read_only_and_matches_archived_case_scope(self):
        paths = [ROOT / name for name in self.delivery.JSON_INPUTS]
        before = {str(path): sha(path) for path in paths}
        with offline_io(deny_writes=True) as observed:
            result = self.delivery.check()
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['cases'], 2)
        self.assertEqual(result['historical_real_calls'], 8)
        self.assertEqual(result['provider_calls_by_check'], 0)
        self.assertFalse(result['runtime_or_key_read'])
        self.assertEqual(result['writes'], 0)
        self.assertIsNone(result['model_quality_score'])
        self.assertEqual(observed['writes'], [])
        self.assertEqual(before, {str(path): sha(path) for path in paths})
        expected = {ROOT / name for name in self.delivery.JSON_INPUTS + self.delivery.RAW_INPUTS}
        self.assertTrue(set(observed['reads']) <= expected)
        self.assertTrue({ROOT / name for name in self.delivery.JSON_INPUTS} <= set(observed['reads']))
        self.assertIn(ROOT / self.delivery.SOURCE / 'data/tau2/domains/airline/policy.md', observed['reads'])

    def test_real_projection_preserves_host_model_split_prices_and_exhausted_budget(self):
        records = self.records
        self.assertEqual(records['schema_version'], 1)
        proposal, clarification = records['cases']
        self.assertEqual((proposal['id'], proposal['state']), ('PROTO-002', 'proposal_ready'))
        self.assertEqual((clarification['id'], clarification['state']), ('CLARIFY-001', 'needs_info'))
        self.assertEqual([row['tool'] for row in proposal['steps']],
                         ['read_reservation', 'search_policy', 'search_flights', 'quote_change', None])
        self.assertEqual([row['kind'] for row in proposal['steps']], ['host', 'model', 'model', 'model', 'model'])
        self.assertEqual(proposal['steps'][0]['arguments'], [])
        quote = proposal['quote']
        self.assertEqual({key: quote[key] for key in ('old_per_person', 'new_per_person', 'old_total', 'new_total', 'party_size', 'delta_total')},
                         {'old_per_person': '159.00', 'new_per_person': '180.00', 'old_total': '318.00',
                          'new_total': '360.00', 'party_size': 2, 'delta_total': '42.00'})
        self.assertTrue(quote['historical_expired'])
        self.assertEqual(quote['state'], 'awaiting_confirmation')
        self.assertIsNone(clarification['quote'])
        self.assertEqual(clarification['model_selected_tools'], 0)
        self.assertEqual([row['kind'] for row in clarification['steps']], ['host', 'model'])
        self.assertIn('目标日期', clarification['steps'][-1]['message'])
        self.assertEqual(records['snapshot']['real_calls'], 8)
        self.assertEqual(records['snapshot']['attempts_remaining'], 0)
        self.assertEqual(records['snapshot']['estimated_cost_usd'], '0.004011')
        self.assertEqual(len(records['failed_history']), 3)

    def test_projection_omits_identity_payment_and_runtime_values(self):
        text = json.dumps(self.records, ensure_ascii=False)
        forbidden_keys = {'actor_id', 'owner_actor_id', 'owner_id', 'workspace', 'provider_request_id',
                          'request_id', 'run_id', 'quote_id', 'payment_methods', 'passengers', 'balance_cents'}
        def visit(value):
            if isinstance(value, dict):
                self.assertFalse(set(value) & forbidden_keys)
                for child in value.values(): visit(child)
            elif isinstance(value, list):
                for child in value: visit(child)
        visit(self.records)
        for forbidden in (str(ROOT), '/home/', 'runtime/airline-', 'gift_card_1617909', 'gift_card_3505102',
                          'gift_card_5483230', 'Daiki', 'Evelyn', 'Thomas', 'daiki_li_5039'):
            self.assertNotIn(forbidden, text)
        self.assertIn('[已隐藏的模拟付款标识]', text)

    def test_wrong_quote_digest_is_rejected(self):
        self.reject_documents(lambda docs: docs[self.delivery.A5 + 'PROTO-002-result.json']['observed_quote'].update(digest='0' * 64))

    def test_wrong_fare_is_rejected_even_with_matching_feedback_and_digest(self):
        self.reject_documents(lambda docs: self.quote_edit(docs, lambda proposal: proposal.update(new_fare_cents=18100, delta_cents=4400)))

    def test_wrong_old_flight_identity_is_rejected_even_when_route_and_fares_match(self):
        self.reject_documents(lambda docs: self.quote_edit(docs, lambda proposal: proposal['old_flight'].update(flight_number='HAT999', date='2024-05-16')))

    def test_feedback_pair_ids_names_and_orphans_are_rejected(self):
        for mutation in ('id', 'name', 'orphan'):
            with self.subTest(mutation=mutation):
                def mutate(docs):
                    transcript = docs[self.delivery.A5 + 'PROTO-002-result.json']['run']['transcript']
                    feedback = next(row for row in transcript if row['role'] == 'tool' and row['name'] == 'search_policy')
                    if mutation == 'id': feedback['tool_call_id'] = 'unobserved-feedback-id'
                    if mutation == 'name': feedback['name'] = 'read_policy'
                    if mutation == 'orphan': transcript.insert(-1, deepcopy(feedback))
                self.reject_documents(mutate)

    def test_policy_anchor_rejects_changed_text_even_with_updated_text_hash(self):
        def mutate(docs):
            result = docs[self.delivery.A5 + 'PROTO-002-result.json']
            anchor = result['run']['action']['host_policy_evidence']['parents'][0]
            anchor['text'] = 'synthetic invented policy text'
            anchor['text_sha256'] = hashlib.sha256(anchor['text'].encode()).hexdigest()
            for message in result['run']['transcript']:
                if message['role'] == 'tool' and message['name'] == 'search_policy':
                    message['content']['data']['parents'][0] = deepcopy(anchor)
        self.reject_documents(mutate)

    def test_wrong_candidate_price_is_rejected_against_public_source(self):
        def mutate(docs):
            transcript = docs[self.delivery.A5 + 'PROTO-002-result.json']['run']['transcript']
            feedback = next(row for row in transcript if row['role'] == 'tool' and row['name'] == 'search_flights')
            feedback['content']['data']['items'][0]['price_cents'] += 100
        self.reject_documents(mutate)

    def test_unknown_tool_argument_cannot_smuggle_unprojected_profile_fields(self):
        def mutate(docs):
            transcript = docs[self.delivery.A5 + 'PROTO-002-result.json']['run']['transcript']
            message = next(row for row in transcript if row['role'] == 'assistant'
                           and row.get('tool_calls') and row['tool_calls'][0]['name'] == 'quote_change')
            message['tool_calls'][0]['arguments']['synthetic_hidden_profile'] = {
                'passengers': ['Daiki'], 'balance_cents': 27200}
        self.reject_documents(mutate)

    def test_wrong_usage_cost_and_duplicate_final_attempt_are_rejected(self):
        for mutation in ('fee', 'duplicate'):
            with self.subTest(mutation=mutation):
                def mutate(docs):
                    row = docs[self.delivery.A7 + 'CLARIFY-001-result.json']['run']['provider_usage'][0]
                    if mutation == 'fee': row['charged_microusd'] += 1
                    else: row['attempt_id'] = docs[self.delivery.A5 + 'report.json']['financial']['usage_rows'][0]['attempt_id']
                self.reject_documents(mutate)

    def test_invented_clarification_date_and_changed_old_business_are_rejected(self):
        for mutation in ('date', 'business'):
            with self.subTest(mutation=mutation):
                def mutate(docs):
                    result = docs[self.delivery.A7 + 'CLARIFY-001-result.json']
                    if mutation == 'date':
                        message = '目标日期就是2024-05-16，HAT008。'
                        result['run']['action']['message'] = message
                        result['run']['transcript'][-1]['content'] = message
                        result['run']['transcript'][-1]['action']['message'] = message
                    else:
                        result['business_after_excluding_one_new_request']['entities']['profile']['sha256'] = 'f' * 64
                self.reject_documents(mutate)

    def test_changed_public_source_and_malformed_raw_evidence_fail_closed(self):
        paths = [self.delivery.SOURCE + 'data/tau2/domains/airline/db.json',
                 self.delivery.SOURCE + 'data/tau2/domains/airline/policy.md',
                 self.delivery.A7 + 'CLARIFY-001-result.json']
        for name in paths:
            with self.subTest(name=name), offline_io(deny_writes=True, replacements={ROOT / name: b'not valid source JSON\xff'}):
                with self.assertRaises(self.delivery.DeliveryError): self.delivery.load_records()

    def test_export_has_only_safe_assets_manifest_hashes_and_original_license(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'fresh-bundle'
            with offline_io(): result = self.delivery.export_bundle(output)
            expected = {'index.html', 'records.json', 'manifest.json', 'README.txt', 'LICENSE.tau2-bench'}
            self.assertEqual(set(result['files']), expected)
            self.assertEqual({path.name for path in output.iterdir()}, expected)
            manifest = json.loads((output / 'manifest.json').read_text())
            self.assertEqual(set(manifest['asset_sha256']), expected - {'manifest.json'})
            for name, expected_sha in manifest['asset_sha256'].items(): self.assertEqual(sha(output / name), expected_sha)
            self.assertFalse(manifest['contains_runtime_credentials_or_raw_traces'])
            self.assertEqual(manifest['provider_calls_by_export'], 0)
            self.assertEqual(json.loads((output / 'records.json').read_text()), self.records)
            self.assertEqual((output / 'LICENSE.tau2-bench').read_bytes(), (ROOT / self.delivery.SOURCE / 'LICENSE').read_bytes())
            for path in output.iterdir():
                text = path.read_text()
                self.assertNotIn(str(ROOT), text)
                self.assertNotIn('gift_card_1617909', text)
                self.assertNotIn('traveler-charge-', text)
                self.assertNotIn('daiki_li_5039', text)
            before = {path.name: sha(path) for path in output.iterdir()}
            with offline_io(), self.assertRaises(self.delivery.DeliveryError): self.delivery.export_bundle(output)
            self.assertEqual(before, {path.name: sha(path) for path in output.iterdir()})

    def test_export_rejects_existing_empty_directory_and_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            existing = Path(temp) / 'exists'
            existing.mkdir()
            link = Path(temp) / 'link'
            link.symlink_to(existing, target_is_directory=True)
            for target in (existing, link):
                with self.subTest(target=target.name), offline_io(), self.assertRaises(self.delivery.DeliveryError):
                    self.delivery.export_bundle(target)
            self.assertEqual(list(existing.iterdir()), [])

    def test_html_embedding_escapes_script_end_without_altering_json_text(self):
        payload = '</script><script>globalThis.DELIVERY_XSS=1</script><img src=x onerror=alert(1)>&\u2028\u2029'
        records = deepcopy(self.records)
        records['cases'][0]['user_request'] = payload
        records['cases'][0]['steps'][-1]['message'] = payload
        with offline_io(deny_writes=True): html = self.delivery.render_html(records)
        match = re.search(r'<script id="airline-records" type="application/json">(.*?)</script>', html, re.S)
        self.assertIsNotNone(match)
        self.assertNotIn('</script>', match[1].lower())
        self.assertNotIn('<img', match[1].lower())
        self.assertEqual(json.loads(match[1]), records)
        self.assertNotIn('innerHTML', html)
        self.assertNotIn('insertAdjacentHTML', html)
        self.assertIn('textContent', html)
        self.assertIn("connect-src 'none'", html)

