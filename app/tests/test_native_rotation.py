"""Native image fitting, measured corners and export agree through rotated groups."""
from copy import deepcopy
import json
from pathlib import Path
import selectors
import subprocess
import sys

import av
import numpy as np
import pytest

from moviestar.resolved import resolve_project
from moviestar.spatial_layout import _chrome_path, browser_available
from moviestar.spatial_model import compile_spatial_frame, edit_spatial_model, spatial_state_id
from moviestar.spatial_render import render_spatial_frame
from moviestar.spatial_session import BrowserSession
from moviestar.spec import load_spec, save_spec
from tests.test_live_browser_preview import live_project


@pytest.fixture
def rotating_project(live_project):
    spec,project,root=live_project
    image=root/'pattern.png'
    raw=bytes(v for y in range(90)for x in range(160)for v in(x,y,255-x,128 if x<80 else 255))
    subprocess.run(['ffmpeg','-v','error','-y','-f','rawvideo','-pixel_format','rgba','-video_size','160x90',
        '-i','pipe:0','-frames:v','1',str(image)],input=raw,check=True)
    spec['composition'][0].update(slots=[],duration=3,audio_from=None);spec['overlays']=[]
    def keys(a,b):return [{'at':0,'value':a,'easing':'ease-in-out'},{'at':2.4,'value':b}]
    picture={'id':'picture','type':'image','content':{'asset_id':'pattern'},
        'layout':{'position':'absolute','left':10,'top':12,'width':'85%','height':100,'padding':'3px 7px 5px 11px'},
        'style':{'border_width':'2px 4px 6px 8px','border_style':'solid','border_color':'#ffe000',
                 'border_radius':16,'object_fit':'cover','object_position':'right 10px bottom 5px','background_color':'#182838'},
        'motion':{'rotate':keys(8,-8),'rotate_origin_x':[{'at':0,'value':'0%'}],
                  'rotate_origin_y':[{'at':0,'value':'100%'}]}}
    spec['spatial']={'assets':{'pattern':{'type':'image','path':str(image)}},
        'definitions':{'card':{'name':'RotatingCard','children':[picture,
            {'id':'name','type':'text','content':{'text':'JAMES / MATT'},
             'layout':{'position':'absolute','left':15,'top':130,'width':'85%','height':30},
             'style':{'font_family':'monospace','font_size':20,'color':'#ffffff'}}]}},
        'scenes':{'scene':{'layout':{'background_color':'#07111d','children':[{
            'instance_id':'card','definition_id':'card',
            'layout':{'position':'absolute','left':'15%','top':50,'width':'70%','height':180,'overflow':'hidden'},
            'style':{'border_radius':20,'background_color':'#17212b'},
            'motion':{'rotate':keys(-20,20),'scale':keys(.8,1.1),'translate_x':keys('-3%','3%'),
                'opacity':keys(.7,1),'rotate_origin_x':[{'at':0,'value':'50%'}],
                'rotate_origin_y':[{'at':0,'value':'50%'}]}}]}}}}
    save_spec(spec,cwd=root)
    return spec,project,root


@pytest.mark.skipif(not browser_available(),reason='Chrome and Node required')
@pytest.mark.parametrize('canvas',[(640,360),(360,640)])
@pytest.mark.parametrize('camera',[False,True])
def test_native_rotated_media_matches_canonical_pixels_quads_pivot_edit_and_undo(rotating_project,tmp_path,canvas,camera):
    assert_native_pose_edit_undo(rotating_project,tmp_path,canvas,camera)


