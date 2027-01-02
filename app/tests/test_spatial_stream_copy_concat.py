"""M3: Video-only scene stream-copy concat on hard-cut spatial timelines."""

from copy import deepcopy
from fractions import Fraction
import json
import math
from pathlib import Path
import struct
import subprocess

import av
import pytest
from click.testing import CliRunner

from moviestar.cli import cli
from moviestar.ffmpeg import (
    build_concat_stream_copy_command,
    build_render_layout_video_command,
    render_concat_stream_copy,
    render_layout_video,
)
from moviestar.project import save_project
from moviestar.render_profiles import REVIEW_VIDEO_FILTER
from moviestar.spatial_layout import browser_available
from moviestar.spec import save_spec
from tests.test_spatial_render import project
from tests.test_spatial_video import _invoke, _pixels, _transition_project, video_project


def _tone_frequency(path: Path, start: float, *, duration: float = 0.025, candidates=(300, 600, 1200, 2400)) -> int:
    raw = subprocess.check_output([
        'ffmpeg', '-v', 'error', '-ss', str(start), '-i', str(path),
        '-t', str(duration), '-vn', '-ac', '1', '-ar', '48000', '-f', 'f32le', 'pipe:1',
    ])
    samples = struct.unpack('<' + 'f' * (len(raw) // 4), raw)

    def strength(hz: int) -> float:
        return abs(sum(
            value * complex(math.cos(2 * math.pi * hz * i / 48000),
                            math.sin(2 * math.pi * hz * i / 48000))
            for i, value in enumerate(samples)
        ))

    return max(candidates, key=strength)


def _assert_exact_cfr(path: Path, *, expected_frames: int, expected_fps: int) -> None:
    probe = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=nb_frames,r_frame_rate,avg_frame_rate,duration',
        '-of', 'json', str(path),
    ]))
    stream = probe['streams'][0]
    assert int(stream['nb_frames']) == expected_frames
    assert stream['r_frame_rate'] == f'{expected_fps}/1'
    assert stream['avg_frame_rate'] == f'{expected_fps}/1'
    assert float(stream['duration']) == pytest.approx(expected_frames / expected_fps, abs=1e-4)

    with av.open(str(path)) as container:
        frames = list(container.decode(video=0))
        assert len(frames) == expected_frames
        pts = [frame.pts * frame.time_base for frame in frames]
        assert pts[0] == Fraction(0)
        if expected_frames > 1:
            deltas = {b - a for a, b in zip(pts, pts[1:])}
            assert deltas == {Fraction(1, expected_fps)}, deltas
        durations = {frame.duration * frame.time_base for frame in frames if frame.duration is not None}
        assert durations == {Fraction(1, expected_fps)}, durations

    decode = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'null', '-'],
        capture_output=True, text=True,
    )
    assert decode.returncode == 0 and decode.stderr == '', decode.stderr


