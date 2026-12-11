"""Behavioral qualification must detect silent frame loss, not just encoders."""
import json

import av
from click.testing import CliRunner
import pytest

from moviestar import cli as cli_module
from tests.test_spatial_render import project
from tests.test_spatial_video import video_project


def test_probe_counts_decoded_frames_through_encode_and_assembly(tmp_path):
    from moviestar.spatial_ffmpeg_health import probe_spatial_encoding
    report = probe_spatial_encoding('x264', directory=tmp_path)
    assert report['status'] == 'passed', report
    assert [s['name'] for s in report['stages']] == ['scene_encode', 'assembly', 'stream_copy_assembly']
    assert [s['actual_frames'] for s in report['stages']] == [90, 180, 91]
    # Independent decoder oracle, rather than trusting the probe's counters.
    for name, count in [('scene.mp4', 90), ('assembled.mp4', 180), ('stream_copied.mp4', 91)]:
        with av.open(str(tmp_path / name)) as source:
            frames = list(source.decode(video=0))
        assert len(frames) == count
        assert float(frames[-1].pts * frames[-1].time_base) == pytest.approx((count-1)/30)


def test_doctor_rejects_spatial_readiness_after_silent_loss(monkeypatch):
    from tests.test_doctor import _report
    monkeypatch.setattr(cli_module, 'ffmpeg_capability_report', _report)
    monkeypatch.setattr('moviestar.spatial_ffmpeg_health.probe_spatial_encoding',
        lambda *a, **k: {'status': 'failed', 'encoder': 'x264',
            'stages': [{'expected_frames': 90, 'actual_frames': 77}], 'error': 'frame loss'})
    result = CliRunner().invoke(cli_module.cli, ['doctor'])
    data = json.loads(result.stdout)
    assert data['status'] != 'ready'
    assert data['spatial_encoding']['status'] == 'failed'
    assert any(w['code'] == 'ffmpeg_spatial_frame_check_failed' for w in data['warnings'])


def test_duration_hint_does_not_diagnose_source_vfr(monkeypatch):
    monkeypatch.setattr(cli_module, '_rendered_video_duration', lambda _: 77/30)
    with pytest.raises(RuntimeError) as error:
        cli_module._assert_rendered_video_duration('card.mp4', 3, 'title card')
    message = str(error.value)
    assert 'doctor' in message
    assert 'This usually means a source' not in message


@pytest.mark.parametrize('failed_stage', ['scene_encode', 'assembly'])
def test_silent_loss_is_detected_by_decoding_real_output(tmp_path, monkeypatch, failed_stage):
    import moviestar.spatial_ffmpeg_health as health
    run = health._run
    def lose_frames(command, **kwargs):
        command = list(command)
        stage = 'scene_encode' if 'pipe:0' in command else 'assembly'
        if command[0] == 'ffmpeg' and stage == failed_stage:
            index = command.index('-filter_complex')+1
            # Controlled fault: the subprocess succeeds but drops 13 pictures.
            command[index] = command[index].replace('[outv]', ',select=lt(n\\,77)[outv]')
        return run(command, **kwargs)
    monkeypatch.setattr(health, '_run', lose_frames)
    report = health.probe_spatial_encoding('x264', directory=tmp_path)
    assert report['status'] == 'failed'
    assert report['stages'][-1]['name'] == failed_stage
    assert report['stages'][-1]['actual_frames'] == 77
    assert 'expected' in report['error']


def test_early_check_preserves_output_and_does_not_request_browser(tmp_path, monkeypatch):
    from moviestar import spatial_ffmpeg_health as health
    output = tmp_path/'delivered.mp4'
    output.write_bytes(b'previous delivery')
    work = tmp_path/'work'
    work.mkdir()
    (work/'prior.txt').write_text('retained')
    monkeypatch.setattr(health, 'probe_spatial_encoding', lambda encoder: {
        'status': 'failed', 'error': 'expected 90 decoded frames; got 77'})
    with pytest.raises(RuntimeError, match='got 77'):
        cli_module._render_scene_video_artifacts(artifacts={
            'video_encoder': 'x264', 'render_plans': [{'spatial_render': True}],
            'work_dir': work}, abs_output=str(output), preview=False)
    assert output.read_bytes() == b'previous delivery'
    assert (work/'prior.txt').read_text() == 'retained'


def test_probe_deadline_becomes_actionable_failure(monkeypatch, tmp_path):
    import subprocess
    from moviestar import spatial_ffmpeg_health as health
    def timeout(command, **kwargs):
        assert kwargs['timeout'] == 15
        raise subprocess.TimeoutExpired(command, 15)
    monkeypatch.setattr(health.subprocess, 'run', timeout)
    result = health.probe_spatial_encoding('x264', directory=tmp_path)
    assert result['status'] == 'failed'
    assert 'timed out' in result['error']


