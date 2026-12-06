"""A user's Pause/seek/dispose must cancel a pending audio-device startup."""
import json
import shutil
import subprocess

import pytest
from tests.native_stage_harness import stage_script


@pytest.mark.skipif(not shutil.which('node'), reason='Node is required')
@pytest.mark.parametrize('action', ['pause', 'seek', 'dispose', 'dispose_seek'])
@pytest.mark.parametrize('phase', ['resume', 'output_clock'])
def test_cancel_during_audio_startup(action, phase):
    stage = stage_script()
    script = r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
let resume,clock,releaseClock;const clockWait=new Promise(resolve=>releaseClock=resolve);
const video={paused:true,plays:0,currentTime:1,readyState:4,listeners:new Map(),
 addEventListener(name,fn){this.listeners.set(name,fn);},removeEventListener(name){this.listeners.delete(name);},
 pause(){this.paused=true;},async play(){this.plays++;this.paused=false;},
 removeAttribute(){},load(){},cancelVideoFrameCallback(){}};
const audio={state:'suspended',resume:()=>new Promise(resolve=>resume=resolve),close:async()=>{},
 getOutputTimestamp:()=>clock?{contextTime:1,performanceTime:1}:{contextTime:0,performanceTime:0}};
const context={window:{moviestarScene:{entries:[],applyMotion(){}}},document:{createElement:()=>({getContext:()=>({})})},
 location:{search:'?request=unit'},URLSearchParams,AbortController,performance:{now:()=>1},Date,
 fetch:()=>new Promise(()=>{}),clearTimeout(){},setTimeout:fn=>{clockWait.then(fn);return 1;},
 requestAnimationFrame:fn=>fn(),console};
