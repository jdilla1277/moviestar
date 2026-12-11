"""Authored frame cuts survive persistence without relaxing native admission."""
from copy import deepcopy
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess

from click.testing import CliRunner
import pytest

from moviestar.cli import cli
from moviestar.local_preview import read_snapshot
from moviestar.native_preview import compile_snapshot, NativePreviewUnsupported
from moviestar.project import save_project
from moviestar.resolved import resolve_project
from moviestar.spec import load_spec, parse_timecode_string, save_spec
from moviestar.spec import set_scene_composition
from moviestar.frame_grid import scene_boundary_warnings
from moviestar.timecodes import format_timecode
from moviestar.spatial_layout import browser_available
from tests.test_native_cuts import cut_project
from tests.test_live_browser_preview import live_project


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def author_file(root, spec, ranges):
    scenes = []
    for scene, (start, end) in zip(spec['composition'], ranges):
        slot = scene['slots'][0]
        scenes.append({'id': scene['id'], 'name': scene['name'], 'layout': 'single',
            'audio_from': slot['source'], 'slots': [{
                'id': slot['id'], 'slot': slot['slot'], 'source': slot['source'],
                'from': start, 'to': end}]})
    path = root / 'scenes.json'
    path.write_text(json.dumps({'canvas': '640x360', 'scenes': scenes}))
    return str(path)


@pytest.mark.parametrize('fps', [24, 30, 60, 30000 / 1001, 60000 / 1001])
def test_frame_cuts_round_trip_dry_run_native_audio_and_undo(cut_project, monkeypatch, fps):
    spec, project, root = cut_project
    monkeypatch.chdir(root)
    monkeypatch.setattr('moviestar.cli.probe_last_video_packet_timestamp', lambda *a: None)
    for source in project['sources']:
        source['fps'] = fps
    save_project(project, cwd=root)
    ranges = [(3 / fps, 4 / fps), (9 / fps, 11 / fps), (17 / fps, 21 / fps)]
    for scene, (start, end) in zip(spec['composition'], ranges):
        spec['spatial']['scenes'][scene['id']]['layout']['children'][0]['bindings']['clip']['source'] = {
            'start': start, 'end': end}
    save_spec(spec, cwd=root, record=False)
    before = (root / 'moviestar/spec.json').read_bytes()
    path = author_file(root, spec, ranges)
    dry = invoke('scenes', 'set', path, '--dry-run')
    assert (root / 'moviestar/spec.json').read_bytes() == before
    actual = invoke('scenes', 'set', path)
    assert actual.get('warnings', []) == dry.get('warnings', [])
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in actual.get('warnings', []))
    assert actual['scenes'][0]['result_range']['to']['seconds'] == pytest.approx(1 / fps, abs=1e-11, rel=0)
    assert actual['scenes'][0]['slots'][0]['source_range']['to']['seconds'] == pytest.approx(4 / fps, abs=1e-11, rel=0)
    saved = load_spec(root)
    for scene, (start, end) in zip(saved['composition'], ranges):
        slot = scene['slots'][0]
        assert parse_timecode_string(slot['source_from'], 'from') == pytest.approx(start, abs=1e-11, rel=0)
        assert parse_timecode_string(slot['source_to'], 'to') == pytest.approx(end, abs=1e-11, rel=0)
    timeline = resolve_project(project, saved)
    assert [s.end_s * fps for s in timeline.spans] == pytest.approx([1, 3, 7], abs=1e-7)
    packet, assets = compile_snapshot(read_snapshot(root, 0, 7 / fps))
    assert [len(s['packet']['samples']) for s in packet['segments']] == [1, 2, 4]
    assert [s['packet']['source_start'] for s in packet['segments']] == pytest.approx(
        [r[0] for r in ranges], abs=1e-11, rel=0)
    audio = assets[packet['audio_plane']['job']]
    assert [p['source_start'] for p in audio['source_pieces']] == pytest.approx(
        [r[0] for r in ranges], abs=1e-11, rel=0)
    assert [p['duration'] * fps for p in audio['source_pieces']] == pytest.approx([1, 2, 4], abs=1e-7)
    middle, _ = compile_snapshot(read_snapshot(root, 1 / fps, 3 / fps))
    assert 'segments' not in middle
    assert middle['initial']['scene_id'] == 'middle'
    assert len(middle['samples']) == 2
    with pytest.raises(ValueError, match='within'):
        read_snapshot(root, 0, 7 / fps + 1e-6)
    saved_composition = deepcopy(saved['composition'])
    # Re-authoring from the persisted strings must not drift.
    path = author_file(root, saved, [(s['slots'][0]['source_from'], s['slots'][0]['source_to'])
                                    for s in saved['composition']])
    invoke('scenes', 'set', path)
    assert load_spec(root)['composition'] == saved_composition
    invoke('undo')
    assert load_spec(root)['composition'] == spec['composition']
    invoke('scenes', 'set', path)
    assert load_spec(root)['composition'] == saved_composition


