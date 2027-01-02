"""Slice 0 / M4: shared worker process-group reaping and direct-raster draft exports."""

from copy import deepcopy
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from moviestar.ffmpeg import build_render_layout_video_command
from moviestar.project import save_project
from moviestar.render_profiles import (
    REVIEW_VIDEO_FILTER,
    preview_direct_raster_size,
    review_direct_raster_size,
    review_profile_receipt,
)
from moviestar.spatial_layout import _run_browser, browser_available
from moviestar.spatial_session import BrowserSession
from moviestar.spatial_stream import FrameEncoder
from moviestar.spec import save_spec
from tests.test_spatial_render import project
from tests.test_spatial_video import _invoke, video_project


# ---------------------------------------------------------------------------
# 1. Worker-owned process-group opt-in (MOVIESTAR_SHARED_PROCESS_GROUP=1)
# ---------------------------------------------------------------------------


def test_shared_process_group_env_defaults_and_explicit_overrides(monkeypatch):
    monkeypatch.delenv('MOVIESTAR_SHARED_PROCESS_GROUP', raising=False)
    assert BrowserSession()._own_process_group is True
    assert BrowserSession(own_process_group=False)._own_process_group is False
    assert FrameEncoder(['true']).own_process_group is True
    assert FrameEncoder(['true'], own_process_group=False).own_process_group is False

    monkeypatch.setenv('MOVIESTAR_SHARED_PROCESS_GROUP', '1')
    assert BrowserSession()._own_process_group is False
    assert BrowserSession(own_process_group=True)._own_process_group is True
    assert FrameEncoder(['true']).own_process_group is False
    assert FrameEncoder(['true'], own_process_group=True).own_process_group is True


