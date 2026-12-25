"""Saved mix metadata reads/dry runs: no media, journal writes or persistence."""
import copy
import pytest
from moviestar.spec import empty_spec, set_audio_mix
from moviestar.audio_surface import default_audio_mix
from moviestar.saved_edit_validation import prepare_saved_edit
from moviestar.edit_validation import EditValidationError

A = '00000000-0000-4000-8000-000000000021'
B = '00000000-0000-4000-8000-000000000022'
SOURCES = [{'source_id':'speaker','asset_id':A,'media':{'duration_ms':10000,'width':640,'height':360,'audio_codec':'aac'}}]


def saved():
    spec = empty_spec([{'id':'speaker','path':f'asset:{A}'}])
    mix = default_audio_mix()
    mix['source_audio'].update(gain_db=-2, fade_in=0.1, fade_out=0.2)
    return set_audio_mix(spec, mix)


def test_read_saved_mix_and_validate_without_changing_spec_or_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = saved(); before = copy.deepcopy(spec)
    read = prepare_saved_edit(SOURCES, spec)
    check = prepare_saved_edit(SOURCES, spec, {'type':'audio_source','gain_db':-6})
    assert spec == before and not list(tmp_path.iterdir())
    assert read['origin'] == 'saved_revision'
    assert read['resolved']['audio_mix']['source_audio'] == before['audio_mix']['source_audio']
    assert read['resolved']['routing'][0]['source_id'] == 'speaker'
    assert check['changes'] is True and check['changed_fields'] == ['audio_mix']
    assert check['current_undo_remaining'] == 0
    assert check['projected_resolved']['undo_remaining'] == 1
    assert check['candidate_spec']['audio_mix']['source_audio'] == {**before['audio_mix']['source_audio'],'gain_db':-6}
    assert check['spec'] == before
    assert prepare_saved_edit(SOURCES, spec) == read


def test_noop_and_mute_preserve_full_mix():
    spec = saved()
    noop = prepare_saved_edit(SOURCES, spec, {'type':'audio_source','gain_db':-2,'muted':False})
    assert noop['changes'] is False and noop['changed_fields'] == []
    assert noop['candidate_spec'] == spec
    assert noop['projected_resolved']['undo_remaining'] == 0
    muted = prepare_saved_edit(SOURCES, spec, {'type':'audio_source','muted':True})
    assert muted['candidate_spec']['audio_mix']['source_audio']['muted'] is True
    assert muted['candidate_spec']['composition_audio_from'] == spec['composition_audio_from']


def test_saved_scene_dialogue_routing_survives_patch():
    from moviestar.spec import set_scene_composition
    sources=[*SOURCES,{'source_id':'camera','asset_id':B,'media':SOURCES[0]['media']}]
    spec=empty_spec([{'id':'speaker','path':f'asset:{A}'},{'id':'camera','path':f'asset:{B}'}])
    spec=set_scene_composition(spec,scenes=[
        {'name':name,'layout':'single','audio_from':source,'slots':[('main',source,1.0,5.0,{'mode':'fit'})]}
        for name,source in [('first','speaker'),('second','camera')]],source_durations={'speaker':10,'camera':10},
        canvas={'preset':None,'width':640,'height':360,'aspect_ratio':'16:9'})
    before=prepare_saved_edit(sources,spec)
    checked=prepare_saved_edit(sources,spec,{'type':'audio_source','muted':True})
    assert checked['candidate_spec']['composition']==spec['composition']
    assert [r['source_id'] for r in before['resolved']['routing']]==['speaker','camera']
    assert checked['projected_resolved']['routing']==before['resolved']['routing']


