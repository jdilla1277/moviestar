"""The diagnostic driver must preserve CDP operations, captures and failures."""
import base64
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

from moviestar.spatial_layout import browser_available
from tests.test_spatial_render import project
from tests.test_spatial_video import video_project


ROOT = Path(__file__).parents[2]


def probe_module():
    spec = importlib.util.spec_from_file_location(
        'browser_probe', ROOT/'experiments/spatial_preview_performance/browser_probe.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('fail', [False, True])
def test_instrumented_real_driver_preserves_operations_and_failure(tmp_path, monkeypatch, fail):
    monkeypatch.delenv('MOVIESTAR_SPATIAL_FULL_CANVAS_MASKS', raising=False)
    probe = probe_module()
    source = (ROOT/'app/src/moviestar/spatial_browser.mjs').read_text()
    report_path = str(tmp_path/'browser.json')
    patched = probe.instrument_driver(source, ROOT/'app/src/moviestar', Path(report_path))

    def run(driver, start):
        # Execute actual request functions with deterministic CDP replies.
        # This independent parity oracle requires neither Chrome nor media.
        functions = driver[driver.index(start):driver.index('async function withDeadline(')]
        harness = '''
const calls = [], writes = {}, pending = new Map(); let nextId = 0;
const render = () => {}; const join = (...parts) => parts.join('/');
const writeFileSync = (path, data) => { writes[path] = Buffer.from(data).toString('base64'); };
const socket = {send(raw) {
  const message = JSON.parse(raw); calls.push([message.method, message.params]);
  const waiter = pending.get(message.id); pending.delete(message.id);
  if (FAIL && message.method === 'Page.captureScreenshot') return waiter.reject(new Error('capture failed'));
  waiter.resolve(message.method === 'Page.captureScreenshot'
    ? {result: {data: Buffer.from('exact PNG bytes').toString('base64')}}
    : {result: {result: {value: {video_planes: [{id: 'video0', rect: {x: 12, y: 8, width: 640, height: 360}}]}}}});
}};
'''.replace('FAIL', str(fail).lower())
        script = harness + functions + '''
let result, error;
try { result = await renderRequest({canvas: {width: 1920, height: 1080}, paint_dir: 'paint'}); }
catch (e) { error = e.message; }
console.log(JSON.stringify({result, error, calls, writes}));
'''
        return json.loads(subprocess.check_output(['node', '--input-type=module', '-e', script], text=True))

    before = run(source, 'function send(')
    after = run(patched, '// Browser probe aggregates')
    report = json.loads(base64.b64decode(after['writes'].pop(report_path)))
    assert before == after
    assert report['stages']['screenshot']['calls'] == (1 if fail else 2)
    assert report['stages']['layout_evaluate']['calls'] == 1
    assert report['requests'] == 1
    assert report['failures'] == int(fail)
    assert report['canvas'] == {'width': 1920, 'height': 1080}
    if fail:
        assert after['error'] == 'capture failed'
    else:
        assert after.get('error') is None
        captures = [params for method, params in after['calls'] if method == 'Page.captureScreenshot']
        assert captures[1]['clip'] == {'x': 12, 'y': 8, 'width': 640, 'height': 360, 'scale': 1}


def test_unknown_driver_fails_before_running():
    with pytest.raises(ValueError, match='unsupported browser driver'):
        probe_module().instrument_driver('unknown driver', Path('/unused'), Path('/unused'))


def test_cache_diagnostics_do_not_admit_rejected_paint():
    probe = probe_module()
    spec = importlib.util.spec_from_file_location('paint', ROOT/'app/src/moviestar/spatial_paint.py')
    paint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(paint)
    cache = paint.PaintCache()
    for request, expected in [
        ({'paint_dir': 'paint', 'nodes': []}, ['eligible']),
        ({'paint_dir': 'paint', 'nodes': [{'children': [{'media_motion': {'x': 2}}]}]}, ['media_motion']),
        ({'paint_dir': 'paint', 'nodes': [{'motion': {'x': 2}, 'video': {'raster_image': 'private bytes'}}]}, ['motion', 'raster_image']),
        ({'paint_dir': 'paint', 'future_field': True}, ['other_ineligible']),
    ]:
        before = cache.key(request)
        assert probe.paint_key_reasons(cache, request) == expected
        assert cache.key(request) == before
        assert cache._entry is None


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
def test_real_preview_probe_preserves_complete_video_and_audio(video_project, tmp_path):
    from hashlib import sha256
    import moviestar
    driver = Path(moviestar.__file__).with_name('spatial_browser.mjs')
    driver_before = driver.read_bytes()
    spec_before = (tmp_path/'moviestar/spec.json').read_bytes()
    reports, streams = [], []
    for label, flags in [('off', []), ('on', ['--browser-probe'])]:
        folder = tmp_path/label
        result = subprocess.run([
            sys.executable, str(ROOT/'experiments/spatial_preview_performance/profile_preview.py'),
            '--project', str(tmp_path), '--out', str(folder), '--from', '0', '--to', '.2',
            '--variant', 'production', *flags,
        ], cwd=ROOT, capture_output=True, text=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
        reports.append(json.loads(result.stdout))  # stdout stays one JSON object
        streams.append(tuple(subprocess.check_output([
            'ffmpeg', '-v', 'error', '-i', str(folder/'preview.mp4'), '-map', selector,
            *options, 'pipe:1',
        ]) for selector, options in [
            ('0:v:0', ['-f', 'rawvideo', '-pix_fmt', 'rgb24']),
            ('0:a:0', ['-f', 'f32le', '-acodec', 'pcm_f32le']),
        ]))
    assert all(streams[0]) and streams[0] == streams[1]
    assert driver.read_bytes() == driver_before
    assert (tmp_path/'moviestar/spec.json').read_bytes() == spec_before
    assert 'browser_probe' not in reports[0]
    probe = reports[1]['browser_probe']
    assert probe['source_driver_sha256'] == sha256(driver_before).hexdigest()
    assert probe['browser']['requests'] == reports[1]['counts']['browser_requests']
    assert probe['browser']['stages']['screenshot']['calls'] == reports[1]['counts']['browser_png_captures']
    assert probe['browser']['failures'] == 0
    assert reports[1]['counts']['paint_key.eligible'] > 0
