"""Bounded startup evidence kept outside the disposable Chrome profile."""
from pathlib import Path
import json
import os
import re
import shutil
from tempfile import mkdtemp

_MAX_SNAPSHOT_BYTES = 32768
_MAX_WORKER_LOG_READ = 65536
_PREFIX = 'moviestar-startup-'
_SNAPSHOT_NAME = 'startup.json'
_STARTUP_REASON_RE = re.compile(
    r'(Chrome (?:exited before opening [^:]+|failed to spawn [^:]+'
    r'|did not open a debugging port within 30 seconds'
    r'|opened no page target within 5 seconds [^:]+)'
    r'|browser session timed out after [^:]+'
    r'|browser layout failed: [^:;]+): '
)


def _write_private_bytes(path: Path, payload: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(payload)


def _json_str_len(text: str) -> int:
    return len(json.dumps(text)) - 2


def _trim_json_tail(text: str, max_json_chars: int) -> str:
    if max_json_chars <= 0:
        return ''
    if _json_str_len(text) <= max_json_chars:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if _json_str_len(text[mid:]) <= max_json_chars:
            hi = mid
        else:
            lo = mid + 1
    return text[lo:].lstrip()


def _trim_json_head(text: str, max_json_chars: int) -> str:
    if max_json_chars <= 0:
        return ''
    if _json_str_len(text) <= max_json_chars:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _json_str_len(text[:mid]) <= max_json_chars:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip()


def format_stderr_excerpt(raw: object, limit: int = 256) -> str:
    text = str(raw).replace('\x00', '')
    joined = ' | '.join(line.strip() for line in text.splitlines() if line.strip())
    return _trim_json_tail(joined, limit)


def format_startup_detail(
    path: Path | None,
    *,
    expected_request_id: int | None = None,
    closing: bool = False,
    acknowledged_request_id: int | None = None,
) -> str:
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
        stderr = format_stderr_excerpt(data.get('stderr_tail', ''))
        detail = f'; startup phase={phase}, elapsed_ms={elapsed}'
        request = data.get('request')
        if isinstance(request, dict):
            req_index = str(request.get('index', '?'))[:20]
            req_stage = str(request.get('stage', 'unknown'))[:40]
            req_elapsed = str(request.get('elapsed_ms', 'unknown'))[:40]
            trace_id = request.get('id')
            trace_acknowledged = (
                closing
                and acknowledged_request_id is not None
                and (
                    trace_id is None
                    or (type(trace_id) is int and trace_id <= acknowledged_request_id)
                )
            )
            if expected_request_id is not None and trace_id != expected_request_id:
                detail += (f', request=#{expected_request_id} '
                           f'(no snapshot yet; last trace was earlier request=#{req_index} '
                           f'stage={req_stage} elapsed_ms={req_elapsed})')
            elif trace_acknowledged:
                detail += f', last request observation=#{req_index} stage={req_stage} elapsed_ms={req_elapsed}'
            else:
                detail += f', request=#{req_index} stage={req_stage} elapsed_ms={req_elapsed}'
                cdp = request.get('cdp')
                if isinstance(cdp, dict) and cdp.get('pending_method'):
                    method = str(cdp['pending_method'])[:60]
                    pending_id = str(cdp.get('pending_id', '?'))[:20]
                    detail += f' pending={method}#{pending_id}'
        elif expected_request_id is not None and phase == 'ready':
            detail += f', request=#{expected_request_id} (no snapshot yet)'
        shutdown = data.get('shutdown')
        if isinstance(shutdown, dict) and shutdown.get('stage'):
            detail += f", shutdown={str(shutdown['stage'])[:40]}"
        elif closing and phase == 'ready':
            detail += ', shutdown=(no snapshot yet)'
        if stderr:
            detail += '; Chrome stderr: ' + stderr
    except (OSError, ValueError, TypeError, AttributeError):
        detail = '; startup evidence unavailable'
    return detail + f'; startup diagnostics: {path}'


def _parse_json_error_envelope(text: str) -> dict | None:
    stripped = text.strip()
    if not stripped:
        return None
    for candidate in (stripped, stripped.splitlines()[-1].strip()):
        if not candidate.startswith('{'):
            continue
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get('error'), str):
            return parsed
    return None


