import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from support_workbench import parsing
from support_workbench.knowledge import AccessDenied, EvidenceUnavailable, KnowledgeStore, Principal

OUTPUT = Path(os.environ['SUPPORT_PARSER_EVIDENCE'])


class ParserIsolation(unittest.TestCase):
    def probe(self, name, code, expected=None):
        script = OUTPUT / (name + '.py')
        script.write_text(code)
        script.chmod(0o444)
        started = time.monotonic()
        try:
            result = parsing._execute(b'fixture', script)
        except parsing.ParseRejected as error:
            result = str(error)
            self.assertEqual(result, expected)
        else:
            self.assertIsNone(expected)
            result = json.loads(result)
        elapsed = time.monotonic() - started
        (OUTPUT / (name + '.json')).write_text(json.dumps({'result': result, 'seconds': elapsed}, indent=2))
        self.assertLess(elapsed, 15)
        self.assertFalse(parsing._docker('ps', '-a', '--filter', 'label=' + parsing.LABEL, '--format', '{{.Names}}'))
        self.assertFalse(list(parsing.STATE.glob('job-*')))
        return result

    def test_01_real_uid_files_network_capabilities_and_resource_configuration(self):
        canary = OUTPUT / 'host-private-canary'
        canary.write_text('host-private-canary')
        self.addCleanup(canary.unlink)
        result = self.probe('isolation', f'''
import json, os, pathlib, resource, socket
p = pathlib.Path
assert os.getuid() == 65534
assert not p({str(canary)!r}).exists()
assert not p('/var/run/docker.sock').exists()
assert not p('/home/zry').exists()
assert not p('/proc/1/root/home/zry').exists()
mounts = {{parts[1]: parts[3].split(',') for parts in
          (line.split() for line in p('/proc/mounts').read_text().splitlines())}}
assert all('ro' in mounts[path] for path in ['/', '/input', '/parser.py', '/supervisor.py'])
assert all(flag in mounts['/tmp'] for flag in ['noexec', 'nosuid', 'nodev'])
for path in ['/input', '/parser.py', '/etc/passwd']:
    try:
        open(path, 'a').write('bad')
    except OSError:
        pass
    else:
        raise AssertionError(path)
status = p('/proc/self/status').read_text()
fields = dict(line.split(':', 1) for line in status.splitlines() if ':' in line)
assert int(fields['CapEff'].strip(), 16) == 0
assert fields['NoNewPrivs'].strip() == '1'
assert fields['Seccomp'].strip() == '2'
assert set(os.environ) <= {{'LANG', 'LC_CTYPE'}}
s = socket.socket(); s.settimeout(.2)
try:
    s.connect(('1.1.1.1', 80))
except OSError as error:
    network_error = error.errno
else:
    raise AssertionError('unexpected_network')
assert network_error in (101, 113)
cgroup = p('/sys/fs/cgroup')
values = {{key: (cgroup / key).read_text().strip() for key in
          ['memory.max', 'memory.swap.max', 'cpu.max', 'pids.max']}}
assert values == {{'memory.max': '134217728', 'memory.swap.max': '0',
                  'cpu.max': '50000 100000', 'pids.max': '16'}}
assert resource.getrlimit(resource.RLIMIT_CPU) == (2, 2)
assert resource.getrlimit(resource.RLIMIT_AS) == (100663296, 100663296)
print(json.dumps({{'uid': os.getuid(), 'network_errno': network_error,
                  'cgroup': values, 'cap_eff': fields['CapEff'].strip(),
                  'no_new_privs': fields['NoNewPrivs'].strip(), 'seccomp': fields['Seccomp'].strip()}}))
''')
        self.assertEqual(result['uid'], 65534)

    def test_02_literal_markdown_never_fetches_or_executes(self):
        body = '# 中文\n![url](http://169.254.169.254/latest/meta-data/)\n!include /etc/passwd\n<script>alert(1)</script>\n```python\nraise Exception()\n```'
        result = parsing.parse_document(b'\xef\xbb\xbf' + body.encode(), filename='guide.md')
        self.assertEqual(result['body'], body)
        self.assertEqual(result['raw_sha256'], hashlib.sha256(b'\xef\xbb\xbf' + body.encode()).hexdigest())
        (OUTPUT / 'literal.json').write_text(json.dumps({k: v for k, v in result.items() if k != 'body'}, indent=2))

    def test_03_bad_inputs_rejected_without_starting_container(self):
        with patch.object(parsing, '_execute') as execute:
            for filename in ('../x.txt', '/tmp/x.md', 'x\\y.txt', 'bad\x00.txt', 'a\n.md', 'x.pdf', 'x.zip'):
                with self.subTest(filename=repr(filename)), self.assertRaises(parsing.ParseRejected):
                    parsing.parse_document(b'valid', filename=filename)
            for raw in (b'', b'x' * 256001, 'text'):
                with self.assertRaises(parsing.ParseRejected):
                    parsing.parse_document(raw, filename='x.txt')
            execute.assert_not_called()

    def test_04_bad_encoding_binary_and_empty_text_rejected(self):
        for raw in (b'\xff', b'x\x00', b' \n\t'):
            with self.subTest(raw=repr(raw)), self.assertRaisesRegex(parsing.ParseRejected, '^invalid_text$'):
                parsing.parse_document(raw, filename='x.txt')

    def test_05_wall_timeout(self):
        self.probe('wall-timeout', 'import time\ntime.sleep(60)\n', 'parser_timeout')

    def test_06_cpu_limit(self):
        self.probe('cpu-limit', 'while True: pass\n', 'parser_resource_or_execution_failure')

    def test_07_address_space_limit(self):
        self.probe('memory-limit', "x = bytearray(200 * 1024 * 1024)\n", 'parser_resource_or_execution_failure')

    def test_08_output_flood(self):
        self.probe('output-limit', "import os\nwhile True: os.write(1, b'x' * 65536)\n", 'parser_output_limit')

    def test_09_file_size_limit(self):
        # Linux may return a short first write at RLIMIT_FSIZE. Check the actual
        # size, then verify that writing beyond the cap fails.
        self.probe('file-limit', '''
import errno, json, os
with open('/tmp/big', 'wb', buffering=0) as f:
    written = f.write(b'x' * (2 * 1024 * 1024))
    assert written == os.stat('/tmp/big').st_size == 1048576
    try:
        f.write(b'x')
    except OSError as error:
        assert error.errno == errno.EFBIG
    else:
        raise AssertionError('unbounded_file')
print(json.dumps({'file_bytes': written, 'overflow_rejected': True}))
''')

    def test_10_process_limit(self):
        result = self.probe('pids-limit', '''
import json, os, signal, time
children = []
try:
    for _ in range(40):
        try:
            pid = os.fork()
        except BlockingIOError:
            break
        if pid == 0:
            time.sleep(30); os._exit(0)
        children.append(pid)
    assert 1 <= len(children) <= 14
    print(json.dumps({'spawned': len(children), 'limit_reached': True}))
finally:
    for pid in children:
        os.kill(pid, signal.SIGKILL); os.waitpid(pid, 0)
''')
        self.assertTrue(result['limit_reached'])

    def test_11_cross_process_busy_and_after_host_death_recovery(self):
        script = OUTPUT / 'host-death-payload.py'
        script.write_text('import time\ntime.sleep(60)\n')
        script.chmod(0o444)
        child = subprocess.Popen([sys.executable, '-c',
            'from pathlib import Path; from support_workbench.parsing import _execute; '
            f'_execute(b"fixture", Path({str(script)!r}))'],
            env={'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(parsing.ROOT / 'src')},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while not parsing._docker('ps', '--filter', 'label=' + parsing.LABEL, '--format', '{{.Names}}'):
                self.assertIsNone(child.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.05)
            with self.assertRaisesRegex(parsing.ParseRejected, '^parser_busy$'):
                parsing.parse_document(b'another', filename='x.txt')
            child.kill(); child.wait()
            with self.assertRaisesRegex(parsing.ParseRejected, '^parser_busy$'):
                parsing.parse_document(b'another', filename='x.txt')
            while parsing._docker('ps', '--filter', 'label=' + parsing.LABEL, '--format', '{{.Names}}'):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.1)
            self.assertEqual(parsing.parse_document(b'after crash', filename='x.txt')['body'], 'after crash')
            self.assertFalse(list(parsing.STATE.glob('job-*')))
        finally:
            if child.poll() is None:
                child.kill(); child.wait()

    def test_12_result_boundary_and_maximum_input(self):
        self.assertEqual(len(parsing.parse_document(b'x' * 256000, filename='limit.txt')['body']), 256000)
        for output in (b'bad json', b'{"body": "ok", "command": "bad"}', b'{"body": 1}', b'{"body":""}', b'[' * 2000):
            with patch.object(parsing, '_execute', return_value=output):
                with self.assertRaisesRegex(parsing.ParseRejected, '^invalid_parser_result$'):
                    parsing.parse_document(b'ok', filename='x.txt')

    def test_17_aggregate_memory_cgroup_kills_excess_allocation(self):
        self.probe('cgroup-memory', '''
import json, pathlib, subprocess, sys
children = [subprocess.Popen([sys.executable, '-I', '-c',
    'import time; x = bytearray(50*1024*1024); time.sleep(1)']) for _ in range(3)]
codes = [child.wait() for child in children]
events = dict(line.split() for line in pathlib.Path('/sys/fs/cgroup/memory.events').read_text().splitlines())
assert -9 in codes and int(events['oom_kill']) >= 1
print(json.dumps({'child_exit_codes': codes, 'oom_kill': int(events['oom_kill'])}))
''')

    def test_18_tmpfs_aggregate_capacity(self):
        self.probe('tmpfs-limit', '''
import errno, json, os
try:
    for i in range(10):
        with open('/tmp/part' + str(i), 'wb') as f:
            f.write(b'x' * 1048576)
except OSError as error:
    assert error.errno == errno.ENOSPC
else:
    raise AssertionError('unbounded_tmpfs')
total = sum(os.stat('/tmp/' + name).st_size for name in os.listdir('/tmp'))
assert total <= 8388608
print(json.dumps({'bytes': total, 'overflow_rejected': True}))
''')


class ParserStorage(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=parsing.ROOT / 'runtime')
        self.addCleanup(self.temporary.cleanup)
        self.store = KnowledgeStore(Path(self.temporary.name) / 'knowledge.sqlite')
        self.editor, self.reader, self.other = map(Principal, ('editor', 'reader', 'other'))
        self.store.provision('editor', 'alpha', 'editor')
        self.store.provision('reader', 'alpha')
        self.store.provision('other', 'beta', 'editor')

    def ingest(self, principal=None, **kwargs):
        args = dict(content=b'TestClient lifespan fixture', filename='guide.md',
                    source_key='fixture-guide', version='1.0', title='Fixture guide')
        args.update(kwargs)
        return parsing.parse_and_ingest(self.store, principal or self.editor, **args)

    def test_13_real_parse_to_atomic_index_dedup_and_withdraw(self):
        eid = self.ingest()
        self.assertEqual(eid, self.ingest(filename='renamed.txt'))
        self.assertEqual(self.store.search(self.reader, query='TestClient', version='1.0')['hits'][0]['evidence_id'], eid)
        with self.assertRaises(EvidenceUnavailable):
            self.store.read(self.other, evidence_id=eid, version='1.0')
        old = self.store.read(self.reader, evidence_id=eid, version='1.0', full=True)
        self.assertEqual(old['provenance']['parser'], 'utf8-literal-v1')
        with self.assertRaises(parsing.ParseRejected):
            self.ingest(content=b'\xff')
        self.assertEqual(self.store.read(self.reader, evidence_id=eid, version='1.0'), old)
        fresh = self.ingest(content=b'TestClient replacement')
        self.assertNotEqual(fresh, eid)
        with self.assertRaises(EvidenceUnavailable):
            self.store.read(self.reader, evidence_id=eid, version='1.0')
        self.store.withdraw(self.editor, fresh)
        self.assertEqual(self.store.search(self.reader, query='TestClient', version='1.0')['hits'], [])

    def test_14_authorize_before_expensive_parse(self):
        with patch.object(parsing, 'parse_document') as parse:
            with self.assertRaises(AccessDenied):
                self.ingest(self.reader)
            parse.assert_not_called()

    def test_15_revoke_or_move_during_parse_cannot_publish(self):
        def fake_parse(*args, **kwargs):
            mutation()
            return {'body': 'TestClient race fixture', 'parser': 'fixture-only'}
        for mutation in (lambda: self.store.revoke_member('editor'),
                         lambda: self.store.provision('editor', 'beta', 'editor'),
                         lambda: self.store.provision('editor', 'alpha', 'reader')):
            self.store.provision('editor', 'alpha', 'editor')
            with patch.object(parsing, 'parse_document', side_effect=fake_parse):
                with self.assertRaises(AccessDenied):
                    self.ingest()
            with self.store.connection() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM evidence').fetchone()[0], 0)

    def test_16_parse_holds_no_storage_lock(self):
        # A fresh DB connection in a different thread remains usable while a
        # parser callback is pending; this is not a load/performance claim.
        def fake_parse(*args, **kwargs):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                found = pool.submit(self.store.search, self.reader, query='fixture', version='1.0').result(timeout=1)
            self.assertEqual(found['hits'], [])
            return {'body': 'fixture', 'parser': 'fixture-only'}
        with patch.object(parsing, 'parse_document', side_effect=fake_parse):
            self.ingest()
