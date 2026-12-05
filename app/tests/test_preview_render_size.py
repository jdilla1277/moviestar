"""Preview pixels scale without changing authored layout or source clocks."""
from copy import deepcopy

import av
import numpy as np
import pytest

from moviestar.spatial_layout import browser_available
from moviestar.spatial_media import MediaSession
from moviestar.spatial_render import render_spatial_frame, render_spatial_pixels
from moviestar.spatial_session import BrowserSession
from tests.test_spatial_render import project, _frame
from tests.test_spatial_video import video_project


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
@pytest.mark.parametrize('rect', [(2, 0, 500, 1080), (0, 2, 1920, 500),
                                 (-2, -2, 500, 500), (2, 2, 1, 1)])
def test_fractional_preview_edges_match_chrome_white_capture(project, tmp_path, rect):
    import subprocess
    spec, metadata = project
    # A white source makes Chrome's reference capture an independent mask-edge
    # oracle: every covered pixel must receive video, including partial pixels.
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo',
                    '-pixel_format', 'rgb24', '-video_size', '160x90', '-framerate', '1',
                    '-i', 'pipe:0', '-c:v', 'ffv1', '-pix_fmt', 'bgr0',
                    spec['sources'][0]['path']], input=bytes([255]) * 160 * 90 * 3, check=True)
    x, y, width, height = rect
    spec['spatial']['scenes']['interview']['layout'] = {
        'background_color': '#ff0000', 'children': [{
            'id': 'footage', 'type': 'video',
            'content': {'asset_id': 'camera', 'source': {'start': 0, 'end': 1}},
            'layout': {'position': 'absolute', 'left': x, 'top': y,
                       'width': width, 'height': height},
            'style': {'object_fit': 'fill'},
        }]}
    canvas = {'width': 1920, 'height': 1080}
    with BrowserSession() as browser, MediaSession() as media:
        for size in [(1920, 1080), (1280, 720)]:
            output, reference = tmp_path/'actual.png', tmp_path/'chrome.png'
            render_spatial_frame(spec, _frame(spec, metadata, 0), canvas,
                output_path=output, reference_path=reference, project_root=tmp_path,
                browser_session=browser, media_session=media, _render_size=size)
            def pixels(path):
                with av.open(str(path)) as source:
                    return next(source.decode(video=0)).to_ndarray(format='rgb24').astype(int)
            error = np.abs(pixels(output) - pixels(reference))
            assert error.max() <= 1, (size, rect, error.max(), np.count_nonzero(error > 1))


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
@pytest.mark.parametrize('canvas,size', [({'width': 320, 'height': 180}, (160, 90)),
                                       ({'width': 321, 'height': 181}, (160, 90)),
                                       ({'width': 180, 'height': 320}, (90, 160))])
def test_preview_raster_keeps_logical_geometry_and_current_video(project, tmp_path, canvas, size):
    spec, metadata = project
    original = deepcopy(spec)
    with BrowserSession() as browser, MediaSession() as media:
        for index, at in enumerate([.1, .6]):
            frame = _frame(spec, metadata, at)
            full = render_spatial_frame(spec, frame, canvas, output_path=tmp_path/'full.png',
                project_root=tmp_path, browser_session=browser, media_session=media)
            small = render_spatial_frame(spec, frame, canvas, output_path=tmp_path/'small.png',
                project_root=tmp_path, browser_session=browser, media_session=media, _render_size=size)
            assert small['boxes'] == full['boxes']
            assert small['media'] == full['media']
            assert small['diagnostics'] == full['diagnostics']
            with av.open(str(tmp_path/'small.png')) as container:
                pixels = next(container.decode(video=0))
                assert (pixels.width, pixels.height) == size
                actual = pixels.to_ndarray(format='rgb24')
            if index:
                assert not np.array_equal(actual, previous), 'Preview must advance source frames'
            previous = actual
            streamed = render_spatial_pixels(spec, frame, canvas, project_root=tmp_path,
                browser_session=browser, media_session=media, render_size=size)
            assert np.array_equal(streamed.to_ndarray(format='rgb24'), actual)
    assert spec == original


