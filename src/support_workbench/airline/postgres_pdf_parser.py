"""Run local MinerU with a private filesystem for queued PDF candidates."""

import ctypes
import os
from pathlib import Path
import re
import shlex
import signal
import stat
import subprocess
import sys
import time


WALL_SECONDS = 35
CPU_SECONDS = 30
ADDRESS_SPACE_BYTES = 4 * 1024**3
FILE_BYTES = 16 * 1024**2
OPEN_FILES = 96

# Linux mount flags and prctl operations for the isolated helper.
_RDONLY, _NOSUID, _NODEV, _NOEXEC = 1, 2, 4, 8
_REMOUNT, _BIND = 32, 4096
_CAPBSET_READ, _CAPBSET_DROP, _NO_NEW_PRIVS = 23, 24, 38
_SETUP_FAILURE = 125
_PRIVATE_TMPFS = "size=32m,mode=0700"
_TASK_DIRECTORY = "/work"
_PYTHON_NAME = re.compile(r"python3(?:\.\d+)?\Z")
_LIBRARY_NAME = re.compile(r"(?:lib[^/]+\.so(?:\.[^/]+)?|ld-[^/]+\.so(?:\.[^/]+)?)\Z")
_SHARED_FILES = (
    "/etc/ld.so.cache", "/etc/fonts", "/usr/lib/locale", "/usr/share/fontconfig",
    "/usr/share/fonts", "/usr/share/zoneinfo", "/usr/share/terminfo", "/usr/lib/terminfo",
)


def _mount(source, target, filesystem=None, *, flags=0, options=None, libc):
    source, target, filesystem, options = (
        None if value is None else os.fsencode(value) for value in (source, target, filesystem, options)
    )
    if libc.mount(source, target, filesystem, ctypes.c_ulong(flags), options):
        raise OSError(ctypes.get_errno(), "parser mount failed")


def _bind(root, source, target, *, readonly=True, device=False, noexec=False, libc):
    source = Path(source)
    item = root / str(target).lstrip("/")
    item.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        item.mkdir(exist_ok=True)
    elif not item.is_file():
        item.touch(exist_ok=False)
    _mount(source, item, flags=_BIND, libc=libc)
    flags = _BIND | _REMOUNT | _NOSUID
    if not device:
        flags |= _NODEV
    if readonly:
        flags |= _RDONLY
    if not readonly or noexec:
        flags |= _NOEXEC
    _mount(None, item, flags=flags, libc=libc)


def _venv_interpreter(path, root, libc):
    interpreter = Path(path)
    target = interpreter.resolve(strict=True)
    if not interpreter.is_absolute() or not _PYTHON_NAME.fullmatch(target.name):
        raise ValueError("expected a Python interpreter")
    match = re.fullmatch(r"python(3\.\d+)", target.name)
    if not match or target.parent.name != "bin":
        raise ValueError("unsupported Python layout")
    prefix = target.parent.parent
    stdlib = prefix / "lib" / ("python" + match[1])
    if not stdlib.is_dir() or prefix in {Path("/"), Path("/home"), Path("/tmp")}:
        raise ValueError("expected a Python standard library")
    _bind(root, target, target, libc=libc)
    _bind(root, stdlib, stdlib, libc=libc)
    if interpreter != target:
        _bind(root, target, interpreter, libc=libc)
    if prefix != Path("/usr"):
        for library in sorted((prefix / "lib").iterdir()):
            if _LIBRARY_NAME.fullmatch(library.name) and library.is_file():
                resolved = library.resolve(strict=True)
                if resolved.parent != prefix / "lib":
                    raise ValueError("unexpected Python shared-library target")
                _bind(root, resolved, library, libc=libc)
        # A dedicated MinerU venv is recognized by its own pyvenv.cfg. Preserve
        # its interpreter and dependency paths as used by the original shebang.
        venv = interpreter.parent.parent
        config = venv / "pyvenv.cfg"
        if venv != prefix and config.is_file():
            config_body = config.read_text(encoding="utf-8")
            if "include-system-site-packages = false" not in config_body.splitlines():
                raise ValueError("expected a venv without system site packages")
            imports = venv / "lib" / stdlib.name / "site-packages"
            if imports.resolve(strict=True) != imports or not imports.is_dir():
                raise ValueError("expected a private venv dependency directory")
            # Hide Conda's base packages from this venv. A fresh, empty tmpfs
            # covers the existing directory inside the read-only runtime mount.
            base_packages = root / str(stdlib / "site-packages").lstrip("/")
            if base_packages.is_dir():
                _mount("tmpfs", base_packages, "tmpfs", flags=_RDONLY | _NOSUID | _NODEV | _NOEXEC,
                       options="size=4k", libc=libc)
            _bind(root, config, config, libc=libc)
            _bind(root, imports, imports, libc=libc)


