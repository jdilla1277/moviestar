"""Bounded startup evidence kept outside the disposable Chrome profile."""
from pathlib import Path
import json
import os
import shutil
from tempfile import mkdtemp

_MAX_SNAPSHOT_BYTES = 32768
_PREFIX = 'moviestar-startup-'
_SNAPSHOT_NAME = 'startup.json'


def _write_private_bytes(path: Path, payload: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(payload)


def _format_stderr_excerpt(raw: object, limit: int = 256) -> str:
    text = str(raw).replace('\x00', '')
    joined = ' | '.join(line.strip() for line in text.splitlines() if line.strip())
    if len(joined) > limit:
        return joined[-limit:].lstrip()
    return joined


def format_startup_detail(path: Path | None) -> str:
    if path is None:
        return '; startup diagnostics unavailable'
    # Never replace the original failure with an observer/read/parse error.
    try:
        with path.open('rb') as source:
            raw = source.read(_MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > _MAX_SNAPSHOT_BYTES:
            raise ValueError('oversized startup snapshot')
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError('startup snapshot must be an object')
        phase = str(data.get('phase', 'unknown'))[:80]
        elapsed = str(data.get('elapsed_ms', 'unknown'))[:40]
        stderr = _format_stderr_excerpt(data.get('stderr_tail', ''))
        detail = f'; startup phase={phase}, elapsed_ms={elapsed}'
        if stderr:
            detail += '; Chrome stderr: ' + stderr
    except (OSError, ValueError, TypeError, AttributeError):
        detail = '; startup evidence unavailable'
    return detail + f'; startup diagnostics: {path}'


def _create_persistent_dir(*, exclude_root: Path | None = None) -> Path | None:
    try:
        root = Path.home() / '.moviestar' / 'diagnostics' / 'startup'
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        return Path(mkdtemp(prefix=_PREFIX, dir=root))
    except (OSError, RuntimeError):
        pass
    try:
        fallback = Path(mkdtemp(prefix=_PREFIX))
    except (OSError, RuntimeError):
        return None
    if exclude_root is not None:
        try:
            if fallback.resolve().is_relative_to(exclude_root.resolve()):
                shutil.rmtree(fallback, ignore_errors=True)
                return None
        except OSError:
            shutil.rmtree(fallback, ignore_errors=True)
            return None
    return fallback


def promote_startup_snapshot(source: Path, *, exclude_root: Path | None = None) -> Path | None:
    """Copy a bounded startup snapshot out of disposable storage into private retention."""
    try:
        if source.is_symlink() or not source.is_file():
            return None
        with source.open('rb') as handle:
            raw = handle.read(_MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > _MAX_SNAPSHOT_BYTES:
            return None
    except OSError:
        return None
    directory = _create_persistent_dir(exclude_root=exclude_root)
    if directory is None:
        return None
    destination = directory / _SNAPSHOT_NAME
    try:
        _write_private_bytes(destination, raw)
    except OSError:
        shutil.rmtree(directory, ignore_errors=True)
        return None
    return destination


def promote_preview_startup_diagnostics(temp_dir: Path, error: str) -> str:
    """Promote startup evidence for a published preview failure out of request storage."""
    try:
        if not temp_dir.is_dir() or temp_dir.is_symlink():
            return error
        candidates = []
        for entry in sorted(temp_dir.iterdir()):
            if entry.is_symlink() or not entry.is_dir() or not entry.name.startswith(_PREFIX):
                continue
            snapshot = entry / _SNAPSHOT_NAME
            if not snapshot.is_symlink() and snapshot.is_file():
                candidates.append(snapshot)
    except OSError:
        return error
    if not candidates:
        return error

    envelope = None
    try:
        parsed = json.loads(error)
        if isinstance(parsed, dict) and isinstance(parsed.get('error'), str):
            envelope = parsed
    except ValueError:
        pass

    target = envelope['error'] if envelope is not None else error
    matched_any = False
    exclude_root = temp_dir.parent
    for snapshot in candidates:
        forms = []
        try:
            resolved = str(snapshot.resolve())
        except OSError:
            resolved = str(snapshot)
        for text in dict.fromkeys((str(snapshot), resolved)):
            forms.append((text, False))
            if envelope is None:
                escaped = json.dumps(text)[1:-1]
                if escaped != text:
                    forms.append((escaped, True))
        present = [item for item in forms if item[0] in target]
        if not present:
            continue
        matched_any = True
        promoted = promote_startup_snapshot(snapshot, exclude_root=exclude_root)
        replacement = str(promoted) if promoted is not None else 'unavailable'
        for needle, is_escaped in present:
            target = target.replace(needle, json.dumps(replacement)[1:-1] if is_escaped else replacement)

    if not matched_any:
        try:
            newest = max(candidates, key=lambda item: item.stat().st_mtime_ns)
        except OSError:
            newest = candidates[-1]
        promoted = promote_startup_snapshot(newest, exclude_root=exclude_root)
        target += format_startup_detail(promoted)

    if envelope is not None:
        envelope['error'] = target
        return json.dumps(envelope)
    return target


class StartupDiagnostics:
    def __init__(self):
        self.directory = None
        self.path = None
        try:
            # Keep in-flight evidence in caller-owned TMPDIR, outside Chrome's
            # profile. Preview workers point TMPDIR at disposable request storage
            # so superseded/cancelled work cleans up automatically; published
            # preview failures promote their snapshot before request cleanup.
            self.directory = Path(mkdtemp(prefix=_PREFIX))
            self.path = self.directory / _SNAPSHOT_NAME
            _write_private_bytes(self.path, json.dumps({'phase': 'driver_spawn'}).encode('utf-8'))
        except (OSError, RuntimeError):
            self.discard()
            self.directory = None
            self.path = None

    @property
    def argument(self):
        return '--startup-diagnostics=' + (str(self.path) if self.path else '')

    def discard(self):
        if self.directory is not None:
            shutil.rmtree(self.directory, ignore_errors=True)

    def failure_detail(self):
        return format_startup_detail(self.path)