@pytest.mark.parametrize('mode', ['title', 'cfr_video'])
def test_three_second_chrome_scene_preserves_all_frames(project, tmp_path, monkeypatch, mode):
    from moviestar.spatial_layout import browser_available
    from tests.test_spatial_static import _static
    from tests.test_spatial_inspection import _save
    from moviestar.spatial_media import MediaSession
    if not browser_available():
        pytest.skip('Chrome required')
    spec, metadata = project
    _static(spec, 3)
    spec['composition_canvas'].update(width=160, height=90)
    spec['spatial']['scenes']['title']['layout']['children'] = [
        spec['spatial']['scenes']['title']['layout']['children'][0]]
    # The schema requires a registered source even for a source-free title.
    if mode == 'cfr_video':
        import subprocess
        source = tmp_path/'cfr.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
            'testsrc2=s=160x90:r=30:d=3', '-c:v', 'libx264', '-an', str(source)], check=True)
        spec['sources'][0]['path'] = str(source)
        metadata['sources'][0].update(path=str(source), duration={'seconds': 3}, fps=30)
        scene = spec['composition'][0]
        scene.pop('duration')
        scene['slots'] = [{'slot': 'main', 'source': 'camera',
                           'source_from': '0:00:00.000', 'source_to': '0:00:03.000'}]
        spec['spatial']['scenes']['title']['layout']['children'] = [{
            'id': 'footage', 'type': 'video', 'content': {'asset_id': 'camera'},
            'layout': {'width': '100%', 'height': '100%'}, 'style': {'object_fit': 'cover'}}]
    _save(spec, metadata, tmp_path, monkeypatch)
    if mode == 'title':
        def unexpected(*args, **kwargs):
            raise AssertionError('source-free title tried to decode source footage')
        monkeypatch.setattr(MediaSession, 'pixels', unexpected)
    result = CliRunner().invoke(cli_module.cli, ['export', '--out', 'title.mp4',
                                                '--quiet', '--video-encoder', 'x264'])
    assert result.exit_code == 0, result.output
    with av.open(str(tmp_path/'title.mp4')) as source:
        frames = list(source.decode(video=0))
    assert len(frames) == 90
    assert float(frames[-1].pts * frames[-1].time_base) == pytest.approx(89/30)


@pytest.mark.parametrize('command,args', [('export', []), ('watch', ['--from', '0', '--to', '.4'])])
def test_cli_failure_is_structured_and_dry_run_does_not_encode(video_project, tmp_path, monkeypatch, command, args):
    from moviestar.spatial_layout import browser_available
    from moviestar import spatial_ffmpeg_health as health
    if not browser_available():
        pytest.skip('Chrome required')
    def unavailable(encoder):
        return {'status': 'failed', 'error': 'expected 90 frames; got 77'}
    monkeypatch.setattr(health, 'probe_spatial_encoding', unavailable)
    output = tmp_path/'delivery.mp4'
    output.write_bytes(b'previous delivery')
    argv = [command, *args, '--out', str(output), '--video-encoder', 'x264']
    dry = CliRunner().invoke(cli_module.cli, [*argv, '--dry-run'])
    assert dry.exit_code == 0, dry.output
    result = CliRunner().invoke(cli_module.cli, argv)
    assert result.exit_code == 1, result.output
    data = json.loads(result.stdout)
    assert data['code'] == 'ffmpeg_spatial_frame_check_failed'
    assert data['video_encoder'] == 'x264'
    assert 'doctor' in data['hint']
    assert output.read_bytes() == b'previous delivery'


def test_missing_legacy_text_filters_do_not_fail_spatial_encoding(monkeypatch):
    from tests.test_doctor import _report
    monkeypatch.setattr(cli_module, 'ffmpeg_capability_report', lambda: _report(filters=[]))
    result = CliRunner().invoke(cli_module.cli, ['doctor'])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data['status'] == 'degraded'
    assert data['spatial_encoding']['status'] == 'passed'
    for capability in data['capabilities']:
        if capability['capability'] in ('drawtext', 'ass'):
            assert not capability['available']
            assert 'Chrome-painted' in capability['hint']
            assert 'legacy' in ' '.join(capability['blocks'])


