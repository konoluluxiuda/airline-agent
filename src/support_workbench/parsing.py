"""Bounded, single-host document parser; no HTTP upload or arbitrary-code tool.

The Docker daemon and project operator are trusted. Container inputs never
receive daemon access, application credentials, database mounts or host paths.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / 'runtime/parser-sandbox'
IMAGE = 'python@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72'
LABEL = 'support-workbench.parser=' + hashlib.sha256(str(ROOT).encode()).hexdigest()[:16]
PARSER = Path(__file__).with_name('parser_payload.py')
SUPERVISOR = Path(__file__).with_name('parser_supervisor.py')
OUTPUT_LIMIT = 1_048_576
DOCKER_ENV = {'PATH': '/usr/bin:/bin', 'HOME': str(STATE), 'LANG': 'C.UTF-8',
              'DOCKER_HOST': 'unix:///var/run/docker.sock'}


class ParseRejected(RuntimeError):
    """Only stable error codes, never container output or source contents."""


def _docker(*args, timeout=10):
    try:
        result = subprocess.run(['/usr/bin/docker', *args], env=DOCKER_ENV,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=timeout, check=True)
        return result.stdout.decode().strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ParseRejected('parser_infrastructure_unavailable') from None


def _initialize():
    STATE.mkdir(mode=0o700, exist_ok=True)
    status = STATE.lstat()
    if STATE.is_symlink() or status.st_uid != os.getuid() or status.st_mode & 0o077:
        raise ParseRejected('parser_state_not_private')


def _remove(name):
    # Only the exact randomly named, project-labelled parser can be removed.
    owned = json.loads(_docker('inspect', '--format', '{{json .Config.Labels}}', name))
    key, value = LABEL.split('=', 1)
    if owned.get(key) != value:
        raise ParseRejected('parser_cleanup_ownership_mismatch')
    _docker('rm', '-f', name)


@contextmanager
def _slot():
    _initialize()
    descriptor = os.open(STATE / 'slot.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ParseRejected('parser_busy') from None
        # A caller crash releases flock but may leave a bounded container. Do
        # not admit another until it exits; reclaim only our labelled leftovers.
        names = _docker('ps', '-a', '--filter', 'label=' + LABEL, '--format', '{{.Names}}').splitlines()
        for name in names:
            if not re.fullmatch(r'support-parse-[a-f0-9]{32}', name):
                raise ParseRejected('parser_cleanup_ownership_mismatch')
            if _docker('inspect', '--format', '{{.State.Running}}', name) == 'true':
                raise ParseRejected('parser_busy')
            _remove(name)
        for path in STATE.glob('job-*'):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
        yield
    finally:
        os.close(descriptor)


def _create_arguments(name, source, parser):
    return ['create', '--pull=never', '--name', name, '--label', LABEL,
            '--network=none', '--user=65534:65534', '--read-only',
            '--cap-drop=ALL', '--security-opt=no-new-privileges',
            '--memory=128m', '--memory-swap=128m', '--cpus=0.5', '--pids-limit=16',
            '--shm-size=1m', '--ipc=none', '--log-driver=none',
            '--ulimit', 'core=0:0', '--ulimit', 'nofile=64:64',
            '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=8m,mode=700,uid=65534,gid=65534',
            '--mount', f'type=bind,src={source},dst=/input,readonly',
            '--mount', f'type=bind,src={parser},dst=/parser.py,readonly',
            '--mount', f'type=bind,src={SUPERVISOR},dst=/supervisor.py,readonly',
            '--workdir=/tmp', '--entrypoint=python3', IMAGE, '-I', '-B', '/supervisor.py']


def _attach(name):
    # Bound Docker CLI output too; never capture unlimited malicious stdout.
    child = subprocess.Popen(['/usr/bin/docker', 'start', '--attach', name],
                             env=DOCKER_ENV, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    output = bytearray()
    deadline = time.monotonic() + 15
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ParseRejected('parser_timeout')
                for key, _ in selector.select(min(0.1, remaining)):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        break
                    output.extend(chunk)
                    if len(output) > OUTPUT_LIMIT:
                        raise ParseRejected('parser_output_limit')
        child.wait(timeout=max(0.001, deadline - time.monotonic()))
        state = json.loads(_docker('inspect', '--format', '{{json .State}}', name))
        code = state['ExitCode']
        if state['Running'] or code != 0 or child.returncode != 0:
            reason = {20: 'invalid_text', 24: 'parser_timeout', 25: 'parser_output_limit',
                      26: 'parser_resource_or_execution_failure'}.get(code, 'parser_resource_or_execution_failure')
            raise ParseRejected(reason)
        return bytes(output)
    except subprocess.TimeoutExpired:
        raise ParseRejected('parser_timeout') from None
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
        child.stdout.close()


def _execute(content, parser=PARSER):
    """Internal trusted-code seam for isolation probes, never exposed as a tool."""
    with _slot():
        with tempfile.TemporaryDirectory(prefix='job-', dir=STATE) as temporary:
            source = Path(temporary) / 'input'
            source.write_bytes(content)
            source.chmod(0o444)
            name = 'support-parse-' + uuid4().hex
            created = False
            try:
                _docker(*_create_arguments(name, source, parser))
                created = True
                return _attach(name)
            finally:
                if created:
                    _remove(name)
                # A daemon create timeout can leave a late-created container.
                # Its project label is reconciled under the next slot lock.


def parse_document(content, *, filename):
    if (not isinstance(filename, str) or not 1 <= len(filename) <= 200
            or filename in ('.', '..') or any(c in filename for c in '/\\\x00')
            or any(ord(c) < 32 for c in filename)):
        raise ParseRejected('invalid_filename')
    if Path(filename).suffix.lower() not in ('.txt', '.md'):
        raise ParseRejected('unsupported_format')
    if not isinstance(content, bytes) or not 1 <= len(content) <= 256_000:
        raise ParseRejected('document_size_limit')
    raw_digest = hashlib.sha256(content).hexdigest()
    output = _execute(content)
    try:
        parsed = json.loads(output)
        body = parsed['body']
        if (set(parsed) != {'body'} or not isinstance(body, str) or not body.strip()
                or len(body.encode()) > 256_000
                or any(ord(c) < 32 and c not in '\t\r\n' for c in body)):
            raise ValueError()
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise ParseRejected('invalid_parser_result') from None
    return {'body': body, 'raw_sha256': raw_digest, 'parser': 'utf8-literal-v1',
            'parser_sha256': hashlib.sha256(PARSER.read_bytes()).hexdigest(),
            'image': IMAGE, 'trust': 'untrusted_source_data'}


def parse_and_ingest(store, principal, *, content, filename, source_key, version, title):
    # Authorization before expensive parsing; no database lock across parsing.
    with store.connection() as db:
        workspace = store._member(db, principal, write=True)['workspace']
    result = parse_document(content, filename=filename)
    return store.ingest(principal, source_key=source_key, version=version, title=title,
                        body=result['body'], expected_workspace=workspace,
                        provenance={k: v for k, v in result.items() if k != 'body'})