vm.createContext(context);vm.runInContext(STAGE,context);
context.testVideo=video;context.testAudio=audio;
vm.runInContext("packet={fps:30,source_start:1,samples:Array(150).fill({nodes:[]})};video=testVideo;audio=testAudio;resolveReady(true)",context);
const api=context.window.moviestarLiveStage,flush=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
 const pending=api.play();await flush();
 if(PHASE==='output_clock'){resume();await flush();}
 let canceled;
 if(ACTION==='dispose_seek'){canceled=api.seek(2);await flush();api.dispose();}
 else canceled=ACTION==='seek'?api.seek(0):api[ACTION]();
 if(PHASE==='resume')resume();clock=true;releaseClock();
 await pending;await canceled;
 assert.equal(video.plays,0,'Canceled startup must never call video.play()');
 assert.equal(video.paused,true);
 if(ACTION==='seek'){api.metrics.finished=true;await api.seek(0);assert.equal(api.metrics.finished,false,'Manual seek clears the completed marker');}
 assert.equal(video.listeners.size,0,'Disposal removes pending seek listeners');
 if(!ACTION.startsWith('dispose')){
   audio.resume=async()=>{};await api.play();assert.equal(video.plays,1,'A new Play still works');
 }
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    result = subprocess.run(['node', '-e', 'const STAGE='+json.dumps(stage)+';const ACTION='+json.dumps(action)+';const PHASE='+json.dumps(phase)+';\n'+script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node is required')
@pytest.mark.parametrize('playback_drops', [0, 2])
def test_final_seek_discards_are_separate_from_playback_quality(playback_drops):
    stage = stage_script()
    script = r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const context={window:{moviestarScene:{entries:[],applyMotion(){}}},document:{createElement:()=>({getContext:()=>({})})},
 location:{search:'?request=unit'},URLSearchParams,AbortController,performance:{now:()=>1},Date,
 fetch:()=>new Promise(()=>{}),clearTimeout(){},setTimeout(){},requestAnimationFrame:fn=>fn(),console};
context.document.createElement=()=>({style:{},getContext:()=>({drawImage(){}})});
vm.createContext(context);vm.runInContext(STAGE,context);context.PLAYBACK_DROPS=PLAYBACK_DROPS;
vm.runInContext(`
 const make=()=>({currentTime:5.98,paused:false,drops:PLAYBACK_DROPS,style:{},parentElement:{append(){}},pause(){this.paused=true;},
  getVideoPlaybackQuality(){return{totalVideoFrames:150,droppedVideoFrames:this.drops};}});
 const a=make(),b=make();video=a;
 videos.push({video:a,path:['main'],primary:true,beforePlay:{totalVideoFrames:0,droppedVideoFrames:0}},
  {video:b,path:['inset'],beforePlay:{totalVideoFrames:0,droppedVideoFrames:0}});
 packet={fps:30,source_start:1,samples:Array(150).fill({nodes:[]})};
 videoGroup={pause(){a.pause();b.pause();},async seek(at){a.currentTime=b.currentTime=1+at;a.drops+=2;b.drops+=2;return true;}};
 playing=true;resolveReady(true);
`,context);
(async()=>{
 await vm.runInContext('finishScene()',context);
 const metrics=context.window.moviestarLiveStage.metrics;
 assert.equal(metrics.finished,true);
 assert.deepEqual(Array.from(metrics.video_quality,q=>q.dropped_frames),[PLAYBACK_DROPS,PLAYBACK_DROPS],
  'Only post-playback seek discards are excluded; real playback drops remain visible');
 assert.equal(metrics.settled_quality.droppedVideoFrames,2*PLAYBACK_DROPS+4,'Keep post-seek counters for diagnosis');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    result = subprocess.run(['node', '-e', f'const STAGE={json.dumps(stage)},PLAYBACK_DROPS={playback_drops};\n'+script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node is required')
@pytest.mark.parametrize('shared', [False, True])
@pytest.mark.parametrize('silent_listener', [False, True])
@pytest.mark.parametrize('prepared', [False, True])
def test_audio_graph_uses_one_final_meter_and_only_real_streams(shared, silent_listener, prepared):
    stage = stage_script()
    script = r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const sources=[],gains=[],meters=[],destination={id:'device'},scene={id:'scene'};
const audio={destination,createGain(){const node={gain:{value:1},connect(to){this.destination=to;}};gains.push(node);return node;},
 createMediaElementSource(video){const node={video,connect(to){this.destination=to;}};sources.push(node);return node;}};
class Meter{constructor(context,name,options){this.port={};this.options=options;meters.push(this);}connect(to){this.destination=to;}}
const context={window:{moviestarScene:{entries:[],applyMotion(){}}},document:{createElement:()=>({getContext:()=>({})})},
 location:{search:'?request=unit&segment=0'},URLSearchParams,AbortController,performance:{now:()=>1},Date,
 fetch:()=>new Promise(()=>{}),clearTimeout(){},setTimeout(){},requestAnimationFrame:fn=>fn(),AudioWorkletNode:Meter,console};
vm.createContext(context);vm.runInContext(STAGE,context);
context.testAudio=audio;context.testShared=SHARED?{destinations:[scene]}:null;context.silent=SILENT;context.prepared=PREPARED;
vm.runInContext('packet={prepared_audio:prepared};audio=testAudio;shared=testShared;videos.push({video:{id:1},hasAudio:true,primary:true},{video:{id:2},hasAudio:!silent,primary:false});connectAudioGraph()',context);
assert.equal(sources.length,SILENT?1:2,'An empty audio source must not join the output graph');
assert.deepEqual(gains.map(node=>node.gain.value),[PREPARED?0:1,0]);
assert.equal(meters.length,SHARED?0:1,'Cut children feed the final parent meter without redundant worklets or timestamp queries');
for(const gain of gains)assert.equal(gain.destination,SHARED?scene:meters[0]);
if(!SHARED){assert.equal(meters[0].destination,destination);assert.equal(meters[0].options.channelCount,2);}
'''
    result = subprocess.run(['node', '-e', f'const STAGE={json.dumps(stage)},SHARED={json.dumps(shared)},SILENT={json.dumps(silent_listener)},PREPARED={json.dumps(prepared)};\n'+script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node is required')
def test_cut_preparation_copies_presented_destination_into_held_canvas():
    stage=stage_script()
    script=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const context={window:{moviestarScene:{entries:[],applyMotion(){}}},
 document:{createElement:()=>{const c={};c.getContext=()=>({drawImage:image=>{c.copied=image.pixel;},getImageData:()=>({data:new Uint8ClampedArray(128*17*4)})});return c;}},
 location:{search:'?request=unit'},URLSearchParams,AbortController,performance:{now:()=>1},Date,
 fetch:()=>new Promise(()=>{}),clearTimeout(){},setTimeout(){},requestAnimationFrame:fn=>fn(),console};
vm.createContext(context);vm.runInContext(STAGE,context);
vm.runInContext(`
 video={currentTime:4,readyState:4,seeking:false,videoWidth:640,videoHeight:360,pixel:120};
 videos.push({video,start:4,metadata:true,firstFrame:true,primary:true});
 packet={fps:30,source_start:4,cut_segment:true,samples:Array(90).fill({nodes:[]})};
 metadataReady=imageReady=true;
 videoGroup={async seek(at,options){
  // seeked alone can leave starting pixels behind. Only a presentation-
  // checked seek supplies the destination that preparation may copy.
  video.pixel=at>2?(options?.presented?209:120):120;return true;
 }};
`,context);
(async()=>{await vm.runInContext('checkReady()',context);
 assert.equal(vm.runInContext('videos[0].endFrame.copied',context),209,
  'The actual preparation path waits for destination pixels before copying');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    result=subprocess.run(['node','-e','const STAGE='+json.dumps(stage)+';\n'+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr


def test_audit_copies_callback_pixels_before_dom_work_can_advance_the_video_image():
    stage=stage_script()
    script=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');let copied=0;
const pixels={drawImage(image,sx){if(sx===0)copied=image.pixel;},getImageData(){const data=new Uint8ClampedArray(128*17*4);for(let bit=0;bit<8;bit++)data[(8*128+bit*16+8)*4]=copied&(1<<bit)?255:0;return{data};}};
const context={window:{moviestarScene:{entries:[],applyMotion(){context.testVideo.pixel=32;}}},document:{createElement:()=>({getContext:()=>pixels})},
 location:{search:'?audit=1'},URLSearchParams,AbortController,performance:{now:()=>1,timeOrigin:0},Date,
 fetch:()=>new Promise(()=>{}),clearTimeout(){},setTimeout(){},requestAnimationFrame:fn=>fn(),console};
vm.createContext(context);vm.runInContext(STAGE,context);
context.testVideo={pixel:31,currentTime:1.033333,paused:false,videoWidth:640,videoHeight:360,requestVideoFrameCallback(){return 1;},getVideoPlaybackQuality(){return{totalVideoFrames:2,droppedVideoFrames:0};}};
vm.runInContext(`video=testVideo;playing=true;readyDone=true;packet={fps:30,source_start:1,source_end:6,samples:Array(150).fill({nodes:[]})};
 videos.push({video,primary:true,path:['main'],beforePlay:{totalVideoFrames:0,droppedVideoFrames:0}});
 onFrame(1,{mediaTime:1.033333,expectedDisplayTime:1,presentedFrames:2});`,context);
const frame=context.window.moviestarLiveStage.metrics.frames[0];
assert.equal(context.testVideo.pixel,32,'The live image can advance during motion/layout work');
assert.equal(frame.media_time,1.033333);assert.equal(frame.number,31,'Retain the callback image, not a later DOM readback');
assert.equal(vm.runInContext('sourceFrame().number',context),32,'Independent late read observes the changed image');
'''
    result=subprocess.run(['node','-e','const STAGE='+json.dumps(stage)+';'+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.parametrize('cut', [False,True])
@pytest.mark.parametrize('audit_enabled', [False,True])
def test_secondary_video_callback_uses_its_own_frame_and_image(cut,audit_enabled):
    source=stage_script()
    body=source.split('const observe=(now,frame)=>{',1)[1].split('\n      };',1)[0]
    script=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');let scheduled=0,checks=0;
const context={disposed:false,playing:true,audit:AUDIT,video:{paused:false},packet:{cut_segment:CUT,fps:30},
 item:{path:['inset'],end:5},metrics:{},media:{requestVideoFrameCallback(){scheduled++;return scheduled;}},
 sourceFrame(which){assert.equal(which,context.item,'The listener must sample its own image, not the primary video');return{number:61};},
 recordVideoQuality(){},standalonePair:()=>false,freezeFollower(){throw Error('This is not the final frame');},checkReady(){checks++;}};
vm.runInNewContext('const observe=(now,frame)=>{'+BODY+'};observe(0,{mediaTime:2.033333,expectedDisplayTime:20,presentedFrames:2});',context);
assert.equal(context.item.firstFrame,true);assert.equal(context.item.frame.media_time,2.033333);
assert.equal(scheduled,1);assert.equal(checks,1);
if(AUDIT){assert.equal(context.metrics.video_frames.length,1);assert.equal(context.metrics.video_frames[0].number,61);}
else assert.equal(context.metrics.video_frames,undefined);
'''
    prefix='const BODY='+json.dumps(body)+',CUT='+json.dumps(cut)+',AUDIT='+json.dumps(audit_enabled)+';'
    result=subprocess.run(['node','-e',prefix+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr
