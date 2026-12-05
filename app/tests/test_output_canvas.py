"""One composition, independent output canvases and review identities."""
import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from moviestar.cli import cli
from moviestar.ffmpeg import run_ffprobe
from moviestar.spec import save_spec
from moviestar.spatial_layout import browser_available
from tests.test_spatial_render import project
from tests.test_spatial_video import video_project


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, (result.output, result.exception)
    return json.loads(result.stdout)


@pytest.mark.parametrize('command,args', [('export', []), ('watch', ['--from', '0', '--to', '.4'])])
def test_canvas_dry_run_is_non_mutating(video_project, command, args):
    before = Path('moviestar/spec.json').read_bytes()
    data = invoke(command, *args, '--canvas', '180x320', '--review-report', '--dry-run')
    assert data['composition_canvas']['width'] == 180
    assert data['composition_canvas']['height'] == 320
    assert Path('moviestar/spec.json').read_bytes() == before
    assert not Path('moviestar/reviews').exists()


@pytest.mark.parametrize('canvas', ['nonsense', '0x100', '101x200'])
def test_invalid_canvas_preserves_output(video_project, canvas):
    Path('existing.mp4').write_bytes(b'keep')
    result = CliRunner().invoke(cli, ['export', '--canvas', canvas, '--out', 'existing.mp4'])
    assert result.exit_code == 1
    assert 'canvas' in json.loads(result.stdout)['error'].lower()
    assert Path('existing.mp4').read_bytes() == b'keep'


def test_canvas_rejects_raw_source_extraction(video_project):
    result = CliRunner().invoke(cli, ['watch', '--source', 'camera', '--from', '0', '--to', '.4',
                                    '--canvas', '180x320', '--dry-run'])
    assert result.exit_code == 1
    assert '--canvas' in json.loads(result.stdout)['error']


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
def test_three_delivered_canvases_keep_independent_current_reports(video_project, tmp_path):
    spec, _ = video_project
    # A responsive text layout, with an intentional portrait arrangement.
    spec['spatial']['scenes']['interview']['layout'] = {
        'display': 'grid', 'columns': '1fr 1fr', 'rows': '1fr',
        'format_rules': [{'id': 'portrait', 'when': {'orientation': 'portrait'},
                          'layout': {'columns': '1fr', 'rows': '1fr 1fr'}}],
        'children': [
            {'id': name, 'type': 'text', 'content': {'text': text},
             'style': {'font_size': 16, 'color': '#ffffff',
                       'background_color': '#ff0000' if name == 'title' else '#0000ff'},
             'layout': {'width': '100%', 'height': '100%'}}
            for name, text in [('title', 'Summer Sale'), ('body', 'Read this text')]]}
    save_spec(spec, cwd=tmp_path)
    before = Path('moviestar/spec.json').read_bytes()
    reports = []
    for canvas, expected in [('320x180', (320, 180)), ('180x320', (180, 320)), ('240x240', (240, 240))]:
        data = invoke('export', '--canvas', canvas, '--review-report', '--out', f'{canvas}.mp4')
        stream = next(s for s in run_ffprobe(data['out'])['streams'] if s['codec_type'] == 'video')
        assert (int(stream['width']), int(stream['height'])) == expected
        report = invoke('review', 'show', '--report', data['review_report']['out'])
        assert report['render_facts']['composition_canvas']['width'] == expected[0]
        reports.append(report)
        measured = invoke('composition', 'model', 'layout', '--at', '0:00:00.000', '--canvas', canvas)
        assert measured['layout']['scene_layout']['matched_format_rules'] == (['portrait'] if expected[1] > expected[0] else [])
        boxes = measured['layout']['boxes']
        title, body = boxes
        assert title['path'][-1] == 'title' and body['path'][-1] == 'body'
        # Independently check delivered pixels: bottom-right belongs to the blue panel,
        # and the red panel reaches bottom-left only in landscape/square.
        pixels = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', data['out'],
            '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'])
        def pixel(y, x, channel):
            return pixels[((y % expected[1]) * expected[0] + x % expected[0]) * 3 + channel]
        assert pixel(-10, -10, 2) > 220
        if expected[1] > expected[0]:
            assert pixel(-10, 10, 2) > 220
            assert pixel(expected[1] // 2 - 10, -10, 0) > 220
        else:
            assert pixel(-10, 10, 0) > 220
    clip = invoke('watch', '--from', '0', '--to', '.2', '--canvas', '180x320',
                  '--review-report', '--out', 'portrait-clip.mp4')
    assert clip['review_report']['currency']['current']
    assert clip['review_report']['artifact']['width'] == 180
    assert clip['review_report']['artifact']['height'] == 320
    assert len({r['artifact']['sha256'] for r in reports}) == 3
    assert len({r['id'] for r in reports}) == 3
    assert len({r['project']['state']['fingerprint'] for r in reports}) == 1
    for report in reports:
        invoke('review', 'record', '--report', str(Path('moviestar/reviews') / f"{report['id']}.json"),
               '--dimension', 'visual', '--status', 'passed', '--full', '--actor', 'agent:test',
               '--method', 'test assertion only')
        assert invoke('review', 'show', '--report', str(Path('moviestar/reviews') / f"{report['id']}.json"))['currency']['current']
    assert Path('moviestar/spec.json').read_bytes() == before
    # Content edits stale every current-project assessment.
    spec['spatial']['scenes']['interview']['layout']['children'][0]['content']['text'] = 'Winter Sale'
    save_spec(spec, cwd=tmp_path)
    for report in reports:
        view = invoke('review', 'show', '--report', str(Path('moviestar/reviews') / f"{report['id']}.json"))
        assert not view['currency']['current']
        assert view['dimensions']['visual']['status'] == 'stale'


def test_legacy_two_up_canvas_override_preserves_identities_and_saved_roles():
    from copy import deepcopy
    from moviestar.cli import _render_canvas_spec
    from moviestar.spec import layout_regions
    spec = {'composition_canvas': {'width': 320, 'height': 180, 'preset': None, 'aspect_ratio': '16:9'},
            'composition': [{'id': 'scene_a', 'name': 'interview',
                             'layout': {'preset': 'two-up', 'orientation': 'horizontal'},
                             'slots': [{'id': 'slot_a', 'slot': 'left'}, {'id': 'slot_b', 'slot': 'right'}]}],
            'motion': {'scenes': [{'scene_id': 'scene_a', 'scene': 'interview',
                                  'slots': [{'slot_id': 'slot_a', 'slot': 'left'}]}]}}
    original = deepcopy(spec)
    result = _render_canvas_spec(spec, '180x320', None, 'export')
    scene = result['composition'][0]
    assert scene['layout']['orientation'] == 'vertical'
    assert [slot['slot'] for slot in scene['slots']] == ['top', 'bottom']
    assert [slot['id'] for slot in scene['slots']] == ['slot_a', 'slot_b']
    assert result['motion']['scenes'][0]['slots'][0]['slot'] == 'top'
    assert set(layout_regions(scene['layout'], result['composition_canvas'], result_time_s=0)) == {'top', 'bottom'}
    assert spec == original
