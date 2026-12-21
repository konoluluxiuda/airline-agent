"""A14 test-harness boundaries, never evidence of production authorization.

The few native graphs here use only memory and deterministic callbacks. CLI
tests replace the probe and source-copy entry points, so invalid destinations
cannot dispatch a graph, open a network connection or inspect old instances.
"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import replace
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("airline_a14_checkpoint_test", PROJECT / "scripts/airline_checkpoint_probe.py")
PROBE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = PROBE
SPEC.loader.exec_module(PROBE)
BAIT = "private_exception_decoy_never_publish_this"


class CheckpointProbeBoundaries(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="a14t-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project"
        self.root.mkdir(mode=0o700)
        (self.root / "evidence").mkdir(mode=0o700)
        self.output = self.root / "evidence/new-checkpoint-test"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(PROBE, "ROOT", self.root))
        self.stack.enter_context(patch.dict(os.environ, {
            "PATH": "/usr/bin:/bin", "LANGCHAIN_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
            "LANGSMITH_TRACING": "false"}, clear=True))
        self.stack.enter_context(patch.object(socket, "socket", side_effect=AssertionError("network_forbidden")))
        self.stack.enter_context(patch.object(socket, "create_connection", side_effect=AssertionError("network_forbidden")))
        self.stack.enter_context(patch.object(subprocess, "Popen", side_effect=AssertionError("process_forbidden")))

    @staticmethod
    def ledger_state(harness):
        return (harness.ledger.models, harness.ledger.tools, harness.ledger.call_guards,
                harness.ledger.dispatch_digest(), list(harness.tool_names), list(harness.model_observations))

    def paused(self):
        harness = PROBE.Harness()
        harness.begin()
        self.assertEqual((harness.ledger.models, harness.ledger.tools), (1, 1))
        return harness, harness.capture()

    def rejects_resume(self, harness, watermark, **kwargs):
        before = self.ledger_state(harness)
        compilations = harness.compilations
        with self.assertRaises(PROBE.ProbeError) as raised:
            harness.resume(watermark, **kwargs)
        self.assertNotIn(BAIT, str(raised.exception))
        self.assertEqual(self.ledger_state(harness), before)
        self.assertEqual(harness.compilations, compilations)

    def reject_output(self, path):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(PROBE, "snapshot") as snapshot, patch.object(PROBE, "execute_probe") as execute, \
                redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as raised:
            PROBE.main(["--output", str(path)])
        self.assertEqual(raised.exception.code, 2)
        snapshot.assert_not_called()
        execute.assert_not_called()
        self.assertNotIn(BAIT, out.getvalue() + err.getvalue())

    def test_existing_output_is_preserved_and_rejected_before_probe_or_source_copy(self):
        self.output.mkdir(mode=0o700)
        sentinel = self.output / "original.json"
        sentinel.write_bytes(b'{"historical":true}\n')
        before = (sentinel.read_bytes(), sentinel.stat().st_mtime_ns)
        self.reject_output(self.output)
        self.assertEqual((sentinel.read_bytes(), sentinel.stat().st_mtime_ns), before)
        self.assertEqual({path.name for path in self.output.iterdir()}, {sentinel.name})

    def test_invalid_paths_and_symlink_destinations_reject_before_probe(self):
        for path in (self.root / "outside", self.root / "evidence/nested/output",
                     self.root / "evidence/../outside", self.root / "evidence" / BAIT / "nested"):
            with self.subTest(path=path):
                self.reject_output(path)
                self.assertFalse(path.exists())
        for exists in (False, True):
            with self.subTest(exists=exists):
                outside = self.root / ("outside-" + str(exists))
                if exists:
                    outside.mkdir(mode=0o700)
                self.output.symlink_to(outside, target_is_directory=True)
                self.reject_output(self.output)
                self.assertTrue(self.output.is_symlink())
                self.assertFalse(outside.exists() and list(outside.iterdir()))
                self.output.unlink()
        evidence = self.root / "evidence"
        evidence.rmdir()
        outside = self.root / "outside-evidence"
        outside.mkdir(mode=0o700)
        evidence.symlink_to(outside, target_is_directory=True)
        self.reject_output(self.output)
        self.assertFalse(list(outside.iterdir()))

    def test_unknown_cli_argument_and_missing_required_output_do_not_echo_decoy(self):
        for argv in (["--output", str(self.output), "--" + BAIT], ["--" + BAIT]):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with patch.object(PROBE, "execute_probe") as execute, redirect_stdout(out), redirect_stderr(err), \
                        self.assertRaises(SystemExit) as raised:
                    PROBE.main(argv)
                self.assertEqual(raised.exception.code, 2)
                execute.assert_not_called()
                self.assertNotIn(BAIT, out.getvalue() + err.getvalue())
                self.assertFalse(self.output.exists())

    def test_changed_native_checkpoint_id_rejects_old_watermark_before_callback(self):
        harness, watermark = self.paused()
        saved = harness.saver.get_tuple(harness.config())
        # Replace only the native saver's checkpoint address. A runtime must
        # compare it against the captured mapping before loading callbacks.
        changed = {**saved.checkpoint, "id": "ffffffff-ffff-6fff-afff-ffffffffffff"}
        harness.saver.put(saved.config, changed, saved.metadata, {})
        changed_id = harness.graph.get_state(harness.config()).config["configurable"]["checkpoint_id"]
        self.assertNotEqual(changed_id, watermark.checkpoint_id)
        self.rejects_resume(harness, watermark)

    def test_forged_watermark_checkpoint_or_authority_does_not_resume(self):
        harness, watermark = self.paused()
        for changed in (replace(watermark, checkpoint_id="untrusted-checkpoint-address"),
                        replace(watermark, thread_id="a14-foreign-thread"),
                        replace(watermark, authority=replace(watermark.authority, workspace="foreign-workspace")),
                        replace(watermark, authority=replace(watermark.authority, actor="foreign-actor")),
                        replace(watermark, models=watermark.models + 1),
                        replace(watermark, dispatch_sha256="f" * 64)):
            with self.subTest(changed=changed):
                self.rejects_resume(harness, changed)

    def test_missing_or_wrong_type_watermark_rejects_without_recompilation(self):
        harness, watermark = self.paused()
        for value in (None, {}, [], "watermark", False, 0,
                      replace(watermark, authority=None), replace(watermark, authority={}),
                      replace(watermark, models=True), replace(watermark, tools="1"),
                      replace(watermark, checkpoint_id=None), replace(watermark, dispatch_sha256="bad-digest")):
            with self.subTest(value=value):
                self.rejects_resume(harness, value)

    def test_missing_identity_wrong_scope_or_invalid_thread_types_reject_before_callback(self):
        harness, watermark = self.paused()
        for scope in ({}, [], False, "scope", replace(watermark.authority, actor=""),
                      replace(watermark.authority, revision=True), replace(watermark.authority, generation="1"),
                      replace(watermark.authority, deadline=float("nan"))):
            with self.subTest(scope=scope):
                self.rejects_resume(harness, watermark, scope=scope)
        for thread in ("", False, 0, {}, [], BAIT):
            with self.subTest(thread=thread):
                self.rejects_resume(harness, watermark, thread_id=thread)

    def test_new_graph_with_same_memory_saver_continues_from_saved_tool_feedback_once(self):
        harness, watermark = self.paused()
        original_graph, saver = harness.graph, harness.saver
        harness.resume(watermark)
        self.assertIsNot(harness.graph, original_graph)
        self.assertIs(harness.saver, saver)
        self.assertEqual(harness.tool_names, ["search_policy", "search_flights"])
        self.assertEqual(harness.model_observations, [[], ["search_policy"]])
        self.assertEqual((harness.ledger.models, harness.ledger.tools), (2, 2))
        self.assertEqual(harness.graph.get_state(harness.config()).next, ("model",))

    def test_dispatch_completion_requires_original_identity_not_equal_forged_dictionary(self):
        ledger = PROBE.FixtureLedger()
        original = ledger.reserve("model", "fixture")
        before = (ledger.models, ledger.tools, ledger.dispatch_digest())
        with self.assertRaises(PROBE.ProbeError):
            ledger.complete(dict(original), {"forged": True})
        self.assertEqual((ledger.models, ledger.tools, ledger.dispatch_digest()), before)
        self.assertEqual(original["state"], "reserved_unknown")
        ledger.complete(original, {"valid": True})
        self.assertEqual(original["state"], "completed")

    def test_cli_failure_report_never_contains_arbitrary_probe_or_exception_text(self):
        errors = (PROBE.ProbeError(BAIT), RuntimeError(BAIT), type(BAIT, (RuntimeError,), {})(BAIT))
        for index, error in enumerate(errors):
            with self.subTest(error=type(error)):
                output = self.root / "evidence" / ("failed-" + str(index))
                out, err = io.StringIO(), io.StringIO()
                with patch.object(PROBE, "snapshot", return_value=[]), \
                        patch.object(PROBE, "execute_probe", side_effect=error), \
                        redirect_stdout(out), redirect_stderr(err):
                    result = PROBE.main(["--output", str(output)])
                report_body = (output / "report.json").read_text()
                self.assertEqual(result, 1)
                self.assertEqual(json.loads(report_body)["status"], "failed")
                self.assertEqual(json.loads(report_body)["provider_calls"], 0)
                self.assertNotIn(BAIT, report_body + out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
