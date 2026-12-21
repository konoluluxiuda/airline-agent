"""Verify PostgreSQL consultation corpus isolation and startup gates."""

from contextlib import redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("src", "scripts")]

import airline_postgres_web as cli
from support_workbench.airline.bootstrap import SetupError
from support_workbench.airline.pdf_consultation import register_pdf
from support_workbench.airline.postgres_pdf_corpus import copy_corpus, open_corpus
from test_airline_pdf_consultation import _middle_json, _PASSENGER


class PostgresPdfCorpusTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.source = self.base / "registered"
        self.copy = self.base / "instance-corpus"
        original = self.base / "reference.pdf"
        parsed = self.base / "reference.json"
        self.original = b"%PDF-1.7\ntrusted synthetic fixture\n%%EOF\n"
        original.write_bytes(self.original)
        parsed.write_text(json.dumps(_middle_json(_PASSENGER), ensure_ascii=False), encoding="utf-8")
        for version in ("v1", "v2"):
            register_pdf(
                self.source, pdf=original, source_id="passenger", version=version, title="旅客服务规定",
                source_url="https://example.test/reference.pdf", expected_sha256=hashlib.sha256(self.original).hexdigest(),
                article_range=(22, 27), page_range=(1, 2), middle_json=parsed,
            )

    def test_copy_keeps_historical_versions_independent_and_rejects_catalog_changes(self):
        (self.source / "not-in-catalog").write_text("unregistered artifact", encoding="utf-8")
        checksum = copy_corpus(self.source, self.copy)
        self.assertFalse((self.copy / ".import.lock").exists())
        self.assertFalse((self.copy / "not-in-catalog").exists())

        # Replace an artifact in the originating instance after making the new one.
        (self.source / "passenger/v1/original.pdf").write_bytes(b"%PDF-1.7\nreplacement")
        library = open_corpus(self.copy, checksum)
        self.assertEqual(library.document("passenger", "v1").read_bytes(), self.original)
        self.assertEqual(library.search("自愿改签")["citations"][0]["version"], "v2")

        catalog = self.copy / "catalog.json"
        changed = json.loads(catalog.read_bytes())
        changed["active"]["passenger"] = "v1"
        catalog.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaisesRegex(SetupError, "postgres_pdf_catalog_changed"):
            open_corpus(self.copy, checksum)

    def test_copy_rejects_a_damaged_inactive_source_version(self):
        (self.source / "passenger/v1/middle.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(SetupError, "postgres_pdf_corpus_unavailable"):
            copy_corpus(self.source, self.copy)

    def test_explicit_inactive_version_is_rejected_without_breaking_historical_originals(self):
        digest = copy_corpus(self.source, self.copy)
        library = open_corpus(self.copy, digest)
        wrong = library.search("《旅客服务规定》版本 v1 的第二十三条，请勿采用 v2。")
        self.assertEqual(wrong["reason"], "version_unavailable")
        self.assertFalse(wrong["citations"])
        denied = library.search("《旅客服务规定》第二十三条，不要使用 v2。")
        self.assertEqual(denied["reason"], "version_unavailable")
        self.assertFalse(denied["citations"])
        current = library.search("请查《旅客服务规定》v2的第二十三条，禁止使用 v1。")
        self.assertEqual({item["version"] for item in current["citations"]}, {"v2"})
        self.assertEqual(library.document("passenger", "v1").read_bytes(), self.original)


class PostgresPdfCliTest(unittest.TestCase):
    def test_invalid_corpus_flags_stop_before_opening_state(self):
        flags = ("--state", "runtime/airline-a12-pdf-boundary", "--postgres", "--agent-fixture", "--policy-index")
        corpus = ("--pdf-corpus", "/fixture/corpus")
        init_config = ("--config", "/fixture/runtime.json", "--provision-config", "/fixture/provision.json")
        with patch.object(cli, "state_path") as state, redirect_stderr(io.StringIO()):
            for arguments in (
                ("api", "--port", "18240", "--pdf-consultation"),
                ("api", "--port", "18240", "--aftersales-fixture", "--pdf-consultation", *corpus),
                ("init", *init_config, "--aftersales-fixture", "--pdf-consultation"),
                ("init", *init_config, "--aftersales-fixture", *corpus),
            ):
                with self.subTest(arguments=arguments), self.assertRaises(SystemExit) as stopped:
                    cli.main([*arguments, *flags])
                self.assertEqual(stopped.exception.code, 2)
            state.assert_not_called()