def test_build_concat_stream_copy_command_shapes_and_validation():
    # Single-scene video-only omits concat demuxer and filter_complex.
    single_silent = build_concat_stream_copy_command(
        ['/tmp/scene_0001.mp4'], [0.4], '/tmp/out.mp4',
    )
    assert '-f' not in single_silent
    assert '-filter_complex' not in single_silent
    assert single_silent[single_silent.index('-c:v') + 1] == 'copy'
    assert '-c:a' not in single_silent

    # Multi-scene with routed audio (zero-start omits -ss), silence fill, speed, and join fades.
    multi = build_concat_stream_copy_command(
        ['/tmp/s1.mp4', '/tmp/s2.mp4', '/tmp/s3.mp4'],
        [0.4, 0.3, 0.5],
        '/tmp/out.mp4',
        concat_list_path='/tmp/concat.txt',
        scene_audio_inputs=[
            ('/tmp/a.mp4', [(0.0, 0.4)]),
            None,
            ('/tmp/b.mp4', [(1.2, 1.7), (2.0, 2.5)]),
        ],
        scene_audio_speeds=[1.0, 1.0, 2.0],
        audio_join_fade=0.05,
    )
    assert multi[multi.index('-f') + 1] == 'concat'
    assert multi[multi.index('-safe') + 1] == '0'
    assert multi[multi.index('-i') + 1] == '/tmp/concat.txt'
    assert multi[multi.index('-c:v') + 1] == 'copy'
    assert multi[multi.index('-c:a') + 1] == 'aac'
    # Zero-start audio slice omits -ss to preserve AAC priming; nonzero slices keep -ss.
    a_idx = multi.index('/tmp/a.mp4')
    assert multi[a_idx - 2] != '-ss'
    b_first = multi.index('/tmp/b.mp4')
    assert multi[b_first - 3:b_first - 1] == ['-ss', '1.2']
    fg = multi[multi.index('-filter_complex') + 1]
    assert 'anullsrc=r=48000:cl=stereo:d=0.3' in fg
    assert 'atempo=2.0' in fg
    assert 'afade=t=in:st=0:d=0.05' in fg
    assert 'afade=t=out:st=' in fg
    assert 'concat=n=3:v=0:a=1[outa]' in fg

    # Small positive floats (< 1e-4) must never serialize in scientific notation
    # (FFmpeg's AV_OPT_TYPE_DURATION parser rejects strings like "5e-05").
    tiny = build_concat_stream_copy_command(
        ['/tmp/s1.mp4', '/tmp/s2.mp4'],
        [0.1, 0.1],
        '/tmp/out.mp4',
        concat_list_path='/tmp/concat.txt',
        scene_audio_inputs=[('/tmp/a.mp4', [(0.00005, 0.10005)]), None],
        audio_join_fade=0.00005,
    )
    tiny_fg = tiny[tiny.index('-filter_complex') + 1]
    assert 'e-' not in tiny_fg.lower()
    assert 'e-' not in ' '.join(tiny).lower()
    assert 'afade=t=in:st=0:d=0.00005' in tiny_fg
    assert 'afade=t=out:st=0.09995:d=0.00005' in tiny_fg

    # Validation errors fail closed.
    with pytest.raises(ValueError, match='empty'):
        build_concat_stream_copy_command([], [], '/tmp/out.mp4')
    with pytest.raises(ValueError, match='concat_list_path'):
        build_concat_stream_copy_command(['/tmp/s1.mp4', '/tmp/s2.mp4'], [0.5, 0.5], '/tmp/out.mp4')
    with pytest.raises(ValueError, match='newline'):
        build_concat_stream_copy_command(['/tmp/s1\n.mp4', '/tmp/s2.mp4'], [0.5, 0.5], '/tmp/out.mp4',
                                         concat_list_path='/tmp/concat.txt')
    with pytest.raises(ValueError, match='audio_join_fade'):
        build_concat_stream_copy_command(['/tmp/s1.mp4', '/tmp/s2.mp4'], [0.1, 0.5], '/tmp/out.mp4',
                                         concat_list_path='/tmp/concat.txt', audio_join_fade=0.08)


def test_build_render_layout_video_command_supports_stream_copy_and_review():
    cmd = build_render_layout_video_command(
        [], '/tmp/scene.mp4', (1280, 720), 1.0,
        frame_stream=True, output_fps=30, video_encoder='x264',
        review=True, stream_copy_compatible=True,
    )
    assert cmd[cmd.index('-crf') + 1] == '23'
    assert cmd[cmd.index('-bf') + 1] == '0'
    assert '-c:a' not in cmd


def test_render_concat_stream_copy_escapes_quotes_and_spaces_in_paths(tmp_path):
    weird_dir = tmp_path / "dir with 'quotes' & spaces"
    weird_dir.mkdir()
    clips = []
    for i, count in enumerate([3, 1, 4]):
        clip = weird_dir / f"scene 'part' {i}.mp4"
        raw = bytes([30 + i * 50, 70, 120]) * (160 * 90 * count)
        cmd = build_render_layout_video_command(
            [], str(clip), (160, 90), count / 30,
            frame_stream=True, output_fps=30, video_encoder='x264',
            stream_copy_compatible=True,
        )
        subprocess.run(cmd, input=raw, check=True)
        clips.append(str(clip))

    out = weird_dir / "merged 'final'.mp4"
    concat_list = weird_dir / "concat.txt"
    render_concat_stream_copy(
        clips, [0.1, 0.033, 0.133], str(out),
        concat_list_path=str(concat_list),
        progress_cb=lambda _line: None,
    )
    _assert_exact_cfr(out, expected_frames=8, expected_fps=30)