def test_populated_track_roundtrip_uses_only_supplied_audio_metadata():
    spec = saved()
    spec['audio_mix']['tracks'] = [{'id':'music','kind':'music','path':f'asset:{B}',
        'at':'0:00:01.000','source_from':'0:00:00.500','source_to':'0:00:02.500',
        'gain_db':-18,'muted':False,'loop':True,'fade_in':0.2,'fade_out':0.3,'ducking':{'under':['source'],'preset':'speech'}}]
    audio = [{'asset_id':B,'media':{'duration_ms':3000,'audio_codec':'pcm_s16le','sample_rate':48000,'channels':2}}]
    result = prepare_saved_edit(SOURCES, spec, {'type':'audio_source','muted':True}, audio_assets=audio)
    assert result['candidate_spec']['audio_mix']['tracks'] == spec['audio_mix']['tracks']
    track = result['resolved']['audio_mix']['tracks'][0]
    assert track['id'] == 'music' and track['path'] == f'asset:{B}' and track['loop'] is True
    assert track['media']['codec'] == 'pcm_s16le'
    assert track['media']['sample_rate'] == 48000 and track['media']['channels'] == 2
    assert result['resolved']['track_count'] == 1
    with pytest.raises(EditValidationError): prepare_saved_edit(SOURCES, spec)


@pytest.mark.parametrize('op', [
 {'type':'audio_source'}, {'type':'audio_source','muted':0}, {'type':'audio_source','muted':None},
 {'type':'audio_source','gain_db':True}, {'type':'audio_source','gain_db':float('nan')},
 {'type':'audio_source','gain_db':25}, {'type':'audio_source','gain_db':-61},
 {'type':'audio_source','source_id':'speaker','muted':True}, {'type':'audio_source','fade_in':1},
])
def test_invalid_patch_does_not_change_saved_state(op):
    spec = saved(); before = copy.deepcopy(spec)
    with pytest.raises(EditValidationError): prepare_saved_edit(SOURCES, spec, op)
    assert spec == before


@pytest.mark.parametrize('path', ['/private/input.mp4','https://example.invalid/video','asset:'+B])
def test_mismatched_or_nonportable_source_is_rejected(path):
    spec = saved(); spec['sources'][0]['path'] = path
    with pytest.raises(EditValidationError): prepare_saved_edit(SOURCES, spec)


@pytest.mark.parametrize('codec,expected',[('aac','stream_reported'),(None,'no_stream_in_metadata'),('missing','unreported')])
def test_saved_read_distinguishes_controls_from_audio_presence_and_measurements(codec,expected):
    sources=copy.deepcopy(SOURCES)
    if codec=='missing':sources[0]['media'].pop('audio_codec')
    else:sources[0]['media']['audio_codec']=codec
    spec=saved();before=copy.deepcopy(spec)
    result=prepare_saved_edit(sources,spec)
    assert result['resolved']['audio_mix']['source_audio']==spec['audio_mix']['source_audio']
    assert result['resolved']['source_audio_availability']=={'speaker':expected}
    assert result['resolved']['loudness'] is None
    assert result['resolved']['loudness_status']=='not_measured'
    assert spec==before


REF_B = '00000000-0000-4000-8000-000000000032'
VIDEO_20S = [{'source_id':'speaker','asset_id':A,'media':{'duration_ms':20000,'width':640,'height':360,'audio_codec':'aac'}}]
AUDIO_10S = [{'asset_id':B,'media':{'duration_ms':10000,'audio_codec':'pcm_s16le','sample_rate':48000,'channels':1}}]


def _add_op(**overrides):
    track = {'id':'narration','kind':'voiceover','asset_id':B,'reference_id':REF_B,
             'at_ms':10000,'source_from_ms':2000,'source_to_ms':8000,
             'gain_db':-6,'muted':False,'fade_in_ms':250,'fade_out_ms':250}
    track.update(overrides)
    return {'type':'audio_track_add','track':track}


def test_audio_track_add_validates_places_and_undoes_without_touching_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec = saved(); before = copy.deepcopy(spec)
    checked = prepare_saved_edit(VIDEO_20S, spec, _add_op(), audio_assets=AUDIO_10S)
    assert spec == before and not list(tmp_path.iterdir())
    assert checked['changes'] is True and checked['changed_fields'] == ['audio_mix']
    assert checked['current_undo_remaining'] == 0
    assert checked['projected_resolved']['undo_remaining'] == 1
    assert checked['projected_resolved']['track_count'] == 1
    expected_track = {'id':'narration','kind':'voiceover','path':f'asset:{B}',
        'at':'0:00:10.000','source_from':'0:00:02.000','source_to':'0:00:08.000',
        'gain_db':-6,'muted':False,'loop':False,'fade_in':0.25,'fade_out':0.25,'ducking':None}
    assert checked['candidate_spec']['audio_mix']['tracks'] == [expected_track]
    assert checked['candidate_spec']['audio_mix']['source_audio'] == before['audio_mix']['source_audio']
    assert checked['candidate_spec']['sources'] == before['sources']
    resolved_track = checked['projected_resolved']['audio_mix']['tracks'][0]
    assert resolved_track['placed_range']['from']['text'] == '0:00:10.000'
    assert resolved_track['placed_range']['to']['text'] == '0:00:16.000'
    assert resolved_track['source_range']['from']['text'] == '0:00:02.000'
    assert resolved_track['source_range']['to']['text'] == '0:00:08.000'
    assert resolved_track['clipped_at_result_end'] is False
    assert resolved_track['media']['codec'] == 'pcm_s16le'
    # Null source_to_ms uses full audio asset duration and clips cleanly at video end.
    to_end = prepare_saved_edit(VIDEO_20S, spec, _add_op(at_ms=15000, source_from_ms=2000, source_to_ms=None), audio_assets=AUDIO_10S)
    assert to_end['candidate_spec']['audio_mix']['tracks'][0]['source_to'] is None
    assert to_end['projected_resolved']['audio_mix']['tracks'][0]['placed_range']['to']['text'] == '0:00:20.000'
    assert to_end['projected_resolved']['audio_mix']['tracks'][0]['clipped_at_result_end'] is True
    # Whole-command undo restores the exact prior mix.
    undone = prepare_saved_edit(VIDEO_20S, checked['candidate_spec'], {'type':'undo'}, audio_assets=AUDIO_10S)
    assert undone['changes'] is True and undone['changed_fields'] == ['audio_mix']
    assert undone['candidate_spec'] == before
    assert undone['projected_resolved']['track_count'] == 0
    assert undone['projected_resolved']['undo_remaining'] == 0


def test_audio_track_add_rejects_scene_field_as_unsupported():
    spec = saved()
    with pytest.raises(EditValidationError) as exc:
        prepare_saved_edit(VIDEO_20S, spec, _add_op(scene='scene_1'), audio_assets=AUDIO_10S)
    assert exc.value.code == 'unsupported_feature'