@pytest.mark.parametrize('fps', [24, 30, 60, 30000 / 1001, 60000 / 1001])
def test_thousand_adjacent_frame_cuts_do_not_accumulate_native_rejection(cut_project, fps):
    spec, project, root = cut_project
    for source in project['sources']:
        source['fps'] = fps
    updated = set_scene_composition(spec, scenes=[{
        'id': f'frame_{i}', 'name': f'frame_{i}', 'layout': 'single', 'audio_from': 'camera',
        'slots': [('main', 'camera', 0, 1 / fps, None)],
    } for i in range(1000)], source_durations={'camera': 8, 'other': 8},
        canvas=spec['composition_canvas'])
    updated['spatial']['scenes'] = {
        f'frame_{i}': {'layout': {'children': [{
            'id': 'video', 'type': 'video', 'content': {'asset_id': 'camera',
                'source': {'start': 0, 'end': 1 / fps}}, 'layout': {}}]}}
        for i in range(1000)}
    save_spec(updated, cwd=root)
    timeline = resolve_project(project, load_spec(root))
    assert [s.end_s * fps for s in timeline.spans] == pytest.approx(list(range(1, 1001)), abs=1e-6, rel=0)
    assert scene_boundary_warnings(timeline) == []
    from moviestar.spatial_video import _frame_window
    windows = [_frame_window({
        'result_start_s': span.start_s, 'result_end_s': span.end_s,
        'duration': span.duration_s, 'output_fps': fps,
        'scene_window': {'scene': span.scene_name, 'result_range': {
            'from': {'seconds': span.start_s}, 'to': {'seconds': span.end_s}}},
    }) for span in timeline.spans]
    assert windows == [(i, 1) for i in range(1000)]
    from moviestar.spatial_model import compile_spatial_scene_frame
    for i in [0, 24, 50, 62, 999]:
        frame = compile_spatial_scene_frame(updated, timeline, i,
            i / fps - timeline.spans[i].scene_start_s, source_durations={'camera': 8})
        media = frame['children'][0]['media']
        assert not frame['diagnostics']
        assert media['visible']
        assert media['source_time_s'] == pytest.approx(0, abs=1e-11, rel=0)


@pytest.mark.parametrize('seconds', [1 / 30, 1001 / 30000, 59.999999999999, 3599.999999999999])
def test_precise_timecodes_carry_and_reparse_without_changing_display_default(seconds):
    precise = format_timecode(seconds, precision=12)
    assert parse_timecode_string(precise['text'], 'precise') == pytest.approx(seconds, abs=1e-11, rel=0)
    assert precise['seconds'] == pytest.approx(seconds, abs=1e-11, rel=0)
    assert format_timecode(seconds)['seconds'] == round(seconds, 3)


def test_output_frame_addressing_keeps_real_off_grid_boundaries_off_grid():
    from moviestar.frame_grid import frame_ceiling, frame_floor, is_frame_aligned
    # Ten times the existing admission tolerance must not be rounded to a frame.
    for frame in [0, 1, 1000]:
        at = (frame + 1e-5) / 30
        assert not is_frame_aligned(at, 30)
        assert frame_floor(at, 30) == frame
        assert frame_ceiling(at, 30) == frame + 1


def test_repeated_flags_preserve_an_ordinary_frame_boundary(cut_project, monkeypatch):
    _, _, root = cut_project
    monkeypatch.chdir(root)
    result = invoke('scenes', 'set', '--canvas', '640x360', '--scene', 'frame=single',
        '--slot', 'frame:main=camera', '--from', '0', '--to', '0:00:00.033333333333',
        '--audio-from', 'frame=camera')
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in result.get('warnings', []))
    assert load_spec(root)['composition'][0]['slots'][0]['source_to'] == '0:00:00.033333333333'


def test_packet_probe_keeps_stream_tick_precision(tmp_path, monkeypatch):
    from moviestar.ffmpeg import probe_last_video_packet_timestamp
    from types import SimpleNamespace
    path = tmp_path / 'source.mp4'
    path.touch()
    monkeypatch.setattr('moviestar.ffmpeg.check_ffmpeg_available', lambda: None)
    monkeypatch.setattr('moviestar.ffmpeg.subprocess.run', lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps({'streams': [{'time_base': '1/15360'}],
            'packets': [{'pts': 1024, 'pts_time': '.066667'}]})))
    assert probe_last_video_packet_timestamp(str(path), .1) == pytest.approx(2 / 30, abs=1e-12, rel=0)


def test_short_scene_suggests_a_positive_frame_not_an_empty_scene(cut_project):
    spec, project, _ = cut_project
    spec['composition'][0]['slots'][0]['source_to'] = '0:00:01.010'
    warning = scene_boundary_warnings(resolve_project(project, spec))[0]
    assert warning['seconds'] == .01
    assert warning['suggested']['frame'] == 1
    assert warning['suggested']['seconds'] == pytest.approx(1 / 30, abs=1e-11, rel=0)


@pytest.mark.parametrize('dry_run', [False, True])
def test_off_grid_scene_warns_early_without_snapping(cut_project, monkeypatch, dry_run):
    spec, project, root = cut_project
    monkeypatch.chdir(root)
    monkeypatch.setattr('moviestar.cli.probe_last_video_packet_timestamp', lambda *a: None)
    path = author_file(root, spec, [(1, 1.05), (2, 2.05), (4, 4.1)])
    result = invoke('scenes', 'set', path, *(['--dry-run'] if dry_run else []))
    warnings = [w for w in result['warnings'] if w['code'] == 'native_scene_boundary_off_grid']
    assert len(warnings) == 1  # .05 is off grid; accumulated .1 and .2 are on grid.
    warning = warnings[0]
    assert warning['scene_id'] == 'scene' and warning['boundary'] == 'end'
    assert warning['fps'] == 30 and warning['seconds'] == pytest.approx(.05)
    suggested = warning['suggested']
    assert abs(suggested['seconds'] * 30 - suggested['frame']) < 1e-6
    assert parse_timecode_string(suggested['text'], 'suggested') == pytest.approx(suggested['seconds'], abs=1e-11, rel=0)
    if not dry_run:
        timeline = resolve_project(project, load_spec(root))
        assert timeline.spans[0].end_s == pytest.approx(.05, abs=1e-12)
        with pytest.raises(NativePreviewUnsupported, match='frame-aligned scene'):
            compile_snapshot(read_snapshot(root, 0, .2))


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
@pytest.mark.parametrize('spatial', [False, True])
def test_decoded_render_and_native_pcm_keep_adjacent_source_frames(tmp_path, monkeypatch, spatial):
    """Independent pixel/tone oracles catch a rounded source seek or cut."""
    import numpy as np
    from moviestar.native_audio import prepare_audio

    def run(*args):
        return subprocess.run(list(args), capture_output=True, check=True).stdout

    source = tmp_path / 'clock.mp4'
    run('ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
        "nullsrc=s=96x64:r=30:d=1,geq=r='255*eq(mod(N,3),0)':"
        "g='255*eq(mod(N,3),1)':b='255*eq(mod(N,3),2)'", '-f', 'lavfi', '-i',
        'aevalsrc=0.3*sin(2*PI*(500+200*floor(t*30))*t):s=48000:d=1',
        '-c:v', 'libx264', '-crf', '0', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(source))
    monkeypatch.chdir(tmp_path)
    invoke('load', str(source), '--as', 'clock', '--no-transcribe', '--no-frames')
    args = ['scenes', 'set', '--canvas', '96x64']
    for i, (start, end) in enumerate([(3, 4), (9, 11), (17, 21)]):
        args += ['--scene', f's{i}=single', '--slot', f's{i}:main=clock',
                 '--from', str(start / 30), '--to', str(end / 30), '--audio-from', f's{i}=clock']
    invoke(*args)
    # Exercise the spatial export path, with each visible clip bound to the
    # exact same source range as its owning scene.
    spec = load_spec(tmp_path)
    for i, scene in enumerate(spec['composition']):
        scene['id'] = f's{i}'
        scene['slots'][0]['id'] = f'slot{i}'
    spec['spatial'] = {'definitions': {}, 'scenes': {
        scene['id']: {'layout': {'children': [{
            'id': 'video', 'type': 'video', 'content': {'asset_id': 'clock',
                'source': {'start': parse_timecode_string(scene['slots'][0]['source_from'], 'start'),
                           'end': parse_timecode_string(scene['slots'][0]['source_to'], 'end')}},
            'layout': {'width': '100%', 'height': '100%'}}]}}
        for scene in spec['composition']}}
    if spatial:
        save_spec(spec, cwd=tmp_path, command='spatial test fixture')
    output = tmp_path / 'result.mp4'
    invoke('export', '--out', str(output))
    pixels = np.frombuffer(run('ffmpeg', '-v', 'error', '-i', str(output), '-an',
        '-vf', 'scale=1:1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'), dtype=np.uint8).reshape(-1, 3)
    source_frames = [3, 9, 10, 17, 18, 19, 20]
    assert len(pixels) == 7
    assert np.argmax(pixels, axis=1).tolist() == [i % 3 for i in source_frames]
    packet, jobs = compile_snapshot(read_snapshot(tmp_path, 0, 7 / 30))
    native = prepare_audio(jobs[packet['audio_plane']['job']], tmp_path / 'native-audio')
    for path in [native, output]:
        pcm = np.frombuffer(run('ffmpeg', '-v', 'error', '-i', str(path), '-vn', '-ac', '1',
            '-ar', '48000', '-f', 'f32le', '-'), dtype=np.float32)
        assert len(pcm) >= 11200  # AAC may pad its last encoded packet.
        for index, source_frame in enumerate(source_frames):
            center = (index + .5) / 30
            window = pcm[round((center - .006) * 48000):round((center + .006) * 48000)]
            assert np.sqrt(np.mean(window ** 2)) > .1
            spectrum = np.abs(np.fft.rfft(window * np.hanning(len(window))))
            frequencies = np.fft.rfftfreq(len(window), 1 / 48000)
            assert frequencies[np.argmax(spectrum)] == pytest.approx(500 + 200 * source_frame, abs=90)


def _setup_30fps_project(tmp_path, source_id, duration_s=45):
    from moviestar.spec import empty_spec
    source = tmp_path / f'{source_id}.mp4'
    source.write_bytes(b'30 fps documentation verification fixture')
    spec = empty_spec([{'id': source_id, 'path': str(source)}])
    project = {'sources': [{
        'id': source_id, 'path': str(source), 'duration': {'seconds': duration_s},
        'width': 640, 'height': 360, 'fps': 30, 'audio_codec': 'aac', 'video_codec': 'h264',
    }]}
    save_spec(spec, cwd=tmp_path)
    save_project(project, cwd=tmp_path)
    return tmp_path


