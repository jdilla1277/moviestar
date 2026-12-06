"""Authoring capability admission follows placement, without rendering media."""
import json

import pytest
from click.testing import CliRunner

import moviestar.cli as cli_mod
from moviestar.cli import cli
from moviestar.ffmpeg import missing_capability_error
from moviestar.project import save_project
from moviestar.spec import load_spec, save_spec
from tests.conftest import inject_synthetic_transcript, make_segment, make_word
from tests.test_spatial_captions import caption_project


@pytest.fixture
def author_project(caption_project, tmp_path, monkeypatch):
    spec, project = caption_project
    spec['overlays'] = []
    project['sources'][0]['has_audio'] = True
    for scene in spec['composition']:
        scene['audio_from'] = 'camera'
    spec['composition'][1]['slots'][0].update(source_from='0:00:02.000', source_to='0:00:04.000')
    save_spec(spec, cwd=tmp_path)
    save_project(project, cwd=tmp_path)
    inject_synthetic_transcript(tmp_path,
        [make_word('Hello', .2, .8), make_word('World', 2.2, 2.8)],
        [make_segment('Hello', .2, .8), make_segment('World', 2.2, 2.8)])
    monkeypatch.chdir(tmp_path)
    def missing_ass():
        raise missing_capability_error('ass')
    monkeypatch.setattr(cli_mod, 'check_ffmpeg_ass_filter_available', missing_ass)
    def missing_drawtext():
        raise missing_capability_error('drawtext')
    monkeypatch.setattr(cli_mod, 'check_ffmpeg_drawtext_filter_available', missing_drawtext)
    return tmp_path / 'moviestar/spec.json'


def layout(kind):
    spec = load_spec()
    if kind == 'preset':
        spec['spatial']['scenes'] = {}
    elif kind == 'mixed':
        del spec['spatial']['scenes']['second']
    save_spec(spec)


@pytest.mark.parametrize('kind', ['structured', 'preset', 'mixed'])
@pytest.mark.parametrize('mode', ['none', 'spoken-word'])
@pytest.mark.parametrize('timed', [False, True])
@pytest.mark.parametrize('dry_run', [False, True])
def test_overlay_admission(author_project, tmp_path, kind, mode, timed, dry_run):
    layout(kind)
    before = author_project.read_bytes()
    cue = {'id':'test', 'kind':'caption', 'track':'captions', 'text':'Hello',
           'from':'0', 'to':'3', 'highlight':{'mode':mode},
           'tokens':[{'text':'Hello', 'from':'0', 'to':'1'}]}
    if timed:
        cue['timing'] = {'space':'result', 'from':'0', 'to':'3'}
    path = tmp_path / 'overlays.json'
    path.write_text(json.dumps({'overlays':[cue]}))
    result = CliRunner().invoke(cli, ['overlays','set', str(path)] + (['--dry-run'] if dry_run else []))
    blocked = kind != 'structured' and mode == 'spoken-word'
    assert result.exit_code == int(blocked), result.output
    data = json.loads(result.stdout)
    if blocked:
        assert data['code'] == 'ffmpeg_missing_ass_filter'
    else:
        codes = {w['code'] for w in data.get('warnings', [])}
        assert ('ffmpeg_missing_drawtext_filter' in codes) == (kind != 'structured')
    if blocked or dry_run:
        assert author_project.read_bytes() == before
    else:
        assert len(load_spec()['overlays']) == 1


@pytest.mark.parametrize('kind', ['structured', 'preset', 'mixed'])
@pytest.mark.parametrize('mode', ['none', 'spoken-word'])
def test_generate_admission(author_project, kind, mode):
    layout(kind)
    before = author_project.read_bytes()
    result = CliRunner().invoke(cli, ['captions','generate','--highlight',mode])
    blocked = kind != 'structured' and mode == 'spoken-word'
    assert result.exit_code == int(blocked), result.output
    data = json.loads(result.stdout)
    if blocked:
        assert data['code'] == 'ffmpeg_missing_ass_filter'
        assert author_project.read_bytes() == before
    else:
        assert data['status'] == 'generated_captions'
        codes = {w['code'] for w in data.get('warnings', [])}
        assert ('ffmpeg_missing_drawtext_filter' in codes) == (kind != 'structured' and mode == 'none')


