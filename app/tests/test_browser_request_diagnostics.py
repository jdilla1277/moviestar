"""Post-startup request/shutdown evidence survives watchdogs and inherited pipes."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from importlib.resources import files

import pytest

from moviestar.spatial_layout import SpatialLayoutError, browser_available


def _write_fake_chrome(path: Path, *, ignore_sigterm: bool = True) -> None:
    guard = "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_sigterm else ""
    path.write_text('#!' + sys.executable + f'''
import signal, sys, time
from pathlib import Path
{guard}profile = Path(next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--user-data-dir=')))
profile.mkdir(parents=True, exist_ok=True)
(profile / 'DevToolsActivePort').write_text('12345\\n/owned-target')
time.sleep(30)
''')
    path.chmod(0o755)


@pytest.mark.skipif(os.name != 'posix', reason='controlled POSIX signal handling')
@pytest.mark.parametrize('mode', ['oneshot', 'session'])
@pytest.mark.parametrize(('hang_method', 'expected_stage', 'expected_prev'), [
    ('Runtime.evaluate', 'render', 'Emulation.setDeviceMetricsOverride'),
    ('Page.captureScreenshot', 'screenshot', 'Runtime.evaluate'),
])
def test_stalled_request_records_stage_and_pending_cdp_and_freezes_before_teardown(
    tmp_path, mode, hang_method, expected_stage, expected_prev
):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required')
    chrome = tmp_path / 'chrome'
    _write_fake_chrome(chrome, ignore_sigterm=True)
    preload = tmp_path / 'stall-cdp.mjs'
    preload.write_text('''
const origSetTimeout = globalThis.setTimeout;
let deadlines = 0;
globalThis.setTimeout = (cb, ms, ...args) =>
  origSetTimeout(cb, ms === 60000 && ++deadlines > 1 ? 350 : ms, ...args);
globalThis.fetch = async () => Response.json([{type: 'page', webSocketDebuggerUrl: 'ws://owned-target'}]);
globalThis.WebSocket = class extends EventTarget {
  static OPEN = 1;
  constructor() { super(); this.readyState = 1; queueMicrotask(() => this.dispatchEvent(new Event('open'))); }
  send(data) {
    const {id, method} = JSON.parse(data);
    if (method === ''' + json.dumps(hang_method) + ''') return;
    const result = method === 'Runtime.evaluate'
      ? {result: {value: {boxes: [], diagnostics: [], scene_layout: {}, video_planes: [], media_planes: []}}}
      : {};
    queueMicrotask(() => this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({id, result})})));
  }
  close() {}
};
''')
    profile = tmp_path / 'profile'
    profile.mkdir()
    trace = tmp_path / 'startup.json'
    req = {
        'canvas': {'width': 320, 'height': 180},
        'output_path': str(tmp_path / 'out.png'),
        'canary': 'CANARY_SCENE_SECRET_TEXT',
    }
    cmd = [node, str(files('moviestar').joinpath('spatial_browser.mjs')),
           str(chrome), str(profile), '--startup-diagnostics=' + str(trace)]
    if mode == 'session':
        cmd.append('--session')
        payload = json.dumps({'id': 7, 'request': req}) + '\n'
    else:
        payload = json.dumps(req)
    result = subprocess.run(cmd, input=payload, capture_output=True, text=True, timeout=15,
                            env={**os.environ, 'NODE_OPTIONS': '--import=' + preload.as_uri()})
    assert result.returncode != 0
    assert not profile.exists()
    raw = trace.read_text()
    assert 'CANARY_SCENE_SECRET_TEXT' not in raw
    assert len(trace.read_bytes()) <= 32768
    evidence = json.loads(raw)
    assert evidence['phase'] == 'ready'
    # Frozen before stopBrowser() teardown sends SIGKILL to the live browser.
    assert evidence['exit_code'] is None
    assert evidence['signal_code'] is None
    req_trace = evidence['request']
    assert req_trace['index'] == 1
    assert req_trace['id'] == (7 if mode == 'session' else None)
    assert req_trace['stage'] == expected_stage
    assert req_trace['cdp']['pending_method'] == hang_method
    assert req_trace['cdp']['pending_count'] == 1
    assert isinstance(req_trace['cdp']['pending_id'], int) and req_trace['cdp']['pending_id'] >= 3
    assert req_trace['cdp']['last_completed_method'] == expected_prev
    assert req_trace['error_kind'] == 'request_timeout'
    assert 'error' not in req_trace


@pytest.mark.skipif(os.name != 'posix', reason='POSIX process-group ownership')
def test_session_second_request_stall_reports_request_index_and_watchdog_preserves_evidence(tmp_path, monkeypatch):
    import moviestar.spatial_session as sessions

    if not shutil.which('node'):
        pytest.skip('Node is required')
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    chrome = tmp_path / 'chrome'
    _write_fake_chrome(chrome, ignore_sigterm=False)
    preload = tmp_path / 'second-stall.mjs'
    preload.write_text('''
let evals = 0;
globalThis.fetch = async () => Response.json([{type: 'page', webSocketDebuggerUrl: 'ws://owned-target'}]);
globalThis.WebSocket = class extends EventTarget {
  static OPEN = 1;
  constructor() { super(); this.readyState = 1; queueMicrotask(() => this.dispatchEvent(new Event('open'))); }
  send(data) {
    const {id, method} = JSON.parse(data);
    if (method === 'Page.captureScreenshot' && evals >= 2) return;
    if (method === 'Runtime.evaluate') evals++;
    const result = method === 'Runtime.evaluate'
      ? {result: {value: {boxes: [], diagnostics: [], scene_layout: {}, video_planes: [], media_planes: []}}}
      : {data: Buffer.from('png').toString('base64')};
    queueMicrotask(() => this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({id, result})})));
  }
  close() {}
};
''')
    monkeypatch.setenv('NODE_OPTIONS', '--import=' + preload.as_uri())
    monkeypatch.setattr(sessions, '_chrome_path', lambda: str(chrome))
    monkeypatch.setattr(sessions, '_REQUEST_TIMEOUT', 0.7)

    trace_path = None
    try:
        with sessions.BrowserSession() as session:
            first = session.run({'canvas': {'width': 320, 'height': 180}, 'output_path': str(tmp_path / 'first.png')})
            assert first['boxes'] == []
            profile = Path(session._profile.name)
            with pytest.raises(SpatialLayoutError, match='timed out') as exc_info:
                session.run({'canvas': {'width': 320, 'height': 180}, 'output_path': str(tmp_path / 'second.png')})
        message = str(exc_info.value)
        assert 'request=#2' in message
        assert 'stage=screenshot' in message
        assert 'pending=Page.captureScreenshot#' in message
        trace_path = Path(message.rsplit('startup diagnostics: ', 1)[1].strip())
        assert trace_path.is_file()
        assert not profile.exists()
        evidence = json.loads(trace_path.read_text())
        assert evidence['phase'] == 'ready'
        assert evidence['request']['index'] == 2
        assert evidence['request']['id'] == 2
        assert evidence['request']['stage'] == 'screenshot'
        assert evidence['request']['capture_target'] == 'output'
        assert evidence['request']['cdp']['pending_method'] == 'Page.captureScreenshot'
    finally:
        if trace_path and trace_path.parent.exists():
            shutil.rmtree(trace_path.parent, ignore_errors=True)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX process-group isolation')
def test_oneshot_timeout_bounds_inherited_pipe_cleanup_and_surfaces_driver_stderr(tmp_path, monkeypatch):
    import moviestar.spatial_layout as layout

    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    escaped_pid_file = tmp_path / 'escaped.pid'
    driver = tmp_path / 'spatial_browser.mjs'
    driver.write_text('''
import subprocess, sys, time
from pathlib import Path
# Detached grandchild inherits stdout/stderr outside the owned process group.
helper = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True)
Path(''' + repr(str(escaped_pid_file)) + ''').write_text(str(helper.pid))
sys.stderr.write('controlled driver stderr line\\n')
sys.stderr.flush()
time.sleep(30)
''')
    original = subprocess.Popen

    class ShortDeadline(original):
        def communicate(self, input=None, timeout=None):
            return super().communicate(input=input, timeout=0.4 if timeout == 60 else timeout)

    monkeypatch.setattr(layout.subprocess, 'Popen', ShortDeadline)
    monkeypatch.setattr(layout, '_CLEANUP_TIMEOUT', 0.3)
    monkeypatch.setattr(layout, '_chrome_path', lambda: '/unused-chrome')
    monkeypatch.setattr(layout.shutil, 'which', lambda name: sys.executable)
    monkeypatch.setattr(layout, 'files', lambda package: tmp_path)

    started = time.monotonic()
    try:
        with pytest.raises(SpatialLayoutError, match='timed out') as exc_info:
            layout._run_browser({})
        elapsed = time.monotonic() - started
        assert elapsed < 3.0, f'Cleanup hung on inherited pipe ({elapsed:.2f}s)'
        message = str(exc_info.value)
        assert 'controlled driver stderr line' in message
        assert 'startup diagnostics: ' in message
        trace_path = Path(message.rsplit('startup diagnostics: ', 1)[1].strip())
        assert trace_path.is_file()
    finally:
        if escaped_pid_file.exists():
            try:
                os.kill(int(escaped_pid_file.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass


def test_session_timeout_surfaces_bounded_driver_stderr(tmp_path, monkeypatch):
    import moviestar.spatial_session as sessions

    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    driver = tmp_path / 'spatial_browser.mjs'
    driver.write_text('''
import sys, time
sys.stderr.write('診' * 300 + 'DRIVER_TAIL\\n')
sys.stderr.flush()
time.sleep(30)
''')
    monkeypatch.setattr(sessions, '_chrome_path', lambda: '/unused-chrome')
    monkeypatch.setattr(sessions.shutil, 'which', lambda name: sys.executable)
    monkeypatch.setattr(sessions, 'files', lambda package: tmp_path)
    monkeypatch.setattr(sessions, '_REQUEST_TIMEOUT', 0.4)

    with sessions.BrowserSession() as session:
        with pytest.raises(SpatialLayoutError, match='timed out') as exc_info:
            session.run({})
    message = str(exc_info.value)
    assert 'DRIVER_TAIL' in message
    assert len(json.dumps({'error': message, 'command': 'watch'})) < 2000


@pytest.mark.skipif(os.name != 'posix', reason='controlled POSIX signal handling')
def test_shutdown_stall_records_shutdown_stage_in_snapshot(tmp_path, monkeypatch):
    import moviestar.spatial_session as sessions

    if not shutil.which('node'):
        pytest.skip('Node is required')
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    chrome = tmp_path / 'chrome'
    # Ignore SIGTERM so stopBrowser() spends 2s waiting before SIGKILL, exceeding the shortened 0.7s shutdown budget.
    _write_fake_chrome(chrome, ignore_sigterm=True)
    preload = tmp_path / 'slow-close.mjs'
    preload.write_text('''
globalThis.fetch = async () => Response.json([{type: 'page', webSocketDebuggerUrl: 'ws://owned-target'}]);
globalThis.WebSocket = class extends EventTarget {
  static OPEN = 1;
  constructor() { super(); this.readyState = 1; queueMicrotask(() => this.dispatchEvent(new Event('open'))); }
  send(data) {
    const {id, method} = JSON.parse(data);
    if (method === 'Browser.close') return;
    const result = method === 'Runtime.evaluate'
      ? {result: {value: {boxes: [], diagnostics: [], scene_layout: {}, video_planes: [], media_planes: []}}}
      : {};
    queueMicrotask(() => this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({id, result})})));
  }
  close() {}
};
''')
    monkeypatch.setenv('NODE_OPTIONS', '--import=' + preload.as_uri())
    monkeypatch.setattr(sessions, '_chrome_path', lambda: str(chrome))
    monkeypatch.setattr(sessions, '_SHUTDOWN_TIMEOUT', 0.7)

    trace_path = None
    try:
        with pytest.raises(SpatialLayoutError, match='shutdown timed out') as exc_info:
            with sessions.BrowserSession() as session:
                assert session.run({'canvas': {'width': 320, 'height': 180}})['boxes'] == []
        message = str(exc_info.value)
        assert 'shutdown=stop_browser' in message
        trace_path = Path(message.rsplit('startup diagnostics: ', 1)[1].strip())
        assert trace_path.is_file()
        evidence = json.loads(trace_path.read_text())
        assert evidence['phase'] == 'ready'
        assert evidence['shutdown']['stage'] == 'stop_browser'
    finally:
        if trace_path and trace_path.parent.exists():
            shutil.rmtree(trace_path.parent, ignore_errors=True)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX process stop/kill control')
def test_session_timeout_does_not_misidentify_earlier_completed_request(tmp_path, monkeypatch):
    import moviestar.spatial_session as sessions

    if not shutil.which('node'):
        pytest.skip('Node is required')
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    chrome = tmp_path / 'chrome'
    _write_fake_chrome(chrome, ignore_sigterm=False)
    preload = tmp_path / 'slow-first.mjs'
    preload.write_text('''
globalThis.fetch = async () => Response.json([{type: 'page', webSocketDebuggerUrl: 'ws://owned-target'}]);
globalThis.WebSocket = class extends EventTarget {
  static OPEN = 1;
  constructor() { super(); this.readyState = 1; queueMicrotask(() => this.dispatchEvent(new Event('open'))); }
  send(data) {
    const {id, method} = JSON.parse(data);
    const delay = method === 'Runtime.evaluate' ? 400 : 0;
    const result = method === 'Runtime.evaluate'
      ? {result: {value: {boxes: [], diagnostics: [], scene_layout: {}, video_planes: [], media_planes: []}}}
      : {};
    setTimeout(() => this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({id, result})})), delay);
  }
  close() {}
};
''')
    monkeypatch.setenv('NODE_OPTIONS', '--import=' + preload.as_uri())
    monkeypatch.setattr(sessions, '_chrome_path', lambda: str(chrome))
    monkeypatch.setattr(sessions, '_REQUEST_TIMEOUT', 2.0)

    trace_path = None
    with sessions.BrowserSession() as session:
        # Request 1 takes 400ms (>250ms heartbeat), leaving a request #1 snapshot on disk.
        assert session.run({'canvas': {'width': 320, 'height': 180}})['boxes'] == []
        monkeypatch.setattr(sessions, '_REQUEST_TIMEOUT', 0.4)
        os.kill(session._process.pid, signal.SIGSTOP)
        try:
            with pytest.raises(SpatialLayoutError, match='timed out') as exc_info:
                session.run({'canvas': {'width': 320, 'height': 180}})
        finally:
            try:
                os.kill(session._process.pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
    message = str(exc_info.value)
    assert 'request=#2' in message
    assert 'earlier request=#1' in message
    assert 'pending=Runtime.evaluate#' not in message
    trace_path = Path(message.rsplit('startup diagnostics: ', 1)[1].strip())
    assert trace_path.is_file()
    shutil.rmtree(trace_path.parent, ignore_errors=True)


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
@pytest.mark.parametrize('mode', ['oneshot', 'session'])
def test_failed_render_keeps_actionable_caller_error_without_leaking_scene_values_to_snapshot(
    tmp_path, monkeypatch, mode
):
    import moviestar.spatial_layout as layout
    import moviestar.spatial_session as sessions

    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    request = {
        'canvas': {'width': 120, 'height': 80},
        'root_style': {'background-color': 'REVIEW_SCENE_CANARY'},
        'nodes': [],
    }
    trace_path = None
    try:
        with pytest.raises(SpatialLayoutError, match='REVIEW_SCENE_CANARY') as exc_info:
            if mode == 'oneshot':
                layout._run_browser(request)
            else:
                with sessions.BrowserSession() as session:
                    session.run(request)
        message = str(exc_info.value)
        trace_path = Path(message.rsplit('startup diagnostics: ', 1)[1].strip())
        assert trace_path.is_file()
        raw = trace_path.read_text()
        assert 'REVIEW_SCENE_CANARY' not in raw
        evidence = json.loads(raw)
        assert evidence['phase'] == 'ready'
        assert evidence['request']['stage'] == 'render'
        assert evidence['request']['cdp']['last_completed_method'] == 'Runtime.evaluate'
        assert evidence['request']['error_kind'] == 'browser_evaluation_error'
        assert 'error' not in evidence['request']
    finally:
        if trace_path and trace_path.parent.exists():
            shutil.rmtree(trace_path.parent, ignore_errors=True)


def test_session_shutdown_timeout_surfaces_captured_driver_stderr(tmp_path, monkeypatch):
    import moviestar.spatial_session as sessions

    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    driver = tmp_path / 'spatial_browser.mjs'
    driver.write_text('''
import json, sys, time
for line in sys.stdin:
    envelope = json.loads(line)
    print(json.dumps({'id': envelope['id'], 'result': {'boxes': []}}), flush=True)
sys.stderr.write('診' * 300 + 'EOF_SHUTDOWN_MARKER\\n')
sys.stderr.flush()
time.sleep(30)
''')
    monkeypatch.setattr(sessions, '_chrome_path', lambda: '/unused-chrome')
    monkeypatch.setattr(sessions.shutil, 'which', lambda name: sys.executable)
    monkeypatch.setattr(sessions, 'files', lambda package: tmp_path)
    monkeypatch.setattr(sessions, '_SHUTDOWN_TIMEOUT', 0.4)

    with pytest.raises(SpatialLayoutError, match='shutdown timed out') as exc_info:
        with sessions.BrowserSession() as session:
            assert session.run({}) == {'boxes': []}
    message = str(exc_info.value)
    assert 'EOF_SHUTDOWN_MARKER' in message
    assert len(json.dumps({'error': message, 'command': 'watch'})) < 2000


def test_oneshot_timeout_tolerates_undecodable_and_truncated_utf8_stderr(tmp_path, monkeypatch):
    import moviestar.spatial_layout as layout

    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    driver = tmp_path / 'spatial_browser.mjs'
    driver.write_text('''
import json, sys, time
from pathlib import Path
trace = Path(next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--startup-diagnostics=')))
trace.write_text(json.dumps({
    'phase': 'ready',
    'elapsed_ms': 12,
    'request': {'index': 1, 'id': None, 'stage': 'render', 'elapsed_ms': 250},
}))
sys.stderr.buffer.write(b'\\xffUNDECODABLE_STDERR_MARKER\\xe8\\xa8')
sys.stderr.buffer.flush()
time.sleep(30)
''')
    original = subprocess.Popen

    class ShortDeadline(original):
        def communicate(self, input=None, timeout=None):
            return super().communicate(input=input, timeout=0.4 if timeout == 60 else timeout)

    monkeypatch.setattr(layout.subprocess, 'Popen', ShortDeadline)
    monkeypatch.setattr(layout, '_chrome_path', lambda: '/unused-chrome')
    monkeypatch.setattr(layout.shutil, 'which', lambda name: sys.executable)
    monkeypatch.setattr(layout, 'files', lambda package: tmp_path)

    trace_path = None
    try:
        with pytest.raises(SpatialLayoutError, match='timed out') as exc_info:
            layout._run_browser({})
        message = str(exc_info.value)
        assert 'UNDECODABLE_STDERR_MARKER' in message
        assert 'startup diagnostics: ' in message
        trace_path = Path(message.rsplit('startup diagnostics: ', 1)[1].strip())
        assert trace_path.is_file()
        evidence = json.loads(trace_path.read_text())
        assert evidence['phase'] == 'ready'
        assert evidence['request']['stage'] == 'render'
    finally:
        if trace_path and trace_path.parent.exists():
            shutil.rmtree(trace_path.parent, ignore_errors=True)


@pytest.mark.skipif(os.name != 'posix', reason='POSIX process stop/kill control')
def test_session_shutdown_timeout_after_acknowledged_request_omits_stale_pending_cdp(tmp_path, monkeypatch):
    import moviestar.spatial_session as sessions

    if not shutil.which('node'):
        pytest.skip('Node is required')
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(tempfile, 'tempdir', None)
    chrome = tmp_path / 'chrome'
    _write_fake_chrome(chrome, ignore_sigterm=False)
    preload = tmp_path / 'slow-ack-then-close.mjs'
    preload.write_text('''
globalThis.fetch = async () => Response.json([{type: 'page', webSocketDebuggerUrl: 'ws://owned-target'}]);
globalThis.WebSocket = class extends EventTarget {
  static OPEN = 1;
  constructor() { super(); this.readyState = 1; queueMicrotask(() => this.dispatchEvent(new Event('open'))); }
  send(data) {
    const {id, method} = JSON.parse(data);
    const delay = method === 'Runtime.evaluate' ? 420 : 0;
    const result = method === 'Runtime.evaluate'
      ? {result: {value: {boxes: [], diagnostics: [], scene_layout: {}, video_planes: [], media_planes: []}}}
      : {};
    setTimeout(() => this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({id, result})})), delay);
  }
  close() {}
};
''')
    monkeypatch.setenv('NODE_OPTIONS', '--import=' + preload.as_uri())
    monkeypatch.setattr(sessions, '_chrome_path', lambda: str(chrome))
    monkeypatch.setattr(sessions, '_REQUEST_TIMEOUT', 2.0)
    monkeypatch.setattr(sessions, '_SHUTDOWN_TIMEOUT', 0.4)

    trace_path = None
    session = sessions.BrowserSession()
    try:
        with session:
            # Request 1 takes 420ms (>250ms heartbeat), leaving a pending CDP heartbeat on disk.
            assert session.run({'canvas': {'width': 320, 'height': 180}})['boxes'] == []
            snapshot_before_close = json.loads(session._startup.path.read_text())
            assert snapshot_before_close['request']['id'] == 1
            assert snapshot_before_close['request']['cdp']['pending_method'] == 'Runtime.evaluate'
            os.kill(session._process.pid, signal.SIGSTOP)
            with pytest.raises(SpatialLayoutError, match='shutdown timed out') as exc_info:
                session.close()
        message = str(exc_info.value)
        assert 'last request observation=#1' in message
        assert 'pending=' not in message
        trace_path = Path(message.rsplit('startup diagnostics: ', 1)[1].strip())
        assert trace_path.is_file()
    finally:
        if session._process is not None:
            try:
                os.kill(session._process.pid, signal.SIGCONT)
            except ProcessLookupError:
                pass
        if trace_path and trace_path.parent.exists():
            shutil.rmtree(trace_path.parent, ignore_errors=True)