def _setup_spatial_interview_fixture(tmp_path):
    """Mirror prepare_interview's 8s 30 fps three-camera spatial bindings without PyAV."""
    from moviestar.spec import empty_spec
    sources = []
    project_sources = []
    for name in ('alice', 'bob', 'casey'):
        path = tmp_path / f'{name}.mp4'
        path.write_bytes(f'interview {name} fixture'.encode())
        sources.append({'id': name, 'path': str(path)})
        project_sources.append({
            'id': name, 'path': str(path), 'duration': {'seconds': 8},
            'width': 640, 'height': 360, 'fps': 30, 'audio_codec': 'aac', 'video_codec': 'h264',
        })
    spec = empty_spec(sources)
    spec['composition_canvas'] = {'preset': None, 'width': 640, 'height': 360, 'aspect_ratio': '16:9'}
    spec['composition'] = [
        {'id': 'intro', 'name': 'Alice leads', 'layout': {'preset': 'single'}, 'audio_from': 'alice',
         'slots': [{'id': 'slot_intro', 'slot': 'main', 'source': 'alice',
                    'source_from': '0:00:01.000', 'source_to': '0:00:04.000'}]},
        {'id': 'reply', 'name': 'Bob leads', 'layout': {'preset': 'single'}, 'audio_from': 'bob',
         'slots': [{'id': 'slot_reply', 'slot': 'main', 'source': 'bob',
                    'source_from': '0:00:02.000', 'source_to': '0:00:05.000'}]},
    ]
    def clip_node(node_id, asset_id, start):
        return {'id': node_id, 'type': 'video',
                'content': {'asset_id': asset_id, 'source': {'start': start, 'end': start + 3}},
                'layout': {'width': '100%', 'height': '100%'}}
    spec['spatial'] = {
        'definitions': {},
        'scenes': {
            'intro': {'layout': {'children': [
                clip_node('speaker', 'alice', 1),
                clip_node('left', 'bob', 2),
                clip_node('right', 'casey', 3),
            ]}},
            'reply': {'layout': {'children': [
                clip_node('speaker', 'bob', 2),
                clip_node('left', 'alice', 3),
                clip_node('right', 'casey', 4),
            ]}},
        },
    }
    save_spec(spec, cwd=tmp_path)
    save_project({'sources': project_sources}, cwd=tmp_path)
    return tmp_path


def _extract_walkthrough_frame_aligned_doc():
    walkthrough = (Path(__file__).parents[2] / 'docs/spatial-interview.md').read_text()
    blocks = re.findall(r'```json\n(.*?)\n```', walkthrough, flags=re.DOTALL)
    matching = [block for block in blocks if '0:00:03.966666666667' in block]
    assert matching, 'Expected a runnable JSON scene example using 0:00:03.966666666667 in docs/spatial-interview.md'
    return walkthrough, json.loads(matching[0])