@pytest.mark.parametrize('placement', ['structured-window', 'unused-track', 'beyond-timeline', 'detached'])
@pytest.mark.parametrize('dry_run', [False, True])
def test_drafts_and_window_selection(author_project, tmp_path, placement, dry_run):
    layout('mixed')
    cue = {'id':'draft', 'kind':'caption', 'track':'captions', 'text':'Hello',
           'from':'0', 'to':'2', 'highlight':{'mode':'spoken-word'},
           'tokens':[{'text':'Hello', 'from':'0', 'to':'1'}]}
    if placement == 'unused-track':
        # Unbound tracks in structured scenes are drafts, even if highlighted.
        layout('structured')
        cue['track'] = 'unused'
    elif placement == 'beyond-timeline':
        cue.update({'from':'8', 'to':'9', 'tokens':[{'text':'Hello', 'from':'8', 'to':'9'}]})
    elif placement == 'detached':
        cue['scene'] = 'removed-scene'
    path = tmp_path / 'draft.json'
    path.write_text(json.dumps({'overlays':[cue]}))
    before = author_project.read_bytes()
    result = CliRunner().invoke(cli, ['overlays','set',str(path)] + (['--dry-run'] if dry_run else []))
    assert result.exit_code == 0, result.output
    assert not json.loads(result.stdout).get('burned_in', False)
    if dry_run:
        assert author_project.read_bytes() == before


def test_later_preset_layout_still_requires_ass_at_render(author_project, monkeypatch):
    result = CliRunner().invoke(cli, ['captions','generate','--highlight','spoken-word'])
    assert result.exit_code == 0, result.output
    layout('preset')
    # Use the real render planner and capability guard, without decoding or
    # encoding the synthetic source. Authoring success is no render receipt.
    from moviestar.ffmpeg import FFmpegCapabilityError, preflight_overlay_render_capabilities
    from moviestar.project import load_project
    monkeypatch.setattr('moviestar.ffmpeg.ffmpeg_filter_available', lambda name: name != 'ass')
    spec = load_spec()
    context = cli_mod._overlay_render_context(load_project(), spec, (640, 360), 0, 4, 'export')
    with pytest.raises(FFmpegCapabilityError) as error:
        preflight_overlay_render_capabilities(context['plans'])
    assert error.value.code == 'ffmpeg_missing_ass_filter'


@pytest.mark.parametrize('dry_run', [False, True])
def test_invalid_spatial_tokens_still_fail_atomically(author_project, tmp_path, dry_run):
    path = tmp_path / 'invalid.json'
    path.write_text(json.dumps({'overlays':[{
        'text':'Hello', 'kind':'caption', 'from':'0', 'to':'1',
        'highlight':{'mode':'spoken-word'},
        'tokens':[{'text':'Wrong', 'from':'0', 'to':'1'}]}]}))
    before = author_project.read_bytes()
    result = CliRunner().invoke(cli, ['overlays','set',str(path)] + (['--dry-run'] if dry_run else []))
    assert result.exit_code == 1
    assert json.loads(result.stdout)['reason'] == 'invalid_caption_tokens'
    assert author_project.read_bytes() == before


def test_spatial_overlay_add_does_not_advise_drawtext(author_project):
    result = CliRunner().invoke(cli, ['overlays','add','--text','Draft title','--from','0','--to','1'])
    assert result.exit_code == 0, result.output
    assert 'ffmpeg_missing_drawtext_filter' not in {
        w['code'] for w in json.loads(result.stdout).get('warnings', [])}


