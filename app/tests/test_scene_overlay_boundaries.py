"""Scene-local overlay ranges must not depend on global subtraction noise."""
from copy import deepcopy
import json
import math

from click.testing import CliRunner
import pytest

from moviestar.cli import cli, _scene_overlay_timing_preview
from moviestar.project import save_project
from moviestar.resolved import resolve_project, resolve_overlays
from moviestar.spec import save_spec, load_spec, parse_timecode_string
from tests.test_spatial_captions import caption_project
from tests.test_spatial_captions import _frame, _caption


def project_with_prefix(caption_project, count, prefix_to='0:00:00.110'):
    spec, project = caption_project
    original = spec['composition'][0]
    prefix=[]
    for i in range(count):
        scene=deepcopy(original); scene.update(id=f'prefix_{i}', name=f'prefix_{i}')
        scene['slots'][0]['source_to']=prefix_to
        prefix.append(scene)
    scene=spec['composition'][1]
    scene['slots'][0]['source_to']='0:00:01.900'
    spec['composition']=[*prefix, scene]
    spec['spatial']['scenes']={'second':spec['spatial']['scenes']['second']}
    spec['overlays']=[]
    return spec, project


def overlay(kind, start='0:00:00.000', end='0:00:01.900'):
    item={'id':'label','text':'Exact scene label','kind':kind,'track':'captions',
          'position':{},'style':{}}
    if kind=='manual': item['timing']={'space':'scene','scene':'second','from':start,'to':end}
    else: item.update(scene='second', **{'from':start,'to':end})
    return item


@pytest.mark.parametrize('count',[1,20,501])
@pytest.mark.parametrize('kind',['manual','caption'])
def test_exact_scene_end_survives_accumulated_prefix_and_reload(caption_project, tmp_path, count, kind):
    spec, project=project_with_prefix(caption_project,count)
    spec['overlays']=[overlay(kind)]
    save_spec(spec,cwd=tmp_path)
    loaded=load_spec(tmp_path)
    timeline=resolve_project(project,loaded)
    state=resolve_overlays(timeline,loaded['overlays'])
    assert state.clipped==()
    record,=state.records
    assert record['resolved_timing']['visibility']=='visible'
    scene=timeline.spans[-1]
    last_sample=scene.scene_start_s+1.8
    assert parse_timecode_string(record['from'],'from') <= last_sample < parse_timecode_string(record['to'],'to')
    assert parse_timecode_string(record['to'],'to')==pytest.approx(scene.scene_end_s,abs=1e-10,rel=0)
    _, view, warnings=_scene_overlay_timing_preview(project,spec,scene_ref='second',from_tc='0',to_tc='1.9',command='test')
    assert warnings==[]
    assert view['visibility']=='visible'


@pytest.mark.parametrize('kind',['manual','caption'])
@pytest.mark.parametrize('count,prefix',[(1,'0:00:00.110'),(20,'0:00:00.400')])
@pytest.mark.parametrize('start,end,renders',[
    ('0:00:00.000','0:00:01.901',True),
    ('0:00:01.900','0:00:02.000',False),
    ('0:00:02.000','0:00:02.100',False),
])
def test_true_clipping_and_half_open_end_remain_exact(caption_project,kind,start,end,renders,count,prefix):
    spec,project=project_with_prefix(caption_project,count,prefix)
    state=resolve_overlays(resolve_project(project,spec),[overlay(kind,start,end)])
    issue,=state.clipped
    assert issue['renders'] is renders
    assert issue['visible_to_s']==1.9
    assert bool(state.records) is renders
    if not renders: assert issue['visible_from_s']==1.9
    _,view,warnings=_scene_overlay_timing_preview(project,spec,scene_ref='second',from_tc=start,to_tc=end,command='test')
    assert len(warnings)==1
    assert warnings[0]['renders'] is renders
    assert view['visibility']==('clipped' if renders else 'outside_scene')