def _mount_parser(root, workdir, executable, libc):
    _mount("tmpfs", root, "tmpfs", flags=_NOSUID | _NODEV, options=_PRIVATE_TMPFS, libc=libc)
    # System user-space shared libraries and loader. Bind mounts are
    # non-recursive and use a read-only view.
    platform = os.uname().machine
    triplet = {"x86_64": "x86_64-linux-gnu", "aarch64": "aarch64-linux-gnu"}.get(platform)
    if triplet is None:
        raise ValueError("unsupported parser architecture")
    library = Path("/usr/lib") / triplet
    _bind(root, library, library, libc=libc)
    os.symlink("usr/lib", root / "lib")
    if (Path("/usr/lib64")).is_dir():
        _bind(root, "/usr/lib64", "/usr/lib64", libc=libc)
        os.symlink("usr/lib64", root / "lib64")
    for shared in _SHARED_FILES:
        if Path(shared).exists():
            _bind(root, shared, shared, libc=libc)
    for path in ("/dev/null", "/dev/urandom", "/dev/random"):
        _bind(root, path, path, device=True, libc=libc)
    _bind(root, workdir, _TASK_DIRECTORY, readonly=False, libc=libc)
    _bind(root, workdir / "original.pdf", _TASK_DIRECTORY + "/original.pdf", libc=libc)
    # Hide the empty host mount point also visible through the work bind.
    _mount("tmpfs", root / "work" / ".parser-root", "tmpfs",
           flags=_RDONLY | _NOSUID | _NODEV | _NOEXEC, options="size=4k", libc=libc)
    # Expose only the parser's status and networking identity. Mounting all
    # of proc would also expose system-wide information from the host kernel.
    _bind(root, "/proc/self/status", "/proc/self/status", noexec=True, libc=libc)
    (root / "proc" / "self" / "ns").mkdir()
    network = os.readlink("/proc/self/ns/net")
    os.symlink(network, root / "proc" / "self" / "ns" / "net")

    with executable.open("rb") as handle:
        first = handle.readline(256)
    if first.startswith(b"#!"):
        command = shlex.split(first[2:].decode("utf-8"))
        if len(command) != 1:
            raise ValueError("expected an explicit parser shebang")
        interpreter = Path(command[0])
        if interpreter in {Path("/bin/sh"), Path("/usr/bin/sh")}:
            _bind(root, interpreter, interpreter, libc=libc)
        else:
            _venv_interpreter(interpreter, root, libc)
    elif not first.startswith(b"\x7fELF"):
        raise ValueError("expected an executable parser")
    _bind(root, executable, "/parser", libc=libc)
    if executable.is_relative_to(workdir):
        _bind(root, executable, Path(_TASK_DIRECTORY) / executable.relative_to(workdir), libc=libc)
    (root / "scratch").mkdir(mode=0o700)
    _mount("tmpfs", root / "scratch", "tmpfs", flags=_NOSUID | _NODEV | _NOEXEC,
           options=_PRIVATE_TMPFS, libc=libc)
    (root / "scratch" / "shm").mkdir(mode=0o700)
    os.symlink("/scratch/shm", root / "dev" / "shm")
    _mount(None, root, "tmpfs", flags=_REMOUNT | _RDONLY | _NOSUID | _NODEV, options=_PRIVATE_TMPFS, libc=libc)


