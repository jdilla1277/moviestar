"""Performance fixtures must enter through current full-spec validation."""
import json
from pathlib import Path
import sys
import pytest
from click.testing import CliRunner
from moviestar.cli import cli
from moviestar.spec import load_spec


@pytest.mark.parametrize('mode', ['pip', 'still'])
def test_word_timed_fixture_survives_current_full_spec_admission(tmp_path, monkeypatch, mode):
    helper = Path(__file__).parents[2] / 'experiments/live_browser_preview'
    monkeypatch.syspath_prepend(str(helper))
    from spatial_caption_benchmark import prepare
    root = tmp_path / 'project'
    prepare(root, (360, 640), mode)
    spec = load_spec(root)
    assert len(spec['overlays']) == 5
    assert all([t['text'] for t in cue['tokens']] == ['First', 'second'] for cue in spec['overlays'])
    edit = root / 'roundtrip.json'
    edit.write_text(json.dumps(spec))
    monkeypatch.chdir(root)
    before = (root / 'moviestar/spec.json').read_bytes()
    result = CliRunner().invoke(cli, ['spec', '--edit', str(edit), '--dry-run'])
    assert result.exit_code == 0, result.output
    assert (root / 'moviestar/spec.json').read_bytes() == before
