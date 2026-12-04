"""Behavioral qualification must detect silent frame loss, not just encoders."""
import json

import av
from click.testing import CliRunner
import pytest

from moviestar import cli as cli_module


def test_probe_counts_decoded_frames_through_encode_and_assembly(tmp_path):
    from moviestar.spatial_ffmpeg_health import probe_spatial_encoding
    report = probe_spatial_encoding('x264', directory=tmp_path)
    assert report['status'] == 'passed', report
    assert [s['actual_frames'] for s in report['stages']] == [90, 180]
    # Independent decoder oracle, rather than trusting the probe's counters.
    for name, count in [('scene.mp4', 90), ('assembled.mp4', 180)]:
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


from tests.test_spatial_render import project


def test_three_second_chrome_title_without_source_frames(project, tmp_path, monkeypatch):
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
    # The schema requires a registered source, but this scene references none.
    _save(spec, metadata, tmp_path, monkeypatch)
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


from tests.test_spatial_video import video_project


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