def _run_isolated(root, workdir, executable):
    import resource

    libc = ctypes.CDLL(None, use_errno=True)
    _mount_parser(root, workdir, executable, libc)
    # Chroot with the current directory reset, then drop every capability from
    # the bounding set. No external file descriptor reaches the parser.
    os.chroot(root)
    os.chdir(_TASK_DIRECTORY)
    if libc.prctl(_NO_NEW_PRIVS, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "could not disable privilege gain")
    for capability in range(64):
        if libc.prctl(_CAPBSET_READ, capability, 0, 0, 0) < 0:
            break
        if libc.prctl(_CAPBSET_DROP, capability, 0, 0, 0):
            raise OSError(ctypes.get_errno(), "could not drop capability")
    cap_header = (ctypes.c_uint32 * 2)(0x20080522, 0)
    cap_data = (ctypes.c_uint32 * 6)()
    if libc.capset(ctypes.byref(cap_header), ctypes.byref(cap_data)):
        raise OSError(ctypes.get_errno(), "could not clear capabilities")
    # The external supervisor retains the queue slot. Clear every remaining
    # descriptor above stdio before invoking the parser.
    os.closerange(3, resource.getrlimit(resource.RLIMIT_NOFILE)[1])
    for limit, value in ((resource.RLIMIT_AS, ADDRESS_SPACE_BYTES), (resource.RLIMIT_CPU, CPU_SECONDS),
                         (resource.RLIMIT_FSIZE, FILE_BYTES), (resource.RLIMIT_NOFILE, OPEN_FILES),
                         (resource.RLIMIT_CORE, 0)):
        resource.setrlimit(limit, (value, value))
    arguments = ["/parser", "parse", _TASK_DIRECTORY + "/original.pdf", "--output",
                 _TASK_DIRECTORY + "/middle.json", "--format", "middle_json",
                 "--tier", "flash", "--ocr-mode", "txt"]
    os.execve(arguments[0], arguments, os.environ)


def _stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def run_mineru_candidate(executable: Path, workdir: Path, *, slot_fd=None) -> bytes:
    """Return a size-bounded local parse artifact from an owned private directory."""
    from .pdf_consultation import PdfConsultationError, _PDF_LIMIT, _RESULT_LIMIT, _read, _require

    executable, workdir = Path(executable), Path(workdir)
    _require(executable.is_absolute() and executable.resolve() == executable
             and executable.is_file() and os.access(executable, os.X_OK),
             "local_mineru_executable_required")
    try:
        info = workdir.lstat()
        _require(workdir.is_absolute() and workdir.resolve() == workdir and stat.S_ISDIR(info.st_mode)
                 and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                 "private_pdf_parser_workspace_required")
        original = workdir / "original.pdf"
        output = workdir / "middle.json"
        original_info = original.lstat()
        entries = [item.lstat() for item in workdir.iterdir()]
        safe_entries = all(stat.S_ISLNK(item.st_mode) or (stat.S_ISREG(item.st_mode) and item.st_nlink == 1)
                           for item in entries)
        _require(stat.S_ISREG(original_info.st_mode) and safe_entries and not os.path.lexists(output)
                 and _read(original, _PDF_LIMIT).startswith(b"%PDF-"),
                 "pdf_parser_input_or_output_invalid")
        environment = {
            "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
            "HOME": "/scratch", "TMPDIR": "/scratch",
            "MINERU_HOME": "/scratch/mineru-home", "XDG_CACHE_HOME": "/scratch/mineru-cache",
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "MINERU_TELEMETRY_DISABLED": "1",
            "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
        }
        # Keep a wall clock outside the namespace. It tears down unshare
        # and the PID namespace even if the queue Worker itself disappears.
        held_slot = () if slot_fd is None else (slot_fd,)
        root = workdir / ".parser-root"
        root.mkdir(mode=0o700)
        try:
            command = [
                "/usr/bin/timeout", "--foreground", "--kill-after=1s", f"{WALL_SECONDS}s",
                "/usr/bin/unshare", "--map-root-user", "--mount", "--net", "--pid", "--fork",
                "--kill-child=SIGKILL", "--",
                "/usr/bin/python3", "-I", str(Path(__file__).resolve()), root, str(workdir), str(executable),
            ]
            started = time.monotonic()
            process = subprocess.Popen(command, cwd=workdir, env=environment, close_fds=True, pass_fds=held_slot,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                status = process.wait(timeout=WALL_SECONDS + 3)
            except subprocess.TimeoutExpired:
                _stop(process)
                raise PdfConsultationError("local_mineru_timeout") from None
            except BaseException:
                _stop(process)
                raise
        finally:
            root.rmdir()
        # GNU timeout reports 137 when it must escalate to SIGKILL.
        timed_out = status == 124 or (status == 137 and time.monotonic() - started >= WALL_SECONDS)
        _require(not timed_out, "local_mineru_timeout")
        _require(status != _SETUP_FAILURE, "local_pdf_filesystem_isolation_unavailable")
        _require(status == 0, "offline_mineru_failed")
        return _read(output, _RESULT_LIMIT)
    except OSError:
        raise PdfConsultationError("local_mineru_unavailable") from None


if __name__ == "__main__":
    try:
        _run_isolated(*map(Path, sys.argv[1:4]))
    except (OSError, ValueError):
        sys.exit(_SETUP_FAILURE)
