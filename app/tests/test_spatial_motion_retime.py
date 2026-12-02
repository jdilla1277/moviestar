"""Explicit scene-local retiming preserves shared designs and non-visual clocks."""
from copy import deepcopy

import pytest

from moviestar.spatial_model import SpatialModelError, edit_spatial_model, expand_spatial_scene, spatial_state_id
from moviestar.spatial_layout import prepare_layout_frame
from tests.test_spatial_model import _project
from tests.test_spatial_composed_editing import composed_interview


def _track(a=0, b=40):
    return [{'at': 0, 'value': a, 'easing': 'ease-in-out'}, {'at': 2, 'value': a}, {'at': 8, 'value': b}]


def _spec():
    spec = _project()
    spec['composition'][0]['slots'][0]['source_to'] = '0:00:04.000'
    left, right, _ = spec['spatial']['definitions']['pair']['children']
    left['motion'] = {'translate_x': _track('0%', '-25%')}
    left['media_motion'] = {'scale': _track(1, 1.5)}
    right['motion'] = {'opacity': _track(1, .2)}
    scene = spec['spatial']['scenes']['scene_a']
    instance = scene['layout']['children'][0]
    instance['motion'] = {'translate_y': _track()}
    instance['customizations'] = [{'op': 'property_set', 'path': ['left_video'],
        'property': 'motion.translate_x', 'value': _track(0, 50)}]
    copy = deepcopy(instance); copy['instance_id'] = 'second'
    scene['layout']['children'].append(copy)
    return spec


def _request(**extra):
    return {'op': 'scene.retime_motion', 'target': {'scene_id': 'scene_a'}, 'from_duration_s': 8, **extra}


def _tracks(spec, scene='scene_a'):
    result = {}
    def walk(nodes):
        for node in nodes:
            for kind in ('motion', 'media_motion'):
                for property, keys in node.get(kind, {}).items():
                    result[(tuple(node['occurrence_path']), kind+'.'+property)] = keys
            walk(node.get('children', []))
    walk(expand_spatial_scene(spec, scene)['children'])
    return result


def test_retime_all_effective_tracks_once_without_mutating_shared_design_or_other_clocks():
    spec = _spec(); before = deepcopy(spec)
    tracks = _tracks(spec)
    changed, report = edit_spatial_model(spec, _request())
    assert spec == before
    assert changed['spatial']['definitions'] == before['spatial']['definitions']
    assert changed['spatial']['scenes']['scene_b'] == before['spatial']['scenes']['scene_b']
    assert {k:v for k,v in changed.items() if k!='spatial'} == {k:v for k,v in before.items() if k!='spatial'}
    after = _tracks(changed)
    assert after.keys() == tracks.keys()
    for key, keys in tracks.items():
        assert after[key] == [{**frame, 'at': frame['at'] / 2} for frame in keys]
    assert report['affected'] == ['scene_a'] and report['affected_layouts'] == []
    timing = report['retiming']
    assert timing['from_duration_s'] == 8 and timing['to_duration_s'] == 4
    assert timing['time_scale'] == .5
    assert len(timing['tracks']) == len(tracks) == 8
    assert all(track['from_times_s'] == [0, 2, 8] and track['to_times_s'] == [0, 1, 4] for track in timing['tracks'])
    assert report['writes_spec'] is False
    assert report['state_id_before'] == spatial_state_id(before)
    assert report['state_id_after'] == spatial_state_id(changed)


def test_nested_shared_instance_retiming_is_owned_by_scene_not_definition():
    spec = _spec()
    nested = spec['spatial']['scenes']['scene_a']['layout']['children'][0]
    spec['spatial']['definitions']['outer'] = {'name': 'Outer', 'children': [deepcopy(nested)]}
    for scene in ('scene_a', 'scene_b'):
        spec['spatial']['scenes'][scene]['layout']['children'] = [{'instance_id': 'outer', 'definition_id': 'outer'}]
    before = deepcopy(spec); tracks = _tracks(spec)
    changed, _ = edit_spatial_model(spec, _request())
    assert changed['spatial']['definitions'] == before['spatial']['definitions']
    assert _tracks(changed, 'scene_b') == _tracks(before, 'scene_b')
    for key, keys in tracks.items():
        assert _tracks(changed)[key] == [{**frame, 'at': frame['at']/2} for frame in keys]