def test_generate_unplaced_track_can_be_saved_without_ass(author_project):
    result = CliRunner().invoke(cli, [
        'captions','generate','--track','draft','--highlight','spoken-word'])
    assert result.exit_code == 0, result.output
    assert all(cue['track'] == 'draft' for cue in load_spec()['overlays'])
    assert not any(w['code'].startswith('ffmpeg_missing_')
                   for w in json.loads(result.stdout).get('warnings', []))


@pytest.fixture(params=['preroll', 'postroll'])
def mixed_dissolve(author_project, request):
    """Each cue lives outside the preset's nominal scene, inside its handle."""
    spec = load_spec()
    preset = 'second' if request.param == 'preroll' else 'first'
    del spec['spatial']['scenes'][preset]
    spec['composition'][1]['transition_in'] = {'type': 'dissolve', 'duration': 1.0}
    save_spec(spec)
    return (1.6, 1.9) if request.param == 'preroll' else (2.1, 2.4)


@pytest.mark.parametrize('mode', ['none', 'spoken-word'])
@pytest.mark.parametrize('timed', [False, True])
@pytest.mark.parametrize('dry_run', [False, True])
def test_dissolve_handle_admission(author_project, mixed_dissolve, tmp_path, mode, timed, dry_run):
    start, end = mixed_dissolve
    cue = {'id': 'handle', 'kind': 'caption', 'track': 'captions', 'text': 'Hello',
           'from': str(start), 'to': str(end), 'highlight': {'mode': mode},
           'tokens': [{'text': 'Hello', 'from': str(start), 'to': str(end)}]}
    if timed:
        cue['timing'] = {'space': 'result', 'from': str(start), 'to': str(end)}
    path = tmp_path / 'handle.json'
    path.write_text(json.dumps({'overlays': [cue]}))
    before = author_project.read_bytes()
    result = CliRunner().invoke(cli, ['overlays', 'set', str(path)] + (['--dry-run'] if dry_run else []))
    assert result.exit_code == (1 if mode == 'spoken-word' else 0), result.output
    data = json.loads(result.stdout)
    if mode == 'spoken-word':
        assert data['code'] == 'ffmpeg_missing_ass_filter'
    else:
        assert 'ffmpeg_missing_drawtext_filter' in {w['code'] for w in data.get('warnings', [])}
    if dry_run or mode == 'spoken-word':
        assert author_project.read_bytes() == before


@pytest.mark.parametrize('mode', ['none', 'spoken-word'])
def test_generate_dissolve_handle_admission(author_project, mixed_dissolve, tmp_path, mode):
    start, end = mixed_dissolve
    inject_synthetic_transcript(tmp_path, [make_word('Hello', start, end)],
                                [make_segment('Hello', start, end)])
    before = author_project.read_bytes()
    result = CliRunner().invoke(cli, ['captions', 'generate', '--highlight', mode,
                                    '--from', str(start), '--to', str(end)])
    assert result.exit_code == (1 if mode == 'spoken-word' else 0), result.output
    data = json.loads(result.stdout)
    if mode == 'spoken-word':
        assert data['code'] == 'ffmpeg_missing_ass_filter'
        assert author_project.read_bytes() == before
    else:
        assert 'ffmpeg_missing_drawtext_filter' in {w['code'] for w in data.get('warnings', [])}