def assert_native_pose_edit_undo(rotating_project,tmp_path,canvas,camera,edit=None):
    spec,metadata,root=rotating_project
    spec['composition_canvas'].update(width=canvas[0],height=canvas[1],aspect_ratio='16:9'if canvas[0]>canvas[1]else'9:16')
    if camera:
        spec['spatial']['definitions']['card']['children'][0]['media_motion']={
            'rotate':[{'at':0,'value':5,'easing':'ease-out'},{'at':2.5,'value':-5}],
            'scale':[{'at':0,'value':1},{'at':2.5,'value':1.15}],
            'rotate_origin_x':[{'at':0,'value':0}],'rotate_origin_y':[{'at':0,'value':'50%'}]}
    save_spec(spec,cwd=root);before=load_spec(root)
    request={'op':'instance.customize','target':{'occurrence_path':['scene','card']},
        'property':'motion.rotate_origin_x','value':[{'at':0,'value':'0%'}],
        'expected_state_id':spatial_state_id(before)}
    if edit:request.update(edit)
    after,_=edit_spatial_model(before,request);request_file=root/'pivot.json';request_file.write_text(json.dumps(request))
    expected=[]
    with BrowserSession()as browser:
        for phase,current in enumerate((before,after)):
            group=[];timeline=resolve_project(metadata,current)
            for index,at in enumerate((0,.5,1,1.2,2.5)if phase==0 else(1,)):
                # Native seeks select output frames; keep the independent
                # canonical oracle on that same grid, including the zero pose.
                assert abs(at*timeline.output_fps-round(at*timeline.output_fps))<1e-8
                path=tmp_path/f'reference-{phase}-{index}.png'
                f=compile_spatial_frame(current,timeline,at)
                measured=render_spatial_frame(current,f,timeline.canvas,project_root=root,output_path=path,browser_session=browser)
                group.append({'at':at,'boxes':measured['boxes'],'image':str(path)})
            expected.append(group)
    snapshots=tmp_path/'snapshots.json'
    with(tmp_path/'server.log').open('w')as log:
        server=subprocess.Popen([sys.executable,'-m','moviestar.cli','preview','--workspace',str(root),'--mode','native',
            '--from','0','--to','3','--port','0','--no-open'],stdout=subprocess.PIPE,stderr=log,text=True)
        try:
            with selectors.DefaultSelector()as selector:
                selector.register(server.stdout,selectors.EVENT_READ);assert selector.select(20)
                ready=json.loads(server.stdout.readline())
            values={'HELPER':(Path(__file__).parents[2]/'experiments/live_browser_preview/browser.mjs').as_uri(),
                'CHROME':str(_chrome_path()),'OUT':str(tmp_path/'browser'),'URL':ready['url'],
                'EXPECTED':expected,'PYTHON':sys.executable,'ROOT':str(root),'REQUEST':str(request_file),
                'CANVAS':canvas,'SNAPSHOTS':str(snapshots)}
            script=r'''
import assert from'node:assert/strict';import{writeFile}from'node:fs/promises';import{spawnSync}from'node:child_process';
const{Browser}=await import(HELPER),b=await Browser.launch(CHROME,OUT),shots=[];
async function verify(samples,capture){for(const expected of samples){
 await b.evaluate('window.moviestarLive.stage.seek('+expected.at+')');
 const state=await b.evaluate('window.moviestarLive.stage.snapshot()');
 for(const box of expected.boxes){
  const actual=state.boxes.find(item=>JSON.stringify(item.path)===JSON.stringify(box.path));
  for(const key of ['x','y','width','height'])assert.ok(Math.abs(actual.rect[key]-box.rect[key])<.03,JSON.stringify({actual,box}));
  assert.deepEqual(actual.quad,box.quad);
  if(box.media_box){
   assert.deepEqual(actual.media_box.content_quad,box.media_box.content_quad);
   assert.deepEqual(actual.media_box.camera_quad,box.media_box.camera_quad);
   for(const key of ['x','y','width','height'])assert.ok(Math.abs(actual.media_box.content_rect[key]-box.media_box.content_rect[key])<.03);
  }
 }
 if(capture){
  const clip=await b.evaluate(`(()=>{const r=document.querySelector('iframe:not(.pending)').getBoundingClientRect();return{x:r.x,y:r.y,width:r.width,height:r.height,scale:1}})()`);
  assert.ok(Math.abs(clip.width-CANVAS[0])<.01&&Math.abs(clip.height-CANVAS[1])<.01,JSON.stringify(clip));
  const png=expected.image.replace('reference-','native-');
  const shot=await b.send('Page.captureScreenshot',{format:'png',clip,captureBeyondViewport:true});
  await writeFile(png,Buffer.from(shot.data,'base64'));shots.push({png,reference:expected.image,boxes:expected.boxes});
 }
}}
async function edit(args){const prior=await b.evaluate('window.moviestarLive.current.request_id');
 const result=spawnSync(PYTHON,['-m','moviestar.cli',...args],{cwd:ROOT,encoding:'utf8'});assert.equal(result.status,0,result.stdout+result.stderr);
 await b.wait('window.moviestarLive.is_current&&window.moviestarLive.current.request_id!=='+JSON.stringify(prior),15000);
}
try{
 await b.send('Page.navigate',{url:URL});await b.wait('window.moviestarLive?.is_current',20000);
 await b.evaluate(`(async()=>{const s=document.getElementById('stage'),style=document.createElement('style');style.textContent='#stage{max-width:none!important;width:'+(${CANVAS[0]}+s.offsetWidth-s.clientWidth)+'px!important;border-radius:0!important;border-color:transparent!important;box-shadow:none!important}';document.head.append(style);await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));})()`);
 await verify(EXPECTED[0],true);
 // Change the actual layout width: percentage pivots must resolve again after
 // ResizeObserver, not retain geometry from initial packet preparation.
 await b.evaluate(`(async()=>{const w=document.querySelector('iframe:not(.pending)').contentWindow;
 const e=w.moviestarScene.entries[0].element;e.style.width='220px';
 await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));})()`);
 const resized=await b.evaluate('window.moviestarLive.stage.snapshot()');
 const root=resized.boxes.find(box=>box.path.length===2),xs=root.quad.map(p=>p.x),ys=root.quad.map(p=>p.y);
 for(const[key,value]of Object.entries({x:Math.min(...xs),y:Math.min(...ys),width:Math.max(...xs)-Math.min(...xs),height:Math.max(...ys)-Math.min(...ys)}))
  assert.ok(Math.abs(root.rect[key]-value)<.03,JSON.stringify({root,key,value}));
 await edit(['composition','model','edit',REQUEST]);await verify(EXPECTED[1],true);
 await edit(['undo']);await verify([EXPECTED[0][2]],false);
 await writeFile(SNAPSHOTS,JSON.stringify(shots));
}finally{await b.close();}
'''
            result=subprocess.run(['node','--input-type=module','-e',''.join('const '+k+'='+json.dumps(v)+';'for k,v in values.items())+script],capture_output=True,text=True,timeout=80)
            assert result.returncode==0,result.stdout+result.stderr
        finally:
            server.terminate()
            try:server.wait(timeout=9)
            except subprocess.TimeoutExpired:server.kill();server.wait()
    assert load_spec(root)==before
    for shot in json.loads(snapshots.read_text()):
        def pixels(path):
            with av.open(path)as image:return next(image.decode(video=0)).to_ndarray(format='rgb24').astype(int)
        actual,reference=pixels(shot['png']),pixels(shot['reference'])
        assert actual.shape==reference.shape==(canvas[1],canvas[0],3)
        picture=next(box for box in shot['boxes']if box['kind']=='image')
        q=picture['media_box']['content_quad'];p0,p1,p3=[np.array([q[i]['x'],q[i]['y']])for i in (0,1,3)]
        for u in (.25,.5,.75):
            for v in (.25,.5,.75):
                x,y=np.rint(p0+u*(p1-p0)+v*(p3-p0)).astype(int)
                assert np.abs(actual[y,x]-reference[y,x]).max()<=4,(shot['png'],x,y,actual[y,x],reference[y,x])
