"""Independent positive axis factors compose with existing uniform scale."""
from copy import deepcopy
import pytest
from moviestar.spatial_motion import sample_motion,validate_motion,SpatialMotionError
from moviestar.spatial_layout import measure_spatial_layout,browser_available
from tests.test_spatial_rotation import frame,keys,project


def test_axis_samples_keep_legacy_json_and_independent_easing():
    old=sample_motion({'scale':keys(1,2)},1,'motion')
    assert old=={'scene_time_s':1,'translate_x':'0px','translate_y':'0px','scale':1.5,'opacity':1}
    motion={'scale':keys(2,2),'scale_x':keys(1,3,'ease-in'),'scale_y':keys(1,.5)}
    before=deepcopy(motion);m=sample_motion(motion,1,'motion')
    assert m['scale']==2 and m['scale_x']==pytest.approx(1.6307136252) and m['scale_y']==.75
    assert motion==before


@pytest.mark.parametrize('axis',['scale_x','scale_y'])
@pytest.mark.parametrize('value',[0,-1,True,'2',None,float('nan'),float('inf')])
def test_axis_rejects_invalid_factors(axis,value):
    with pytest.raises(SpatialMotionError):validate_motion({axis:[{'at':0,'value':value}]},'motion')


@pytest.mark.parametrize('factor',[1e308,1e-308])
def test_effective_factor_must_not_overflow_or_collapse(factor):
    with pytest.raises(SpatialMotionError):
        sample_motion({'scale':keys(factor,factor),'scale_x':keys(factor,factor)},1,'motion')


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
@pytest.mark.parametrize('rotation',[False,True])
def test_axes_compose_with_uniform_scale_rotation_and_nested_media_padding(rotation):
    child={'occurrence_path':['scene','card','picture'],'type':'video','content':{},
        'layout':{'position':'absolute','left':10,'top':5,'width':40,'height':20,'padding':2},'children':[]}
    motion={'scale':keys(2,2),'scale_x':keys(1.5,1.5),'scale_y':keys(.25,.25),
        'translate_x':keys(10,10),'translate_y':keys(20,20)}
    if rotation:motion.update(rotate=keys(90,90),rotate_origin_x=[{'at':0,'value':0}],rotate_origin_y=[{'at':0,'value':0}])
    boxes=measure_spatial_layout(frame(motion,children=[child]),{'width':400,'height':300})['boxes']
    if rotation:
        assert boxes[0]['rect']=={'x':-10,'y':70,'width':120,'height':40}
        assert boxes[1]['media_box']['content_rect']=={'x':41,'y':76,'width':48,'height':18}
    else:
        assert boxes[0]['rect']=={'x':110,'y':70,'width':240,'height':20}
        assert boxes[1]['media_box']['content_rect']=={'x':146,'y':73.5,'width':108,'height':8}
    assert 'quad'in boxes[0] and 'content_quad'in boxes[1]['media_box']


@pytest.mark.parametrize('kind',['motion','media_motion'])
@pytest.mark.parametrize('axis',['scale_x','scale_y'])
def test_axis_tracks_survive_edit_reset_saved_layout_and_retime(kind,axis):
    from tests.test_spatial_rotation import test_rotation_tracks_survive_local_reset_variation_saved_layout_and_retime
    test_rotation_tracks_survive_local_reset_variation_saved_layout_and_retime(kind,axis,(.5,2))


@pytest.mark.parametrize('axis',['scale_x','scale_y'])
def test_cli_axis_edit_dry_run_validation_and_undo(tmp_path,monkeypatch,axis):
    from tests.test_spatial_rotation import test_cli_rotation_validation_dry_run_and_one_step_undo
    test_cli_rotation_validation_dry_run_and_one_step_undo(tmp_path,monkeypatch,axis,0,keys(.5,2))