@pytest.mark.parametrize('transition', ['dissolve', 'dip-black', 'dip-white'])
@pytest.mark.parametrize('dry_run', [False, True])
def test_spatial_cues_outside_legacy_handles_need_no_filters(
        author_project, mixed_dissolve, tmp_path, transition, dry_run, monkeypatch):
    start, _ = mixed_dissolve
    # Preroll begins at 1.5, postroll ends at 2.5 (half-open).
    start, end = (1.2, 1.5) if start < 2 else (2.5, 2.8)
    spec = load_spec()
    spec['composition'][1]['transition_in']['type'] = transition
    save_spec(spec)
    def no_probe():
        pytest.fail('a spatial-only cue must not probe legacy filters')
    monkeypatch.setattr(cli_mod, 'check_ffmpeg_ass_filter_available', no_probe)
    monkeypatch.setattr(cli_mod, 'check_ffmpeg_drawtext_filter_available', no_probe)
    path = tmp_path / 'outside.json'
    path.write_text(json.dumps({'overlays': [{
        'text': 'Hello', 'kind': 'caption', 'from': str(start), 'to': str(end),
        'highlight': {'mode': 'spoken-word'},
        'tokens': [{'text': 'Hello', 'from': str(start), 'to': str(end)}]}]}))
    result = CliRunner().invoke(cli, ['overlays', 'set', str(path)] + (['--dry-run'] if dry_run else []))
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize('transition', ['dip-black', 'dip-white'])
def test_dips_do_not_add_legacy_overlay_handles(author_project, mixed_dissolve, tmp_path, transition):
    start, end = mixed_dissolve
    spec = load_spec()
    spec['composition'][1]['transition_in']['type'] = transition
    save_spec(spec)
    path = tmp_path / 'dip.json'
    path.write_text(json.dumps({'overlays': [{
        'text': 'Hello', 'kind': 'caption', 'from': str(start), 'to': str(end),
        'highlight': {'mode': 'spoken-word'},
        'tokens': [{'text': 'Hello', 'from': str(start), 'to': str(end)}]}]}))
    result = CliRunner().invoke(cli, ['overlays', 'set', str(path), '--dry-run'])
    assert result.exit_code == 0, result.output
    assert not json.loads(result.stdout).get('warnings')


def test_dissolve_windows_match_real_transition_and_overlay_plans(author_project, mixed_dissolve):
    from moviestar.project import load_project
    spec, project = load_spec(), load_project()
    _, plans = cli_mod._scene_render_plans_for_range(
        project=project, spec=spec, composition=spec['composition'],
        start_s=0, end_s=4, command='export', prepare_assets=False)
    plans, _ = cli_mod._apply_internal_transition_rendering(
        command='export', project=project, spec=spec, render_plans=plans)
    legacy = next(plan for plan in plans if plan['scene']['id'] not in spec['spatial']['scenes'])
    expected = (1.5, 4.0) if mixed_dissolve[0] < 2 else (0.0, 2.5)
    window = cli_mod._scene_overlay_window(legacy, global_frame_grid=True)
    assert window == expected
    start, end = mixed_dissolve
    cue = cli_mod._normalized_overlay({
        'id': 'handle', 'text': 'Hello', 'kind': 'caption', 'from': str(start), 'to': str(end),
        'highlight': {'mode': 'spoken-word'},
        'tokens': [{'text': 'Hello', 'from': str(start), 'to': str(end)}]}, existing_ids=set())
    spec['overlays'] = [cue]
    context = cli_mod._overlay_render_context(project, spec, (640, 360), *window, 'export')
    assert [plan['id'] for plan in context['plans']] == ['handle']
    assert context['plans'][0]['highlight']


def test_preroll_selection_uses_first_output_sample(author_project, tmp_path):
    spec = load_spec()
    del spec['spatial']['scenes']['second']
    # At 10 fps, a 1.55 s preroll starts painting at 1.6 s.
    spec['composition'][1]['transition_in'] = {'type': 'dissolve', 'duration': .9}
    save_spec(spec)
    path = tmp_path / 'between-frames.json'
    path.write_text(json.dumps({'overlays': [{
        'text': 'Hello', 'kind': 'caption', 'from': '1.56', 'to': '1.59',
        'highlight': {'mode': 'spoken-word'},
        'tokens': [{'text': 'Hello', 'from': '1.56', 'to': '1.59'}]}]}))
    result = CliRunner().invoke(cli, ['overlays', 'set', str(path), '--dry-run'])
    assert result.exit_code == 0, result.output


@pytest.fixture
def unfinished_dissolve(mixed_dissolve):
    spec = load_spec()
    # No media exists after the outgoing source range or before the incoming
    # one. The saved dissolve is an unfinished edit, independent of captions.
    spec['composition'][0]['slots'][0].update(source_from='0:00:02.000', source_to='0:00:04.000')
    spec['composition'][1]['slots'][0].update(source_from='0:00:00.000', source_to='0:00:02.000')
    save_spec(spec)
    return mixed_dissolve