@pytest.mark.parametrize('kind', ['structured', 'preset', 'mixed', 'missing_canvas', 'upscale'])
def test_worker_stream_copies_direct_preview_video(tmp_path, monkeypatch, kind):
    import json
    from pathlib import Path
    from moviestar import preview_worker, spatial_video
    from moviestar import spatial_session, spatial_stream, project as project_module
    for module, name in [(spatial_video, 'BrowserSession'), (spatial_session, 'BrowserSession'), (spatial_stream, 'FrameEncoder')]:
        monkeypatch.setattr(module, name, getattr(module, name))
    monkeypatch.setattr(project_module, 'set_explicit_workspace_root', lambda root: None)
    calls = []
    monkeypatch.setattr(spatial_video, 'spatial_video_command', lambda **kw: calls.append(kw))
    def finish(command, **kwargs):
        calls.append(command)
        Path(command[-1]).write_bytes(b'preview')
    monkeypatch.setattr(preview_worker.subprocess, 'run', finish)
    request = {'root': str(tmp_path), 'project': {}, 'spec': {
        'composition': [{'id': 'scene'}], 'spatial': {'scenes': {} if kind == 'preset' else {'scene': {}}}},
        'logical_canvas': {'width': 1920, 'height': 1080},
        'range': {'from': 0, 'to': 1}, 'profile': {'width': 1280, 'height': 720}}
    if kind == 'mixed':
        request['spec']['composition'].append({'id': 'preset'})
    elif kind == 'missing_canvas':
        del request['logical_canvas']
    elif kind == 'upscale':
        request['logical_canvas']['width'] = 1
    path = tmp_path/'request.json'; path.write_text(json.dumps(request))
    preview_worker.render(path)
    if kind == 'structured':
        assert calls[0]['render_size'] == (1280, 720)
        assert calls[1][calls[1].index('-c:v')+1] == 'copy'
        assert '-vf' not in calls[1]
    else:
        assert 'render_size' not in calls[0]
        assert calls[1][calls[1].index('-c:v')+1] == 'libx264'
        assert calls[1][calls[1].index('-vf')+1] == 'scale=1280:720'
    assert (tmp_path/'preview.mp4').read_bytes() == b'preview'


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
@pytest.mark.parametrize('canvas', [(320, 180), (180, 320)])
@pytest.mark.parametrize('window,effects', [((0, .4), None), ((.05, .35), None),
                                          ((0, .4), 'edges'), ((.25, .55), 'dissolve')])
def test_worker_renders_small_frames_with_original_audio_and_timestamps(video_project, tmp_path, canvas, window, effects):
    import json
    import subprocess
    import sys
    from moviestar.local_preview import read_snapshot
    from moviestar.spec import save_spec
    from moviestar.spatial_video import spatial_video_command
    from moviestar.cli import cli
    import click
    spec, metadata = video_project
    if effects == 'edges':
        spec['opening_transition'] = {'type': 'dip-black', 'duration': .2}
        spec['closing_transition'] = {'type': 'dip-white', 'duration': .2}
    elif effects == 'dissolve':
        from tests.test_spatial_video import _transition_project
        _transition_project(spec, metadata)
    spec['composition_canvas'].update(width=canvas[0], height=canvas[1])
    save_spec(spec, cwd=tmp_path)
    before = (tmp_path/'moviestar/spec.json').read_bytes()
    request = read_snapshot(tmp_path, *window)
    size = (canvas[0]//2, canvas[1]//2)
    request['profile'].update(width=size[0], height=size[1])
    path = tmp_path/'request.json';path.write_text(json.dumps(request))
    completed = subprocess.run([sys.executable, '-m', 'moviestar.preview_worker', str(path)], capture_output=True, text=True, timeout=90)
    assert completed.returncode == 0, completed.stdout+completed.stderr
    with click.Context(cli):
        spatial_video_command(project=request['project'], spec=request['spec'], command='watch',
            output=str(tmp_path/'baseline.mp4'), from_s=window[0], to_s=window[1], video_encoder='x264', quiet=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(tmp_path/'baseline.mp4'),
        '-vf', f'scale={size[0]}:{size[1]}', '-c:v', 'libx264', '-preset', 'fast', '-crf', '23',
        '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ar', '48000', str(tmp_path/'reference.mp4')], check=True)
    def samples(path):
        with av.open(str(path)) as source:
            frames = list(source.decode(video=0))
            timing = [(f.pts*f.time_base, f.duration*f.time_base) for f in frames]
            assert all((f.width, f.height) == size for f in frames)
        pcm = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:a:0', '-f', 'f32le', '-'])
        return frames, timing, pcm
    actual, timing, pcm = samples(tmp_path/'preview.mp4')
    reference, expected_timing, expected_pcm = samples(tmp_path/'reference.mp4')
    assert timing == expected_timing
    assert pcm == expected_pcm
    # Independent full-resolution render+downscale oracle. Lower-resolution
    # glyph rasterization/antialiasing differs; large layout/crop shifts must not.
    mse = np.mean([(a.to_ndarray(format='rgb24').astype(float)-b.to_ndarray(format='rgb24'))**2
                   for a,b in zip(actual, reference)])
    assert mse < 500, mse
    assert (tmp_path/'moviestar/spec.json').read_bytes() == before


def test_paint_cache_keys_raster_dimensions_and_rejects_unknown_raster_fields(tmp_path):
    from moviestar.spatial_paint import PaintCache
    from tests.test_spatial_paint_cache import request
    base = request(tmp_path)
    base['canvas'] = {'width': 320, 'height': 180}
    small = {**base, 'raster_canvas': {'width': 160, 'height': 90}}
    key = PaintCache.key(small)
    assert key is not None
    assert key != PaintCache.key(base)
    assert key != PaintCache.key({**small, 'raster_canvas': {'width': 80, 'height': 44}})
    assert PaintCache.key({**small, 'raster_canvas': {**small['raster_canvas'], 'future': True}}) is None
