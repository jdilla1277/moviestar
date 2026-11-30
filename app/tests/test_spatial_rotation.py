"""Rotation has its own pivot; existing scale/translation geometry stays stable."""
from copy import deepcopy

import pytest

from moviestar.spatial_motion import SpatialMotionError, sample_motion, validate_motion
from moviestar.spatial_layout import SpatialLayoutError, browser_available, measure_spatial_layout


def keys(a, b, easing='linear'):
    return [{'at': 0, 'value': a, 'easing': easing}, {'at': 2, 'value': b}]


def frame(motion, *, children=None):
    return {'scene_id': 'scene', 'scene_time_s': 1, 'result_time_s': 1,
        'children': [{'occurrence_path': ['scene','card'], 'type': 'shape',
            'layout': {'position':'absolute','left':100,'top':50,'width':80,'height':40},
            'style': {'background_color':'#65ffb2'}, 'motion': motion, 'children': children or []}],
        'diagnostics': []}


def test_rotation_keeps_unwrapped_degrees_easing_holds_and_explicit_pivot_tracks():
    motion = {'rotate': keys(0, 720, 'ease-in-out'),
              'rotate_origin_x': keys('0%', '100%'), 'rotate_origin_y': [{'at':0,'value':'12px'}]}
    before = deepcopy(motion)
    for at, angle in [(0,0),(.5,92.99659032),(1,360),(2,720),(3,720)]:
        sampled = sample_motion(motion,at,'card.motion')
        assert sampled['rotate'] == pytest.approx(angle, abs=1e-7)
        assert sampled['rotate_origin_y']=='12px'
    assert sample_motion(motion,1,'motion')['rotate_origin_x']=='50%'
    assert motion == before


def test_rotation_default_pivot_is_center_and_legacy_samples_have_no_new_fields():
    new = sample_motion({'rotate': keys(-10,10)},1,'motion')
    assert new['rotate'] == 0 and new['rotate_origin_x'] == new['rotate_origin_y'] == '50%'
    old = sample_motion({'scale':keys(1,2)},1,'motion')
    assert old == {'scene_time_s':1,'translate_x':'0px','translate_y':'0px','scale':1.5,'opacity':1}


@pytest.mark.parametrize('property,value', [('rotate',True),('rotate','15deg'),('rotate',float('nan')),
    ('rotate',float('inf')),('rotate_origin_x','center'),('rotate_origin_y',None),('rotate_x',30)])
