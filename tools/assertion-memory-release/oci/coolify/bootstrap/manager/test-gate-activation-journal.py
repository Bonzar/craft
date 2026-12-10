"""Durable root-controlled TEST activation transaction record; no host commands."""
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile


class Journal:
    def __init__(self, root, marker_type, *, owner=0, _fixture_parent=None):
        self.root = Path(root)
        self.marker_type = marker_type
        self.owner = owner
        self.marker_path = self.root / "test-activation.pending.json"
        self._locked = False
        # Non-root filesystem fixtures may stop at their own synthetic anchor.
        # No production CLI or environment accepts this argument.
        anchor = Path(_fixture_parent) if _fixture_parent is not None else Path("/")
        if not self.root.is_absolute() or self.root.resolve(strict=True)!=self.root or anchor not in self.root.parents:
            raise ValueError("Untrusted TEST activation state directory")
        for entry in (self.root,*self.root.parents):
            meta=entry.lstat()
            if not stat.S_ISDIR(meta.st_mode) or meta.st_uid!=owner or stat.S_IMODE(meta.st_mode)&0o022:
                raise ValueError("Untrusted TEST activation state ancestry")
            if entry==anchor:
                break

    def _read_fd(self, path, flags):
        fd=os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        m=os.fstat(fd)
        if (not stat.S_ISREG(m.st_mode) or m.st_uid!=self.owner
                or m.st_nlink!=1 or stat.S_IMODE(m.st_mode)!=0o600):
            os.close(fd)
            raise ValueError("Untrusted TEST activation transaction file")
        return fd

    @contextmanager
    def test_activation_lock(self):
        if self._locked:
            raise ValueError("TEST activation lock already held")
        fd=self._read_fd(self.root/"test-activation.lock", os.O_CREAT|os.O_RDWR)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self._locked=True
            yield
        finally:
            self._locked=False
            os.close(fd)

    def _require_lock(self):
        if not self._locked:
            raise ValueError("TEST activation journal requires exclusive lock")

    def read_durable_marker(self):
        self._require_lock()
        try:
            fd=self._read_fd(self.marker_path,os.O_RDONLY)
        except FileNotFoundError:
            return None
        with os.fdopen(fd,"rb") as stream:
            blob=stream.read(4097)
        if not 0<len(blob)<=4096:
            raise ValueError("Invalid TEST activation journal size")
        def unique(pairs):
            r={}
            for k,v in pairs:
                if k in r: raise ValueError("Duplicate TEST activation journal member")
                r[k]=v
            return r
        data=json.loads(blob,object_pairs_hook=unique)
        if not isinstance(data,dict) or set(data)!={"old","target","socket","outside","phase","mode","old_gate","target_gate"} or any(
            not isinstance(v,str) or len(v)>192 for v in data.values()
        ):
            raise ValueError("Invalid TEST activation journal record")
        return self.marker_type(**data)

    def _fsync_parent(self):
        fd=os.open(self.root,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
        try: os.fsync(fd)
        finally: os.close(fd)

    def write_durable_marker(self, marker):
        self._require_lock()
        blob=(json.dumps(asdict(marker),sort_keys=True,separators=(",",":"))+"\n").encode("ascii")
        if len(blob)>4096: raise ValueError("TEST activation journal record too large")
        fd,name=tempfile.mkstemp(prefix=".test-activation.",dir=self.root)
        try:
            with os.fdopen(fd,"wb") as stream:
                stream.write(blob)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name,self.marker_path)
            self._fsync_parent()
        finally:
            try: os.unlink(name)
            except FileNotFoundError: pass

    def clear_durable_marker(self):
        self._require_lock()
        self.marker_path.unlink()
        self._fsync_parent()