def test_audio_track_add_supports_layered_multi_track_looping_ducking_and_repeated_assets():
    spec = saved()
    c_id = '00000000-0000-4000-8000-000000000023'
    ref_c = '00000000-0000-4000-8000-000000000033'
    audio_assets = [
        *AUDIO_10S,
        {'asset_id': c_id, 'media': {'duration_ms': 4000, 'audio_codec': 'pcm_s16le', 'sample_rate': 48000, 'channels': 2}},
    ]
    # Add first voiceover, then repeated-asset second overlapping voiceover.
    r1 = prepare_saved_edit(VIDEO_20S, spec, _add_op(id='vo_1', at_ms=1000, source_from_ms=0, source_to_ms=4000), audio_assets=audio_assets)
    r2 = prepare_saved_edit(VIDEO_20S, r1['candidate_spec'], _add_op(id='vo_2', at_ms=3000, source_from_ms=2000, source_to_ms=7000, gain_db=-9), audio_assets=audio_assets)
    assert r2['projected_resolved']['track_count'] == 2
    # Duplicate id still rejected as invalid_edit.
    with pytest.raises(EditValidationError) as dup:
        prepare_saved_edit(VIDEO_20S, r2['candidate_spec'], _add_op(id='vo_1'), audio_assets=audio_assets)
    assert dup.value.code == 'invalid_edit'
    # Add looping music bed ducking under source + vo_1 with fade longer than 4s source clip (valid because loop=True spans 20s!).
    r3 = prepare_saved_edit(
        VIDEO_20S, r2['candidate_spec'],
        _add_op(id='bed', kind='music', asset_id=c_id, reference_id=ref_c, at_ms=0, source_from_ms=0, source_to_ms=4000,
                gain_db=-12, fade_in_ms=5000, fade_out_ms=6000, loop=True, ducking={'under': ['source', 'vo_1'], 'preset': 'speech'}),
        audio_assets=audio_assets,
    )
    assert r3['projected_resolved']['track_count'] == 3
    bed_spec = r3['candidate_spec']['audio_mix']['tracks'][2]
    assert bed_spec['loop'] is True
    assert bed_spec['ducking'] == {'under': ['source', 'vo_1'], 'preset': 'speech'}
    bed_res = r3['projected_resolved']['audio_mix']['tracks'][2]
    assert bed_res['placed_range']['to']['text'] == '0:00:20.000'
    assert bed_res['loop_count'] == 5.0
    # Self-ducking and unknown sidechain rejected.
    with pytest.raises(EditValidationError) as self_duck:
        prepare_saved_edit(VIDEO_20S, r3['candidate_spec'], _add_op(id='extra', ducking={'under': ['extra'], 'preset': 'speech'}), audio_assets=audio_assets)
    assert self_duck.value.code == 'invalid_edit'
    with pytest.raises(EditValidationError) as missing_duck:
        prepare_saved_edit(VIDEO_20S, r3['candidate_spec'], _add_op(id='extra', ducking={'under': ['does_not_exist'], 'preset': 'speech'}), audio_assets=audio_assets)
    assert missing_duck.value.code == 'invalid_edit'
    # 32-track ceiling: 33rd track rejected as invalid_edit.
    cur = spec
    for i in range(32):
        cur = prepare_saved_edit(VIDEO_20S, cur, _add_op(id=f't{i}', at_ms=0, source_from_ms=0, source_to_ms=1000, fade_in_ms=0, fade_out_ms=0), audio_assets=AUDIO_10S)['candidate_spec']
    assert len(cur['audio_mix']['tracks']) == 32
    with pytest.raises(EditValidationError) as over_cap:
        prepare_saved_edit(VIDEO_20S, cur, _add_op(id='t32', at_ms=0, source_from_ms=0, source_to_ms=1000, fade_in_ms=0, fade_out_ms=0), audio_assets=AUDIO_10S)
    assert over_cap.value.code == 'invalid_edit'


@pytest.mark.parametrize('op', [
    {'type':'audio_track_add'},
    {'type':'audio_track_add','track':'not-an-object'},
    {'type':'audio_track_add','track':{},'extra':True},
    _add_op(id='source'),
    _add_op(id=''),
    _add_op(id='bad id'),
    _add_op(kind='sfx'),
    _add_op(asset_id='not-a-uuid'),
    _add_op(reference_id='not-a-uuid'),
    _add_op(at_ms=-1),
    _add_op(at_ms=10.5),
    _add_op(at_ms=True),
    _add_op(at_ms=20000),
    _add_op(source_from_ms=-1),
    _add_op(source_from_ms=8000, source_to_ms=8000),
    _add_op(source_from_ms=9000, source_to_ms=8000),
    _add_op(source_to_ms=11000),
    _add_op(source_from_ms=10000, source_to_ms=None),
    _add_op(gain_db=25),
    _add_op(gain_db=-61),
    _add_op(gain_db=float('nan')),
    _add_op(gain_db=True),
    _add_op(muted=0),
    _add_op(fade_in_ms=-1),
    _add_op(fade_in_ms=7000),
    _add_op(fade_out_ms=7000),
    _add_op(fade_in_ms=250.5),
    _add_op(path='/local/file.wav'),
])
def test_audio_track_add_rejects_invalid_fields_and_bounds(op):
    spec = saved(); before = copy.deepcopy(spec)
    with pytest.raises(EditValidationError) as exc:
        prepare_saved_edit(VIDEO_20S, spec, op, audio_assets=AUDIO_10S)
    assert exc.value.code == 'invalid_edit'
    assert spec == before


def test_audio_track_add_requires_pinned_audio_asset_metadata():
    spec = saved()
    with pytest.raises(EditValidationError) as exc:
        prepare_saved_edit(VIDEO_20S, spec, _add_op(), audio_assets=[])
    assert exc.value.code == 'invalid_edit'


