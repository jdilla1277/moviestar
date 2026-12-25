"""Real engine state/CLI checks; media qualification is separate."""
import copy
import json

import pytest
from click.testing import CliRunner

from moviestar.spec import (empty_spec, append_cut, append_trim, append_revision,
                            pop_revision, validate_spec, normalize_composition_storage,
                            ensure_scene_motion_identities, save_spec, load_spec)
from moviestar.logical_clips import prepare_clips, clip_summary


def project():
    return {'sources': [dict(id=s, path=f'/tmp/{s}.mp4', duration={'seconds':60},
                            width=320,height=180,audio_codec='aac') for s in 'abc']}


def baseline():
    p=project()
    s=empty_spec(p['sources'])
    s=append_cut(s,'a',20,25,60)
    s=append_trim(s,'a',15,55,60)
    return p,s


def selection(id,source,start,end):
    return dict(clip_id=id,selection=dict(source_id=source,time_space='source_result',from_ms=start,to_ms=end))


def assemble():
    return dict(type='join',clips=[selection('opening','a',0,10000),selection('broll','b',0,4000),
                                   selection('detail','c',0,3000),selection('closing','a',30000,33000)])


def test_multispan_group_repeated_source_and_real_journal_reopen(tmp_path):
    p,before=baseline();candidate=prepare_clips(before,p,assemble())
    clips=clip_summary(candidate)
    assert [c['clip_id'] for c in clips]==['opening','broll','detail','closing']
    assert clips[0]['source_spans_ms']==[[15000,20000],[25000,30000]]
    assert clips[0]['source_edit_state_id']==clips[-1]['source_edit_state_id']
    save_spec(before,tmp_path,record=False)
    saved=save_spec(candidate,tmp_path,command='concat')
    reopened=load_spec(tmp_path)
    assert reopened==saved
    reorder=dict(type='join',clips=[{'clip_id':v} for v in ['broll','opening','detail','closing']])
    moved=prepare_clips(reopened,p,reorder)
    assert {c['clip_id']:c['source_spans_ms'] for c in clip_summary(moved)}=={c['clip_id']:c['source_spans_ms'] for c in clips}
    assert clip_summary(moved)[1]['result_range_ms']==[4000,14000]
    undone,_=pop_revision(append_revision(reopened,moved,'concat'))
    assert undone==reopened


def test_reference_does_not_reselect_new_source_edits_and_duplicate_gets_fresh_ids():
    p,s=baseline();s=prepare_clips(s,p,assemble())
    s=append_trim(s,'a',0,10,60)
    moved=prepare_clips(s,p,dict(type='join',clips=[{'clip_id':'closing'},{'clip_id':'opening'},
        {'duplicate_of':'opening'}]))
    clips=clip_summary(moved)
    assert clips[1]['source_spans_ms']==clips[2]['source_spans_ms']==[[15000,20000],[25000,30000]]
    assert clips[2]['clip_id'] not in {'opening','closing'}
    ids=[x['id'] for x in moved['composition']]
    assert len(ids)==len(set(ids))
    assert prepare_clips(s,p,dict(type='join',clips=[{'clip_id':c['clip_id']} for c in clip_summary(s)]))==s


def test_legacy_read_adopt_and_undo_without_inferred_grouping():
    from moviestar.spec import set_composition
    p,s=baseline();s=set_composition(s,[('a',0,10),('b',0,4),('c',0,3),('a',30,33)],{x:60 for x in 'abc'})
    prior=copy.deepcopy(s)
    assert [c['clip_id'] for c in clip_summary(s)]==[None]*5
    assert s==prior
    adopted=prepare_clips(s,p,{'type':'adopt_clip_ids'})
    assert len({c['clip_id'] for c in clip_summary(adopted)})==5
    restored,_=pop_revision(append_revision(s,adopted,'concat'))
    assert restored==prior


@pytest.mark.parametrize('operation',[
 {'type':'join','clips':[{'clip_id':'absent'}]},
 {'type':'join','clips':[{'clip_id':'opening'},{'clip_id':'opening'}]},
 {'type':'join','clips':[selection('new','a',True,1000)]},
 {'type':'join','clips':[dict(clip_id='new',selection={'source_id':'a','time_space':'source','from_ms':0,'to_ms':1000})]},
 {'type':'join','clips':[{'clip_id':'copy','duplicate_of':'opening','extra':True}]},
])
def test_bad_requests_fail_without_changing_input(operation):
    p,s=baseline();s=prepare_clips(s,p,assemble());before=copy.deepcopy(s)
    with pytest.raises(ValueError):prepare_clips(s,p,operation)
    assert s==before