def test_rotation_rejects_bad_degrees_pivots_and_3d_axes(property,value):
    with pytest.raises(SpatialMotionError):
        validate_motion({property:[{'at':0,'value':value}]}, 'motion')


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
@pytest.mark.parametrize('origin,x,y,quad', [
    ('0%',60,50,[(100,50),(100,130),(60,130),(60,50)]),
    ('50%',120,30,[(160,30),(160,110),(120,110),(120,30)]),
])
def test_rotation_border_bounds_and_ordered_quad_match_analytical_corners(origin,x,y,quad):
    result=measure_spatial_layout(frame({'rotate':keys(90,90),
        'rotate_origin_x':[{'at':0,'value':origin}], 'rotate_origin_y':[{'at':0,'value':origin}]}), {'width':400,'height':300})
    box=result['boxes'][0]
    assert box['base_rect']=={'x':100,'y':50,'width':80,'height':40}
    assert box['rect']=={'x':x,'y':y,'width':40,'height':80}
    assert box['quad']==[{'x':x,'y':y}for x,y in quad]


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_rotation_pivot_does_not_change_top_left_scale_or_parent_axis_translation():
    result=measure_spatial_layout(frame({'rotate':keys(90,90),'scale':keys(1.5,1.5),
        'translate_x':keys(10,10),'translate_y':keys(20,20)}), {'width':400,'height':300})
    assert result['boxes'][0]['rect']=={'x':140,'y':40,'width':60,'height':120}
    plain=measure_spatial_layout(frame({'scale':keys(1.5,1.5),'translate_x':keys(10,10),
        'translate_y':keys(20,20)}),{'width':400,'height':300})
    zero=measure_spatial_layout(frame({'rotate':keys(0,0),'scale':keys(1.5,1.5),
        'translate_x':keys(10,10),'translate_y':keys(20,20)}),{'width':400,'height':300})
    assert zero['boxes'][0]['rect']==plain['boxes'][0]['rect']


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_nested_opposite_rotations_keep_child_axes_and_media_content_quad_correct():
    child={'occurrence_path':['scene','card','child'],'type':'video','content':{},
        'layout':{'position':'absolute','left':20,'top':10,'width':120,'height':80,
                  'padding':'3px 5px 7px 9px'},
        'style':{'border_style':'solid','border_width':'2px 4px 6px 8px'},'children':[]}
    f=frame({'rotate':keys(90,90),'rotate_origin_x':[{'at':0,'value':0}],
        'rotate_origin_y':[{'at':0,'value':0}]},children=[child])
    box=measure_spatial_layout(f,{'width':400,'height':300})['boxes'][1]
    assert box['media_box']['content_rect']=={'x':23,'y':87,'width':62,'height':94}
    assert box['media_box']['content_quad']==[{'x':85,'y':87},{'x':85,'y':181},{'x':23,'y':181},{'x':23,'y':87}]
    child['motion']={'rotate':keys(-90,-90),'rotate_origin_x':[{'at':0,'value':0}],
                     'rotate_origin_y':[{'at':0,'value':0}]}
    box=measure_spatial_layout(f,{'width':400,'height':300})['boxes'][1]
    assert box['rect']=={'x':90,'y':70,'width':120,'height':80}
    assert box['media_box']['content_rect']=={'x':107,'y':75,'width':94,'height':62}


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_authoring_only_a_pivot_does_not_create_a_containing_block():
    f=frame({'rotate_origin_x':[{'at':0,'value':'25%'}]})
    f['children'][0]['layout']['position']='static'
    box=measure_spatial_layout(f,{'width':400,'height':300})['boxes'][0]
    assert box['rect']==box['base_rect']