@pytest.mark.parametrize('audio_ms,overrides,should_pass', [
    (10000, {'source_from_ms':0,'source_to_ms':10000,'at_ms':0,'fade_in_ms':0,'fade_out_ms':0}, True),
    (10000, {'source_from_ms':0,'source_to_ms':10001,'at_ms':0,'fade_in_ms':0,'fade_out_ms':0}, False),
    (16000, {'source_from_ms':0,'source_to_ms':16001,'at_ms':0,'fade_in_ms':0,'fade_out_ms':0}, False),
    (10000, {'at_ms':10000,'source_from_ms':2000,'source_to_ms':8000,'fade_in_ms':6000,'fade_out_ms':0}, True),
    (10000, {'at_ms':10000,'source_from_ms':2000,'source_to_ms':8000,'fade_in_ms':6001,'fade_out_ms':0}, False),
    (10000, {'at_ms':10000,'source_from_ms':2000,'source_to_ms':8000,'fade_in_ms':0,'fade_out_ms':6001}, False),
    (16000, {'at_ms':0,'source_from_ms':0,'source_to_ms':16000,'fade_in_ms':16001,'fade_out_ms':0}, False),
    (10000, {'at_ms':19999,'source_from_ms':0,'source_to_ms':5000,'fade_in_ms':1,'fade_out_ms':1}, True),
    (10000, {'at_ms':19999,'source_from_ms':0,'source_to_ms':5000,'fade_in_ms':2,'fade_out_ms':0}, False),
])
def test_audio_track_add_enforces_exact_integer_ms_bounds_without_float_slack(audio_ms, overrides, should_pass):
    spec = saved()
    audio = [{'asset_id':B,'media':{'duration_ms':audio_ms,'audio_codec':'pcm_s16le','sample_rate':48000,'channels':1}}]
    if should_pass:
        checked = prepare_saved_edit(VIDEO_20S, spec, _add_op(**overrides), audio_assets=audio)
        assert checked['changes'] is True
    else:
        with pytest.raises(EditValidationError) as exc:
            prepare_saved_edit(VIDEO_20S, spec, _add_op(**overrides), audio_assets=audio)
        assert exc.value.code == 'invalid_edit'


def test_trim_on_placed_track_enforces_exact_integer_ms_bounds():
    spec = saved()
    added = prepare_saved_edit(VIDEO_20S, spec, _add_op(at_ms=10000, source_from_ms=2000, source_to_ms=8000, fade_in_ms=2000, fade_out_ms=0), audio_assets=AUDIO_10S)['candidate_spec']
    # Trimming to 12000ms leaves placed_ms=2000ms -> fade_in_ms=2000 passes cleanly.
    ok = prepare_saved_edit(VIDEO_20S, added, {'type':'trim','source_id':'speaker','time_space':'source_result','from_ms':0,'to_ms':12000}, audio_assets=AUDIO_10S)
    assert ok['projected_resolved']['result_duration_ms'] == 12000
    # Trimming to 11999ms leaves placed_ms=1999ms -> fade_in_ms=2000 rejected with exact ms bound (no +1ms float slack) and trim field.
    with pytest.raises(EditValidationError) as exc:
        prepare_saved_edit(VIDEO_20S, added, {'type':'trim','source_id':'speaker','time_space':'source_result','from_ms':0,'to_ms':11999}, audio_assets=AUDIO_10S)
    assert exc.value.code == 'invalid_edit'
    assert exc.value.field == 'operation.to_ms'


def test_negative_zero_gain_db_is_canonicalized_across_audio_operations():
    import json
    spec = saved()
    spec['audio_mix']['source_audio']['gain_db'] = 0
    src_noop = prepare_saved_edit(VIDEO_20S, spec, {'type': 'audio_source', 'gain_db': -0.0})
    assert src_noop['changes'] is False
    assert '"-0.0"' not in json.dumps(src_noop['candidate_spec'])

    added = prepare_saved_edit(VIDEO_20S, spec, _add_op(gain_db=-0.0), audio_assets=AUDIO_10S)
    assert added['changes'] is True
    assert '"-0.0"' not in json.dumps(added['candidate_spec'])

    upd_noop = prepare_saved_edit(
        VIDEO_20S, added['candidate_spec'],
        {'type': 'audio_track_update', 'track_id': 'narration', 'patch': {'gain_db': -0.0}},
        audio_assets=AUDIO_10S,
    )
    assert upd_noop['changes'] is False
    assert '"-0.0"' not in json.dumps(upd_noop['candidate_spec'])


