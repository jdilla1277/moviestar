"""Opportunistic expiry of private scene clips across local projects.

One small file per store in a user-private index. Its mtime is a lower
bound on the oldest clip's last use, so most exports never open other
workspaces. Hits only advance clip timestamps. No project discovery scan.
"""

from __future__ import annotations

from contextlib import suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import tempfile
from time import time

from moviestar.spatial_clip_store import _FILES, _KEY, _lock, _ordinary, cache_budget, store_root


_KEEP = 14 * 86400
_ERRORS = (OSError, ValueError, RuntimeError, OverflowError)


def _index() -> Path:
    home = os.environ.get("MOVIESTAR_CACHE_HOME")
    base = Path(home) if home else Path.home() / ".cache" / "moviestar"
    directory = base / "scene-stores-v1"
    if not directory.is_absolute():
        raise ValueError("Expected an absolute cache home")
    return directory


def _private(directory: Path):
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Unsafe scene index")


def register(project: Path):
    """Also enroll pre-existing stores when their project is next exported."""
    if os.name != "posix" or not cache_budget():
        return
    with suppress(*_ERRORS):
        root = store_root(project)
        info = root.lstat()
        if (project.name != "moviestar" or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid() or root.resolve(strict=True) != root or root.is_mount()):
            return
        index = _index()
        index.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private(index)
        data = json.dumps([str(root), info.st_dev, info.st_ino]).encode()
        record = index / sha256(data).hexdigest()
        if record.exists():
            return
        with tempfile.NamedTemporaryFile(dir=index, delete=False) as file:
            file.write(data)
        try:
            # Existing stores may already contain expired clips.
            os.utime(file.name, (0, 0))
            os.replace(file.name, record)
        finally:
            Path(file.name).unlink(missing_ok=True)


def _expire_entry(root_fd, key, cutoff):
    """Lock and recheck the hit timestamp before deleting only known files."""
    with _lock(Path(key), exclusive=True, dir_fd=root_fd) as fd:
        entry = os.fstat(fd)
        if entry.st_mtime > cutoff:
            return entry.st_mtime
        if entry.st_uid != os.getuid() or entry.st_dev != os.fstat(root_fd).st_dev:
            raise ValueError("Unsafe scene directory")
        if set(os.listdir(fd)) != _FILES:
            raise ValueError("Unexpected cache contents")
        for name in _FILES:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                raise ValueError("Unsafe scene file")
        manifest_fd = os.open("manifest.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(manifest_fd, "rb") as manifest:
            data = manifest.read(4097)
        if len(data) > 4096:
            raise ValueError("Oversized manifest")
        metadata = json.loads(data)
        if not isinstance(metadata, dict) or metadata.get("key") != key:
            raise ValueError("Unrecognized scene manifest")
        for name in _FILES:
            os.unlink(name, dir_fd=fd)
        os.rmdir(key, dir_fd=root_fd)
    return None


def _sweep(record, cutoff):
    info = _ordinary(record)
    if info.st_mtime > cutoff or info.st_size > 16384 or info.st_uid != os.getuid():
        return
    data = record.read_bytes()
    if sha256(data).hexdigest() != record.name:
        return
    row = json.loads(data)
    if not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str):
        return
    root = Path(row[0])
    if not root.is_absolute() or root.parts[-4:] != ("moviestar", ".cache", "scene-video", "v1"):
        return
    try:
        if root.resolve(strict=True) != root or root.is_mount():
            return
    except FileNotFoundError:
        record.unlink(missing_ok=True)
        return
    # Same nonblocking parent/entry lock order as publication and manual clean.
    # Anchor all destructive operations to the registered directory inode.
    with _lock(root.parent, exclusive=True) as parent:
        fd = os.open(root.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if [info.st_dev, info.st_ino] != row[1:] or info.st_uid != os.getuid():
                record.unlink(missing_ok=True)
                return
            oldest = None
            for key in os.listdir(fd):
                if not _KEY.fullmatch(key):
                    continue
                try:
                    used = _expire_entry(fd, key, cutoff)
                except _ERRORS:
                    # Retry pinned or inaccessible clips on a future export.
                    used = cutoff
                if used is not None and (oldest is None or used < oldest):
                    oldest = used
            if oldest is None:
                record.unlink(missing_ok=True)
            else:
                os.utime(record, (oldest, oldest), follow_symlinks=False)
        finally:
            os.close(fd)


def maintain(project: Path, *, now=None):
    """Best effort only. Never block export on missing or busy workspaces."""
    if os.name != "posix" or not cache_budget():
        return
    with suppress(*_ERRORS):
        register(project)
        index = _index()
        _private(index)
        cutoff = (time() if now is None else now) - _KEEP
        with _lock(index, exclusive=True):
            for record in index.iterdir():
                if _KEY.fullmatch(record.name):
                    with suppress(*_ERRORS):
                        _sweep(record, cutoff)