@pytest.mark.skipif(os.name != 'posix', reason='POSIX process-group reaping')
def test_shared_process_group_reaps_browser_encoder_and_oneshot_children_atomically(tmp_path):
    """Killing the supervisor's process group must reap Node/Chrome/FFmpeg with zero survivors."""
    fake_script = tmp_path / 'spatial_browser.mjs'
    fake_script.write_text(
        'import json, os, subprocess, sys, time\n'
        'from pathlib import Path\n'
        'marker = Path(os.environ["MARKER_DIR"])\n'
        'grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
        'mode = "session" if "--session" in sys.argv else "oneshot"\n'
        '(marker / f"{mode}.json").write_text(json.dumps({\n'
        '    "driver_pid": os.getpid(), "driver_pgid": os.getpgrp(),\n'
        '    "child_pid": grand.pid, "child_pgid": os.getpgid(grand.pid),\n'
        '}))\n'
        'time.sleep(60)\n',
        encoding='utf-8',
    )
    runner = tmp_path / 'worker_child.py'
    runner.write_text(
        'import json, os, subprocess, sys, threading, time\n'
        'from pathlib import Path\n'
        'import moviestar.spatial_session as ss\n'
        'import moviestar.spatial_layout as sl\n'
        'from moviestar.spatial_stream import FrameEncoder\n'
        'tmp = Path(os.environ["FAKE_DIR"])\n'
        'marker = Path(os.environ["MARKER_DIR"])\n'
        'ss._chrome_path = sl._chrome_path = lambda: "fake-chrome"\n'
        'ss.shutil.which = sl.shutil.which = lambda _name: sys.executable\n'
        'ss.files = sl.files = lambda _pkg: tmp\n'
        'enc = FrameEncoder([sys.executable, "-c", "import time; time.sleep(60)"])\n'
        'enc.__enter__()\n'
        '(marker / "encoder.json").write_text(json.dumps({\n'
        '    "pid": enc.process.pid, "pgid": os.getpgid(enc.process.pid),\n'
        '}))\n'
        'def run_sess():\n'
        '    with ss.BrowserSession() as b:\n'
        '        b.run({"hello": 1})\n'
        'def run_one():\n'
        '    sl._run_browser({"hello": 2})\n'
        'for fn in (run_sess, run_one):\n'
        '    threading.Thread(target=fn, daemon=True).start()\n'
        'time.sleep(60)\n',
        encoding='utf-8',
    )
    marker_dir = tmp_path / 'markers'
    marker_dir.mkdir()
    env = {
        **os.environ,
        'MOVIESTAR_SHARED_PROCESS_GROUP': '1',
        'FAKE_DIR': str(tmp_path),
        'MARKER_DIR': str(marker_dir),
    }
    worker = subprocess.Popen(
        [sys.executable, str(runner)],
        env=env,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        expected = {'encoder.json', 'session.json', 'oneshot.json'}
        while time.monotonic() < deadline:
            if expected.issubset({p.name for p in marker_dir.iterdir()}):
                break
            assert worker.poll() is None, worker.stderr.read().decode('utf-8', errors='replace')
            time.sleep(0.05)
        assert expected.issubset({p.name for p in marker_dir.iterdir()}), list(marker_dir.iterdir())
        enc_info = json.loads((marker_dir / 'encoder.json').read_text())
        sess_info = json.loads((marker_dir / 'session.json').read_text())
        one_info = json.loads((marker_dir / 'oneshot.json').read_text())
        assert enc_info['pgid'] == worker.pid
        assert sess_info['driver_pgid'] == worker.pid
        assert sess_info['child_pgid'] == worker.pid
        assert one_info['driver_pgid'] == worker.pid
        assert one_info['child_pgid'] == worker.pid
        tracked_pids = [
            worker.pid,
            enc_info['pid'],
            sess_info['driver_pid'],
            sess_info['child_pid'],
            one_info['driver_pid'],
            one_info['child_pid'],
        ]
    finally:
        try:
            os.killpg(worker.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        worker.wait(timeout=5)

    # Confirm zero survivors after killing the supervisor's process group.
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        alive = []
        for pid in tracked_pids:
            state = subprocess.run(
                ['ps', '-o', 'stat=', '-p', str(pid)],
                capture_output=True, text=True,
            ).stdout.strip()
            if state and not state.startswith('Z'):
                alive.append((pid, state))
        if not alive:
            break
        time.sleep(0.05)
    assert alive == [], f'Surviving processes after killpg: {alive}'


def test_spatial_browser_disable_dev_shm_usage_flag():
    src = (Path(__file__).resolve().parents[1] / 'src' / 'moviestar' / 'spatial_browser.mjs').read_text(encoding='utf-8')
    assert 'MOVIESTAR_CHROME_DISABLE_DEV_SHM_USAGE' in src
    assert '--disable-dev-shm-usage' in src


# ---------------------------------------------------------------------------
# 2. M4 direct-raster dimension math & builder rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('logical,expected_review,expected_preview', [
    ((1920, 1080), (1280, 720), (854, 480)),
    ((1080, 1920), (720, 1280), (270, 480)),
    ((1080, 1080), (720, 720), (480, 480)),
    ((3840, 2160), (1280, 720), (854, 480)),
    ((2160, 3840), (720, 1280), (270, 480)),
    ((2560, 1080), (1280, 540), (1138, 480)),
    ((2560, 720), (1280, 360), (1706, 480)),
    ((720, 2560), (360, 1280), (136, 480)),
    ((1080, 1350), (720, 900), (384, 480)),
    ((1920, 800), (1280, 534), (1152, 480)),
    ((1920, 1078), (1280, 718), (854, 480)),
    ((1920, 1082), (1278, 720), (852, 480)),
    ((640, 360), (640, 360), None),      # <480px preview must not upscale
    ((320, 180), (320, 180), None),      # <480px preview must not upscale
    ((480, 480), (480, 480), (480, 480)),
    ((481, 480), None, None),            # odd 481 -> 482 > logical width => fallback
    ((321, 241), None, None),            # odd 321x241 -> 322x242 > logical => fallback
    ((1921, 1081), (1278, 720), (852, 480)),
])
def test_direct_raster_size_helpers_match_ffmpeg_and_fallback_rules(logical, expected_review, expected_preview):
    w, h = logical
    assert review_direct_raster_size(w, h) == expected_review
    assert preview_direct_raster_size(w, h) == expected_preview


def test_review_profile_receipt_supports_direct_raster_resize_stage():
    assert review_profile_receipt('x264')['resize_stage'] == 'after_composition_and_text'
    assert review_profile_receipt('x264', resize_stage='direct_raster')['resize_stage'] == 'direct_raster'


def test_build_render_layout_video_command_omits_redundant_preview_scale_only_for_even_480_frames():
    direct_land = build_render_layout_video_command(
        [], '/tmp/scene.mp4', (854, 480), 1.0,
        preview=True, frame_stream=True, output_fps=30, video_encoder='x264',
        stream_copy_compatible=True,
    )
    assert 'scale=-2:480' not in ' '.join(direct_land)
    assert direct_land[direct_land.index('-preset') + 1] == 'ultrafast'
    assert direct_land[direct_land.index('-crf') + 1] == '28'
    assert direct_land[direct_land.index('-bf') + 1] == '0'

    direct_port = build_render_layout_video_command(
        [], '/tmp/scene.mp4', (270, 480), 1.0,
        preview=True, frame_stream=True, output_fps=30, video_encoder='x264',
    )
    assert 'scale=-2:480' not in ' '.join(direct_port)

    # Odd width at height=480 must retain scale=-2:480 to pad/round to even H.264 width.
    odd_480 = build_render_layout_video_command(
        [], '/tmp/scene.mp4', (481, 480), 1.0,
        preview=True, frame_stream=True, output_fps=30, video_encoder='x264',
    )
    assert 'scale=-2:480' in ' '.join(odd_480)

    # Non-480 height (e.g. <480px fallback) must retain scale=-2:480.
    small = build_render_layout_video_command(
        [], '/tmp/scene.mp4', (320, 180), 1.0,
        preview=True, frame_stream=True, output_fps=30, video_encoder='x264',
    )
    assert 'scale=-2:480' in ' '.join(small)


