"""Trusted container PID 1; also bounds lifetime after the host caller dies.

Only /parser.py is executed. Never dispatch code supplied in a document.
"""
import os
import resource
import selectors
import signal
import subprocess
import sys
import time

LIMIT = 1_048_576


def limits():
    resource.setrlimit(resource.RLIMIT_AS, (96 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main():
    # A separate alarm also covers unexpected supervisor blocking. PID 1 exits
    # on this handled signal; the kernel tears down its remaining PID namespace.
    signal.signal(signal.SIGALRM, lambda *_: os._exit(24))
    signal.alarm(7)
    child = subprocess.Popen([sys.executable, '-I', '-B', '/parser.py'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env={'LANG': 'C.UTF-8'},
                             preexec_fn=limits, start_new_session=True)
    output = bytearray()
    deadline = time.monotonic() + 5
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                os._exit(24)
            for key, _ in selector.select(min(0.1, remaining)):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                    break
                output.extend(chunk)
                if len(output) > LIMIT:
                    os._exit(25)
    try:
        status = child.wait(timeout=max(0.001, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        os._exit(24)
    if status != 0:
        os._exit(20 if status == 20 else 26)
    sys.stdout.buffer.write(output)
    sys.stdout.buffer.flush()


if __name__ == '__main__':
    main()