def test_invalid_noncontiguous_or_inconsistent_group_is_rejected():
    p,s=baseline();s=prepare_clips(s,p,assemble())
    s['composition'][-1]['clip_id']='opening'
    with pytest.raises(ValueError,match='contiguous'):validate_spec(s)
    p,s=baseline();s=prepare_clips(s,p,assemble())
    s['composition'][1]['source_edit_state_id']='sha256:'+'0'*64
    with pytest.raises(ValueError,match='snapshot'):validate_spec(s)


def test_cli_dry_run_commit_verification_and_undo(tmp_path,monkeypatch):
    from moviestar.cli import cli
    from moviestar.project import MOVIESTAR_DIR
    p,s=baseline();monkeypatch.chdir(tmp_path)
    folder=tmp_path/MOVIESTAR_DIR;folder.mkdir()
    # Metadata-only CLI setup; real media validation lives in the review harness.
    p.update(version='0.2')
    (folder/'project.json').write_text(json.dumps(p));save_spec(s,record=False)
    request=tmp_path/'join.json';request.write_text(json.dumps(assemble()))
    runner=CliRunner();original=(folder/'spec.json').read_bytes()
    dry=runner.invoke(cli,['concat','--file',str(request),'--dry-run'])
    assert dry.exit_code==0,dry.output
    assert (folder/'spec.json').read_bytes()==original
    assert json.loads(dry.output)['writes_spec'] is False
    commit=runner.invoke(cli,['concat','--file',str(request)])
    assert commit.exit_code==0,commit.output
    result=json.loads(commit.output)
    assert result['save']['status']=='committed'
    assert result['verification']['saved_instructions']=='passed'
    assert len(load_spec()['revisions'])==1
    undo=runner.invoke(cli,['undo'])
    assert undo.exit_code==0,undo.output
    assert load_spec()['composition'] is None
    assert json.loads(undo.output)['verification']['saved_instructions']=='passed'


@pytest.mark.parametrize('entry',[
 {'clip_id':None,'duplicate_of':'opening'}, {'clip_id':'','duplicate_of':'opening'},
 {'clip_id':False,'duplicate_of':'opening'}, {'duplicate_of':[]},
 selection('new',[],0,1000),
])
def test_invalid_json_types_do_not_allocate_or_crash(entry):
    p,s=baseline();s=prepare_clips(s,p,assemble())
    with pytest.raises(ValueError):prepare_clips(s,p,dict(type='join',clips=[entry]))


def test_save_verification_catches_wrong_saved_fields_and_read_failure(monkeypatch):
    from moviestar import local_clips
    expected={'composition':None,'revisions':[]}
    monkeypatch.setattr(local_clips,'load_spec',lambda: {'revisions':[]})
    assert local_clips.verify_saved(expected)['saved_instructions']=='failed'
    def missing():raise OSError('read interrupted')
    monkeypatch.setattr(local_clips,'load_spec',missing)
    assert local_clips.verify_saved(expected)['saved_instructions']=='pending'


def test_continuous_dialogue_reorder_preserves_audio_or_rejects_anchor_change():
    from moviestar.spec import set_composition
    p,s=baseline();s=set_composition(s,[('a',0,10),('b',0,4),('a',30,33)],{x:60 for x in 'abc'},audio_from='a')
    s=prepare_clips(s,p,{'type':'adopt_clip_ids'})
    ids=[c['clip_id'] for c in clip_summary(s)]
    allowed=prepare_clips(s,p,dict(type='join',clips=[{'clip_id':ids[i]} for i in [2,0,1,3]]))
    assert allowed['composition_audio_from']=='a'
    with pytest.raises(ValueError,match='continuous dialogue.*reanchor.*per_clip'):
        prepare_clips(s,p,dict(type='join',clips=[{'clip_id':ids[i]} for i in [3,2,0,1]]))


def test_reselection_preserves_framing(tmp_path,monkeypatch):
    p,s=baseline();s=prepare_clips(s,p,assemble())
    for r in s['composition'][:2]:r['slots'][0]['framing']={'mode':'fit'}
    updated=prepare_clips(s,p,dict(type='join',clips=[selection('opening','a',1000,9000)]))
    assert all(r['slots'][0]['framing']=={'mode':'fit'} for r in updated['composition'])


