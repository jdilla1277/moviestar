"""Private, disposable storage for verified hard-cut spatial clips.

A directory rename publishes the video and its manifest together. Directory
locks are nonblocking and released by the OS on exit. Cache failures are
misses. Explicit cleanup instead reports unsafe paths or concurrent use.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager, ExitStack, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import uuid4

from moviestar.json_identity import canonical_json

_DEFAULT_BYTES = 2 * 1024**3
_KEY = re.compile(r"[0-9a-f]{64}")
_TEMP = re.compile(r"\.partial-[0-9a-f]{32}")
_FILES = {"video.bin", "manifest.json"}


@dataclass(frozen=True)
class Clip:
    """One planner key, its scratch path and expected video properties."""

    key: str
    path: Path
    width: int
    height: int
    fps: float
    frames: int
    b_frames: bool = False


def cache_budget() -> int:
    try:
        return max(0, int(os.environ.get("MOVIESTAR_SCENE_CACHE_BYTES", _DEFAULT_BYTES)))
    except ValueError:
        return 0


def is_private_clip(path: Path) -> bool:
    """Recognize cached media even through an MP4 alias outside the project."""
    try:
        parts = tuple(part.casefold() for part in path.resolve().parts)
    except (OSError, RuntimeError):
        return True
    return any(parts[i:i + 3] == ("moviestar", ".cache", "scene-video")
               for i in range(len(parts) - 2))


def protect_output(project: Path, output: Path) -> None:
    """Protect both lexical paths and aliases, even before the store exists."""
    cache = project / ".cache"
    if (is_private_clip(output) or Path(os.path.abspath(output)).is_relative_to(cache.absolute())
            or output.resolve().is_relative_to(project.resolve() / ".cache")):
        raise ValueError("Output path cannot be inside moviestar/.cache/.")


@contextmanager
def _lock(directory: Path, *, exclusive: bool, dir_fd: int | None = None):
    if os.name != "posix":
        raise OSError("Directory locking unavailable")
    import fcntl

    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _ordinary(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Unsafe clip file")
    return info


def _stats(entry: Path) -> tuple[int, int]:
    if not stat.S_ISDIR(entry.lstat().st_mode) or entry.is_mount():
        raise ValueError("Unsafe clip directory")
    children = list(entry.iterdir())
    if any(item.name not in _FILES for item in children):
        raise ValueError("Unrecognized file in clip directory")
    return len(children), sum(_ordinary(item).st_size for item in children)


def _remove(entry: Path) -> None:
    # Never recursively delete arbitrary contents, even under a managed key.
    _stats(entry)
    for name in _FILES:
        (entry / name).unlink(missing_ok=True)
    entry.rmdir()


def _copy(source: Path, output) -> str:
    digest = sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
            output.write(block)
    return digest.hexdigest()


def _manifest(clip: Clip, path: Path, checksum: str) -> str:
    """Verify CFR and the independent MP4 stream without decoding pictures."""
    import av

    if not math.isfinite(clip.fps) or clip.fps <= 0 or clip.frames <= 0:
        raise ValueError("Invalid frame grid")
    try:
        with av.open(str(path), format="mov") as media:
            return _stream_manifest(clip, media, checksum)
    except av.error.FFmpegError as exc:
        raise ValueError("Unreadable cached video") from exc


def _stream_manifest(clip: Clip, media, checksum: str) -> str:
    if len(media.streams) != 1 or len(media.streams.video) != 1:
        raise ValueError("Expected video only")
    stream = media.streams.video[0]
    codec = stream.codec_context
    if (codec.name != "h264" or codec.pix_fmt != "yuv420p" or bool(codec.has_b_frames) != clip.b_frames
            or (codec.width, codec.height) != (clip.width, clip.height)
            or not codec.extradata or stream.frames != clip.frames):
        raise ValueError("Incompatible video")
    _verify_packet_grid(media, stream, [clip])
    return canonical_json({
        "key": clip.key, "sha256": checksum, "frames": clip.frames, "fps": clip.fps,
        "width": codec.width, "height": codec.height, "codec": codec.name,
        "pixel_format": codec.pix_fmt, "time_base": str(stream.time_base),
        "configuration": sha256(codec.extradata).hexdigest(),
    })


def verify_assembled_video(path: str, clips: list[Clip]) -> None:
    """Reject even a single dropped or mistimed packet at a preset join."""
    import av

    try:
        with av.open(path, format="mov") as media:
            if len(media.streams.video) != 1:
                raise ValueError("Expected one video stream in assembled movie")
            _verify_packet_grid(media, media.streams.video[0], clips)
    except av.error.FFmpegError as exc:
        raise ValueError("Unreadable assembled video") from exc


def _verify_packet_grid(media, stream, clips):
    """Require continuous decode time and each presentation slot exactly once."""
    tick = float(stream.time_base)
    fps = clips[0].fps
    delay = 2 if clips[0].b_frames else 0
    packets = (p for p in media.demux(stream) if p.size)
    start = 0
    for clip in clips:
        if clip.b_frames != clips[0].b_frames or clip.fps != fps:
            raise ValueError("Mixed clip timing profiles")
        seen = bytearray(clip.frames) if delay else None
        for index in range(start, start + clip.frames):
            packet = next(packets, None)
            if packet is None:
                raise ValueError("Incomplete clip")
            if (packet.pts is None or packet.dts is None or packet.is_corrupt
                    or packet.pts < packet.dts or not packet.duration
                    or abs(packet.dts * tick - (index - delay) / fps) > tick / 2):
                raise ValueError("Unexpected packet timing")
            frame = round(packet.pts * tick * fps) if delay else index
            if (not start <= frame < start + clip.frames
                    or (index == start and (not packet.is_keyframe or frame != start))
                    or abs(packet.pts * tick - frame / fps) > tick / 2
                    or abs((packet.pts + packet.duration) * tick - (frame + 1) / fps) > tick / 2):
                raise ValueError("Unexpected packet timing")
            if seen is not None:
                if seen[frame - start]:
                    raise ValueError("Duplicate presentation timestamp")
                seen[frame - start] = 1
        start += clip.frames
    if next(packets, None) is not None:
        raise ValueError("Unexpected extra packets")


class _Pins:
    """One export's remaining uses and independently releasable read locks."""

    def __init__(self, keys):
        self.remaining = Counter(k for k in keys if isinstance(k, str) and _KEY.fullmatch(k))
        self.locks: dict[str, ExitStack] = {}

    def finish(self, key: str, *, staged: bool) -> None:
        self.remaining[key] -= 1
        if not staged or not self.remaining[key]:
            self.locks.pop(key).close()


