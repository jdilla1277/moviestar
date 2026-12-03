"""Local rendering is opt-in; missing libraries give actionable CLI errors."""
import builtins
import json
from pathlib import Path
import pytest
from click.testing import CliRunner
from moviestar.cli import cli
from tests.test_spatial_video import video_project
from tests.test_spatial_render import project


@pytest.mark.parametrize('missing', ['av', 'numpy'])
@pytest.mark.parametrize('args', [
    ['export', '--dry-run', '--out', 'movie.mp4'],
    ['composition', 'model', 'preview', '--at', '0:00:00.100', '--out', 'frame.png'],
])
def test_missing_spatial_dependencies_fail_before_rendering(video_project, monkeypatch, missing, args):
    before = Path('moviestar/spec.json').read_bytes()
    original = builtins.__import__
    def blocked(name, *args, **kwargs):
        if name == missing or name.startswith(missing + '.'):
            raise ModuleNotFoundError(f'No module named {missing}', name=missing)
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', blocked)
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    data = json.loads(result.stdout)
    assert "moviestar[spatial]" in data['error']
    assert Path('moviestar/spec.json').read_bytes() == before
    assert not Path('frame.png').exists()
    assert not Path('movie.mp4').exists()