def test_audio_source_fades_and_trim_fade_bounds():
    spec = saved()
    patched = prepare_saved_edit(VIDEO_20S, spec, {'type': 'audio_source', 'fade_in_ms': 1500, 'fade_out_ms': 2500})
    assert patched['changes'] is True
    assert patched['candidate_spec']['audio_mix']['source_audio']['fade_in'] == 1.5
    assert patched['candidate_spec']['audio_mix']['source_audio']['fade_out'] == 2.5
    # Exact no-op preserves revision stack.
    noop = prepare_saved_edit(VIDEO_20S, patched['candidate_spec'], {'type': 'audio_source', 'fade_in_ms': 1500})
    assert noop['changes'] is False and noop['changed_fields'] == []
    # Overrunning result duration fails with exact ms bound.
    with pytest.raises(EditValidationError) as over:
        prepare_saved_edit(VIDEO_20S, spec, {'type': 'audio_source', 'fade_in_ms': 20001})
    assert over.value.code == 'invalid_edit'
    # Trimming shorter than source_audio fade_out fails cleanly.
    with pytest.raises(EditValidationError) as trim_over:
        prepare_saved_edit(VIDEO_20S, patched['candidate_spec'], {'type': 'trim', 'source_id': 'speaker', 'time_space': 'source_result', 'from_ms': 0, 'to_ms': 2000})
    assert trim_over.value.code == 'invalid_edit'