@pytest.mark.parametrize('case', ['clear', 'spatial', 'highlighted-spatial', 'unplaced', 'detached', 'legacy-handle'])
@pytest.mark.parametrize('dry_run', [False, True])
def test_unfinished_dissolve_does_not_block_caption_edits(
        author_project, unfinished_dissolve, tmp_path, case, dry_run):
    spatial_start, spatial_end = ((.2, .8) if unfinished_dissolve[0] < 2 else (2.6, 2.9))
    start, end = unfinished_dissolve if case == 'legacy-handle' else (spatial_start, spatial_end)
    cue = {'id': 'draft', 'text': 'Hello', 'kind': 'caption', 'track': 'captions',
           'from': str(start), 'to': str(end),
           'highlight': {'mode': 'none' if case == 'spatial' else 'spoken-word'},
           'tokens': [{'text': 'Hello', 'from': str(start), 'to': str(end)}]}
    if case == 'unplaced':
        cue['track'] = 'unplaced'
    elif case == 'detached':
        cue['scene'] = 'removed-scene'
    spec = load_spec()
    # Clear really removes a saved cue, rather than replacing an empty list.
    spec['overlays'] = [cli_mod._normalized_overlay(cue, existing_ids=set())]
    save_spec(spec)
    before = author_project.read_bytes()
    records = [] if case == 'clear' else [cue]
    path = tmp_path / 'draft-edit.json'
    path.write_text(json.dumps({'overlays': records}))
    result = CliRunner().invoke(cli, ['overlays', 'set', str(path)] + (['--dry-run'] if dry_run else []))
    blocked = case == 'legacy-handle'
    assert result.exit_code == int(blocked), result.output
    data = json.loads(result.stdout)
    if blocked:
        # Window selection must still enforce the selected ASS path, even
        # though a future render will also need the transition repaired.
        assert data['code'] == 'ffmpeg_missing_ass_filter'
    else:
        assert not any(w['code'].startswith('ffmpeg_missing_') for w in data.get('warnings', []))
    if dry_run or blocked:
        assert author_project.read_bytes() == before
    else:
        assert len(load_spec()['overlays']) == len(records)


@pytest.mark.parametrize('mode', ['none', 'spoken-word'])
def test_generate_spatial_captions_with_unfinished_dissolve(
        author_project, unfinished_dissolve, tmp_path, mode):
    # Source 2.2 maps to the first (spatial) scene at result time .2.
    # The reverse renderer arrangement uses source .6 at result time 2.6.
    source_start, source_end, start, end = ((2.2, 2.8, .2, .8) if unfinished_dissolve[0] < 2
                                          else (.6, .9, 2.6, 2.9))
    inject_synthetic_transcript(tmp_path, [make_word('Hello', source_start, source_end)],
                                [make_segment('Hello', source_start, source_end)])
    result = CliRunner().invoke(cli, ['captions', 'generate', '--highlight', mode,
                                    '--from', str(start), '--to', str(end)])
    assert result.exit_code == 0, result.output
    assert not any(w['code'].startswith('ffmpeg_missing_')
                   for w in json.loads(result.stdout).get('warnings', []))


def test_render_still_rejects_unfinished_dissolve(author_project, unfinished_dissolve, capsys):
    from moviestar.project import load_project
    spec, project = load_spec(), load_project()
    _, plans = cli_mod._scene_render_plans_for_range(
        project=project, spec=spec, composition=spec['composition'],
        start_s=0, end_s=4, command='export', prepare_assets=False)
    before = author_project.read_bytes()
    with pytest.raises(SystemExit) as error:
        cli_mod._apply_internal_transition_rendering(
            command='export', project=project, spec=spec, render_plans=plans)
    assert error.value.code == 1
    assert json.loads(capsys.readouterr().out)['code'] == 'insufficient_transition_media'
    assert author_project.read_bytes() == before