def store_root(project: Path) -> Path:
    return project.absolute() / ".cache" / "scene-video" / "v1"


class ClipStore:
    def __init__(self, project: Path, *, budget: int | None = None):
        self.project = project.absolute()
        self.root = store_root(self.project)
        self._pins = ContextVar("spatial_clip_pins", default=None)
        self.budget = cache_budget() if budget is None else budget

    def _prepare(self, *, create=False) -> bool:
        for path in (self.project, self.root.parent.parent, self.root.parent):
            if create and path != self.project:
                path.mkdir(mode=0o700, exist_ok=True)
            try:
                if not stat.S_ISDIR(path.lstat().st_mode):
                    raise ValueError("Unsafe cache directory")
            except FileNotFoundError:
                return False
        if create:
            ignore = self.root.parent / ".gitignore"
            try:
                with ignore.open("x") as stream:
                    stream.write("*\n")
            except FileExistsError:
                if _ordinary(ignore).st_size != 2 or ignore.read_bytes() != b"*\n":
                    raise ValueError("Unsafe cache ignore file")
        return True

    def _entries(self, *, preview=False):
        if not stat.S_ISDIR(self.root.lstat().st_mode) or self.root.is_mount():
            raise ValueError("Unsafe cache root")
        for entry in self.root.iterdir():
            if not (_KEY.fullmatch(entry.name) or _TEMP.fullmatch(entry.name)):
                raise ValueError("Unrecognized cache entry")
            if preview and _TEMP.fullmatch(entry.name):
                # A writer owns this directory while filling it. Only count
                # abandoned partials, which force cleanup would actually remove.
                with suppress(BlockingIOError, FileNotFoundError):
                    with _lock(entry, exclusive=False):
                        yield entry, _stats(entry)
            else:
                yield entry, _stats(entry)

    def _discard_partial(self, path: Path) -> None:
        # Never race a directory scan. If the parent is busy, leave the
        # unpublished directory for the next commit or explicit cleanup.
        if path.exists():
            with suppress(BlockingIOError):
                with _lock(self.root.parent, exclusive=True):
                    _remove(path)

    @contextmanager
    def pin(self, keys):
        """Pin existing hits until a failed stage or their last planned use."""
        pins = _Pins(keys if self.budget > 0 else ())
        with ExitStack() as locks:
            with suppress(OSError, ValueError):
                if pins.remaining and self._prepare():
                    with _lock(self.root.parent, exclusive=False):
                        if not stat.S_ISDIR(self.root.lstat().st_mode):
                            raise ValueError("Unsafe cache root")
                        for key in pins.remaining:
                            with suppress(OSError):
                                handle = ExitStack()
                                handle.enter_context(_lock(self.root / key, exclusive=False))
                                locks.callback(handle.close)
                                pins.locks[key] = handle
            token = self._pins.set(pins)
            try:
                yield pins.locks.keys()
            finally:
                self._pins.reset(token)

    def stage(self, clip: Clip) -> bool:
        """Consume one planned use. A miss releases the lock for immediate repair."""
        if self.budget <= 0 or not isinstance(clip.key, str) or not _KEY.fullmatch(clip.key):
            return False
        pins = self._pins.get()
        try:
            if pins is None or clip.key not in pins.locks:
                with self.pin([clip.key]) as pinned:
                    return clip.key in pinned and self._stage_locked(clip)
            staged = False
            try:
                staged = self._stage_locked(clip)
                return staged
            finally:
                pins.finish(clip.key, staged=staged)
        except (ImportError, OSError, ValueError, OverflowError, RuntimeError):
            return False

    def _stage_locked(self, clip: Clip) -> bool:
        protect_output(self.project, clip.path)
        entry = self.root / clip.key
        count, size = _stats(entry)
        manifest = entry / "manifest.json"
        if count != 2 or size > self.budget or manifest.stat().st_size > 4096:
            return False
        expected = manifest.read_text(encoding="utf-8")
        record = json.loads(expected)
        if not isinstance(record, dict) or record.get("key") != clip.key:
            return False
        with tempfile.TemporaryDirectory(dir=clip.path.parent) as scratch:
            path = Path(scratch) / "clip.mp4"
            with path.open("xb") as output:
                checksum = _copy(entry / "video.bin", output)
            if checksum != record.get("sha256") or _manifest(clip, path, checksum) != expected:
                return False
            # Link only the private copy. Never link a cache inode to
            # an output path, or clobber a pre-existing destination.
            os.link(path, clip.path)
        with suppress(OSError):
            os.utime(entry, follow_symlinks=False)
        return True

    def _commit(self, temporary: Path, key: str) -> bool:
        cost = _stats(temporary)[1]
        if cost > self.budget:
            return False
        with _lock(self.root.parent, exclusive=True), ExitStack() as locks:
            entries = []
            total = 0
            for entry, (_, size) in self._entries():
                if _TEMP.fullmatch(entry.name):
                    if entry != temporary:
                        with suppress(BlockingIOError):
                            with _lock(entry, exclusive=True):
                                _remove(entry)
                    continue
                entries.append((entry.name != key, entry.stat().st_mtime_ns, entry, size))
                total += size
            # Reserve all victims first. A pinned working set must not cause
            # eviction of useful clips for an insertion that still won't fit.
            victims = []
            for other, _, entry, size in sorted(entries):
                if other and total + cost <= self.budget:
                    break
                try:
                    locks.enter_context(_lock(entry, exclusive=True))
                except BlockingIOError:
                    if not other:
                        return False
                    continue
                victims.append(entry)
                total -= size
            if total + cost > self.budget:
                return False
            for entry in victims:
                _remove(entry)
            temporary.rename(self.root / key)
            return True

    def publish(self, clip: Clip) -> bool:
        """Publish a complete verified pair, or leave the render untouched."""
        if self.budget <= 0 or not isinstance(clip.key, str) or not _KEY.fullmatch(clip.key):
            return False
        try:
            if _ordinary(clip.path).st_size > self.budget:
                return False
            if not self._prepare(create=True):
                return False
            with ExitStack() as stack:
                with _lock(self.root.parent, exclusive=True):
                    self.root.mkdir(mode=0o700, exist_ok=True)
                    if self.root.is_symlink() or self.root.is_mount():
                        return False
                    temporary = self.root / (".partial-" + uuid4().hex)
                    temporary.mkdir(mode=0o700)
                    stack.enter_context(_lock(temporary, exclusive=True))
                    stack.callback(self._discard_partial, temporary)
                path = temporary / "video.bin"
                with path.open("xb") as output:
                    path.chmod(0o600)
                    checksum = _copy(clip.path, output)
                metadata = _manifest(clip, path, checksum)
                manifest = temporary / "manifest.json"
                with manifest.open("x", encoding="utf-8") as output:
                    manifest.chmod(0o600)
                    output.write(metadata)
                return self._commit(temporary, clip.key)
        except (ImportError, OSError, ValueError, OverflowError, RuntimeError):
            return False

    def clean(self, *, force: bool) -> tuple[bool, int, int]:
        """Validate the entire target before removing even one file."""
        if not self._prepare():
            return False, 0, 0
        with _lock(self.root.parent, exclusive=force), ExitStack() as locks:
            if not self.root.exists() and not self.root.is_symlink():
                return False, 0, 0
            entries = list(self._entries(preview=not force))
            if force:
                for entry, _ in entries:
                    locks.enter_context(_lock(entry, exclusive=True))
                for entry, _ in entries:
                    _remove(entry)
                self.root.rmdir()
            return True, sum(stats[0] for _, stats in entries), sum(stats[1] for _, stats in entries)