# ---------------------------------------------------------------------------
# 3. End-to-end M4 dry-run, real exports, fallbacks & cache-off guard
# ---------------------------------------------------------------------------


def _setup_two_scene_spatial(spec, tmp_path, *, width: int, height: int, aspect_ratio: str = '16:9'):
    first = spec['composition'][0]
    first['id'] = first['name'] = 'first'
    first['slots'][0].update({'source_from': '0:00:00.000', 'source_to': '0:00:00.200'})
    second = deepcopy(first)
    second['id'] = second['name'] = 'second'
    second['slots'][0].update({'source_from': '0:00:00.200', 'source_to': '0:00:00.400'})
    spec['composition'] = [first, second]
    spec['composition_canvas'].update({'width': width, 'height': height, 'aspect_ratio': aspect_ratio})
    spec['spatial']['scenes'] = {
        'first': {
            'layout': {
                'background_color': '#182438',
                'children': [{
                    'id': 'clip', 'type': 'video',
                    'content': {'asset_id': 'camera', 'source': {'start': 0, 'end': 0.2}},
                    'layout': {'position': 'absolute', 'left': 0, 'top': 0, 'width': width, 'height': height},
                    'style': {'object_fit': 'cover'},
                }],
            },
        },
        'second': {
            'layout': {
                'background_color': '#381824',
                'children': [{
                    'id': 'title', 'type': 'text',
                    'content': {'text': 'M4 Direct Raster'},
                    'layout': {'position': 'absolute', 'left': 20, 'top': 20, 'width': max(40, width - 40), 'height': 60},
                    'style': {'color': '#ffffff', 'font_size': 28, 'font_family': 'Inter'},
                }],
            },
        },
    }
    save_spec(spec, cwd=tmp_path)