@pytest.mark.parametrize('fps', [24, 25, 30, 60, 30000/1001])
def test_stream_preserves_frames_and_authored_cadence(tmp_path, fps):
    import numpy as np
    from moviestar.ffmpeg import render_layout_video
    frames = (av.VideoFrame.from_ndarray(np.full((90, 160, 3), i*8, dtype='uint8'),
               format='rgb24') for i in range(30))
    output = tmp_path/'cadence.mp4'
    command = render_layout_video([], str(output), (160, 90), 30/fps,
                        output_fps=fps, frame_source=frames, progress_cb=lambda _: None)
    with av.open(str(output)) as source:
        duration = float(source.streams.video[0].duration * source.streams.video[0].time_base)
        decoded = list(source.decode(video=0))
        timestamps = [float(f.pts*f.time_base) for f in decoded]
        pixels = [int(f.to_ndarray(format='rgb24')[45, 80, 0]) for f in decoded]
    # Retain an independent direct-stdin control to distinguish transfer
    # corruption from the selected FFmpeg build's RGB/YUV conversion.
    import subprocess
    direct = tmp_path/'direct.mp4'
    direct_command = [*command[:-1], str(direct)]
    raw = b''.join(bytes([i*8])*160*90*3 for i in range(30))
    subprocess.run(direct_command, input=raw, capture_output=True, check=True)
    with av.open(str(direct)) as source:
        direct_frames = list(source.decode(video=0))
        direct_pixels = [list(map(int, f.to_ndarray(format='rgb24')[45, 80])) for f in direct_frames]
        direct_yuv = [[memoryview(p)[0] for p in f.planes] for f in direct_frames]
    generated_pixels = []
    for i in range(30):
        f = av.VideoFrame.from_ndarray(np.full((90, 160, 3), i*8, dtype='uint8'), format='rgb24')
        generated_pixels.append(list(map(int, f.to_ndarray(format='rgb24')[45, 80])))
    (tmp_path/'color-evidence.json').write_text(json.dumps({
        'fps': fps, 'command': command, 'direct_command': direct_command,
        'stream_red': pixels, 'stream_yuv': [[memoryview(p)[0] for p in f.planes] for f in decoded],
        'direct_rgb': direct_pixels, 'direct_yuv': direct_yuv,
        'generated_rgb': generated_pixels, 'timestamps': timestamps}, indent=2))
    assert pixels == pytest.approx([i*8 for i in range(30)], abs=3)
    assert len(timestamps) == 30
    assert duration == pytest.approx(30/fps, abs=1e-5)
    assert timestamps == pytest.approx([i/fps for i in range(30)], abs=1e-5)


def test_unwritable_temporary_storage_is_a_structured_check_failure(monkeypatch):
    from moviestar import spatial_ffmpeg_health as health
    from tests.test_doctor import _report
    def unavailable(*args, **kwargs):
        raise PermissionError('temporary storage is not writable')
    monkeypatch.setattr(health.tempfile, 'TemporaryDirectory', unavailable)
    monkeypatch.setattr(cli_module, 'ffmpeg_capability_report', _report)
    result = CliRunner().invoke(cli_module.cli, ['doctor'])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data['status'] == 'degraded'
    assert data['spatial_encoding']['status'] == 'failed'
    assert 'temporary storage' in data['spatial_encoding']['error']


def test_temporary_cleanup_error_does_not_hide_encode_failure(monkeypatch, tmp_path):
    from moviestar import spatial_ffmpeg_health as health
    class Temporary:
        def __enter__(self):
            return tmp_path
        def __exit__(self, *args):
            raise OSError('cleanup failed')
    monkeypatch.setattr(health.tempfile, 'TemporaryDirectory', lambda **kwargs: Temporary())
    def fail(*args, **kwargs):
        raise RuntimeError('primary encoder failure')
    monkeypatch.setattr(health, '_run', fail)
    result = health.probe_spatial_encoding('x264')
    assert result['status'] == 'failed'
    assert result['error'] == 'primary encoder failure'
    assert result['temporary_storage_error'] == 'cleanup failed'


def test_probe_detects_bframe_editlist_drift_in_stream_copy_assembly(tmp_path, monkeypatch):
    import moviestar.spatial_ffmpeg_health as health

    run = health._run

    def drop_bf0(command, **kwargs):
        command = list(command)
        if command[0] == 'ffmpeg' and '-bf' in command:
            idx = command.index('-bf')
            del command[idx:idx + 2]
        return run(command, **kwargs)

    monkeypatch.setattr(health, '_run', drop_bf0)
    report = health.probe_spatial_encoding('x264', directory=tmp_path)
    assert report['status'] == 'failed'
    assert report['stages'][-1]['name'] == 'stream_copy_assembly'
    assert report['stages'][-1]['timestamps_match'] is False
