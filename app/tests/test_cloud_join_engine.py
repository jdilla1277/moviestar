"""The existing engine bridge admits joins, not a second Cloud resolver."""
import copy
import pytest
from moviestar.edit_validation import prepare_initial_edit, EditValidationError
from moviestar.saved_edit_validation import prepare_saved_edit

SOURCES=[dict(source_id=s,asset_id=f'00000000-0000-4000-8000-00000000002{i}',
              media=dict(duration_ms=60000,width=320,height=180,audio_codec='aac')) for i,s in enumerate('abc',1)]

def join():
    def clip(cid,s,a,b):return dict(clip_id=cid,selection=dict(source_id=s,time_space='source_result',from_ms=a,to_ms=b))
    return dict(type='join',clips=[clip('opening','a',0,10000),clip('broll','b',0,4000),clip('detail','c',0,3000),clip('closing','a',30000,33000)])


def test_customer_producible_join_reopen_reorder_and_atomic_undo_no_io(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    baseline=prepare_initial_edit(SOURCES)
    proposed=prepare_initial_edit(SOURCES,join())
    candidate=proposed['candidate_spec'];resolved=proposed['projected_resolved']
    assert [c['clip_id'] for c in resolved['clips']]==['opening','broll','detail','closing']
    assert resolved['result_duration_ms']==20000
    assert resolved['active_source_ids']==['a','b','c']
    assert resolved['undo_remaining']==1
    assert prepare_saved_edit(SOURCES,candidate)['resolved']==resolved
    changed=prepare_saved_edit(SOURCES,candidate,dict(type='join',clips=[{'clip_id':s} for s in ['broll','opening','detail','closing']]))
    assert changed['projected_resolved']['clips'][1]['result_range_ms']==[4000,14000]
    assert changed['projected_resolved']['undo_remaining']==2
    restored=prepare_saved_edit(SOURCES,changed['candidate_spec'],{'type':'undo'})
    assert restored['candidate_spec']==candidate
    initial=prepare_saved_edit(SOURCES,candidate,{'type':'undo'})
    assert initial['candidate_spec']==baseline['spec']
    assert initial['projected_resolved']['result_duration_ms'] is None
    assert not list(tmp_path.iterdir())


def test_reorder_noop_preserves_journal_and_all_saved_fields():
    s=prepare_initial_edit(SOURCES,join())['candidate_spec'];before=copy.deepcopy(s)
    same=prepare_saved_edit(SOURCES,s,dict(type='join',clips=[{'clip_id':s} for s in ['opening','broll','detail','closing']]))
    assert same['candidate_spec']==before and same['changes'] is False
    assert same['changed_fields']==[] and s==before


def test_join_shortening_rejects_invalid_mix_before_returning_candidate():
    s=prepare_initial_edit(SOURCES,join())['candidate_spec'];s['audio_mix']['source_audio']['fade_in']=10
    before=copy.deepcopy(s)
    with pytest.raises(EditValidationError):prepare_saved_edit(SOURCES,s,dict(type='join',clips=[{'clip_id':'detail'}]))
    assert s==before


def test_join_plan_reports_source_spans_and_changed_joins_without_media():
    first=prepare_initial_edit(SOURCES,join())
    assert first['plan']['before']==[]
    assert first['plan']['after']==first['projected_resolved']['clips']
    assert first['plan']['review_at_ms']==[10000,14000,17000]
    spec=first['candidate_spec']
    reorder=prepare_saved_edit(SOURCES,spec,dict(type='join',clips=[{'clip_id':i} for i in ['broll','opening','detail','closing']]))
    assert reorder['plan']['before']==first['plan']['after']
    assert reorder['plan']['review_at_ms']==[4000,14000]
    assert reorder['plan']['audio_routing']=={'mode':'per_clip','source_id':None,'mix_controls_changed':False}
    assert 'audio_mix' in reorder['plan']['preserved_fields']


def test_ready_source_count_is_not_a_separate_product_cap():
    sources=[dict(source_id=f's{i}',asset_id=f'00000000-0000-4000-8000-{i:012d}',media=dict(duration_ms=60000,width=320,height=180,audio_codec='aac')) for i in range(17)]
    result=prepare_initial_edit(sources,dict(type='join',clips=[dict(clip_id='opening',selection=dict(source_id='s16',time_space='source_result',from_ms=0,to_ms=1000))]))
    assert len(result['candidate_spec']['sources'])==17
    assert result['projected_resolved']['result_duration_ms']==1000


def test_remove_six_seconds_from_one_video_and_undo():
    sources = copy.deepcopy(SOURCES[:1])
    sources[0]['media']['duration_ms'] = 52000
    baseline = prepare_initial_edit(sources)
    operation = dict(type='join', clips=[
        dict(clip_id=name, selection=dict(source_id='a', time_space='source_result',
                                          from_ms=start, to_ms=end))
        for name, start, end in [('before', 0, 3000), ('after', 9000, 52000)]
    ])
    edit = prepare_initial_edit(sources, operation)
    reopened = prepare_saved_edit(sources, edit['candidate_spec'])['resolved']
    assert reopened['result_duration_ms'] == 46000
    assert reopened['active_source_ids'] == ['a']
    assert [span['result_range_ms'] for span in reopened['routing']] == [[0, 3000], [3000, 46000]]
    assert [span['source_slices_ms'] for span in reopened['routing']] == [[[0, 3000]], [[9000, 52000]]]
    assert prepare_saved_edit(sources, edit['candidate_spec'], {'type': 'undo'})['candidate_spec'] == baseline['spec']
