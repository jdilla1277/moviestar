"""Released layout capabilities expressed with spatial primitives."""
from copy import deepcopy
import pytest
from moviestar.fonts import add_font, bundled_font_dir
from moviestar.project import save_project
from moviestar.spatial_layout import prepare_layout_frame, browser_available
from moviestar.spatial_render import render_spatial_frame
from tests.test_spatial_render import project, _frame, _rgb
from tests.test_native_rotation import rotating_project, assert_native_pose_edit_undo
from tests.test_live_browser_preview import live_project


@pytest.mark.parametrize('scope',['project','user'])
@pytest.mark.parametrize('mode',['native','rendered'])
def test_same_alias_font_replacement_refreshes_live_preview(project,tmp_path,monkeypatch,scope,mode):
    from moviestar import fonts
    from moviestar.local_preview import PreviewSession,read_snapshot
    from moviestar.spec import save_spec
    spec,metadata=project
    (tmp_path/'moviestar').mkdir();save_project(metadata,cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(fonts,'_USER_FONT_DIR',tmp_path/'user-fonts')
    alias='PreviewReplacementFace'
    add_font(bundled_font_dir()/'Inter-Regular.ttf',name=alias,scope=scope)
    spec['spatial']['scenes']['interview']['layout']={'children':[{
        'id':'title','type':'text','content':{'text':'James'},'style':{'font_family':alias}}]}
    save_spec(spec,cwd=tmp_path)
    before=read_snapshot(tmp_path,0,1)
    prior_fonts=prepare_layout_frame(_frame(spec,metadata),{'width':320,'height':180})['fonts']
    session=PreviewSession(tmp_path,0,1,tmp_path/'review',mode=mode)
    session.refresh();first=session.queue.state()['latest']['request_id']
    session.refresh();assert session.queue.state()['latest']['request_id']==first
    add_font(bundled_font_dir()/'DMSerifDisplay-Regular.ttf',name=alias,scope=scope)
    assert prepare_layout_frame(_frame(spec,metadata),{'width':320,'height':180})['fonts']!=prior_fonts
    after=read_snapshot(tmp_path,0,1)
    assert before['state_id']==after['state_id']
    assert before['input_identity']!=after['input_identity']
    session.refresh();assert session.queue.state()['latest']['request_id']!=first
    latest=session.queue.state()['latest']['request_id']
    session.refresh();assert session.queue.state()['latest']['request_id']==latest
    # Replacing bytes in place must invalidate even if size/mtime are retained.
    import os
    from pathlib import Path
    face=Path(fonts.resolve_font(alias,project_dir=tmp_path/'moviestar')['path'])
    stat=face.stat();data=face.read_bytes()
    face.write_bytes(data[:-1]+bytes([data[-1]^1]))
    os.utime(face,ns=(stat.st_atime_ns,stat.st_mtime_ns))
    assert read_snapshot(tmp_path,0,1)['input_identity']!=after['input_identity']
    session.refresh();assert session.queue.state()['latest']['request_id']!=latest


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_project_font_transition_layout_outside_project(project,tmp_path,monkeypatch):
    from moviestar.spatial_layout import measure_spatial_layout
    spec,metadata=project
    (tmp_path/'moviestar').mkdir();save_project(metadata,cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    add_font(bundled_font_dir()/'DMSerifDisplay-Regular.ttf',name='TransitionProjectFace',scope='project')
    spec['spatial']['scenes']['interview']['layout']={'children':[{
        'id':'title','type':'text','content':{'text':'James / Matt'},
        'layout':{'width':200,'height':70},'style':{'font_family':'TransitionProjectFace','font_size':24}}]}
    single=_frame(spec,metadata)
    transition={'kind':'transition','scene_id':'transition','diagnostics':[],
        'result_time_s':.5,'sample_time_s':.5,'color_weights':{'black':0,'white':0},
        'transitions':[],'layers':[{'scene_id':'interview','role':'outgoing','weight':1,'frame':single}]}
    monkeypatch.chdir(tmp_path.parent)
    prepare_layout_frame(single,{'width':320,'height':180},project_root=tmp_path)
    prepared=prepare_layout_frame(transition,{'width':320,'height':180},project_root=tmp_path)
    assert prepared['diagnostics']==[]
    measured=measure_spatial_layout(single,{'width':320,'height':180},project_root=tmp_path)
    labeled=measure_spatial_layout(transition,{'width':320,'height':180},project_root=tmp_path,
                                   output_path=tmp_path/'transition-layout.png')
    assert labeled['boxes'][0]['rect']==measured['boxes'][0]['rect']
    assert (tmp_path/'transition-layout.png').is_file()


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
def test_registered_fonts_paint_distinct_faces_and_reject_missing(project,tmp_path,monkeypatch):
    spec,metadata=project
    (tmp_path/'moviestar').mkdir()
    save_project(metadata,cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    for file,name in [('Inter-Regular.ttf','ParitySans'),('DMSerifDisplay-Regular.ttf','ParitySerif')]:
        add_font(bundled_font_dir()/file,name=name,scope='project')
    spec['spatial']['scenes']['interview']['layout']={'background_color':'#102030','children':[{
        'id':'title','type':'text','content':{'text':'WiWi MMM iii'},
        'layout':{'width':300,'height':80},
        'style':{'font_family':'ParitySans','font_size':24,'color':'white'}}]}
    pixels=[]
    for family in ['ParitySans','ParitySerif']:
        spec['spatial']['scenes']['interview']['layout']['children'][0]['style']['font_family']=family
        output=tmp_path/f'{family}.png'
        render_spatial_frame(spec,_frame(spec,metadata),{'width':320,'height':180},output_path=output,project_root=tmp_path)
        pixels.append(_rgb(output))
    assert pixels[0]!=pixels[1]
    node=spec['spatial']['scenes']['interview']['layout']['children'][0]
    node['style']['font_family']='ParityMissingFace'
    output=tmp_path/'prior.png';output.write_bytes(b'prior')
    with pytest.raises(ValueError,match='font|Font'):
        render_spatial_frame(spec,_frame(spec,metadata),{'width':320,'height':180},output_path=output,project_root=tmp_path)
    assert output.read_bytes()==b'prior'


def test_manual_title_track_uses_scene_timing_and_keeps_authored_state(project):
    spec,metadata=project
    spec['spatial']['scenes']['interview']['layout']={'children':[{
        'id':'name','type':'caption','content':{'track':'names'},'layout':{'width':200,'height':60}}]}
    spec['overlays']=[{'id':'name','kind':'manual','track':'names','text':'James',
        'timing':{'space':'scene','scene':'interview','from':'0:00:00.250','to':'0:00:01.000'},
        'position':{'preset':'bottom'},'style':{'preset':'title'}}]
    before=deepcopy(spec)
    for at,visible in [(0,False),(.25,True),(.999,True),(1,False)]:
        caption=_frame(spec,metadata,at)['children'][0]['caption']
        assert caption['visible']==visible
        assert caption['text']==('James' if visible else '')
    assert spec==before


def test_text_effects_reach_browser_styles(project):
    spec,metadata=project
    spec['spatial']['scenes']['interview']['layout']={'children':[{
        'id':'title','type':'text','content':{'text':'Hello'},
        'style':{'text_shadow':'2px 2px black','text_transform':'uppercase'}}]}
    style=prepare_layout_frame(_frame(spec,metadata),{'width':320,'height':180})['nodes'][0]['style']
    assert style['text-shadow']=='2px 2px black'
    assert style['text-transform']=='uppercase'


def test_font_bytes_invalidate_browser_paint_cache():
    from moviestar.spatial_paint import PaintCache
    request={'paint_dir':'/tmp/unused','nodes':[],'fonts':[{'family':'Face','url':'first'}]}
    first=PaintCache.key(request)
    request['fonts'][0]['url']='second'
    assert first is not None and PaintCache.key(request)!=first


@pytest.mark.parametrize('origin,bound,velocity,duration',[(20,240,100,30),(240,240,100,30),(0,0,100,2)])
def test_bounce_tracks_reach_walls_without_leaving_bounds(origin,bound,velocity,duration):
    from moviestar.spatial_animation import bounce_axis
    from moviestar.spatial_motion import sample_motion
    track=bounce_axis(origin,bound,velocity,duration)
    for index in range(101):
        at=duration*index/100
        x=origin+float(sample_motion({'translate_x':track},at,'bounce')['translate_x'][:-2])
        assert -.00001<=x<=bound+.00001


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_timed_title_hides_its_entire_background(project,tmp_path):
    spec,metadata=project
    spec['spatial']['scenes']['interview']['layout']={'background_color':'#00ff00','children':[{
        'id':'title','type':'caption','content':{'track':'names'},
        'layout':{'width':200,'height':60},
        'style':{'background_color':'#ff0000','text_shadow':'2px 2px black','text_transform':'uppercase'}}]}
    spec['overlays']=[{'id':'name','kind':'manual','track':'names','text':'James',
        'timing':{'space':'result','from':'0:00:00.250','to':'0:00:01.000'},
        'position':{'preset':'top'},'style':{'preset':'title'}}]
    for at,expected in [(0,(0,255,0)),(.5,(255,0,0)),(1.2,(0,255,0))]:
        path=tmp_path/f'title-{at}.png'
        render_spatial_frame(spec,_frame(spec,metadata,at),{'width':320,'height':180},output_path=path)
        pixel=(40*320+100)*3
        assert tuple(_rgb(path)[pixel:pixel+3])==expected


@pytest.mark.parametrize('animation_request',[
    {'kind':'bounce','speed':'invalid'},
    {'kind':'bounce','expected_state_id':'stale'},
    {'kind':'zoom','box':[0,0,0,1]},
    {'kind':'zoom','box':[0,0,1,1],'at_s':0},
    {'kind':'bounce','extra':True},
])
def test_invalid_animation_does_not_mutate(project,tmp_path,animation_request):
    from moviestar.spatial_animation import animate
    spec,metadata=project;before=deepcopy(spec)
    with pytest.raises(ValueError):
        animate(spec,metadata,{**animation_request,'target':{'occurrence_path':['interview','speaker','panel','footage']}},project_root=tmp_path)
    assert spec==before


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_native_registered_font_shadow_and_case_match_export(rotating_project,tmp_path,monkeypatch):
    spec,metadata,root=rotating_project
    monkeypatch.chdir(root)
    add_font(bundled_font_dir()/'DMSerifDisplay-Regular.ttf',name='ParityNativeFace',scope='project')
    text=spec['spatial']['definitions']['card']['children'][1]
    text['content']['text']='James / Matt'
    text['style'].update(font_family='ParityNativeFace',text_shadow='2px 2px black',text_transform='uppercase')
    assert_native_pose_edit_undo(rotating_project,tmp_path,(640,360),False)


def test_zoom_helper_customizes_nested_video_without_changing_other_instances(project,tmp_path):
    from moviestar.spatial_animation import animate
    from moviestar.spatial_model import expand_spatial_scene
    spec,metadata=project;before=deepcopy(spec)
    request={'kind':'zoom','target':{'occurrence_path':['interview','speaker','panel','footage']},
             'box':[.4,.4,.6,.6],'at_s':.3,'move_in_s':.2,'hold_s':.2,'move_out_s':.2}
    changed,_=animate(spec,metadata,request,project_root=tmp_path)
    assert spec==before
    expanded=expand_spatial_scene(changed,'interview')
    speaker=expanded['children'][0]['children'][0]['children'][0]
    assert speaker['media_motion']['scale'][1]['value']>1
    assert changed['spatial']['definitions']==spec['spatial']['definitions']


@pytest.mark.parametrize('kind',['bounce','zoom'])
def test_animation_helpers_dry_run_save_and_undo(project,tmp_path,monkeypatch,kind):
    import json
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.spec import save_spec,load_spec
    spec,metadata=project
    (tmp_path/'moviestar').mkdir()
    save_project(metadata,cwd=tmp_path)
    spec['spatial']['scenes']['interview']['layout']={'children':[{
        'id':'video','type':'video','content':{'asset_id':'camera'},
        'layout':{'position':'absolute','left':20,'top':20,'width':80,'height':80},
        'style':{'object_fit':'cover'}}]}
    save_spec(spec,cwd=tmp_path);monkeypatch.chdir(tmp_path)
    before=(tmp_path/'moviestar/spec.json').read_bytes()
    request={'kind':kind,'target':{'occurrence_path':['interview','video']}}
    if kind=='zoom':request.update(box=[.35,.35,.65,.65],at_s=.3,move_in_s=.2,hold_s=.2,move_out_s=.2)
    path=tmp_path/'animation.json';path.write_text(json.dumps(request))
    runner=CliRunner()
    result=runner.invoke(cli,['composition','model','animate',str(path),'--dry-run'])
    assert result.exit_code==0,result.output
    assert (tmp_path/'moviestar/spec.json').read_bytes()==before
    result=runner.invoke(cli,['composition','model','animate',str(path)])
    assert result.exit_code==0,result.output
    node=load_spec()['spatial']['scenes']['interview']['layout']['children'][0]
    tracks=node['motion' if kind=='bounce' else 'media_motion']
    assert 'translate_x' in tracks
    if kind=='bounce':
        from moviestar.spatial_layout import measure_spatial_layout
        from moviestar.spatial_model import compile_spatial_frame
        from moviestar.resolved import resolve_project
        changed=load_spec();timeline=resolve_project(metadata,changed)
        for at in [0,.3,.8,1.4]:
            frame=compile_spatial_frame(changed,timeline,at,source_durations={'camera':2})
            rect=measure_spatial_layout(frame,{'width':320,'height':180})['boxes'][0]['rect']
            assert rect['x']>=-.001 and rect['x']+rect['width']<=320.001
            assert rect['y']>=-.001 and rect['y']+rect['height']<=180.001
    else:
        from moviestar.spatial_motion import sample_motion
        assert sample_motion(tracks,.3,'camera')['scale']>1
        assert sample_motion(tracks,.7,'camera')['scale']==1
    result=runner.invoke(cli,['undo'])
    assert result.exit_code==0,result.output
    assert load_spec()['spatial']==spec['spatial']