@pytest.mark.parametrize('original,target', [(8,4), (2,4)])
def test_retiming_preserves_eased_poses_at_normalized_scene_times(original, target):
    spec = _spec(); changed, report = edit_spatial_model(spec, _request(from_duration_s=original))
    factor = target / original
    for at in (0, .25, 1, 2, 3.9):
        before = expand_spatial_scene(spec, 'scene_a'); before['scene_time_s'] = at / factor
        after = expand_spatial_scene(changed, 'scene_a'); after['scene_time_s'] = at
        a = prepare_layout_frame(before, {'width': 640, 'height': 360})
        b = prepare_layout_frame(after, {'width': 640, 'height': 360})
        def samples(nodes):
            for node in nodes:
                for kind in ('motion', 'media_motion'):
                    if kind in node:
                        yield node['path'], kind, {k:v for k,v in node[kind].items() if k!='scene_time_s'}
                yield from samples(node['children'])
        assert list(samples(a['nodes'])) == list(samples(b['nodes']))
    assert report['retiming']['time_scale'] == factor


@pytest.mark.parametrize('value', [None, True, 0, -1, '8', float('nan'), float('inf'), pytest.param(10**400, id='overflowing-int')])
def test_retime_rejects_invalid_original_duration(value):
    with pytest.raises(SpatialModelError, match='from_duration_s'):
        edit_spatial_model(_spec(), _request(from_duration_s=value))


@pytest.mark.parametrize('patch', [{'target': {'scene_id': 'gone'}}, {'target': {}},
    {'target': {'scene_id': 'scene_a', 'extra': 1}}, {'to_duration_s': 3}, {'expected_state_id': 'stale'}])
def test_retime_rejects_unknown_targets_extra_fields_and_stale_state(patch):
    spec = _spec(); before = deepcopy(spec)
    with pytest.raises(SpatialModelError):
        edit_spatial_model(spec, _request(**patch))
    assert spec == before


@pytest.mark.parametrize('entry,duration', [
    ({'id': 'slow', 'mode': 'speed', 'range': {'from': '0:00:00.000',
      'to': '0:00:04.000', 'space': 'source-local'}, 'speed': .5}, 8),
    ({'id': 'pause', 'mode': 'hold', 'at': '0:00:02.000',
      'space': 'source-local', 'duration': '0:00:02.000'}, 6),
])
def test_retime_uses_current_paced_result_duration_not_raw_source_range(entry, duration):
    spec = _spec()
    spec['motion'] = {'version': 1, 'scenes': [{'scene': 'scene_a', 'scene_id': 'scene_a',
        'slots': [{'slot': 'main', 'camera': [], 'pacing': [entry]}]}]}
    changed, report = edit_spatial_model(spec, _request(from_duration_s=4))
    assert report['retiming']['to_duration_s'] == duration and report['retiming']['time_scale'] == duration/4
    assert changed['motion'] == spec['motion']
    assert next(iter(_tracks(changed).values()))[-1]['at'] == 8*duration/4


def test_noop_retime_adds_no_overrides_or_project_state_change():
    spec = _spec()
    changed, report = edit_spatial_model(spec, _request(from_duration_s=4))
    assert changed == spec and report['affected'] == [] and report['retiming']['tracks'] == []
    assert report['state_id_after'] == report['state_id_before']


def test_retime_rejects_nonfinite_factor_and_collapsed_key_times_atomically():
    spec = _spec(); before = deepcopy(spec)
    with pytest.raises(SpatialModelError):
        edit_spatial_model(spec, _request(from_duration_s=1e-308))
    assert spec == before
    spec['spatial']['scenes']['scene_a']['layout']['children'][0]['motion']['translate_y'][1]['at'] = 1e-320
    before = deepcopy(spec)
    with pytest.raises(SpatialModelError):
        edit_spatial_model(spec, _request(from_duration_s=1e308))
    assert spec == before