from tests.test_spatial_captions import caption_project
from tests.test_spatial_render import project


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
@pytest.mark.parametrize('canvas',[{'width':640,'height':360},{'width':360,'height':640}])
def test_rotated_highlighted_caption_keeps_two_layout_lines_and_overflow_checks(caption_project,canvas,tmp_path):
    from tests.test_spatial_caption_highlights import highlighted
    from tests.test_spatial_captions import _frame
    from moviestar.spatial_render import render_spatial_frame, SpatialRenderError
    spec,metadata=caption_project;highlighted(spec);spec['overlays']=spec['overlays'][:1]
    target=spec['spatial']['scenes']['first']['layout']['children'][0]
    target['layout']={'position':'absolute','left':'15%','top':40,'width':'70%'}
    target['motion']={'rotate':keys(30,30),'rotate_origin_x':[{'at':0,'value':0}],
                      'rotate_origin_y':[{'at':0,'value':0}]}
    f=_frame(spec,metadata,.3)
    measured=measure_spatial_layout(f,canvas)['boxes'][1]
    assert len(measured['text_lines'])==2
    assert not measured['overflow']
    assert [w['word_index']for w in measured['caption_words']if w['active']]==[0]
    spec['spatial']['definitions']['subtitles']['children'][0]['layout']['height']=20
    output=tmp_path/'prior.png';output.write_bytes(b'keep prior')
    with pytest.raises(SpatialRenderError,match='caption_overflow'):
        render_spatial_frame(spec,_frame(spec,metadata,.3),canvas,output_path=output,project_root=tmp_path)
    assert output.read_bytes()==b'keep prior'


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_rotation_inside_media_frame_keeps_viewport_fixed_and_reports_camera_quad():
    f=frame({});n=f['children'][0];n['type']='video'
    n['layout'].update(left=20,top=20,width=120,height=80,padding=10)
    n['media_motion']={'rotate':keys(90,90)}
    box=measure_spatial_layout(f,{'width':400,'height':300})['boxes'][0]
    assert box['rect']=={'x':20,'y':20,'width':120,'height':80}
    assert box['media_box']['content_rect']=={'x':30,'y':30,'width':100,'height':60}
    assert box['media_box']['camera_rect']=={'x':50,'y':10,'width':60,'height':100}
    assert box['media_box']['camera_quad']==[{'x':110,'y':10},{'x':110,'y':110},{'x':50,'y':110},{'x':50,'y':10}]


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_rotated_camera_video_pixels_follow_rotation_not_axis_aligned_resize(project,tmp_path):
    import subprocess
    import av
    import numpy as np
    from tests.test_spatial_render import _frame
    from moviestar.spatial_render import render_spatial_frame
    spec,metadata=project;source=tmp_path/'gradient.mkv'
    pixels=bytes(v for y in range(90)for x in range(160)for v in(x,y,255-x))
    subprocess.run(['ffmpeg','-v','error','-y','-f','rawvideo','-pixel_format','rgb24','-video_size','160x90',
        '-framerate','10','-i','pipe:0','-c:v','ffv1','-pix_fmt','bgr0',str(source)],input=pixels*20,check=True)
    spec['sources'][0]['path']=str(source)
    node={'id':'picture','type':'video','content':{'asset_id':'camera','source':{'start':0,'end':1.5}},
        'layout':{'position':'absolute','left':20,'top':20,'width':100,'height':100,'padding':10},
        'style':{'object_fit':'fill','background_color':'#102030'},'media_motion':{'rotate':keys(0,0)}}
    spec['spatial']['scenes']['interview']['layout']={'background_color':'#07111d','children':[node]}
    images=[]
    for angle in (0,90):
        node['media_motion']['rotate']=keys(angle,angle)
        output=tmp_path/f'angle-{angle}.png'
        render_spatial_frame(spec,_frame(spec,metadata,.5),{'width':180,'height':160},project_root=tmp_path,output_path=output)
        with av.open(str(output))as image:images.append(next(image.decode(video=0)).to_ndarray(format='rgb24').astype(int))
    for x in (45,60,80,95):
        for y in (45,60,80,95):
            assert np.abs(images[1][y,x]-images[0][139-x,y]).max()<=4,(x,y,images[1][y,x],images[0][139-x,y])


@pytest.mark.parametrize('kind', ['motion', 'media_motion'])
@pytest.mark.parametrize('property,values', [('rotate',(-30,390)),
    ('rotate_origin_x',('0%','100%')),('rotate_origin_y',(0,100))])