def test_audio_track_update_and_remove_with_ducking_cycles_and_undo():
    spec = saved()
    r1 = prepare_saved_edit(VIDEO_20S, spec, _add_op(id='vo_1', at_ms=2000, source_from_ms=0, source_to_ms=4000, fade_in_ms=200, fade_out_ms=200), audio_assets=AUDIO_10S)['candidate_spec']
    r2 = prepare_saved_edit(VIDEO_20S, r1, _add_op(id='bed', kind='music', at_ms=0, source_from_ms=0, source_to_ms=4000, fade_in_ms=5000, fade_out_ms=500, loop=True, ducking={'under': ['source', 'vo_1'], 'preset': 'speech'}), audio_assets=AUDIO_10S)['candidate_spec']

    # Update move/re-trim/gain/mute/fades/ducking in place.
    u1 = prepare_saved_edit(VIDEO_20S, r2, {'type': 'audio_track_update', 'track_id': 'vo_1', 'patch': {'at_ms': 3000, 'source_from_ms': 1000, 'source_to_ms': 5000, 'gain_db': -3, 'fade_in_ms': 400}}, audio_assets=AUDIO_10S)
    assert u1['changes'] is True and u1['changed_fields'] == ['audio_mix']
    vo_upd = u1['candidate_spec']['audio_mix']['tracks'][0]
    assert vo_upd['at'] == '0:00:03.000' and vo_upd['source_from'] == '0:00:01.000' and vo_upd['source_to'] == '0:00:05.000' and vo_upd['gain_db'] == -3 and vo_upd['fade_in'] == 0.4
    # Exact no-op produces changes=False.
    u_noop = prepare_saved_edit(VIDEO_20S, u1['candidate_spec'], {'type': 'audio_track_update', 'track_id': 'vo_1', 'patch': {'gain_db': -3}}, audio_assets=AUDIO_10S)
    assert u_noop['changes'] is False and u_noop['changed_fields'] == []

    # Toggling loop=False on `bed` fails because fade_in=5000ms exceeds 4000ms non-looping clip!
    with pytest.raises(EditValidationError) as loop_fade:
        prepare_saved_edit(VIDEO_20S, u1['candidate_spec'], {'type': 'audio_track_update', 'track_id': 'bed', 'patch': {'loop': False}}, audio_assets=AUDIO_10S)
    assert loop_fade.value.code == 'invalid_edit'

    # Ducking cycle (bed -> vo_1, now vo_1 -> bed) fails as invalid_edit.
    with pytest.raises(EditValidationError) as cyc:
        prepare_saved_edit(VIDEO_20S, u1['candidate_spec'], {'type': 'audio_track_update', 'track_id': 'vo_1', 'patch': {'ducking': {'under': ['bed'], 'preset': 'speech'}}}, audio_assets=AUDIO_10S)
    assert cyc.value.code == 'invalid_edit'

    # Scene in update patch fails as unsupported_feature.
    with pytest.raises(EditValidationError) as scene_upd:
        prepare_saved_edit(VIDEO_20S, u1['candidate_spec'], {'type': 'audio_track_update', 'track_id': 'vo_1', 'patch': {'scene': 's1'}}, audio_assets=AUDIO_10S)
    assert scene_upd.value.code == 'unsupported_feature'

    # Removing `vo_1` while `bed` still ducks under `vo_1` fails as invalid_edit.
    with pytest.raises(EditValidationError) as dangling:
        prepare_saved_edit(VIDEO_20S, u1['candidate_spec'], {'type': 'audio_track_remove', 'track_id': 'vo_1'}, audio_assets=AUDIO_10S)
    assert dangling.value.code == 'invalid_edit'

    # Update `bed` ducking to remove `vo_1`, then remove `vo_1` cleanly and undo!
    u2 = prepare_saved_edit(VIDEO_20S, u1['candidate_spec'], {'type': 'audio_track_update', 'track_id': 'bed', 'patch': {'ducking': {'under': ['source'], 'preset': 'speech'}}}, audio_assets=AUDIO_10S)
    rem = prepare_saved_edit(VIDEO_20S, u2['candidate_spec'], {'type': 'audio_track_remove', 'track_id': 'vo_1'}, audio_assets=AUDIO_10S)
    assert rem['changes'] is True and rem['projected_resolved']['track_count'] == 1
    assert [t['id'] for t in rem['candidate_spec']['audio_mix']['tracks']] == ['bed']
    undone = prepare_saved_edit(VIDEO_20S, rem['candidate_spec'], {'type': 'undo'}, audio_assets=AUDIO_10S)
    assert undone['candidate_spec'] == u2['candidate_spec']
    assert [t['id'] for t in undone['candidate_spec']['audio_mix']['tracks']] == ['vo_1', 'bed']

    # Unknown track_id on update/remove fails as invalid_edit.
    for op in ({'type': 'audio_track_update', 'track_id': 'missing', 'patch': {'muted': True}}, {'type': 'audio_track_remove', 'track_id': 'missing'}):
        with pytest.raises(EditValidationError) as exc:
            prepare_saved_edit(VIDEO_20S, r2, op, audio_assets=AUDIO_10S)
        assert exc.value.code == 'invalid_edit'