def test_commit_result_stays_committed_when_readback_is_pending(tmp_path,monkeypatch):
    from moviestar import local_clips
    p,s=baseline();monkeypatch.chdir(tmp_path);save_spec(s,record=False)
    monkeypatch.setattr(local_clips,'verify_saved',lambda expected: {'saved_instructions':'pending','rendered_media':'not_checked'})
    result=local_clips.run(p,s,assemble(),False)
    assert result['status']==result['save']['status']=='committed'
    assert result['verification']['saved_instructions']=='pending'
    assert len(load_spec()['revisions'])==1


def test_explicit_null_identity_metadata_is_invalid():
    p,s=baseline();s=prepare_clips(s,p,assemble())
    s['composition'][0]['clip_id']=None;s['composition'][0]['source_edit_state_id']=None
    with pytest.raises(ValueError):validate_spec(s)


def test_dry_run_only_suggests_save_and_marks_generated_ids_provisional():
    from moviestar.local_clips import run
    p,s=baseline();operation=assemble();operation['clips'][0].pop('clip_id')
    result=run(p,s,operation,True)
    assert len(result['provisional_clip_ids'])==1
    assert result['provisional_clip_ids'][0]==result['clips'][0]['clip_id']
    assert all('export' not in action.get('command','') and action.get('creates_media') is False for action in result['next_actions'])
    assert result['next_actions'][0]['action']=='save'


def test_unverified_saved_result_does_not_suggest_a_render(tmp_path,monkeypatch):
    from moviestar import local_clips
    p,s=baseline();monkeypatch.chdir(tmp_path);save_spec(s,record=False)
    monkeypatch.setattr(local_clips,'verify_saved',lambda expected: {'saved_instructions':'failed','rendered_media':'not_checked'})
    result=local_clips.run(p,s,assemble(),False)
    assert result['status']=='committed'
    assert all('export' not in action.get('command','') for action in result['next_actions'])


def test_continuous_route_cannot_silently_fall_back_to_other_source_with_same_times():
    from moviestar.spec import set_composition
    p=project();s=empty_spec(p['sources'])
    s=set_composition(s,[('a',0,4),('b',0,4)],{x:60 for x in 'abc'},audio_from='a')
    s=prepare_clips(s,p,{'type':'adopt_clip_ids'})
    with pytest.raises(ValueError,match='continuous dialogue.*reanchor.*per_clip'):
        prepare_clips(s,p,dict(type='join',clips=[selection('replacement','b',0,8000)]))


def test_invalid_operation_type_has_an_actionable_error():
    p,s=baseline()
    with pytest.raises(ValueError):prepare_clips(s,p,dict(type=[],clips=[]))


def test_reselection_does_not_discard_different_per_span_framing():
    p,s=baseline();s=prepare_clips(s,p,assemble())
    s['composition'][0]['slots'][0]['framing']={'mode':'fit'}
    with pytest.raises(ValueError,match='per-span framing'):
        prepare_clips(s,p,dict(type='join',clips=[selection('opening','a',1000,9000)]))


def test_saved_reorder_suggests_exact_output_checks_at_changed_joins(tmp_path,monkeypatch):
    from moviestar.local_clips import run
    p,s=baseline();s=prepare_clips(s,p,assemble());monkeypatch.chdir(tmp_path);save_spec(s,record=False)
    result=run(p,s,dict(type='join',clips=[{'clip_id':c} for c in ['broll','opening','detail','closing']]),False)
    action=next(a for a in result['next_actions'] if a.get('action')=='inspect_changed_joins')
    assert action['at_ms']==[4000,9000,14000]
    assert action['document_sha256']==result['save']['document_sha256']
    assert action['automatic'] is False
    assert all(a.get('document_sha256')==result['save']['document_sha256'] for a in result['next_actions'])
    assert 'screenshot --file EXACT_OUTPUT' in action['command_template']
    assert result['verification']['rendered_media']=='not_checked'


def test_clip_file_does_not_rewrite_existing_spatial_visuals():
    from tests.test_spatial_model import _project
    s=_project();s['composition_authored_as']='concat'
    before=copy.deepcopy(s)
    with pytest.raises(ValueError,match='spatial'):
        prepare_clips(s,project(),{'type':'adopt_clip_ids'})
    assert s==before