def test_rotation_tracks_survive_local_reset_variation_saved_layout_and_retime(kind,property,values):
    from moviestar.spatial_model import edit_spatial_model, expand_spatial_scene
    from moviestar.spatial_saved_layouts import save_layout
    from tests.test_spatial_model import _project
    from tests.test_spatial_motion_retime import _tracks
    spec=_project();spec['composition'][0]['slots'][0]['source_to']='0:00:04.000'
    shared=keys(*values,'ease-in');local=keys(*values,'ease-out')
    spec['spatial']['definitions']['pair']['children'][0][kind]={property:shared}
    target={'occurrence_path':['scene_a','listeners','left_video']}
    spec,_=edit_spatial_model(spec,{'op':'instance.customize','target':target,
        'property':kind+'.'+property,'value':local})
    variant,_=edit_spatial_model(spec,{'op':'component.save_variation',
        'source':{'occurrence_path':['scene_a','listeners']},'new_definition_id':'tilted_pair','relink_source':True})
    assert expand_spatial_scene(variant,'scene_a')['children'][0]['children'][0][kind][property]==local
    reset,_=edit_spatial_model(spec,{'op':'instance.reset','target':target,'property':kind+'.'+property})
    assert expand_spatial_scene(reset,'scene_a')['children'][0]['children'][0][kind][property]==shared
    spec,_=save_layout(spec,'tilted','scene_a');before=deepcopy(spec)
    changed,_=edit_spatial_model(spec,{'op':'scene.retime_motion','target':{'scene_id':'scene_a'},'from_duration_s':8})
    assert changed['spatial']['definitions']==before['spatial']['definitions']
    assert changed['spatial']['layouts']==before['spatial']['layouts']
    assert changed['spatial']['scenes']['scene_b']==before['spatial']['scenes']['scene_b']
    assert {k:v for k,v in changed.items()if k!='spatial'}=={k:v for k,v in before.items()if k!='spatial'}
    track=_tracks(changed)[(('scene_a','listeners','left_video'),kind+'.'+property)]
    assert track==[{**key,'at':key['at']/2}for key in local]


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_encoded_rotation_preserves_video_clock_pixels_clips_and_saved_tracks(project,tmp_path,monkeypatch):
    import av
    import math
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.project import save_project
    from moviestar.spec import save_spec,load_spec
    spec,metadata=project
    spec['composition_canvas']={'preset':None,'width':320,'height':240,'aspect_ratio':'4:3'}
    node={'id':'picture','type':'video','content':{'asset_id':'camera','source':{'start':0,'end':1.5}},
        'layout':{'position':'absolute','left':80,'top':75,'width':160,'height':90},
        'style':{'object_fit':'fill','border_radius':12},
        'motion':{'rotate':[{'at':0,'value':-35,'easing':'ease-in-out'},{'at':1.5,'value':35}]}}
    spec['spatial']['scenes']['interview']['layout']={'background_color':'#07111d','children':[node]}
    save_spec(spec,cwd=tmp_path);save_project(metadata,cwd=tmp_path);before=load_spec(tmp_path)
    monkeypatch.chdir(tmp_path)
    result=CliRunner().invoke(cli,['export','--out','rotation.mp4','--video-encoder','x264','--quiet'])
    assert result.exit_code==0,result.output
    with av.open(str(tmp_path/'rotation.mp4'))as movie:
        assert float(movie.streams.video[0].average_rate)==10
        count=0
        for index,decoded in enumerate(movie.decode(video=0)):
            count+=1
            if index not in (0,5,10,14):continue
            image=decoded.to_ndarray(format='rgb24');at=index/10
            angle=math.radians(sample_motion(node['motion'],at,'motion')['rotate'])
            # Independent analytical rotated interior point; an unrotated resize
            # would miss this point near the long edge at the first/last pose.
            for dx,dy in ((0,0),(60,28),(-60,-28)):
                x=round(160+dx*math.cos(angle)-dy*math.sin(angle))
                y=round(120+dx*math.sin(angle)+dy*math.cos(angle))
                expected=(20+8*int(at*10),40,60)
                assert max(abs(int(a)-b)for a,b in zip(image[y,x],expected))<=12,(index,x,y,image[y,x],expected)
            # The inverse side of the rotated long edge remains background.
            if abs(angle)>.2:
                x=round(160+70*math.cos(angle)+65*math.sin(angle))
                y=round(120+70*math.sin(angle)-65*math.cos(angle))
                assert max(abs(int(a)-b)for a,b in zip(image[y,x],(7,17,29)))<=12
        assert count==15
    assert load_spec(tmp_path)==before


@pytest.mark.parametrize('property,invalid,valid', [('rotate','12deg',keys(-12,0)),
    ('rotate_origin_x','center',[{'at':0,'value':'50%'}])])