def test_scenes_set_help_30fps_example_runs_dry_run_without_off_grid_warning(tmp_path, monkeypatch):
    help_result = CliRunner().invoke(cli, ['scenes', 'set', '--help'])
    assert help_result.exit_code == 0, help_result.output
    compact = ' '.join(help_result.output.split())
    assert '0:00:33.966666666667' in compact
    assert '0:00:33.967' in compact
    assert 'native_scene_boundary_off_grid' in compact
    assert 'millisecond' in compact.lower()
    assert 'suggested' in compact.lower()
    assert 'result' in compact.lower()
    assert 'slot_from + (suggested.seconds - scene_result_start)' in compact

    joined = re.sub(r'\\\s*\n\s*', ' ', help_result.output)
    match = re.search(r'(moviestar scenes set [^\n]*0:00:33\.966666666667[^\n]*)', joined)
    assert match, f'Expected a runnable 30 fps scenes set example in --help:\n{help_result.output}'
    args = shlex.split(match.group(1))
    assert args[:3] == ['moviestar', 'scenes', 'set']
    assert '--dry-run' in args
    slot_arg = args[args.index('--slot') + 1]
    source_id = slot_arg.split('=', 1)[1]

    _setup_30fps_project(tmp_path, source_id, duration_s=800)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('moviestar.cli.probe_last_video_packet_timestamp', lambda *a: None)
    dry = invoke(*args[1:])
    assert dry['status'] == 'would_set_scene_composition'
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in dry.get('warnings', []))
    assert dry['scenes'][0]['result_range']['to']['seconds'] == pytest.approx(1019 / 30, abs=1e-11, rel=0)

    rounded_args = ['0:00:33.967' if a == '0:00:33.966666666667' else a for a in args[1:]]
    warned = invoke(*rounded_args)
    off_grid = [w for w in warned.get('warnings', []) if w['code'] == 'native_scene_boundary_off_grid']
    assert len(off_grid) == 1
    assert off_grid[0]['clock'] == 'result'
    assert off_grid[0]['suggested']['text'] == '0:00:33.966666666667'

    # Non-zero from offset (e.g. 0:12:10 from the JSON example at the top of --help):
    # suggested.text is on the result clock (0:00:33.966666666667), so slot_from +
    # (suggested.seconds - scene_result_start) yields 0:12:43.966666666667.
    offset_warned = invoke(
        'scenes', 'set', '--canvas', 'short', '--scene', 'intro=single',
        '--slot', f'intro:main={source_id}', '--from', '0:12:10', '--to', '0:12:43.967',
        '--audio-from', f'intro={source_id}', '--dry-run',
    )
    offset_off_grid = [w for w in offset_warned.get('warnings', []) if w['code'] == 'native_scene_boundary_off_grid']
    assert len(offset_off_grid) == 1
    assert offset_off_grid[0]['clock'] == 'result'
    assert offset_off_grid[0]['suggested']['text'] == '0:00:33.966666666667'
    slot_from_s = parse_timecode_string('0:12:10', 'from')
    scene_result_start_s = offset_warned['scenes'][0]['result_range']['from']['seconds']
    adjusted_to = format_timecode(
        slot_from_s + (offset_off_grid[0]['suggested']['seconds'] - scene_result_start_s),
        precision=12,
    )['text']
    assert adjusted_to == '0:12:43.966666666667'
    offset_fixed = invoke(
        'scenes', 'set', '--canvas', 'short', '--scene', 'intro=single',
        '--slot', f'intro:main={source_id}', '--from', '0:12:10', '--to', adjusted_to,
        '--audio-from', f'intro={source_id}', '--dry-run',
    )
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in offset_fixed.get('warnings', []))


