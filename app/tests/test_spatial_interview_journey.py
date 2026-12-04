"""Exercise the documented interview edits through the CLI, not spec mutations."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from moviestar.local_preview import read_snapshot
from moviestar.native_preview import compile_snapshot
from moviestar.spatial_model import expand_spatial_scene, spatial_state_id
from moviestar.spec import load_spec


def _videos(nodes):
    for node in nodes:
        if node.get('type') == 'video':
            yield node
        yield from _videos(node.get('children', []))


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='FFmpeg required')
def test_interview_cli_reuses_components_preserves_local_edits_and_undo(tmp_path, monkeypatch):
    repo = Path(__file__).parents[2]
    monkeypatch.syspath_prepend(str(repo / 'experiments/live_browser_preview'))
    from interview import prepare_interview
    root = tmp_path / 'interview'
    prepare_interview(root)
    original = load_spec(root); original_id = spatial_state_id(original)
    initial_depth = len(original['revisions'])
    def command(*args):
        result = subprocess.run([sys.executable, '-m', 'moviestar.cli', *args], cwd=root,
            capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)
    def colors():
        spec = load_spec(root)
        return [node['style']['border_color'] for scene in ('intro', 'reply')
            for node in _videos(expand_spatial_scene(spec, scene)['children'])]
    assert colors() == ['#ffb81c'] * 6
    assert all(original['spatial']['scenes'][scene]['layout']['children'][2]['definition_id'] == 'listener_pair'
               for scene in ('intro', 'reply'))
    for start in (0, 3):
        packet, _ = compile_snapshot(read_snapshot(root, start, start + 3))
        assert len(packet['media']) == 3
    before = (root / 'moviestar/spec.json').read_bytes()
    command('composition', 'model', 'edit', 'edit-local.json', '--dry-run')
    assert (root / 'moviestar/spec.json').read_bytes() == before
    command('composition', 'model', 'edit', 'edit-local.json')
    assert colors() == ['#ffb81c', '#00d4ff', '#ffb81c', '#ffb81c', '#ffb81c', '#ffb81c']
    command('composition', 'model', 'edit', 'edit-shared.json')
    assert colors() == ['#c084fc', '#00d4ff', '#c084fc', '#c084fc', '#c084fc', '#c084fc']
    command('composition', 'model', 'edit', 'edit-reset.json')
    assert colors() == ['#c084fc'] * 6
    assert len(load_spec(root)['revisions']) == initial_depth + 3
    command('undo')
    assert colors()[1] == '#00d4ff'
    command('undo')
    assert colors() == ['#ffb81c', '#00d4ff', '#ffb81c', '#ffb81c', '#ffb81c', '#ffb81c']
    command('undo')
    assert spatial_state_id(load_spec(root)) == original_id
    command('scenes', 'set', 'scenes-640x360.json')
    landscape = load_spec(root)
    assert landscape['composition_canvas']['width'] == 640
    assert landscape['composition_canvas']['height'] == 360
    assert landscape['spatial'] == original['spatial'], 'Canvas changes preserve the same shared arrangement'
    command('undo')
    assert spatial_state_id(load_spec(root)) == original_id
    assert len(load_spec(root)['revisions']) == initial_depth


def test_documented_model_preview_times_resolve(tmp_path, monkeypatch):
    """Walkthrough frame examples must use the model CLI's saved-timecode form."""
    import re
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.project import save_project
    from moviestar.spec import save_spec
    from tests.test_spatial_model import _project, _source_project

    spec = _project()
    save_spec(spec, cwd=tmp_path)
    save_project(_source_project(spec), cwd=tmp_path)
    repo = Path(__file__).parents[2]
    examples = re.findall(r'composition model preview --at (\S+)',
                          (repo / 'docs/spatial-interview.md').read_text())
    assert examples
    monkeypatch.chdir(tmp_path)
    for at in examples:
        result = CliRunner().invoke(cli, ['composition', 'model', 'frame', '--at', at])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)['frame']['scene_time_s'] == .5