def test_cli_rotation_validation_dry_run_and_one_step_undo(tmp_path,monkeypatch,property,invalid,valid):
    import json
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.project import save_project
    from moviestar.spec import save_spec,load_spec,ensure_scene_motion_identities
    from tests.test_spatial_model import _project,_source_project
    from moviestar.spatial_model import spatial_state_id
    spec,_=ensure_scene_motion_identities(_project());save_spec(spec,cwd=tmp_path)
    save_project(_source_project(spec),cwd=tmp_path);monkeypatch.chdir(tmp_path)
    before=load_spec(tmp_path);path=tmp_path/'rotation.json';runner=CliRunner()
    raw=(tmp_path/'moviestar/spec.json').read_bytes()
    request={'op':'instance.customize','target':{'occurrence_path':['scene_a','listeners','left_video']},
        'property':'motion.'+property,'value':[{'at':0,'value':invalid}],
        'expected_state_id':spatial_state_id(before)}
    path.write_text(json.dumps(request))
    for options in ([],['--dry-run']):
        result=runner.invoke(cli,['composition','model','edit',str(path),*options])
        assert result.exit_code!=0 and property in result.output
        assert (tmp_path/'moviestar/spec.json').read_bytes()==raw
    request['value']=valid;path.write_text(json.dumps(request))
    dry=runner.invoke(cli,['composition','model','edit',str(path),'--dry-run'])
    assert dry.exit_code==0,dry.output
    assert (tmp_path/'moviestar/spec.json').read_bytes()==raw
    saved=runner.invoke(cli,['composition','model','edit',str(path)])
    assert saved.exit_code==0,saved.output
    assert json.loads(saved.stdout)['state_id_after']==json.loads(dry.stdout)['state_id_after']
    assert len(load_spec(tmp_path)['revisions'])==len(before['revisions'])+1
    undone=runner.invoke(cli,['undo']);assert undone.exit_code==0,undone.output
    assert load_spec(tmp_path)==before


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
@pytest.mark.parametrize('layout,child,message', [
    ({'position':'static'},None,'position static'),
    ({'display':'inline','position':'relative'},None,'transformable box'),
    ({}, {'occurrence_path':['scene','card','fixed'],'type':'shape','layout':{'position':'fixed','width':20,'height':20},'children':[]},'fixed descendants'),
])
def test_rotation_rejects_geometry_that_would_change_containing_blocks(layout,child,message):
    f=frame({'rotate':keys(0,20)},children=[child]if child else None)
    f['children'][0]['layout'].update(layout)
    with pytest.raises(SpatialLayoutError,match=message):
        measure_spatial_layout(f,{'width':400,'height':300})


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_fractional_video_fitting_matches_native_css_on_both_sides_of_zero(project,tmp_path):
    import subprocess
    import av
    import numpy as np
    from tests.test_spatial_render import _frame
    from moviestar.spatial_render import render_spatial_frame
    from moviestar.spatial_session import BrowserSession
    spec,metadata=project;source=tmp_path/'pattern.mkv'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=160x90:rate=10:duration=2',
        '-c:v','ffv1',str(source)],check=True)
    spec['sources'][0]['path']=str(source)
    node={'id':'picture','type':'video','content':{'asset_id':'camera'},
        'layout':{'position':'absolute','left':20.375,'top':20.625,'width':101.25,'height':67.75},
        'style':{'object_fit':'fill'},'media_motion':{'rotate':keys(0,0),'scale':keys(1.13,1.13),
            'translate_x':keys('-6.5%','-6.5%')}}
    spec['spatial']['scenes']['interview']['layout']={'background_color':'#07111d','children':[node]}
    # Different angles can select different native raster filters on Linux.
    # Compare each pose to independently authored CSS, rather than assuming
    # two physically different transforms must produce identical bytes.
    import json
    from pathlib import Path
    from moviestar.spatial_layout import _chrome_path
    from moviestar.spatial_render import _decode,_image_data
    angles=(0,1e-8,-1e-8)
    images=[]
    with BrowserSession()as browser:
        for angle in angles:
            node['media_motion']['rotate']=keys(angle,angle);path=tmp_path/f'crossing-{angle}.png'
            measured=render_spatial_frame(spec,_frame(spec,metadata,.5),{'width':180,'height':160},
                project_root=tmp_path,output_path=path,browser_session=browser)
            if angle==0:
                # The original fitting-path bug rounded these world pixels.
                assert measured['media'][0]['rect']==pytest.approx(
                    {'x':13.79375,'y':20.625,'width':114.4125,'height':76.5575},abs=1e-6)
            with av.open(str(path))as image:images.append(next(image.decode(video=0)).to_ndarray(format='rgb24').astype(int))
    source_png=tmp_path/'oracle-source.png';_decode(source,source_png,source_time=.5)
    helper=(Path(__file__).parents[2]/'experiments/live_browser_preview/browser.mjs').as_uri()
    script=r"""
const {Browser}=await import(HELPER),b=await Browser.launch(CHROME,OUT);
try{
 await b.evaluate(`(async()=>{
  document.body.style.cssText='margin:0';
  document.body.innerHTML='<div id="scene"><div id="host"><div id="clip"><div id="camera"><div id="picture"></div></div></div></div></div>';
  const css={scene:'position:relative;overflow:hidden;width:180px;height:160px;background:#07111d',
   host:'position:absolute;left:20.375px;top:20.625px;width:101.25px;height:67.75px;box-sizing:border-box',
   clip:'position:absolute;left:0;top:0;width:100%;height:100%;clip-path:content-box',
   camera:'position:absolute;left:0;top:0;width:100%;height:100%;transform-origin:0 0',
   picture:'position:absolute;left:0;top:0;width:101.25px;height:67.75px;background-size:101.25px 67.75px;background-position:0 0;background-repeat:no-repeat'};
  for(const[id,style]of Object.entries(css))document.getElementById(id).style.cssText=style;
  const image=new Image;image.src=${JSON.stringify(IMAGE)};await image.decode();
  document.getElementById('picture').style.backgroundImage='url('+JSON.stringify(image.src)+')';
 })()`);
 for(const[index,angle]of ANGLES.entries()){
  await b.evaluate(`(async()=>{document.getElementById('camera').style.transform='translate(-6.5%,0px) scale(1.13) translate(50.625px,33.875px) rotate(${angle}deg) translate(-50.625px,-33.875px)';await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));})()`);
  const shot=await b.send('Page.captureScreenshot',{format:'png',clip:{x:0,y:0,width:180,height:160,scale:1},captureBeyondViewport:true});
  const{writeFile}=await import('node:fs/promises');await writeFile(OUT+'/oracle-'+index+'.png',Buffer.from(shot.data,'base64'));
 }
}finally{await b.close();}
"""
    values={'HELPER':helper,'CHROME':str(_chrome_path()),'OUT':str(tmp_path),
        'IMAGE':_image_data(source_png),'ANGLES':angles}
    completed=subprocess.run(['node','--input-type=module','-e',
        ''.join('const '+key+'='+json.dumps(value)+';'for key,value in values.items())+script],
        capture_output=True,text=True,timeout=30)
    assert completed.returncode==0,completed.stdout+completed.stderr
    references=[]
    for index in range(len(angles)):
        with av.open(str(tmp_path/f'oracle-{index}.png'))as image:
            references.append(next(image.decode(video=0)).to_ndarray(format='rgb24').astype(int))
    poses=[]
    for angle,actual,expected in zip(angles,images,references):
        delta=np.abs(actual-expected).max(axis=2);changed=np.argwhere(delta>2)
        poses.append({'angle':angle,'max_error':int(delta.max()),'changed_pixels':len(changed),
            'bounds_yx':(changed.min(axis=0).tolist(),changed.max(axis=0).tolist())if len(changed)else None})
    # Keep native angle-to-angle variation separate from renderer fidelity.
    # Neither this diagnostic nor zero decoder drops can waive a pose failure.
    (tmp_path/'oracle-metrics.json').write_text(json.dumps({'poses':poses,
        'native_cross_angle_max_error':max(int(np.abs(references[0]-image).max())for image in references[1:]),
        'render_cross_angle_max_error':max(int(np.abs(images[0]-image).max())for image in images[1:])},indent=2))
    for pose in poses:
        assert pose['max_error']<=2,pose