@pytest.mark.parametrize('replacement', [
    {'clip_id':'newcopy','duplicate_of':'broll'},
    selection('newcopy','b',0,4000),
])
def test_removed_scene_attachments_never_move_to_new_appearance(replacement):
    from pathlib import Path
    from moviestar.audio_surface import resolve_audio_mix
    from moviestar.resolved import resolve_project, resolve_overlays
    from tests.test_scene_attached_dialogue import mix
    from tests.test_spatial_captions import _cue
    p,s=baseline();s=prepare_clips(s,p,assemble())
    # Existing projects use these counter IDs. Keep the original review
    # reproduction valid even though fresh projects now allocate UUIDs.
    for index,scene in enumerate(s['composition'],1):
        scene['id']=f'scene_{index:04d}'
        scene['slots'][0]['id']=f'slot_{index:04d}'
    owner=s['composition'][0]['id']
    s['audio_mix']=mix();s['audio_mix']['tracks'][0]['scene']=owner
    s['overlays']=[dict(_cue('owner-caption','0:00:00.250','0:00:01.250','Opening'),scene=owner)]
    before=copy.deepcopy(s)
    operation=dict(type='join',clips=[{'clip_id':cid} for cid in ['broll','detail','closing']]+[replacement])
    candidate=prepare_clips(s,p,operation)
    old_ids={v for scene in s['composition'] for v in [scene['id'],*[slot['id'] for slot in scene['slots']]]}
    copy_scene=candidate['composition'][-1]
    assert {copy_scene['id'],*[slot['id'] for slot in copy_scene['slots']]}.isdisjoint(old_ids)
    timeline=resolve_project(p,candidate)
    audio=resolve_audio_mix(candidate['audio_mix'],result_duration=timeline.duration_s,timeline=timeline,
        base_dir=Path('/'),probe_audio=lambda _:dict(duration_seconds=2))
    assert audio['tracks'][0]['inactive_reason']=='scene_removed'
    assert audio['tracks'][0]['placed_range']['duration']['seconds']==0
    overlays=resolve_overlays(timeline,candidate['overlays'])
    assert not overlays.records and overlays.detached[0]['scene']==owner
    assert candidate['audio_mix']==s['audio_mix'] and candidate['overlays']==s['overlays']
    restored,_=pop_revision(append_revision(s,candidate,'concat'))
    assert restored==before
    restored_timeline=resolve_project(p,restored)
    assert resolve_overlays(restored_timeline,restored['overlays']).records
    restored_audio=resolve_audio_mix(restored['audio_mix'],result_duration=20,timeline=restored_timeline,
        base_dir=Path('/'),probe_audio=lambda _:dict(duration_seconds=2))
    assert restored_audio['tracks'][0]['placed_range']['from']['seconds']==.25


@pytest.mark.parametrize('mix_case', ['fade_in','fade_out','fixed_track'])
def test_cli_clip_shortening_validates_complete_saved_audio_before_dry_run_or_save(
        tmp_path,monkeypatch,test_video,mix_case):
    from moviestar.cli import cli
    from moviestar.project import MOVIESTAR_DIR
    from tests.test_spec import _audio_track
    p,s=baseline();s=prepare_clips(s,p,assemble())
    if mix_case=='fixed_track':
        track=_audio_track('voice');track.update(path=test_video,at='0:00:18.000',source_to='0:00:02.000')
        s['audio_mix']['tracks']=[track]
    else:s['audio_mix']['source_audio'][mix_case]=10
    from moviestar.audio_surface import resolve_audio_mix
    from moviestar.resolved import resolve_project
    from moviestar.cli import _audio_probe_file
    timeline=resolve_project(p,s)
    assert timeline.duration_s==20
    resolve_audio_mix(s['audio_mix'],result_duration=20,timeline=timeline,
                      base_dir=tmp_path,probe_audio=_audio_probe_file)
    monkeypatch.chdir(tmp_path);folder=tmp_path/MOVIESTAR_DIR;folder.mkdir()
    (folder/'project.json').write_text(json.dumps(p));save_spec(s,record=False)
    request=tmp_path/'shorten.json';request.write_text(json.dumps(dict(type='join',clips=[{'clip_id':'detail'}])))
    before=(folder/'spec.json').read_bytes();runner=CliRunner()
    for flags in [[],['--dry-run']]:
        result=runner.invoke(cli,['concat','--file',str(request),*flags])
        assert result.exit_code!=0,result.output
        error=json.loads(result.output)
        assert error['writes_spec'] is False
        assert 'invalid audio' in error['error']
        assert error['errors'][0]['path'].startswith('audio_mix.')
        assert (folder/'spec.json').read_bytes()==before
        assert len(load_spec()['revisions'])==0
        legacy=runner.invoke(cli,['concat','--segment','c','--from','0','--to','3',*flags])
        assert legacy.exit_code!=0,legacy.output
        assert json.loads(legacy.output)['errors']==error['errors']
        assert (folder/'spec.json').read_bytes()==before


def test_reselection_preserves_owned_spans_without_reassigning_removed_parts():
    p,s=baseline();s=prepare_clips(s,p,assemble())
    first,second,broll=s['composition'][:3]
    changed=prepare_clips(s,p,dict(type='join',clips=[selection('opening','a',5000,10000),
                                                     selection('broll','b',10000,14000)]))
    kept,replaced=changed['composition']
    assert kept['id']==second['id'] and kept['slots'][0]['id']==second['slots'][0]['id']
    assert kept['id']!=first['id']
    # Explicit one-to-one reselection keeps this appearance's ownership even
    # when the requested passage changes; another clip cannot inherit it.
    assert replaced['id']==broll['id'] and replaced['slots'][0]['id']==broll['slots'][0]['id']


def test_fresh_owners_reserve_still_referenced_and_historical_ids(monkeypatch):
    from types import SimpleNamespace
    from moviestar import logical_clips
    p,s=baseline();s=prepare_clips(s,p,assemble())
    retired_scene='scene_'+'a'*32;retired_slot='slot_'+'c'*32
    # References can outlive the owning scene. Retired journal IDs and these
    # detached references must never be resurrected by an allocator collision.
    from tests.test_spatial_captions import _cue
    s['overlays']=[dict(_cue('retired','0:00:00.000','0:00:01.000','Retired'),scene=retired_scene)]
    historical=copy.deepcopy(s['composition'])
    historical[0]['id']=retired_scene
    historical[0]['slots'][0]['id']=retired_slot
    s['revisions']=[{'command':'prior','changed':{'composition':historical}}]
    validate_spec(s)
    values=iter(['a'*32,'b'*32,'c'*32,'d'*32])
    monkeypatch.setattr(logical_clips,'uuid4',lambda:SimpleNamespace(hex=next(values)))
    changed=prepare_clips(s,p,dict(type='join',clips=[{'clip_id':'copy','duplicate_of':'broll'}]))
    assert changed['composition'][0]['id']=='scene_'+'b'*32
    assert changed['composition'][0]['slots'][0]['id']=='slot_'+'d'*32


def test_cli_removal_copy_reports_inactive_attachments_and_undo_restores_them(tmp_path,monkeypatch,test_video):
    from moviestar.cli import cli
    from moviestar.project import MOVIESTAR_DIR
    from tests.test_scene_attached_dialogue import mix
    from tests.test_spatial_captions import _cue
    p,s=baseline();s=prepare_clips(s,p,assemble())
    for index,scene in enumerate(s['composition'],1):
        scene['id']=f'scene_{index:04d}'
        scene['slots'][0]['id']=f'slot_{index:04d}'
    owner=s['composition'][0]['id']
    s['audio_mix']=mix();s['audio_mix']['tracks'][0].update(scene=owner,path=test_video)
    s['overlays']=[dict(_cue('owner-caption','0:00:00.250','0:00:01.250','Opening'),scene=owner)]
    monkeypatch.chdir(tmp_path);folder=tmp_path/MOVIESTAR_DIR;folder.mkdir()
    (folder/'project.json').write_text(json.dumps(p));save_spec(s,record=False)
    prior=load_spec()
    request=tmp_path/'copy.json'
    request.write_text(json.dumps(dict(type='join',clips=[{'clip_id':c} for c in ['broll','detail','closing']]+
        [{'clip_id':'newcopy','duplicate_of':'broll'}])))
    runner=CliRunner()
    for flags in [['--dry-run'],[]]:
        result=runner.invoke(cli,['concat','--file',str(request),*flags])
        assert result.exit_code==0,result.output
        data=json.loads(result.output)
        assert data['audio_scene_attachments'][0]['inactive_reason']=='scene_removed'
        assert data['overlays_detached'][0]['scene']==owner
        if flags:assert load_spec()==prior
    undo=runner.invoke(cli,['undo']);assert undo.exit_code==0,undo.output
    assert json.loads(undo.output)['verification']['saved_instructions']=='passed'
    assert load_spec()==prior