def read_worker_error(log_path: Path, *, max_read_bytes: int = _MAX_WORKER_LOG_READ) -> str:
    """Read a worker log tail without slicing a structured JSON error envelope in half."""
    try:
        with log_path.open('rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_read_bytes))
            text = handle.read().decode('utf-8', errors='replace')
    except OSError:
        return 'Preview generation stopped.'
    if not text:
        return 'Preview generation stopped.'
    envelope = _parse_json_error_envelope(text)
    if envelope is not None:
        return json.dumps(envelope)
    return text


def _shorten_error_message(message: str, budget: int) -> str:
    if _json_str_len(message) <= budget:
        return message
    # 1. Drop optional inline Chrome stderr (full stderr lives in startup.json).
    marker = '; Chrome stderr: '
    if marker in message:
        before, rest = message.split(marker, 1)
        diag_marker = '; startup diagnostics: '
        if diag_marker in rest:
            _, tail = rest.split(diag_marker, 1)
            message = f'{before}{diag_marker}{tail}'
        else:
            message = before
        if _json_str_len(message) <= budget:
            return message

    # 2. Shorten optional driver stderr detail after the primary startup reason.
    startup_idx = message.find('; startup ')
    head = message[:startup_idx] if startup_idx != -1 else message
    suffix = message[startup_idx:] if startup_idx != -1 else ''
    match = _STARTUP_REASON_RE.search(head)
    if match:
        reason_prefix = head[:match.end(1)]
        detail = head[match.end():]
        available = budget - _json_str_len(reason_prefix) - _json_str_len(suffix) - 2
        if available > 0:
            trimmed = _trim_json_tail(detail, available)
            message = f'{reason_prefix}: {trimmed}{suffix}' if trimmed else f'{reason_prefix}{suffix}'
        else:
            message = f'{reason_prefix}{suffix}'
        if _json_str_len(message) <= budget:
            return message

    # 3. General fallback: preserve reason head and diagnostics path suffix.
    diag_idx = message.rfind('; startup diagnostics: ')
    if diag_idx != -1:
        protected = message[diag_idx:]
        prefix = message[:diag_idx]
        if _json_str_len(protected) + 3 <= budget:
            head_budget = budget - _json_str_len(protected) - 3
            return f'{_trim_json_head(prefix, head_budget)}...{protected}'
    return _trim_json_head(message, max(0, budget - 3)) + ('...' if budget >= 3 else '')


def bound_preview_error(error: str, *, limit: int = 2000) -> str:
    """Keep a published preview error within limit while preserving valid JSON envelopes."""
    if len(error) <= limit:
        return error
    envelope = _parse_json_error_envelope(error)
    if envelope is None:
        return error[-limit:]
    serialized = json.dumps(envelope)
    if len(serialized) <= limit:
        return serialized
    shell = {**envelope, 'error': ''}
    if len(json.dumps(shell)) > limit:
        shell = {'error': ''}
        if 'command' in envelope:
            shell['command'] = envelope['command']
    budget = max(0, limit - len(json.dumps(shell)))
    shell['error'] = _shorten_error_message(envelope['error'], budget)
    return json.dumps(shell)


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

    envelope = _parse_json_error_envelope(error)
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

    def failure_detail(
        self,
        *,
        expected_request_id: int | None = None,
        closing: bool = False,
        acknowledged_request_id: int | None = None,
    ):
        return format_startup_detail(
            self.path,
            expected_request_id=expected_request_id,
            closing=closing,
            acknowledged_request_id=acknowledged_request_id,
        )