def test_saved_layouts_and_locally_added_motion_keep_their_original_owners():
    from moviestar.spatial_saved_layouts import save_layout
    spec, _ = save_layout(_spec(), 'original', 'scene_b')
    instance = spec['spatial']['scenes']['scene_a']['layout']['children'][0]
    instance['customizations'].append({'op': 'child_add', 'path': [], 'after_id': 'name', 'node': {
        'id': 'local-badge', 'type': 'shape', 'style': {'background_color': '#00ff00'},
        'motion': {'opacity': _track(0, 1)}}})
    before = deepcopy(spec)
    changed, report = edit_spatial_model(spec, _request())
    assert changed['spatial']['layouts'] == before['spatial']['layouts']
    assert report['affected_layouts'] == []
    assert _tracks(changed)[(('scene_a', 'listeners', 'local-badge'), 'motion.opacity')][-1]['at'] == 4
    assert changed['spatial']['definitions'] == before['spatial']['definitions']


def test_no_animated_or_zero_time_constant_tracks_create_no_pinned_overrides():
    spec = _project(); spec['composition'][0]['slots'][0]['source_to'] = '0:00:04.000'
    node = spec['spatial']['scenes']['scene_a']['layout']['children'][0]
    node['motion'] = {'opacity': [{'at': 0, 'value': .5}]}
    changed, report = edit_spatial_model(spec, _request())
    assert changed == spec and report['retiming']['tracks'] == [] and report['affected'] == []


def test_blocking_local_customization_conflict_rejects_retime_without_losing_intent():
    spec = _spec()
    spec['spatial']['scenes']['scene_a']['layout']['children'][0]['customizations'].append({
        'op': 'property_set', 'path': ['deleted-child'], 'property': 'motion.scale', 'value': _track(1, 2)})
    before = deepcopy(spec)
    with pytest.raises(SpatialModelError, match='conflict'):
        edit_spatial_model(spec, _request())
    assert spec == before


def test_retime_request_requires_original_duration_and_a_placed_spatial_scene():
    request = _request(); request.pop('from_duration_s')
    with pytest.raises(SpatialModelError, match='from_duration_s'):
        edit_spatial_model(_spec(), request)
    spec = _spec(); spec['composition'] = spec['composition'][1:]
    with pytest.raises(SpatialModelError, match='placed scene|unknown timeline scene'):
        edit_spatial_model(spec, _request())


def test_cli_retime_dry_run_invalid_request_stale_retry_and_one_step_undo(tmp_path, monkeypatch):
    import json
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.spec import ensure_scene_motion_identities, save_spec, load_spec
    from moviestar.project import save_project
    from tests.test_spatial_model import _source_project
    spec, _ = ensure_scene_motion_identities(_spec()); save_spec(spec, cwd=tmp_path)
    save_project(_source_project(spec), cwd=tmp_path); monkeypatch.chdir(tmp_path)
    before = load_spec(tmp_path); raw = (tmp_path/'moviestar/spec.json').read_bytes()
    request = _request(expected_state_id=spatial_state_id(before))
    path = tmp_path/'retime.json'; path.write_text(json.dumps(request)); runner = CliRunner()
    dry = runner.invoke(cli, ['composition', 'model', 'edit', str(path), '--dry-run'])
    assert dry.exit_code == 0, dry.output
    planned = json.loads(dry.stdout)
    assert planned['retiming']['time_scale'] == .5 and planned['writes_spec'] is False
    assert (tmp_path/'moviestar/spec.json').read_bytes() == raw
    saved = runner.invoke(cli, ['composition', 'model', 'edit', str(path)])
    assert saved.exit_code == 0, saved.output
    actual = json.loads(saved.stdout)
    assert actual['retiming'] == planned['retiming'] and actual['affected_occurrences'] == planned['affected_occurrences']
    assert actual['state_id_after'] == planned['state_id_after']
    assert len(load_spec(tmp_path)['revisions']) == len(before['revisions']) + 1
    once = (tmp_path/'moviestar/spec.json').read_bytes()
    replay = runner.invoke(cli, ['composition', 'model', 'edit', str(path)])
    assert replay.exit_code != 0 and 'project changed' in replay.output
    assert (tmp_path/'moviestar/spec.json').read_bytes() == once
    invalid = {**request, 'expected_state_id': spatial_state_id(load_spec(tmp_path)), 'from_duration_s': 0}
    path.write_text(json.dumps(invalid))
    for options in [[], ['--dry-run']]:
        result = runner.invoke(cli, ['composition', 'model', 'edit', str(path), *options])
        assert result.exit_code != 0 and 'from_duration_s' in result.output
        assert (tmp_path/'moviestar/spec.json').read_bytes() == once
    undone = runner.invoke(cli, ['undo'])
    assert undone.exit_code == 0, undone.output
    assert load_spec(tmp_path) == before