def _write_project(tmp_path, monkeypatch, p, spec):
    from moviestar.cli import cli
    from moviestar.project import MOVIESTAR_DIR
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / MOVIESTAR_DIR
    folder.mkdir()
    (folder / 'project.json').write_text(json.dumps(p))
    save_spec(spec, record=False)
    return lambda *args: CliRunner().invoke(cli, list(args), catch_exceptions=False)


def test_cli_undo_to_title_reports_committed_restore_without_clips(tmp_path, monkeypatch):
    from tests.test_cloud_join_engine import title_state
    p, s = baseline()
    clips = prepare_clips(s, p, assemble())
    title = title_state(clips)
    run = _write_project(tmp_path, monkeypatch, p, append_revision(title, clips, 'spec'))
    restored = run('undo', '--composition')
    assert restored.exit_code == 0, restored.output
    data = json.loads(restored.stdout)
    assert data['verification']['saved_instructions'] == 'passed' and 'clips' not in data
    assert load_spec() == title


@pytest.mark.parametrize('mode', ['motion', 'spatial', 'layout', 'multiple_slots'])
def test_clip_projection_excludes_authored_scenes(mode):
    from moviestar.logical_clips import supports_clip_projection
    p, s = baseline()
    clips = prepare_clips(s, p, assemble())
    if mode in ('motion', 'spatial'):
        clips[mode] = {'scenes': {'opening': {}}}
    elif mode == 'layout':
        clips['composition_authored_as'] = 'layout'
    else:
        scene = clips['composition'][0]
        scene['slots'].append(dict(scene['slots'][0], slot='second'))
    assert not supports_clip_projection(clips)


def test_cli_undo_spatial_only_revision(tmp_path, monkeypatch):
    from tests.test_cloud_join_engine import title_state
    p, s = baseline()
    title = title_state(prepare_clips(s, p, assemble()))
    changed = copy.deepcopy(title)
    changed['spatial']['scenes']['title']['layout']['children'][0]['content']['text'] = 'Changed'
    run = _write_project(tmp_path, monkeypatch, p, append_revision(title, changed, 'spec'))
    result = run('undo', '--composition')
    assert result.exit_code == 0, result.output
    assert load_spec() == title


def test_cli_undo_dialogue_only_and_identify_current_pin(tmp_path, monkeypatch):
    from tests.test_continuous_dialogue import fixture, refs
    from moviestar.logical_clips import digest
    p, _, pinned, pin = fixture()
    prior = append_revision(pinned, append_cut(pinned, 'a', 30, 31, 60), 'cut')
    current = digest(prior['sources'][0])
    run = _write_project(tmp_path, monkeypatch, p, prior)
    operation = refs(['opening','broll','detail','closing'], dialogue=dict(
        decision='reanchor', anchor_clip_id='opening', source_edit_state_id=current))
    (tmp_path / 'join.json').write_text(json.dumps(operation))
    saved = run('concat', '--file', 'join.json')
    assert saved.exit_code == 0, saved.output
    assert set(load_spec()['revisions'][-1]['changed']) == {'composition_dialogue'}
    undone = run('undo', '--composition')
    assert undone.exit_code == 0, undone.output
    assert load_spec() == prior
    states = json.loads(run('status').stdout)['available_source_edit_states']
    assert {s['source_edit_state_id']: s['is_current'] for s in states if s['source_id']=='a'} == {pin: False, current: True}


def test_cli_legacy_concat_explains_active_dialogue(tmp_path, monkeypatch):
    from tests.test_continuous_dialogue import fixture
    p, _, pinned, _ = fixture()
    run = _write_project(tmp_path, monkeypatch, p, pinned)
    result = run('concat', '--segment', 'a', '--from', '0', '--to', '5')
    assert result.exit_code != 0
    assert 'concat --file' in result.output and 'per_clip' in result.output
    assert load_spec() == pinned