def test_m4_dry_run_direct_raster_and_fallbacks(video_project, tmp_path, monkeypatch):
    spec, _metadata = video_project
    monkeypatch.setenv('MOVIESTAR_SCENE_CACHE_BYTES', '0')

    # Landscape 1920x1080 -> direct raster review (1280x720) and preview (854x480).
    _setup_two_scene_spatial(spec, tmp_path, width=1920, height=1080, aspect_ratio='16:9')
    dry_rev = _invoke(['export', '--review', '--out', 'rev.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_rev['render_profile']['resize_stage'] == 'direct_raster'
    assert dry_rev['ffmpeg_command'][dry_rev['ffmpeg_command'].index('-c:v') + 1] == 'copy'
    for sc in dry_rev['scene_render_commands']:
        argv = sc['command']
        assert argv[argv.index('-video_size') + 1] == '1280x720'
        assert argv[argv.index('-crf') + 1] == '23'

    dry_prv = _invoke(['export', '--preview', '--out', 'prv.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_prv['ffmpeg_command'][dry_prv['ffmpeg_command'].index('-c:v') + 1] == 'copy'
    for sc in dry_prv['scene_render_commands']:
        argv = sc['command']
        assert argv[argv.index('-video_size') + 1] == '854x480'
        assert 'scale=-2:480' not in ' '.join(argv)
        assert argv[argv.index('-preset') + 1] == 'ultrafast'

    # Cache-off guard under MOVIESTAR_SCENE_CACHE_BYTES=0 on full export.
    dry_full = _invoke(['export', '--out', 'full.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_full['scene_cache'] == {'status': 'would_bypass', 'reason': 'disabled'}
    assert not (tmp_path / 'moviestar' / '.cache').exists()

    # Portrait 1080x1920 -> review 720x1280, preview 270x480 (height == 480!).
    _setup_two_scene_spatial(spec, tmp_path, width=1080, height=1920, aspect_ratio='9:16')
    dry_port_rev = _invoke(['export', '--review', '--out', 'port-rev.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_port_rev['render_profile']['resize_stage'] == 'direct_raster'
    assert dry_port_rev['scene_render_commands'][0]['command'][
        dry_port_rev['scene_render_commands'][0]['command'].index('-video_size') + 1
    ] == '720x1280'
    dry_port_prv = _invoke(['export', '--preview', '--out', 'port-prv.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_port_prv['scene_render_commands'][0]['command'][
        dry_port_prv['scene_render_commands'][0]['command'].index('-video_size') + 1
    ] == '270x480'
    assert 'scale=-2:480' not in ' '.join(dry_port_prv['scene_render_commands'][0]['command'])

    # <480px fallback (320x180) -> preview falls back to 320x180 + scale=-2:480.
    _setup_two_scene_spatial(spec, tmp_path, width=320, height=180, aspect_ratio='16:9')
    dry_small_prv = _invoke(['export', '--preview', '--out', 'small-prv.mp4', '--dry-run', '--video-encoder', 'x264'])
    small_argv = dry_small_prv['scene_render_commands'][0]['command']
    assert small_argv[small_argv.index('-video_size') + 1] == '320x180'
    assert 'scale=-2:480' in ' '.join(small_argv)

    # Mixed spatial + preset -> both review and preview fall back to authored raster.
    _setup_two_scene_spatial(spec, tmp_path, width=1920, height=1080, aspect_ratio='16:9')
    del spec['spatial']['scenes']['second']
    save_spec(spec, cwd=tmp_path)
    dry_mixed_rev = _invoke(['export', '--review', '--out', 'mixed-rev.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_mixed_rev['render_profile']['resize_stage'] == 'after_composition_and_text'
    assert REVIEW_VIDEO_FILTER in ' '.join(dry_mixed_rev['ffmpeg_command'])
    dry_mixed_prv = _invoke(['export', '--preview', '--out', 'mixed-prv.mp4', '--dry-run', '--video-encoder', 'x264'])
    mixed_prv_argv = dry_mixed_prv['scene_render_commands'][0]['command']
    assert mixed_prv_argv[mixed_prv_argv.index('-video_size') + 1] == '1920x1080'
    assert 'scale=-2:480' in ' '.join(mixed_prv_argv)


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
@pytest.mark.parametrize('logical,aspect,mode,expected_size', [
    ((1920, 1080), '16:9', '--review', (1280, 720)),
    ((1080, 1920), '9:16', '--review', (720, 1280)),
    ((1920, 1080), '16:9', '--preview', (854, 480)),
    ((1080, 1920), '9:16', '--preview', (270, 480)),
    ((320, 180), '16:9', '--preview', (854, 480)),  # <480px upscale fallback
])
def test_m4_real_spatial_exports_produce_exact_dimensions_audio_and_receipts(
    video_project, tmp_path, monkeypatch, logical, aspect, mode, expected_size,
):
    spec, _metadata = video_project
    monkeypatch.setenv('MOVIESTAR_SCENE_CACHE_BYTES', '0')
    _setup_two_scene_spatial(spec, tmp_path, width=logical[0], height=logical[1], aspect_ratio=aspect)
    out = tmp_path / f'out_{logical[0]}x{logical[1]}_{mode.lstrip("-")}.mp4'
    result = _invoke(['export', mode, '--out', str(out), '--quiet', '--video-encoder', 'x264'])
    assert result['status'] == 'exported'
    assert not (tmp_path / 'moviestar' / '.cache').exists()

    probe = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(out),
    ]))
    video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
    audio = next((s for s in probe['streams'] if s['codec_type'] == 'audio'), None)
    assert (int(video['width']), int(video['height'])) == expected_size
    assert audio is not None
    assert float(probe['format']['duration']) == pytest.approx(0.4, abs=0.06)

    if mode == '--review':
        assert result['render_profile']['resize_stage'] == 'direct_raster'
        assert result['render_profile']['actual_dimensions'] == {
            'width': expected_size[0], 'height': expected_size[1],
        }


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
def test_m4_real_export_with_transitions_and_edge_fades_preserves_dimensions(video_project, tmp_path, monkeypatch):
    spec, _metadata = video_project
    monkeypatch.setenv('MOVIESTAR_SCENE_CACHE_BYTES', '0')
    _setup_two_scene_spatial(spec, tmp_path, width=1080, height=1920, aspect_ratio='9:16')
    spec['composition'][1]['transition_in'] = {'type': 'dip-black', 'duration': 0.1}
    spec['opening_transition'] = {'type': 'dip-black', 'duration': 0.1}
    save_spec(spec, cwd=tmp_path)

    for mode, expected in [('--preview', (270, 480)), ('--review', (720, 1280))]:
        out = tmp_path / f'trans_{mode.lstrip("-")}.mp4'
        res = _invoke(['export', mode, '--out', str(out), '--quiet', '--video-encoder', 'x264'])
        assert res['status'] == 'exported'
        probe = json.loads(subprocess.check_output([
            'ffprobe', '-v', 'error', '-select_streams', 'v:0',
            '-show_entries', 'stream=width,height', '-of', 'json', str(out),
        ]))
        stream = probe['streams'][0]
        assert (int(stream['width']), int(stream['height'])) == expected
        if mode == '--review':
            assert res['render_profile']['resize_stage'] == 'direct_raster'