def test_preview_help_describes_spatial_highlights_and_native_bounds():
    from click.testing import CliRunner
    from moviestar.cli import cli

    result = CliRunner().invoke(cli, ['preview', '--help'])
    assert result.exit_code == 0
    help_text = ' '.join(result.stdout.split())
    assert 'Spatial caption elements support spoken-word highlighting' in help_text
    assert 'word timing' in help_text
    assert 'support plain text' not in help_text
    assert 'three same-rate MP4 videos' in help_text
    assert 'six video players' in help_text
    assert 'retry with --mode rendered' in help_text


@pytest.mark.parametrize('command', ['frame', 'layout', 'preview'])
def test_model_time_errors_are_json_and_explain_required_format(command):
    from click.testing import CliRunner
    from moviestar.cli import cli

    args = ['composition', 'model', command, '--at', '0.5']
    if command == 'preview':
        args += ['--out', 'unused.png']
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1
    assert 'H:MM:SS.mmm' in json.loads(result.stdout)['error']


def test_interview_documented_stills_and_watch_output_streams(tmp_path, monkeypatch):
    from moviestar.spatial_layout import browser_available
    if not shutil.which('ffmpeg') or not browser_available():
        pytest.skip('FFmpeg, Chrome and Node required')
    repo = Path(__file__).parents[2]
    monkeypatch.syspath_prepend(str(repo / 'experiments/live_browser_preview'))
    from interview import prepare_interview

    root = tmp_path / 'interview'
    prepare_interview(root)
    def command(*args):
        result = subprocess.run([sys.executable, '-m', 'moviestar.cli', *args], cwd=root,
                                capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout), result.stderr

    before = (root / 'moviestar/spec.json').read_bytes()
    command('composition', 'model', 'apply', 'interview.json', '--dry-run')
    assert (root / 'moviestar/spec.json').read_bytes() == before
    command('scenes', 'set', 'scenes-640x360.json')
    command('composition', 'model', 'preview', '--at', '0:00:00.500', '--out', 'landscape.png')
    assert (root / 'landscape.png').read_bytes().startswith(b'\x89PNG')
    command('undo')
    changed = json.loads((root / 'scenes-640x360.json').read_text())
    changed['scenes'][0]['slots'][0]['to'] = '0:00:03.000'
    (root / 'changed-scenes.json').write_text(json.dumps(changed))
    command('scenes', 'set', 'changed-scenes.json', '--dry-run')
    command('scenes', 'set', 'changed-scenes.json')
    command('composition', 'model', 'preview', '--at', '0:00:00.500', '--out', 'changed.png')
    assert (root / 'changed.png').read_bytes().startswith(b'\x89PNG')
    command('undo')
    plan, _ = command('watch', '--from', '0', '--to', '1', '--out', 'review.mp4', '--dry-run')
    assert plan['status'] == 'would_extract'
    assert not (root / 'review.mp4').exists()
    result, progress = command('watch', '--from', '0', '--to', '1', '--out', 'review.mp4')
    assert result['status'] == 'extracted'
    assert (root / 'review.mp4').stat().st_size > 0
    assert 'Rendering spatial composition' in progress


@pytest.mark.parametrize('path', [
    ['composition', 'model'], ['composition', 'model', 'apply'],
    ['composition', 'model', 'edit'], ['composition', 'model', 'frame'],
    ['composition', 'model', 'layout'], ['composition', 'model', 'preview'],
    ['preview'], ['watch'], ['export'],
])
def test_walkthrough_nested_help(path):
    from click.testing import CliRunner
    from moviestar.cli import cli

    result = CliRunner().invoke(cli, [*path, '--help'])
    assert result.exit_code == 0, result.output
    assert 'Usage:' in result.stdout
    if path[-1] in ('frame', 'layout') or path == ['composition', 'model', 'preview']:
        assert 'H:MM:SS.mmm' in result.stdout
