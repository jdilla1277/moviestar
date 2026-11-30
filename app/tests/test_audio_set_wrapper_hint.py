"""Wrong-wrapper guidance must preserve the editable audio round trip (#259)."""
import copy
import json

import pytest
from click.testing import CliRunner

from moviestar.cli import cli


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.stdout
    return json.loads(result.stdout)


@pytest.fixture
def mix(loaded_project, test_video, audio_only_file, tmp_path):
    loaded_project(test_video, frames=False)
    invoke('audio', 'source', '--gain-db', '-6', '--fade-in', '0.1', '--fade-out', '0.2')
    invoke('audio', 'add', audio_only_file, '--as', 'music', '--kind', 'music',
           '--gain-db', '-18', '--loop', '--fade-in', '0.25', '--fade-out', '0.3')
    path = tmp_path / 'audio.json'
    invoke('audio', 'dump', '--out', str(path))
    return tmp_path, path, json.loads(path.read_text())


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes()
            for p in (root / 'moviestar').rglob('*.json')}


@pytest.mark.parametrize('wrapper', ['bare_mix', 'spec', 'renamed_mix', 'missing_version'])
def test_wrong_wrappers_explain_dump_document_without_changing_validation_or_state(mix, wrapper):
    root, path, dumped = mix
    spec = json.loads((root / 'moviestar/spec.json').read_text())
    wrong = {'bare_mix': dumped['audio_mix'], 'spec': spec,
             'renamed_mix': {'version': 1, 'audio': dumped['audio_mix']},
             'missing_version': {'audio_mix': dumped['audio_mix']}}[wrapper]
    path.write_text(json.dumps(wrong))
    document_before = path.read_bytes()
    before = snapshot(root)
    errors = []
    for flags in (['--dry-run'], []):
        result = CliRunner().invoke(cli, ['audio', 'set', str(path), *flags])
        assert result.exit_code == 1, result.stdout
        data = json.loads(result.stdout)
        assert data['command'] == 'audio set'
        assert data['audio_file'] == str(path.resolve())
        assert data['errors']  # retain the path-addressed validation errors
        error_paths = {error['path'] for error in data['errors']}
        expected_path = 'audio_mix' if wrapper in ('bare_mix', 'renamed_mix') else 'version'
        assert expected_path in error_paths
        hint = data['hint']
        for term in ('version', '1', 'audio_mix', 'source_audio', 'tracks', 'spec.json'):
            assert term in hint
        assert 'inner' in hint
        assert 'moviestar audio dump --out audio.json' in hint
        assert 'moviestar audio set audio.json --dry-run' in hint
        errors.append(data['errors'])
        assert snapshot(root) == before
        assert path.read_bytes() == document_before
    assert errors[0] == errors[1]


def test_fade_only_dump_edit_dry_run_apply_preserves_every_other_authored_field(mix):
    root, path, dumped = mix
    edited = copy.deepcopy(dumped)
    edited['audio_mix']['tracks'][0]['fade_in'] = 0.5
    path.write_text(json.dumps(edited))
    document_before = path.read_bytes()
    before = snapshot(root)
    dry = invoke('audio', 'set', str(path), '--dry-run')
    assert dry['status'] == 'would_set_audio_mix'
    assert dry['writes_spec'] is False
    assert snapshot(root) == before
    applied = invoke('audio', 'set', str(path))
    assert applied['status'] == 'audio_mix_set'
    assert path.read_bytes() == document_before
    result = root / 'after.json'
    invoke('audio', 'dump', '--out', str(result))
    assert json.loads(result.read_text()) == edited
