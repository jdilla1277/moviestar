"""Released review contracts also apply to the spatial export/watch adapters."""
import json
from pathlib import Path
import pytest
from click.testing import CliRunner
from moviestar.cli import cli
from moviestar.render_profiles import REVIEW_VIDEO_FILTER
from tests.test_spatial_video import video_project
from tests.test_spatial_render import project


@pytest.mark.parametrize('command,args', [('export', []), ('watch', ['--from', '0', '--to', '.4'])])
def test_spatial_review_resizes_final_picture_not_authored_scene(video_project, command, args):
    result = CliRunner().invoke(cli, [command, *args, '--review', '--dry-run', '--out', 'review.mp4'])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data['mode'] == 'spatial_composition'
    assert data['clock'] == 'result'
    assert REVIEW_VIDEO_FILTER in ' '.join(data['ffmpeg_command'])
    assert all(REVIEW_VIDEO_FILTER not in ' '.join(scene['command']) for scene in data['scene_render_commands'])


def test_spatial_review_default_output_does_not_reuse_full_export_name(video_project):
    result = CliRunner().invoke(cli, ['export', '--review', '--dry-run'])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert Path(data['would_render_to']).name == 'review-720p.mp4'


@pytest.mark.parametrize('canvas,expected', [((1920, 1080), (1280, 720)), ((1080, 1920), (720, 1280))])
def test_installed_review_contract_renders_spatial_hd_without_mutating_project(video_project, tmp_path, canvas, expected):
    from moviestar.spatial_layout import browser_available
    if not browser_available():
        pytest.skip('Chrome and Node required')
    from moviestar.spec import save_spec
    from moviestar.ffmpeg import run_ffprobe
    spec, _ = video_project
    spec['composition_canvas'].update(width=canvas[0], height=canvas[1],
        aspect_ratio='16:9' if canvas[0] > canvas[1] else '9:16')
    save_spec(spec, cwd=tmp_path)
    before = Path('moviestar/spec.json').read_bytes()
    result = CliRunner().invoke(cli, ['export', '--review', '--review-report',
        '--loudness-target', '-16', '--out', 'review.mp4'])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    probe = run_ffprobe('review.mp4')
    video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
    assert (int(video['width']), int(video['height'])) == expected
    assert any(s['codec_type'] == 'audio' for s in probe['streams'])
    assert float(probe['format']['duration']) == pytest.approx(.4, abs=.06)
    assert data['loudness_normalization']['true_peak_status'] in {'compliant', 'exceeded', 'unmeasurable'}
    assert Path(data['review_report']['out']).is_file()
    assert Path('moviestar/spec.json').read_bytes() == before