def test_spatial_walkthrough_30fps_example_runs_dry_run_without_off_grid_warning(tmp_path, monkeypatch):
    walkthrough, doc = _extract_walkthrough_frame_aligned_doc()
    compact = ' '.join(walkthrough.split())
    assert '0:00:33.966666666667' in compact
    assert '0:00:33.967' in compact
    assert 'native_scene_boundary_off_grid' in compact
    assert 'millisecond' in compact.lower()
    assert 'suggested' in compact.lower()
    assert 'slot_from + (suggested.seconds - scene_result_start)' in compact
    assert [scene['id'] for scene in doc['scenes']] == ['intro', 'reply']

    root = _setup_spatial_interview_fixture(tmp_path)
    monkeypatch.chdir(root)
    monkeypatch.setattr('moviestar.cli.probe_last_video_packet_timestamp', lambda *a: None)
    scene_file = root / 'frame-aligned-scenes.json'
    scene_file.write_text(json.dumps(doc))
    dry = invoke('scenes', 'set', str(scene_file), '--dry-run')
    assert dry['status'] == 'would_set_scene_composition'
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in dry.get('warnings', []))
    assert dry['scenes'][0]['result_range']['to']['seconds'] == pytest.approx(89 / 30, abs=1e-11, rel=0)
    assert dry['scenes'][1]['result_range']['to']['seconds'] == pytest.approx(179 / 30, abs=1e-11, rel=0)

    # Applying the walkthrough JSON must remain natively playable across both scenes.
    applied = invoke('scenes', 'set', str(scene_file))
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in applied.get('warnings', []))
    packet, _ = compile_snapshot(read_snapshot(root, 0, 179 / 30))
    assert [len(s['packet']['samples']) for s in packet['segments']] == [89, 90]

    # Rounding intro's `to` to milliseconds (0:00:03.967) warns on BOTH scenes on the
    # result clock; translating intro's result-clock suggestion with its 1.0s offset
    # lands both scenes back on the frame grid.
    rounded_doc = deepcopy(doc)
    rounded_doc['scenes'][0]['slots'][0]['to'] = '0:00:03.967'
    rounded_file = root / 'rounded-scenes.json'
    rounded_file.write_text(json.dumps(rounded_doc))
    warned = invoke('scenes', 'set', str(rounded_file), '--dry-run')
    off_grid = [w for w in warned.get('warnings', []) if w['code'] == 'native_scene_boundary_off_grid']
    assert len(off_grid) == 2
    assert off_grid[0]['scene_id'] == 'intro'
    assert off_grid[0]['clock'] == 'result'
    assert off_grid[0]['suggested']['text'] == '0:00:02.966666666667'
    assert off_grid[1]['scene_id'] == 'reply'
    assert off_grid[1]['clock'] == 'result'
    assert off_grid[1]['suggested']['text'] == '0:00:05.966666666667'

    intro_from_s = parse_timecode_string(rounded_doc['scenes'][0]['slots'][0]['from'], 'from')
    intro_result_start_s = warned['scenes'][0]['result_range']['from']['seconds']
    adjusted_intro_to = format_timecode(
        intro_from_s + (off_grid[0]['suggested']['seconds'] - intro_result_start_s),
        precision=12,
    )['text']
    assert adjusted_intro_to == '0:00:03.966666666667'
    fixed_doc = deepcopy(rounded_doc)
    fixed_doc['scenes'][0]['slots'][0]['to'] = adjusted_intro_to
    fixed_file = root / 'fixed-scenes.json'
    fixed_file.write_text(json.dumps(fixed_doc))
    fixed_dry = invoke('scenes', 'set', str(fixed_file), '--dry-run')
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in fixed_dry.get('warnings', []))


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='FFmpeg required')
def test_spatial_walkthrough_30fps_example_in_prepare_interview_and_native_compile(tmp_path, monkeypatch):
    pytest.importorskip('av')
    pytest.importorskip('numpy')
    repo = Path(__file__).parents[2]
    monkeypatch.syspath_prepend(str(repo / 'experiments/live_browser_preview'))
    from interview import prepare_interview

    _, doc = _extract_walkthrough_frame_aligned_doc()
    root = tmp_path / 'interview'
    prepare_interview(root)
    monkeypatch.chdir(root)

    before = (root / 'moviestar/spec.json').read_bytes()
    scene_file = root / 'frame-aligned-scenes.json'
    scene_file.write_text(json.dumps(doc))
    dry = invoke('scenes', 'set', str(scene_file), '--dry-run')
    assert (root / 'moviestar/spec.json').read_bytes() == before
    assert dry['status'] == 'would_set_scene_composition'
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in dry.get('warnings', []))

    applied = invoke('scenes', 'set', str(scene_file))
    assert not any(w['code'] == 'native_scene_boundary_off_grid' for w in applied.get('warnings', []))
    packet, _ = compile_snapshot(read_snapshot(root, 0, 179 / 30))
    assert [len(s['packet']['samples']) for s in packet['segments']] == [89, 90]

    rounded_doc = deepcopy(doc)
    rounded_doc['scenes'][0]['slots'][0]['to'] = '0:00:03.967'
    rounded_file = root / 'rounded-scenes.json'
    rounded_file.write_text(json.dumps(rounded_doc))
    warned = invoke('scenes', 'set', str(rounded_file), '--dry-run')
    off_grid = [w for w in warned.get('warnings', []) if w['code'] == 'native_scene_boundary_off_grid']
    assert [(w['scene_id'], w['clock'], w['suggested']['text']) for w in off_grid] == [
        ('intro', 'result', '0:00:02.966666666667'),
        ('reply', 'result', '0:00:05.966666666667'),
    ]
    invoke('undo')