def test_render_concat_stream_copy_resolves_relative_video_paths_against_cwd(tmp_path, monkeypatch):
    work = tmp_path / 'work'
    work.mkdir()
    for i, count in enumerate([3, 1]):
        clip = work / f'scene_{i}.mp4'
        raw = bytes([40 + i * 60, 80, 120]) * (160 * 90 * count)
        cmd = build_render_layout_video_command(
            [], str(clip), (160, 90), count / 30,
            frame_stream=True, output_fps=30, video_encoder='x264',
            stream_copy_compatible=True,
        )
        subprocess.run(cmd, input=raw, check=True)

    # FFmpeg resolves relative entries inside work/concat.txt against work/,
    # not cwd; render_concat_stream_copy must write absolute paths so
    # cwd-relative inputs work regardless of where concat.txt lives.
    monkeypatch.chdir(tmp_path)
    render_concat_stream_copy(
        ['work/scene_0.mp4', 'work/scene_1.mp4'],
        [0.1, 1 / 30],
        'out.mp4',
        concat_list_path='work/concat.txt',
        video_durations=[0.1, 1 / 30],
        progress_cb=lambda _line: None,
    )
    concat_body = (work / 'concat.txt').read_text(encoding='utf-8')
    assert f"file '{(work / 'scene_0.mp4').resolve()}'" in concat_body or str((work / 'scene_0.mp4').absolute()) in concat_body
    assert 'duration 0.1' in concat_body
    assert 'duration 0.033333' in concat_body
    _assert_exact_cfr(tmp_path / 'out.mp4', expected_frames=4, expected_fps=30)


def test_render_concat_stream_copy_handles_tiny_audio_join_fade_in_real_ffmpeg(tmp_path):
    audio_src = tmp_path / 'tone.mkv'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-y', '-f', 'lavfi',
        '-i', 'sine=frequency=440:sample_rate=48000:duration=1',
        '-c:a', 'pcm_s16le', str(audio_src),
    ], check=True)
    clips = []
    for i in range(2):
        clip = tmp_path / f's{i}.mp4'
        raw = bytes([30 + i * 50, 70, 110]) * (160 * 90 * 3)
        cmd = build_render_layout_video_command(
            [], str(clip), (160, 90), 0.1,
            frame_stream=True, output_fps=30, video_encoder='x264',
            stream_copy_compatible=True,
        )
        subprocess.run(cmd, input=raw, check=True)
        clips.append(str(clip))

    out = tmp_path / 'tiny-fade.mp4'
    render_concat_stream_copy(
        clips, [0.1, 0.1], str(out),
        concat_list_path=str(tmp_path / 'concat.txt'),
        scene_audio_inputs=[(str(audio_src), [(0.00005, 0.10005)]), None],
        audio_join_fade=0.00005,
        progress_cb=lambda _line: None,
    )
    _assert_exact_cfr(out, expected_frames=6, expected_fps=30)


