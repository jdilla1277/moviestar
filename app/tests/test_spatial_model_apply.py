"""Author-time apply checks must not require a resolved or rendered scene."""
from copy import deepcopy
import json

import pytest
from click.testing import CliRunner

from moviestar.cli import cli
from moviestar.project import save_project
from moviestar.spec import load_spec, save_spec
from tests.test_spatial_model import _project, _source_project


@pytest.mark.parametrize('dry_run', [False, True])
@pytest.mark.parametrize('location', ['node', 'definition', 'inactive_rule', 'override', 'added_child', 'huge_value', 'duplicate_alias', 'root'])
def test_apply_rejects_bad_css_atomically(tmp_path, monkeypatch, location, dry_run):
    spec = _project()
    save_spec(spec, cwd=tmp_path)
    model = deepcopy(spec['spatial'])
    owner = model['scenes']['scene_a']['layout']['children'][0]
    if location == 'node':
        owner['layout']['format_rules'] = []
        expected = 'layout.format_rules'
    elif location == 'definition':
        model['definitions']['unused'] = {'name': 'Draft', 'children': [
            {'id': 'title', 'type': 'text', 'style': {'unknown_color': 'red'}}]}
        expected = 'spatial.definitions.unused.children[0].style.unknown_color'
    elif location == 'inactive_rule':
        owner['format_rules'] = [{'id': 'portrait', 'when': {'orientation': 'portrait'},
                                 'layout': {'unsupported': 20}}]
        expected = 'format_rules[0].layout.unsupported'
    elif location == 'override':
        owner['customizations'] = [{'op': 'property_set', 'path': ['left_video'],
                                    'property': 'style.bad_property', 'value': 'red'}]
        expected = 'customizations[0].style.bad_property'
    elif location == 'added_child':
        owner['customizations'] = [{'op': 'child_add', 'path': [], 'node':
            {'id': 'extra', 'type': 'text', 'layout': {'width': 'url(example.com)'}}}]
        expected = 'customizations[0].node.layout.width'
    elif location == 'huge_value':
        owner['style'] = {'font_size': 10 ** 1000}
        expected = 'style.font_size'
    elif location == 'duplicate_alias':
        owner['layout'] = {'columns': '1fr', 'grid-template-columns': '2fr'}
        expected = 'layout.grid-template-columns'
    else:
        model['scenes']['scene_a']['layout']['width'] = 100
        expected = 'spatial.scenes.scene_a.layout.width'
    document = tmp_path / 'bad.json'
    document.write_text(json.dumps(model))
    prior = tmp_path / 'moviestar/spec.json'
    before = prior.read_bytes()
    output = tmp_path / 'prior.mp4'; output.write_bytes(b'previous output')
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ['composition', 'model', 'apply', str(document),
                                     *(['--dry-run'] if dry_run else [])])
    assert result.exit_code == 1, result.output
    error = json.loads(result.stdout)
    assert error['command'] == 'composition model apply'
    assert expected in error['error']
    if location == 'node':
        assert 'alongside layout and style' in error['error']
    assert prior.read_bytes() == before
    assert output.read_bytes() == b'previous output'
    assert not prior.with_suffix('.tmp').exists()


def test_apply_dry_run_matches_save_and_undo_with_draft_bindings(tmp_path, monkeypatch):
    spec = _project(); save_spec(spec, cwd=tmp_path)
    save_project(_source_project(spec), cwd=tmp_path)
    model = deepcopy(spec['spatial'])
    node = model['scenes']['scene_a']['layout']['children'][0]
    del node['bindings']['left']
    node['format_rules'] = [{'id': 'portrait', 'when': {'orientation': 'portrait'},
                             'layout': {'width': '100%'}, 'style': {'opacity': .5}}]
    document = tmp_path / 'draft.json'; document.write_text(json.dumps(model))
    prior = tmp_path / 'moviestar/spec.json'; before = prior.read_bytes()
    monkeypatch.chdir(tmp_path)
    # Static authoring must remain usable without Chrome or renderer libraries.
    import moviestar.spatial_layout as layout
    monkeypatch.setattr(layout, '_run_browser', lambda *a, **kw: pytest.fail('apply launched Chrome'))
    runner = CliRunner()
    preview = runner.invoke(cli, ['composition', 'model', 'apply', str(document), '--dry-run'])
    assert preview.exit_code == 0, preview.output
    plan = json.loads(preview.stdout)
    assert plan['status'] == 'preview' and plan['writes_spec'] is False
    assert prior.read_bytes() == before
    saved = runner.invoke(cli, ['composition', 'model', 'apply', str(document)])
    assert saved.exit_code == 0, saved.output
    actual = json.loads(saved.stdout)
    assert {k:v for k,v in plan.items() if k not in {'status', 'writes_spec'}} == {
        k:v for k,v in actual.items() if k not in {'status', 'writes_spec'}}
    assert actual['status'] == 'saved' and actual['writes_spec'] is True
    assert len(load_spec()['revisions']) == len(spec['revisions']) + 1
    inspected = runner.invoke(cli, ['composition', 'model', 'inspect', 'scene_a'])
    assert inspected.exit_code == 0, inspected.output
    assert json.loads(inspected.stdout)['scene']['diagnostics']
    undo = runner.invoke(cli, ['undo'])
    assert undo.exit_code == 0, undo.output
    assert load_spec()['spatial'] == spec['spatial']
    assert len(load_spec()['revisions']) == len(spec['revisions'])


def test_apply_can_repair_a_previously_saved_bad_css_document(tmp_path, monkeypatch):
    spec = _project(); save_spec(spec, cwd=tmp_path)
    document = tmp_path / 'repair.json'
    document.write_text(json.dumps(spec['spatial']))
    broken = deepcopy(spec)
    broken['spatial']['scenes']['scene_a']['layout']['children'][0]['layout']['format_rules'] = []
    stored = tmp_path / 'moviestar/spec.json'
    stored.write_text(json.dumps(broken))
    before = stored.read_bytes()
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    planned = runner.invoke(cli, ['composition', 'model', 'apply', str(document), '--dry-run'])
    assert planned.exit_code == 0, planned.output
    assert stored.read_bytes() == before
    saved = runner.invoke(cli, ['composition', 'model', 'apply', str(document)])
    assert saved.exit_code == 0, saved.output
    assert load_spec()['spatial'] == spec['spatial']


@pytest.mark.parametrize('dry_run', [False, True])
@pytest.mark.parametrize('kind', ['element_customizations', 'instance_children'])
def test_apply_rejects_misplaced_node_fields_as_json(tmp_path, monkeypatch, dry_run, kind):
    spec = _project(); save_spec(spec, cwd=tmp_path)
    model = deepcopy(spec['spatial'])
    if kind == 'element_customizations':
        model['definitions']['pair']['children'][0]['customizations'] = [{}]
        expected = 'spatial.definitions.pair.children[0].customizations'
    else:
        model['scenes']['scene_a']['layout']['children'][0]['children'] = ['draft']
        expected = 'spatial.scenes.scene_a.layout.children[0].children'
    document = tmp_path / 'misplaced.json'; document.write_text(json.dumps(model))
    stored = tmp_path / 'moviestar/spec.json'; before = stored.read_bytes()
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ['composition', 'model', 'apply', str(document),
                                     *(['--dry-run'] if dry_run else [])])
    assert result.exit_code == 1
    error = json.loads(result.stdout)
    assert error['command'] == 'composition model apply'
    assert expected in error['error']
    assert stored.read_bytes() == before
    assert not stored.with_suffix('.tmp').exists()