def test_audio_mastering_set_update_noop_clear_undo_and_bounds():
    base = empty_spec([{'id': 'speaker', 'path': f'asset:{A}'}])

    # Setting audio_mix.mastering for the first time requires target_lufs.
    for op in (
        {'type': 'audio_mastering'},
        {'type': 'audio_mastering', 'mode': 'dynamic'},
        {'type': 'audio_mastering', 'true_peak_dbtp': -1.5},
        {'type': 'audio_mastering', 'clear': False},
        {'type': 'audio_mastering', 'clear': True, 'target_lufs': -14},
        {'type': 'audio_mastering', 'target_lufs': -80},
        {'type': 'audio_mastering', 'target_lufs': -2},
        {'type': 'audio_mastering', 'target_lufs': True},
        {'type': 'audio_mastering', 'target_lufs': -14, 'true_peak_dbtp': -10},
        {'type': 'audio_mastering', 'target_lufs': -14, 'true_peak_dbtp': 0.5},
        {'type': 'audio_mastering', 'target_lufs': -14, 'mode': 'loudnorm'},
        {'type': 'audio_mastering', 'target_lufs': -14, 'extra': 1},
    ):
        with pytest.raises(EditValidationError) as exc:
            prepare_saved_edit(VIDEO_20S, base, op)
        assert exc.value.code == 'invalid_edit', op

    # Clearing when already unset is a clean no-op with zero journal entries.
    noop_clear = prepare_saved_edit(VIDEO_20S, base, {'type': 'audio_mastering', 'clear': True})
    assert noop_clear['changes'] is False
    assert noop_clear['changed_fields'] == []
    assert noop_clear['candidate_spec'] == base
    assert 'mastering' not in noop_clear['candidate_spec']['audio_mix']

    # First set with only target_lufs fills defaults (-1.5 dBTP, linear).
    m1 = prepare_saved_edit(VIDEO_20S, base, {'type': 'audio_mastering', 'target_lufs': -16})
    assert m1['changes'] is True
    assert m1['changed_fields'] == ['audio_mix']
    assert m1['candidate_spec']['audio_mix']['mastering'] == {'target_lufs': -16, 'true_peak_dbtp': -1.5, 'mode': 'linear'}
    assert m1['projected_resolved']['audio_mix']['mastering'] == {'target_lufs': -16.0, 'true_peak_dbtp': -1.5, 'mode': 'linear'}
    assert m1['candidate_spec']['revisions'][-1]['command'] == 'audio mastering'

    # Partial update changes only supplied fields and normalizes -0.0 true_peak_dbtp.
    m2 = prepare_saved_edit(VIDEO_20S, m1['candidate_spec'], {'type': 'audio_mastering', 'mode': 'dynamic', 'true_peak_dbtp': -0.0})
    assert m2['changes'] is True
    assert m2['candidate_spec']['audio_mix']['mastering'] == {'target_lufs': -16, 'true_peak_dbtp': 0.0, 'mode': 'dynamic'}

    # Re-sending identical mastering settings (even int vs float) is a clean no-op.
    m_noop = prepare_saved_edit(VIDEO_20S, m2['candidate_spec'], {'type': 'audio_mastering', 'target_lufs': -16.0, 'true_peak_dbtp': 0, 'mode': 'dynamic'})
    assert m_noop['changes'] is False
    assert m_noop['changed_fields'] == []
    assert m_noop['candidate_spec'] == m2['candidate_spec']

    # Coexistence: audio_source preserves saved mastering.
    src_after = prepare_saved_edit(VIDEO_20S, m2['candidate_spec'], {'type': 'audio_source', 'gain_db': -3})
    assert src_after['candidate_spec']['audio_mix']['mastering'] == m2['candidate_spec']['audio_mix']['mastering']

    # Clear removes mastering key completely and undo restores it.
    cleared = prepare_saved_edit(VIDEO_20S, m2['candidate_spec'], {'type': 'audio_mastering', 'clear': True})
    assert cleared['changes'] is True
    assert cleared['changed_fields'] == ['audio_mix']
    assert 'mastering' not in cleared['candidate_spec']['audio_mix']
    assert 'mastering' not in cleared['projected_resolved']['audio_mix']

    undone = prepare_saved_edit(VIDEO_20S, cleared['candidate_spec'], {'type': 'undo'})
    assert undone['candidate_spec'] == m2['candidate_spec']
    assert undone['projected_resolved']['audio_mix']['mastering'] == {'target_lufs': -16.0, 'true_peak_dbtp': 0.0, 'mode': 'dynamic'}


def test_join_preserves_mastering_and_fixed_track_and_undo():
    def edit(spec, op):
        return prepare_saved_edit(VIDEO_20S, spec, op, audio_assets=AUDIO_10S)['candidate_spec']

    spec = edit(saved(), _add_op())
    spec = edit(spec, dict(type='audio_mastering', target_lufs=-14, true_peak_dbtp=-1.5, mode='dynamic'))
    clips = [dict(clip_id=name, selection=dict(source_id='speaker', time_space='source_result',
                                               from_ms=start, to_ms=end))
             for name, start, end in [('a', 0, 8000), ('b', 10000, 20000)]]
    joined = edit(spec, dict(type='join', clips=clips))
    assert joined['audio_mix'] == spec['audio_mix']
    assert edit(joined, dict(type='undo')) == spec
    with pytest.raises(EditValidationError):
        edit(joined, dict(type='join', clips=[{'clip_id': 'a'}]))