@pytest.mark.parametrize('kind',['manual','caption'])
def test_cli_add_edit_reorder_and_undo_keep_exact_boundary(caption_project,tmp_path,monkeypatch,kind):
    spec,project=project_with_prefix(caption_project,1)
    save_spec(spec,cwd=tmp_path);save_project(project,cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    def invoke(*args):
        result=CliRunner().invoke(cli,list(args));assert result.exit_code==0,result.output
        return json.loads(result.stdout)
    def unclipped(result):
        assert not any(w['code']=='overlay_scene_range_clipped' for w in result.get('warnings',[]))
        assert not result.get('overlays_clipped')
    if kind=='manual':
        unclipped(invoke('overlays','add','--text','Exact scene label','--from','0','--to','1.9','--scene','second'))
    else:
        srt=tmp_path/'captions.srt';srt.write_text('1\n00:00:00,000 --> 00:00:01,900\nExact scene label\n')
        unclipped(invoke('captions','import',str(srt),'--scene','second'))
    saved=load_spec(tmp_path)
    for order,duration in [(['second','prefix_0'],1.9),(['prefix_0','second'],1.899)]:
        document={'canvas':'640x360','scenes':[]}
        for name in order:
            document['scenes'].append({'id':name,'name':name,'layout':'single',
                'slots':[{'slot':'main','source':'camera','from':0,'to':duration if name=='second' else .11}]})
        path=tmp_path/'scenes.json';path.write_text(json.dumps(document))
        before=(tmp_path/'moviestar/spec.json').read_bytes()
        dry=invoke('scenes','set',str(path),'--dry-run')
        assert (tmp_path/'moviestar/spec.json').read_bytes()==before
        actual=invoke('scenes','set',str(path))
        assert actual.get('overlays_clipped')==dry.get('overlays_clipped')
        if duration==1.9: unclipped(actual)
        else: assert actual['overlays_clipped'][0]['renders']
        unclipped(invoke('undo'))
        restored=load_spec(tmp_path)
        assert restored['overlays']==saved['overlays']
        assert restored['composition']==saved['composition']


@pytest.mark.parametrize('kind',['manual','caption'])
def test_paced_scene_uses_its_full_local_result_duration(caption_project,kind):
    spec,project=project_with_prefix(caption_project,1)
    spec['composition'][-1]['slots'][0]['source_to']='0:00:01.500'
    spec['motion']={'version':1,'scenes':[{'scene':'second','scene_id':'second','slots':[
        {'slot':'main','camera':[],'pacing':[{'id':'hold','mode':'hold','at':'0:00:00.500',
         'space':'source-local','duration':'0:00:00.400'}]}]}]}
    timeline=resolve_project(project,spec)
    assert [s.scene_local_to_s for s in timeline.spans if s.scene_id=='second']==[.5,.9,1.9]
    state=resolve_overlays(timeline,[overlay(kind)])
    assert not state.clipped
    assert state.records[0]['resolved_timing']['visibility']=='visible'
    assert not _scene_overlay_timing_preview(project,spec,scene_ref='second',from_tc='0',to_tc='1.9',command='test')[2]


def test_caption_is_present_on_every_valid_sample_but_not_at_next_scene(caption_project):
    spec,project=project_with_prefix(caption_project,1)
    spec['overlays']=[overlay('caption')]
    tail=deepcopy(spec['composition'][0]);tail.update(id='tail',name='tail')
    spec['composition'].append(tail)
    spec['spatial']['scenes']['tail']={'layout':{'children':[]}}
    timeline=resolve_project(project,spec);scene=timeline.spans[1]
    first=math.ceil(scene.scene_start_s*timeline.output_fps)
    stop=math.ceil(scene.scene_end_s*timeline.output_fps)
    for frame in range(first,stop):
        assert _caption(_frame(spec,project,frame/timeline.output_fps))['caption']['text']=='Exact scene label'
    assert _frame(spec,project,scene.scene_end_s)['scene_id']=='tail'
