"""Private, durable local content-addressed objects; not an S3 implementation.

The service serializes put/collection under its DB coordinator lock. Host users
with this application's UID and the filesystem are trusted.
"""
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from .guard import Rejected

ROOT = Path(__file__).resolve().parents[2]
KEY = re.compile(r'[a-f0-9]{64}-[a-f0-9]{64}')


class LocalObjects:
    def __init__(self, root):
        path = Path(root).absolute()
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT / 'runtime'):
            raise ValueError('private_project_object_directory_required')
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root = path.resolve()
        info = self.root.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('private_project_object_directory_required')

    def bind(self, identity):
        """Prevent GC with a different database/schema against the same root."""
        path = self.root / '.binding'
        expected = hashlib.sha256(identity.encode()).hexdigest().encode()
        if path.exists() or path.is_symlink():
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, 'rb') as stream:
                if stream.read(65) != expected:
                    raise ValueError('object_database_binding_mismatch')
            return
        if self.keys():
            raise ValueError('unbound_existing_object_directory')
        fd, temporary = tempfile.mkstemp(prefix='.pending-', dir=self.root)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(expected); stream.flush(); os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                return self.bind(identity)
            self._sync()
        finally:
            Path(temporary).unlink(missing_ok=True)

    @staticmethod
    def key(workspace, digest):
        if not re.fullmatch('[a-f0-9]{64}', digest):
            raise ValueError('invalid_object_digest')
        return hashlib.sha256(workspace.encode()).hexdigest() + '-' + digest

    def _path(self, key):
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ValueError('invalid_object_key')
        return self.root / key

    def _sync(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def put(self, workspace, data):
        digest = hashlib.sha256(data).hexdigest()
        key = self.key(workspace, digest)
        path = self._path(key)
        temporary = None
        try:
            if path.exists() or path.is_symlink():
                self.read(key)
                return key
            fd, temporary = tempfile.mkstemp(prefix='.pending-', dir=self.root)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # No overwrite, including if the target is a symlink.
            os.link(temporary, path)
            os.unlink(temporary)
            temporary = None
            self._sync()
            return key
        except OSError:
            raise Rejected('object_store_unavailable') from None
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def read(self, key):
        try:
            fd = os.open(self._path(key), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= 256000:
                    raise Rejected('object_integrity_failure')
                data = stream.read(256001)
            if hashlib.sha256(data).hexdigest() != key[-64:]:
                raise Rejected('object_integrity_failure')
            return data
        except OSError:
            raise Rejected('object_store_unavailable') from None

    def delete(self, key):
        try:
            self._path(key).unlink(missing_ok=True)
            self._sync()
        except OSError:
            raise Rejected('object_store_unavailable') from None

    def keys(self):
        return sorted(p.name for p in self.root.iterdir() if KEY.fullmatch(p.name))

    def clear_pending(self):
        # Only called while the import coordinator is held, so no put is active.
        for path in self.root.glob('.pending-*'):
            path.unlink()
        self._sync()