def test_composed_interview_keeps_dialogue_music_captions_and_source_frames_after_retime(composed_interview, tmp_path):
    import json
    import shutil
    from moviestar.project import load_project
    from moviestar.resolved import resolve_project
    from moviestar.spatial_model import compile_spatial_frame
    from moviestar.spec import load_spec
    from tests.test_spatial_composed_editing import _command
    root = tmp_path/'interview'; shutil.copytree(composed_interview, root)
    document = json.loads((root/'scenes-640x360.json').read_text())
    document['scenes'][0]['slots'][0]['to'] = '3'
    (root/'shorten.json').write_text(json.dumps(document))
    _command(root, 'scenes', 'set', 'shorten.json')
    before = load_spec(root); project = load_project(root)
    request = {'op': 'scene.retime_motion', 'target': {'scene_id': 'intro'},
               'from_duration_s': 3, 'expected_state_id': spatial_state_id(before)}
    (root/'retime.json').write_text(json.dumps(request))
    report = _command(root, 'composition', 'model', 'edit', 'retime.json')
    assert report['retiming']['to_duration_s'] == 2
    after = load_spec(root)
    assert after['audio_mix'] == before['audio_mix'] and len(after['audio_mix']['tracks']) == 2
    assert after['overlays'] == before['overlays'] and len(after['overlays']) == 4
    assert after['sources'] == before['sources'] and after['composition'] == before['composition']
    def clocks(spec, at):
        frame = compile_spatial_frame(spec, resolve_project(project, spec), at)
        def walk(nodes):
            for node in nodes:
                if node.get('media'):yield node['occurrence_path'], node['media']
                if node.get('caption'):yield node['occurrence_path'], node['caption']
                yield from walk(node.get('children', []))
        return list(walk(frame['children']))
    for at in (.5, 1.5, 2.5, 4.5):
        assert clocks(before, at) == clocks(after, at)
    assert after['spatial']['scenes']['reply'] == before['spatial']['scenes']['reply']
    _command(root, 'undo')
    assert load_spec(root) == before


def test_retime_reports_and_saved_state_are_independent_of_track_dictionary_order():
    first = _spec()
    node = first['spatial']['scenes']['scene_a']['layout']['children'][0]
    node['motion']['opacity'] = _track(.2, 1)
    node['motion']['scale'] = _track(1, 1.5)
    first['spatial']['definitions']['pair']['children'][0]['media_motion']['opacity'] = _track(.2, 1)
    second = deepcopy(first)
    leaf = second['spatial']['definitions']['pair']['children'][0]
    leaf['media_motion'] = dict(reversed(list(leaf['media_motion'].items())))
    other = second['spatial']['scenes']['scene_a']['layout']['children'][0]
    other['motion'] = dict(reversed(list(other['motion'].items())))
    assert spatial_state_id(first) == spatial_state_id(second)
    changed_a, report_a = edit_spatial_model(first, _request())
    changed_b, report_b = edit_spatial_model(second, _request())
    assert report_a == report_b
    assert spatial_state_id(changed_a) == spatial_state_id(changed_b)


def test_model_edit_help_explains_the_explicit_retime_operation():
    from click.testing import CliRunner
    from moviestar.cli import cli
    result = CliRunner().invoke(cli, ['composition', 'model', 'edit', '--help'])
    assert result.exit_code == 0
    for phrase in ('scene.retime_motion', 'from_duration_s', 'current result', 'expected_state_id'):
        assert phrase in result.output


def test_noop_cli_fit_preserves_spec_and_revision_journal(tmp_path, monkeypatch):
    import json
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.spec import load_spec, save_spec
    spec = _spec(); save_spec(spec, cwd=tmp_path); before = load_spec(tmp_path)
    monkeypatch.chdir(tmp_path)
    request = _request(from_duration_s=4, expected_state_id=spatial_state_id(before))
    (tmp_path/'retime.json').write_text(json.dumps(request))
    result = CliRunner().invoke(cli, ['composition', 'model', 'edit', 'retime.json'])
    assert result.exit_code == 0, result.output
    assert load_spec(tmp_path) == before
    assert json.loads(result.stdout)['retiming']['tracks'] == []
