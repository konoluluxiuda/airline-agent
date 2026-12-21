"""Mode selection at the public PostgreSQL browser launcher boundary."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import airline_postgres_interview_demo as launcher


class InterviewLauncherModeTest(unittest.TestCase):
    def test_missing_key_stops_default_and_live_alias_before_creating_state(self):
        for flags in ([], ["--live"]):
            with self.subTest(flags=flags), patch.object(launcher, "port_available"), \
                    patch.object(launcher, "key_from_input", side_effect=ValueError("missing")) as read, \
                    patch.object(launcher, "InterviewDemo") as demo, redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as failure:
                    launcher.main(flags)
                self.assertEqual(failure.exception.code, 2)
                self.assertIn("DeepSeek", error.getvalue())
                self.assertIn("--offline", error.getvalue())
                read.assert_called_once_with(pipe=False)
                demo.assert_not_called()

    def test_offline_conflicts_fail_before_reading_secret_or_creating_state(self):
        for flags in (["--offline", "--live"], ["--offline", "--provider-key-stdin"]):
            with self.subTest(flags=flags), patch.object(launcher, "key_from_input") as read, \
                    patch.object(launcher, "InterviewDemo") as demo, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    launcher.main(flags)
                self.assertEqual(failure.exception.code, 2)
                read.assert_not_called()
                demo.assert_not_called()

    def test_default_private_pipe_and_explicit_offline_reach_matching_worker(self):
        fake_key = b"synthetic credential for mocked worker"
        for flags, live in ((["--provider-key-stdin"], True), (["--offline"], False)):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as temp, \
                    patch.object(launcher, "port_available"), patch.object(launcher, "Event") as event, \
                    patch.object(launcher, "key_from_input", return_value=fake_key) as read, \
                    patch.object(launcher, "InterviewDemo") as demo, redirect_stdout(io.StringIO()) as output:
                corpus = Path(temp)
                (corpus / "catalog.json").write_text("{}")
                event.return_value.is_set.return_value = False
                event.return_value.wait.return_value = True
                demo.return_value.state = corpus / "isolated-state"
                self.assertEqual(launcher.main(["--corpus", str(corpus), *flags]), 0)
                demo.assert_called_once_with(corpus, live=live, workspace=None)
                demo.return_value.start_worker.assert_called_once_with(fake_key if live else None)
                if live:
                    read.assert_called_once_with(pipe=True)
                else:
                    read.assert_not_called()
                self.assertNotIn(fake_key.decode(), output.getvalue())
