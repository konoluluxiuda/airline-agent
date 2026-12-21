"""Check the Linux parser runner with a synthetic PDF and test executable."""

import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from support_workbench.airline import postgres_pdf_parser as parser
from support_workbench.airline.pdf_consultation import PdfConsultationError


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux namespaces are required")
class PostgresPdfParserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        namespace_probe = [
            "/usr/bin/unshare", "--map-root-user", "--mount", "--net", "--pid", "--fork",
            "--kill-child=SIGKILL", "--mount-proc", "--", "/usr/bin/true",
        ]
        tools = ["/usr/bin/timeout", "/usr/bin/unshare", "/usr/bin/python3"]
        if not all(os.access(tool, os.X_OK) for tool in tools):
            raise unittest.SkipTest("local Linux parser isolation tools are unavailable")
        probe = subprocess.run(namespace_probe, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=3)
        if probe.returncode:
            raise unittest.SkipTest("local Linux namespace isolation is unavailable")

    def fixture(self, body):
        temporary = TemporaryDirectory(prefix="bounded-pdf-parser-test-")
        self.addCleanup(temporary.cleanup)
        workdir = Path(temporary.name).resolve()
        executable = workdir / "parser-probe"
        executable.write_text("#!/usr/bin/python3\n" + body, encoding="utf-8")
        executable.chmod(0o700)
        (workdir / "original.pdf").write_bytes(b"%PDF-1.7\nsynthetic PDF parser input\n")
        return executable, workdir

    def test_namespace_environment_and_limits_apply_to_parser(self):
        with socket.socket() as host_listener:
            host_listener.bind(("127.0.0.1", 0))
            host_listener.listen()
            host_port = host_listener.getsockname()[1]
            executable, workdir = self.fixture(f"""\
import json
import os
import resource
import socket
import sys
status = dict(line.split(":", 1) for line in open("/proc/self/status") if ":" in line)
facts = {{
    "net": os.readlink("/proc/self/ns/net"),
    "pid": os.getpid(),
    "privilege_escalation_disabled": status["NoNewPrivs"].strip() == "1",
    "no_capabilities": all(not int(status[name], 16) for name in ("CapEff", "CapPrm", "CapInh", "CapBnd", "CapAmb")),
    "secret_inherited": "AIRLINE_PARSER_SYNTHETIC_SECRET" in os.environ,
    "private_home": os.environ["HOME"] == os.environ["TMPDIR"] == "/scratch",
    "workdir": os.getcwd(),
    "limits": {{name: resource.getrlimit(getattr(resource, "RLIMIT_" + name))
               for name in ("CPU", "AS", "FSIZE", "NOFILE", "CORE")}},
}}
try:
    with socket.create_connection(("127.0.0.1", {host_port}), .3):
        facts["host_listener_reachable"] = True
except OSError:
    facts["host_listener_reachable"] = False
with open(sys.argv[4], "w") as output:
    json.dump(facts, output)
""")
            with patch.dict(os.environ, AIRLINE_PARSER_SYNTHETIC_SECRET="test-only"):
                facts = json.loads(parser.run_mineru_candidate(executable, workdir))
        self.assertNotEqual(facts["net"], os.readlink("/proc/self/ns/net"))
        self.assertEqual(facts["pid"], 1)
        self.assertTrue(facts["privilege_escalation_disabled"])
        self.assertTrue(facts["no_capabilities"])
        self.assertTrue(facts["private_home"])
        self.assertEqual(facts["workdir"], "/work")
        self.assertFalse(facts["secret_inherited"])
        self.assertFalse(facts["host_listener_reachable"])
        self.assertEqual(facts["limits"], {
            "CPU": [parser.CPU_SECONDS] * 2, "AS": [parser.ADDRESS_SPACE_BYTES] * 2,
            "FSIZE": [parser.FILE_BYTES] * 2, "NOFILE": [parser.OPEN_FILES] * 2, "CORE": [0, 0],
        })

    def test_only_input_and_curated_runtime_are_readable_and_writes_stay_private(self):
        executable, workdir = self.fixture("""\
import json
import os
import sys

def ok(operation):
    try:
        operation()
    except OSError:
        return False
    return True

def read(path):
    with open(path, "rb") as source:
        return source.read(20)

def write(path):
    with open(path, "wb") as target:
        target.write(b"changed")

os.symlink("../host-marker", "escape")
facts = {
    "input": read(sys.argv[2]).startswith(b"%PDF-"),
    "input_write": ok(lambda: write("original.pdf")),
    "parser_write": ok(lambda: write("parser-probe")),
    "escape_link": ok(lambda: read("escape")),
    "escape_parent": ok(lambda: read("../host-marker")),
    "system_file": ok(lambda: read("/etc/issue")),
    "host_paths": [ok(lambda: read(path)) for path in [
        os.readlink("synthetic-token"), "/proc/1/root/etc/issue", "/proc/sys/kernel/hostname",
    ]],
    "host_directory": ok(lambda: os.listdir("/home")),
    "rename_input": ok(lambda: os.rename("original.pdf", "renamed.pdf")),
    "root_write": ok(lambda: write("/host-marker")),
    "system_write": ok(lambda: write("/usr/lib/python3.12/airline-probe-write")),
    "scratch_write": ok(lambda: write("/scratch/probe")),
}
with open(sys.argv[4], "w") as output:
    json.dump(facts, output)
""")
        sibling = TemporaryDirectory(prefix="airline-parser-host-marker-")
        self.addCleanup(sibling.cleanup)
        marker = Path(sibling.name) / "host-marker"
        marker.write_text("synthetic inaccessible file", encoding="utf-8")
        (workdir / "synthetic-token").symlink_to(marker)
        original = (workdir / "original.pdf").read_bytes()
        code = executable.read_bytes()
        facts = json.loads(parser.run_mineru_candidate(executable, workdir))
        self.assertEqual(facts, {
            "input": True, "input_write": False, "parser_write": False, "escape_link": False,
            "escape_parent": False, "system_file": False, "host_paths": [False, False, False],
            "host_directory": False, "rename_input": False, "root_write": False,
            "system_write": False, "scratch_write": True,
        })
        self.assertEqual((workdir / "original.pdf").read_bytes(), original)
        self.assertEqual(executable.read_bytes(), code)
        self.assertEqual(marker.read_text(encoding="utf-8"), "synthetic inaccessible file")
        self.assertFalse((workdir / ".parser-root").exists())

    def test_unsupported_interpreter_stops_without_running_parser(self):
        executable, workdir = self.fixture("")
        executable.write_text("#!/bin/sh -e\ntouch ran-without-isolation\n", encoding="utf-8")
        with self.assertRaisesRegex(PdfConsultationError, "local_pdf_filesystem_isolation_unavailable"):
            parser.run_mineru_candidate(executable, workdir)
        self.assertFalse((workdir / "ran-without-isolation").exists())
        self.assertFalse((workdir / ".parser-root").exists())

    def test_preexisting_hardlink_to_another_file_is_rejected(self):
        executable, workdir = self.fixture("")
        sibling = TemporaryDirectory(prefix="airline-parser-hardlink-")
        self.addCleanup(sibling.cleanup)
        marker = Path(sibling.name) / "host-marker"
        marker.touch()
        os.link(marker, workdir / "exposed")
        with self.assertRaisesRegex(PdfConsultationError, "pdf_parser_input_or_output_invalid"):
            parser.run_mineru_candidate(executable, workdir)

    def test_wall_deadline_stops_detached_parser_descendants(self):
        executable, workdir = self.fixture("""\
import os
import signal
import time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if not os.fork():
    os.setsid()
    with open("child_started", "w") as ready:
        ready.write("ready")
    time.sleep(2.5)
    open("orphan_wrote", "w").close()
    os._exit(0)
while True:
    time.sleep(.2)
""")
        with patch.object(parser, "WALL_SECONDS", 1):
            with self.assertRaisesRegex(PdfConsultationError, "local_mineru_timeout"):
                parser.run_mineru_candidate(executable, workdir)
        self.assertTrue((workdir / "child_started").exists())
        time.sleep(.6)
        self.assertFalse((workdir / "orphan_wrote").exists())

    def test_supervisor_holds_parser_slot_after_worker_is_killed(self):
        executable, workdir = self.fixture("""\
import os
import time
open("ready", "w").close()
while not os.path.exists("done"):
    time.sleep(.02)
""")
        lock = workdir / "slot"
        lock.touch(mode=0o600)
        program = """\
import fcntl
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from support_workbench.airline import postgres_pdf_parser as parser
parser.WALL_SECONDS = 3
with open(sys.argv[2], "rb") as slot:
    fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
    parser.run_mineru_candidate(Path(sys.argv[3]), Path(sys.argv[4]), slot_fd=slot.fileno())
"""
        worker = subprocess.Popen([sys.executable, "-c", program, str(ROOT / "src"), str(lock),
                                   str(executable), str(workdir)],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        with lock.open("rb") as observer:
            try:
                until = time.monotonic() + 2
                while time.monotonic() < until and not (workdir / "ready").exists():
                    time.sleep(.02)
                self.assertTrue((workdir / "ready").exists())
                worker.kill()
                worker.wait(timeout=2)
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(observer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait(timeout=2)
                (workdir / "done").touch()
                until = time.monotonic() + 5
                while True:
                    try:
                        fcntl.flock(observer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= until:
                            raise
                        time.sleep(.02)