def test_dry_run_static_eligibility_and_fallback_rules(video_project, tmp_path):
    spec, metadata = video_project
    # Two hard-cut structured spatial scenes with a fractional millisecond cut
    # (nonzero video_sample_offset on scene 2) MUST still be admitted.
    first = spec['composition'][0]
    first['id'] = first['name'] = 'first'
    first['slots'][0].update({'source_from': '0:00:00.000', 'source_to': '0:00:00.150'})
    second = deepcopy(first)
    second['id'] = second['name'] = 'second'
    second['slots'][0].update({'source_from': '0:00:00.200', 'source_to': '0:00:00.550'})
    spec['composition'] = [first, second]
    spec['spatial']['scenes'] = {
        name: {'layout': {'background_color': '#112233', 'children': []}}
        for name in ('first', 'second')
    }
    save_spec(spec, cwd=tmp_path)

    # 1. Hard-cut spatial export (nonzero video_sample_offset) -> stream-copy concat + video-only scenes.
    dry = _invoke(['export', '--out', 'hardcut.mp4', '--dry-run', '--video-encoder', 'x264'])
    ff = dry['ffmpeg_command']
    assert ff[ff.index('-f') + 1] == 'concat'
    assert ff[ff.index('-c:v') + 1] == 'copy'
    assert 'libx264' not in ff
    assert ff[ff.index('-c:a') + 1] == 'aac'
    for scene_cmd in dry['scene_render_commands']:
        argv = scene_cmd['command']
        assert '-c:a' not in argv
        assert argv[argv.index('-bf') + 1] == '0'
    assert not (tmp_path / 'moviestar' / 'scene-renders').exists()

    # 2. export --review on structured spatial scenes uses M4 direct raster + stream-copy CRF 23.
    dry_review = _invoke(['export', '--review', '--out', 'review.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_review['render_profile']['resize_stage'] == 'direct_raster'
    assert dry_review['ffmpeg_command'][dry_review['ffmpeg_command'].index('-c:v') + 1] == 'copy'
    for scene_cmd in dry_review['scene_render_commands']:
        argv = scene_cmd['command']
        assert argv[argv.index('-crf') + 1] == '23'
        assert argv[argv.index('-bf') + 1] == '0'

    # 2b. Mixed spatial + preset with export --review falls back to REVIEW_VIDEO_FILTER + CRF 23.
    mixed_rev_spec = deepcopy(spec)
    del mixed_rev_spec['spatial']['scenes']['second']
    save_spec(mixed_rev_spec, cwd=tmp_path)
    dry_mixed_review = _invoke(['export', '--review', '--out', 'mixed-review.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_mixed_review['render_profile']['resize_stage'] == 'after_composition_and_text'
    ff_rev = dry_mixed_review['ffmpeg_command']
    assert REVIEW_VIDEO_FILTER in ' '.join(ff_rev)
    assert ff_rev[ff_rev.index('-c:v') + 1] == 'libx264'
    assert ff_rev[ff_rev.index('-crf') + 1] == '23'
    save_spec(spec, cwd=tmp_path)

    # 3. Internal transition MUST fall back to filtergraph re-encode.
    trans_spec = deepcopy(spec)
    trans_spec['composition'][1]['transition_in'] = {'type': 'dip-black', 'duration': 0.1}
    save_spec(trans_spec, cwd=tmp_path)
    dry_trans = _invoke(['export', '--out', 'trans.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_trans['ffmpeg_command'][dry_trans['ffmpeg_command'].index('-c:v') + 1] == 'libx264'
    assert '-f' not in dry_trans['ffmpeg_command']

    # 4. Mixed spatial + preset composition MUST fall back.
    mixed_spec = deepcopy(spec)
    del mixed_spec['spatial']['scenes']['second']
    save_spec(mixed_spec, cwd=tmp_path)
    dry_mixed = _invoke(['export', '--out', 'mixed.mp4', '--dry-run', '--video-encoder', 'x264'])
    assert dry_mixed['ffmpeg_command'][dry_mixed['ffmpeg_command'].index('-c:v') + 1] == 'libx264'

    # 5. Direct unit checks for odd canvas, mismatched canvas/fps, and review + render_size gating.
    from moviestar.cli import _can_stream_copy_scene_videos
    base_plan = {
        'spatial_render': {'scene_id': 'first'},
        'canvas_tuple': (320, 180),
        'output_fps': 30,
        'frame_encode_duration': 0.5,
    }
    assert _can_stream_copy_scene_videos(
        render_plans=[base_plan], transition_render_plan=[], review=False, render_size=None,
    ) is True
    assert _can_stream_copy_scene_videos(
        render_plans=[{**base_plan, 'canvas_tuple': (321, 181)}],
        transition_render_plan=[], review=False, render_size=None,
    ) is False
    assert _can_stream_copy_scene_videos(
        render_plans=[base_plan, {**base_plan, 'output_fps': 24}],
        transition_render_plan=[], review=False, render_size=None,
    ) is False
    assert _can_stream_copy_scene_videos(
        render_plans=[{**base_plan, 'preset_sample_offset': 0.01}],
        transition_render_plan=[], review=False, render_size=None,
    ) is False
    assert _can_stream_copy_scene_videos(
        render_plans=[base_plan], transition_render_plan=[], review=True, render_size=None,
    ) is False
    assert _can_stream_copy_scene_videos(
        render_plans=[base_plan], transition_render_plan=[], review=True, render_size=(1280, 720),
    ) is True
    assert _can_stream_copy_scene_videos(
        render_plans=[base_plan], transition_render_plan=[], review=True, render_size=(1920, 1080),
    ) is False


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
def test_hard_cut_spatial_export_stream_copies_cfr_video_with_audio_mix_fades_and_loudness(
    video_project, tmp_path, monkeypatch,
):
    spec, metadata = video_project
    # 30 fps source with distinct tones per scene window so we verify exact A/V sync across cuts.
    source_video = tmp_path / 'tones-30fps.mkv'
    w, h, fps = 160, 90, 30
    raw_video = b''.join(bytes([20 + (i * 4) % 220, 60, 100]) * (w * h) for i in range(60))
    tone_expr = (
        'if(lt(t,.35),sin(2*PI*300*t),'
        'if(lt(t,.68),sin(2*PI*600*t),'
        'if(lt(t,1.02),sin(2*PI*1200*t),sin(2*PI*2400*t))))*.15'
    )
    raw_video_path = tmp_path / 'raw.mp4'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-y',
        '-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{w}x{h}', '-framerate', str(fps),
        '-i', 'pipe:0', '-c:v', 'ffv1', '-pix_fmt', 'bgr0', str(raw_video_path),
    ], input=raw_video, check=True)
    subprocess.run([
        'ffmpeg', '-v', 'error', '-y', '-i', str(raw_video_path),
        '-f', 'lavfi', '-i', f'aevalsrc={tone_expr}:s=48000:d=2'.replace(',', r'\,'),
        '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'pcm_s16le', str(source_video),
    ], check=True)
    # Add a quiet background music layer to exercise audio_mix + ducking + two-pass loudness.
    music_path = tmp_path / 'music.wav'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-y', '-f', 'lavfi',
        '-i', 'sine=frequency=110:sample_rate=48000:duration=2',
        '-c:a', 'pcm_s16le', str(music_path),
    ], check=True)

    spec['sources'][0]['path'] = str(source_video)
    metadata['sources'][0].update({
        'path': str(source_video), 'fps': fps, 'width': w, 'height': h,
        'audio_codec': 'pcm_s16le', 'has_audio': True,
    })
    spec['composition_canvas'].update({'width': 160, 'height': 90, 'aspect_ratio': '16:9'})

    # 4 fractional-millisecond scenes: 3 routed audio scenes + 1 silent static scene (s1).
    windows = [
        ('s0', 0.000, 0.350, 'camera', '#cc2222'),
        ('s1', 0.350, 0.680, None, '#22cc22'),
        ('s2', 0.680, 1.020, 'camera', '#2222cc'),
        ('s3', 1.020, 1.370, 'camera', '#cccc22'),
    ]
    template = spec['composition'][0]
    spec['composition'] = []
    spec['spatial']['scenes'] = {}
    for name, s_from, s_to, audio_from, color in windows:
        if audio_from is None:
            scene = {
                'id': name, 'name': name,
                'layout': {'preset': 'single'},
                'duration': round(s_to - s_from, 3),
                'slots': [],
            }
        else:
            scene = deepcopy(template)
            scene['id'] = scene['name'] = name
            scene['audio_from'] = audio_from
            scene['slots'][0].update({'source_from': f'0:00:{s_from:06.3f}', 'source_to': f'0:00:{s_to:06.3f}'})
        spec['composition'].append(scene)
        spec['spatial']['scenes'][name] = {'layout': {'background_color': color, 'children': []}}
    spec['audio_mix']['tracks'] = [{
        'id': 'bed', 'kind': 'music', 'path': str(music_path),
        'at': '0:00:00.000', 'source_from': '0:00:00.000', 'source_to': '0:00:02.000',
        'gain_db': -28.0, 'muted': False, 'loop': False,
        'fade_in': 0.0, 'fade_out': 0.0,
        'ducking': {'under': ['source'], 'preset': 'speech'},
    }]
    save_spec(spec, cwd=tmp_path)
    save_project(metadata, cwd=tmp_path)

    # Dry-run vs real command parity.
    dry = _invoke(['export', '--out', 'final.mp4', '--audio-join-fade', '0.02',
                   '--loudness-target', '-16', '--dry-run', '--video-encoder', 'x264'])
    assert dry['ffmpeg_command'][dry['ffmpeg_command'].index('-c:v') + 1] == 'copy'

    from moviestar import cli as command_module
    orig_encode = command_module.render_layout_video
    clip_audio_streams = []

    def inspect_scene(*args, **kwargs):
        res = orig_encode(*args, **kwargs)
        probe = json.loads(subprocess.check_output([
            'ffprobe', '-v', 'error', '-select_streams', 'a',
            '-show_entries', 'stream=codec_type', '-of', 'json', args[1],
        ]))
        clip_audio_streams.append(probe['streams'])
        return res

    monkeypatch.setattr(command_module, 'render_layout_video', inspect_scene)

    result = _invoke(['export', '--out', 'final.mp4', '--audio-join-fade', '0.02',
                      '--loudness-target', '-16', '--quiet', '--video-encoder', 'x264'])
    assert result['status'] == 'exported'
    assert result['ffmpeg_command'][result['ffmpeg_command'].index('-c:v') + 1] == 'copy'
    # Full argv parity between --dry-run and real render (modulo staging temp dir).
    dry_root = str(tmp_path / 'moviestar' / 'scene-renders' / 'spatial-plan')
    real_root = str(Path(result['ffmpeg_command'][-1]).parent)
    normalize = lambda argv, root: [tok.replace(root, '<STAGE>') for tok in argv]
    assert normalize(dry['ffmpeg_command'], dry_root) == normalize(result['ffmpeg_command'], real_root)
    assert (
        [normalize(item['command'], dry_root) for item in dry['scene_render_commands']]
        == [normalize(item['command'], real_root) for item in result['scene_render_commands']]
    )
    assert clip_audio_streams == [[], [], [], []], 'Eligible spatial scene clips must be video-only'

    out = tmp_path / 'final.mp4'
    expected_frames = math.ceil(1.370 * fps - 1e-9)  # 42 frames at 30 fps
    _assert_exact_cfr(out, expected_frames=expected_frames, expected_fps=fps)

    # Verify visual frames at each scene midpoint.
    for frame_idx, rgb in [(5, (204, 34, 34)), (15, (34, 204, 34)), (25, (34, 34, 204)), (36, (204, 204, 34))]:
        px = _pixels(out, frame_idx)[:3]
        assert max(abs(a - b) for a, b in zip(px, rgb)) <= 6, (frame_idx, list(px), rgb)

    # Verify A/V sync across the 4 fractional cuts (s0=300Hz, s2=1200Hz, s3=2400Hz).
    assert _tone_frequency(out, 0.15) == 300
    assert _tone_frequency(out, 0.85) == 1200
    assert _tone_frequency(out, 1.20) == 2400
    assert result['loudness_normalization']['target_met'] is True


def test_render_layout_video_fallback_preserves_audio_longer_than_quantized_video(tmp_path):
    """Preserve coverage that render_layout_video's audio fallback is not truncated by video frame quantization."""
    audio_src = tmp_path / 'audio.mkv'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-y', '-f', 'lavfi',
        '-i', 'sine=frequency=440:sample_rate=48000:duration=1',
        '-c:a', 'pcm_s16le', str(audio_src),
    ], check=True)
    out = tmp_path / 'scene.mp4'
    frame = av.VideoFrame(160, 90, 'rgb24')
    render_layout_video(
        [], str(out), (160, 90), 0.1,
        audio_from_input=(str(audio_src), [(0.0, 0.15)]),
        output_fps=10, video_encoder='x264',
        frame_source=[frame],
        progress_cb=lambda _line: None,
    )
    probe = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'a:0',
        '-show_entries', 'stream=duration', '-of', 'json', str(out),
    ]))
    assert float(probe['streams'][0]['duration']) == pytest.approx(0.15, abs=0.005)
