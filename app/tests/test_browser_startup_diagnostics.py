"""Startup failure evidence survives Chrome cleanup and the parent watchdog."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from importlib.resources import files

import pytest

from moviestar.spatial_layout import SpatialLayoutError


@pytest.mark.skipif(os.name != 'posix', reason='controlled POSIX browser signal')
@pytest.mark.parametrize('mode', ['signal', 'spawn', 'discovery'])
def test_driver_retains_startup_failure_evidence(tmp_path, mode):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required')
    chrome = tmp_path / 'chrome'
    chrome.write_text('#!' + sys.executable + '''
import os, signal, sys, time
from pathlib import Path
sys.stderr.write('\\0' * 20000 + 'controlled browser stderr\\n'); sys.stderr.flush()
if ''' + repr(mode) + ''' == 'signal':
    os.kill(os.getpid(), signal.SIGTERM)
profile = Path(next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--user-data-dir=')))
(profile / 'DevToolsActivePort').write_text('12345\\n/target')
time.sleep(30)
''')
    chrome.chmod(0o755)
    if mode == 'spawn':
        chrome.unlink()
    profile = tmp_path / 'profile'
    profile.mkdir()
    trace = tmp_path / 'startup.json'
    preload = tmp_path / 'discovery.mjs'
    preload.write_text('globalThis.fetch = async () => new Response("starting", {status: 503});')
    started = time.monotonic()
    result = subprocess.run([node, str(files('moviestar').joinpath('spatial_browser.mjs')),
        str(chrome), str(profile), '--startup-diagnostics=' + str(trace)],
        input='{}', capture_output=True, text=True, timeout=12,
        env={**os.environ, 'NODE_OPTIONS': '--import=' + preload.as_uri()})
    assert result.returncode != 0
    evidence = json.loads(trace.read_text())
    assert evidence['phase'] == ('page_discovery' if mode == 'discovery' else 'debugging_port')
    assert evidence['chrome_path'] == str(chrome)
    assert evidence['elapsed_ms'] >= 0
    assert len(trace.read_bytes()) <= 32768
    assert not profile.exists()
    if mode == 'signal':
        assert time.monotonic() - started < 5
        assert evidence['signal_code'] == 'SIGTERM'
        assert 'SIGTERM' in result.stderr
    elif mode == 'spawn':
        assert evidence['spawn_error'] == 'ENOENT'
        assert 'ENOENT' in result.stderr
    else:
        assert evidence['discovery']['http_errors'] > 1
        assert evidence['discovery']['last_error'] == 'HTTP 503'
        assert 'controlled browser stderr' in evidence['stderr_tail']


@pytest.mark.parametrize('mode', ['oneshot', 'session'])
def test_parent_timeout_preserves_startup_trace(tmp_path, monkeypatch, mode):
    import moviestar.spatial_layout as layout
    import moviestar.spatial_session as sessions

    marker = tmp_path / 'paths.json'
    driver = tmp_path / 'spatial_browser.mjs'
    driver.write_text('''
import json, sys, time
from pathlib import Path
trace = Path(next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--startup-diagnostics=')))
trace.write_text(json.dumps({'phase': 'page_discovery', 'elapsed_ms': 25,
    'stderr_tail': 'controlled startup stderr', 'discovery': {'attempts': 3}}))
Path(''' + repr(str(marker)) + ''').write_text(json.dumps({'trace': str(trace), 'profile': sys.argv[2]}))
time.sleep(30)
''')
    original = subprocess.Popen

    class ShortDeadline(original):
        def communicate(self, input=None, timeout=None):
            return super().communicate(input=input, timeout=.5 if timeout == 60 else timeout)

    monkeypatch.setattr(layout.subprocess, 'Popen', ShortDeadline)
    for module in (layout, sessions):
        monkeypatch.setattr(module, '_chrome_path', lambda: '/unused-chrome')
        monkeypatch.setattr(module.shutil, 'which', lambda name: sys.executable)
        monkeypatch.setattr(module, 'files', lambda package: tmp_path)
    monkeypatch.setattr(sessions, '_REQUEST_TIMEOUT', .5)
    try:
        with pytest.raises(SpatialLayoutError, match='timed out') as error:
            if mode == 'oneshot':
                layout._run_browser({})
            else:
                with sessions.BrowserSession() as session:
                    session.run({})
        paths = json.loads(marker.read_text())
        assert Path(paths['trace']).exists()
        assert not Path(paths['profile']).exists()
        assert paths['trace'] in str(error.value)
        assert 'page_discovery' in str(error.value)
        assert 'controlled startup stderr' in str(error.value)
    finally:
        if marker.exists():
            trace = Path(json.loads(marker.read_text())['trace'])
            shutil.rmtree(trace.parent)


def test_discovery_counters_and_ready_trace_do_not_change_protocol(tmp_path):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required')
    chrome = tmp_path / 'chrome'
    chrome.write_text('#!' + sys.executable + '''
import sys, time
from pathlib import Path
profile = Path(next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--user-data-dir=')))
(profile / 'DevToolsActivePort').write_text('12345\\n/target')
time.sleep(30)
''')
    chrome.chmod(0o755)
    preload = tmp_path / 'startup.mjs'
    preload.write_text('''
let calls = 0;
globalThis.fetch = async () => {
  calls++;
  if (calls === 1) throw new Error('ECONNREFUSED');
  if (calls === 2) return new Response('starting', {status: 503});
  if (calls === 3) return new Response('invalid JSON');
  if (calls === 4) return Response.json([]);
  return Response.json([{type: 'page', webSocketDebuggerUrl: 'ws://owned'}]);
};
globalThis.WebSocket = class extends EventTarget {
  static OPEN = 1;
  constructor() { super(); this.readyState = 1; queueMicrotask(() => this.dispatchEvent(new Event('open'))); }
  send(data) {
    const {id, method} = JSON.parse(data);
    const result = method === 'Runtime.evaluate' ? {result: {value: {boxes: []}}} : {};
    queueMicrotask(() => this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify({id, result})})));
  }
  close() {}
};
''')
    profile = tmp_path / 'profile'
    profile.mkdir()
    trace = tmp_path / 'startup.json'
    result = subprocess.run([node, str(files('moviestar').joinpath('spatial_browser.mjs')),
        str(chrome), str(profile), '--startup-diagnostics=' + str(trace)],
        input=json.dumps({'canvas': {'width': 320, 'height': 180}}),
        capture_output=True, text=True, timeout=8,
        env={**os.environ, 'NODE_OPTIONS': '--import=' + preload.as_uri()})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'boxes': []}
    evidence = json.loads(trace.read_text())
    assert evidence['phase'] == 'ready'
    counts = evidence['discovery']
    assert [counts[k] for k in ('attempts', 'connection_errors', 'http_errors',
        'invalid_responses', 'empty_targets')] == [5, 1, 1, 1, 1]
    milestones = evidence['milestones']
    assert [m['phase'] for m in milestones] == ['debugging_port', 'page_discovery',
        'websocket', 'page_enable', 'runtime_enable', 'ready']
    assert [m['at_ms'] for m in milestones] == sorted(m['at_ms'] for m in milestones)
    assert not profile.exists()


@pytest.mark.parametrize('contents', ['not JSON', '[]', 'x' * 32769])
def test_unreadable_evidence_does_not_replace_primary_error(contents):
    from moviestar.spatial_startup import StartupDiagnostics

    startup = StartupDiagnostics()
    try:
        startup.path.write_text(contents)
        assert str(startup.path) in startup.failure_detail()
    finally:
        startup.discard()


def test_diagnostic_storage_failure_is_observational(monkeypatch):
    import moviestar.spatial_startup as diagnostics

    def unavailable(**kwargs):
        raise PermissionError('controlled unavailable diagnostic directory')

    monkeypatch.setattr(diagnostics, 'mkdtemp', unavailable)
    startup = diagnostics.StartupDiagnostics()
    assert startup.argument == '--startup-diagnostics='
    assert 'unavailable' in startup.failure_detail()
    startup.discard()


def test_oneshot_success_discards_startup_artifacts(tmp_path, monkeypatch):
    import moviestar.spatial_layout as layout
    from moviestar.spatial_startup import StartupDiagnostics

    created = []

    def diagnostics():
        startup = StartupDiagnostics()
        created.append(startup)
        return startup

    driver = tmp_path / 'spatial_browser.mjs'
    driver.write_text('print(\'{"boxes": []}\')')
    monkeypatch.setattr(layout, 'StartupDiagnostics', diagnostics)
    monkeypatch.setattr(layout, '_chrome_path', lambda: '/unused-chrome')
    monkeypatch.setattr(layout.shutil, 'which', lambda name: sys.executable)
    monkeypatch.setattr(layout, 'files', lambda package: tmp_path)
    assert layout._run_browser({}) == {'boxes': []}
    assert len(created) == 1
    assert not created[0].directory.exists()