from tests.test_native_rotation import rotating_project
from tests.test_live_browser_preview import live_project


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
@pytest.mark.parametrize('canvas',[(640,360),(360,640)])
@pytest.mark.parametrize('camera_axes',[False,True])
def test_native_axes_match_rendered_pixels_resize_edit_and_undo(rotating_project,tmp_path,canvas,camera_axes):
    from tests.test_native_rotation import assert_native_pose_edit_undo
    spec,metadata,root=rotating_project
    card=spec['spatial']['scenes']['scene']['layout']['children'][0]
    card['motion'].pop('rotate');card['motion'].update(scale_x=keys(.65,1.25),scale_y=keys(1.1,.75))
    picture=spec['spatial']['definitions']['card']['children'][0]
    picture['motion'].pop('rotate');picture['motion'].update(scale_x=keys(.8,1.1),scale_y=keys(1.2,.8))
    if camera_axes:
        picture['motion']['rotate']=keys(8,-8)
        picture['media_motion']={'scale_x':keys(1,1.3),'scale_y':keys(1,.7)}
    assert_native_pose_edit_undo((spec,metadata,root),tmp_path,canvas,False,
        edit={'property':'motion.scale_x','value':keys(1.2,.6)})


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_encoded_axis_scale_keeps_height_source_clock_and_spec(project,tmp_path,monkeypatch):
    import av
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.project import save_project
    from moviestar.spec import save_spec,load_spec
    spec,metadata=project
    node={'id':'picture','type':'video','content':{'asset_id':'camera'},
        'layout':{'position':'absolute','left':40,'top':50,'width':80,'height':60},
        'style':{'object_fit':'fill'},'motion':{'scale_x':[{'at':0,'value':.5},{'at':1.5,'value':2}]}}
    spec['spatial']['scenes']['interview']['layout']={'background_color':'#07111d','children':[node]}
    save_spec(spec,cwd=tmp_path);save_project(metadata,cwd=tmp_path);before=load_spec(tmp_path);monkeypatch.chdir(tmp_path)
    result=CliRunner().invoke(cli,['export','--out','axes.mp4','--video-encoder','x264','--quiet'])
    assert result.exit_code==0,result.output
    with av.open(str(tmp_path/'axes.mp4'))as movie:
        assert float(movie.streams.video[0].average_rate)==10
        count=0
        for index,f in enumerate(movie.decode(video=0)):
            count+=1
            if index not in (0,5,10,14):continue
            image=f.to_ndarray(format='rgb24');width=80*(.5+index/10)
            for x,y in ((45,55),(round(40+width/2),80),(round(40+width-8),103)):
                assert max(abs(int(a)-b)for a,b in zip(image[y,x],(20+8*index,40,60)))<=12
            for x,y in ((50,42),(50,118),(round(40+width+8),80)):
                assert max(abs(int(a)-b)for a,b in zip(image[y,x],(7,17,29)))<=12
        assert count==15
    assert load_spec(tmp_path)==before


from tests.test_spatial_captions import caption_project


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
@pytest.mark.parametrize('canvas',[{'width':640,'height':360},{'width':360,'height':640}])
def test_caption_axis_scaling_cannot_hide_layout_overflow(caption_project,canvas,tmp_path):
    from tests.test_spatial_rotation import test_rotated_highlighted_caption_keeps_two_layout_lines_and_overflow_checks
    spec,_=caption_project
    spec['spatial']['definitions']['subtitles']['children'][0]['motion']={'scale_x':keys(1.8,1.8),'scale_y':keys(.2,.2)}
    test_rotated_highlighted_caption_keeps_two_layout_lines_and_overflow_checks(caption_project,canvas,tmp_path)


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
def test_camera_axes_paint_actual_video_pixels_inside_fixed_viewport(project,tmp_path):
    import subprocess,av,numpy as np
    from tests.test_spatial_render import _frame
    from moviestar.spatial_render import render_spatial_frame
    spec,metadata=project;source=tmp_path/'gradient.mkv'
    raw=bytes(v for y in range(90)for x in range(160)for v in(x,y,255-x))
    subprocess.run(['ffmpeg','-v','error','-y','-f','rawvideo','-pixel_format','rgb24','-video_size','160x90',
        '-framerate','10','-i','pipe:0','-c:v','ffv1','-pix_fmt','bgr0',str(source)],input=raw*20,check=True)
    spec['sources'][0]['path']=str(source)
    node={'id':'picture','type':'video','content':{'asset_id':'camera'},
        'layout':{'position':'absolute','left':20,'top':20,'width':80,'height':80},
        'style':{'object_fit':'fill'},'media_motion':{'scale_x':keys(2,2),'scale_y':keys(.5,.5)}}
    spec['spatial']['scenes']['interview']['layout']={'background_color':'#07111d','children':[node]}
    output=tmp_path/'axes.png';result=render_spatial_frame(spec,_frame(spec,metadata,.5),
        {'width':180,'height':160},project_root=tmp_path,output_path=output)
    assert result['boxes'][0]['media_box']['camera_rect']=={'x':20,'y':20,'width':160,'height':40}
    with av.open(str(output))as image:pixels=next(image.decode(video=0)).to_ndarray(format='rgb24').astype(int)
    for u in (20,40,60):
        for v in (8,20,32):assert np.abs(pixels[20+v,20+u]-[u,v*2.25,255-u]).max()<=4
    assert pixels[70,40].tolist()==[7,17,29]
