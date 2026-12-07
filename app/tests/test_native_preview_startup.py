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


@pytest.mark.skipif(not shutil.which('node'), reason='Node is required')
def test_standalone_end_timers_refresh_on_rate_and_clock_shifts():
    stage=stage_script()
    script=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
let nowMs=1000,nextTimer=1;
const timers=new Map();
function runDue(untilMs){
  while(true){
    let earliest=null;
    for(const [id,entry] of timers){
      if(entry.at<=untilMs&&(!earliest||entry.at<earliest.at))earliest={id,...entry};
    }
    if(!earliest)break;
    timers.delete(earliest.id);nowMs=earliest.at;earliest.fn();
  }
  nowMs=Math.max(nowMs,untilMs);
}
function makeNode(){
  const children=new Set();
  return {children,append(c){children.add(c);c.parent=this;},removeChild(c){children.delete(c);}};
}
function makeCanvas(){
  return {style:{},width:0,height:0,remove(){this.parent?.removeChild(this);},
    getContext:()=>({drawImage(){},getImageData:()=>({data:new Uint8ClampedArray(128*17*4)})})};
}
function runCase(fn){
  timers.clear();nowMs=1000;nextTimer=1;
  const context={
    window:{moviestarScene:{entries:[],applyMotion(){}}},
    document:{createElement:()=>makeCanvas()},
    location:{search:'?request=unit'},URLSearchParams,AbortController,
    performance:{now:()=>nowMs,timeOrigin:0},Date,
    fetch:()=>new Promise(()=>{}),
    setTimeout(cb,ms){const id=nextTimer++;timers.set(id,{at:nowMs+Math.max(0,ms||0),fn:cb});return id;},
    clearTimeout(id){timers.delete(id);},
    requestAnimationFrame:cb=>cb(),console,
  };
  vm.createContext(context);vm.runInContext(STAGE,context);
  vm.runInContext(`
    const makeVideo=(start,rate)=>({currentTime:start,playbackRate:rate,paused:false,seeking:false,readyState:4,
      videoWidth:640,videoHeight:360,style:{},parentElement:makeNode(),
      pause(){this.paused=true;},requestVideoFrameCallback(){return 1;},
      getVideoPlaybackQuality(){return{totalVideoFrames:150,droppedVideoFrames:0};}});
    const a=makeVideo(1,1),b=makeVideo(2,1.04);
    video=a;
    videos.push(
      {video:a,path:['main'],start:1,end:6,fps:30,rate:1,primary:true,endFrame:makeCanvas()},
      {video:b,path:['inset'],start:2,end:7,fps:30,rate:1,primary:false,endFrame:makeCanvas()}
    );
    packet={fps:30,source_start:1,source_end:6,samples:Array(150).fill({nodes:[]})};
    videoGroup={pause(){a.pause();b.pause();},synchronize(){},async seek(at){a.currentTime=1+at;b.currentTime=2+at;return true;}};
    playing=true;readyDone=true;resolveReady(true);
  `,Object.assign(context,{makeNode,makeCanvas}));
  return fn(context);
}

(async()=>{
  // 1a: Follower starts at 1.04x catch-up rate, then returns to 1.0x mid-clip.
  // Stale frame-1 timer must not freeze the follower ~191ms early.
  await runCase(async ctx=>{
    vm.runInContext(`
      const item=videos[1],media=item.video;
      const observe=(now,frame)=>{${OBSERVE}};
      globalThis.observeFollower=observe;
      observe(1000,{mediaTime:2+1/30,expectedDisplayTime:1031.5,presentedFrames:2});
      videos[1].video.playbackRate=1;
    `,ctx);
    nowMs=2000;
    vm.runInContext(`observeFollower(2000,{mediaTime:3.0,expectedDisplayTime:2031.5,presentedFrames:31});`,ctx);
    runDue(5800);
    assert.equal(vm.runInContext('videos[1].frozen',ctx),undefined,'Refreshed follower timer must not fire at stale 1.04x projection');
    runDue(5970);
    assert.ok(vm.runInContext('Boolean(videos[1].frozen)',ctx),'Follower holds end picture at refreshed 1.0x commit time');
  });

  // 1b: Mid-clip shared +200ms display shift (> 4*frameMs) must push both
  // endPictureTimer and stopTimer forward rather than truncating playback.
  await runCase(async ctx=>{
    vm.runInContext(`
      onFrame(1000,{mediaTime:1+1/30,expectedDisplayTime:1031.5,presentedFrames:2});
    `,ctx);
    nowMs=3666.67;
    vm.runInContext(`
      onFrame(3666.67,{mediaTime:3.5,expectedDisplayTime:3698.17,presentedFrames:76});
    `,ctx);
    runDue(6050);
    assert.equal(vm.runInContext('frozenFrame',ctx),undefined,'Shifted clip must not freeze at stale frame-1 projection');
    assert.equal(vm.runInContext('playing',ctx),true,'Shifted clip must not stop at stale frame-1 projection');
    runDue(6135);
    assert.ok(vm.runInContext('Boolean(frozenFrame)',ctx),'Primary holds at shifted final-frame commit');
    assert.equal(vm.runInContext('playing',ctx),true,'Audio/playback continues until shifted scanout end');
    runDue(6200);
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(vm.runInContext('playing',ctx),false,'Primary stops after shifted scanout end');
    assert.equal(ctx.window.moviestarLiveStage.metrics.finished,true);
  });
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    observe=stage.split('const observe=(now,frame)=>{',1)[1].split('\n      };',1)[0]
    result=subprocess.run(['node','-e','const STAGE='+json.dumps(stage)+',OBSERVE='+json.dumps(observe)+';\n'+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node is required')
def test_standalone_end_uses_commit_clock_and_holds_unheld_end_callbacks():
    stage=stage_script()
    script=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
let nowMs=5000,nextTimer=1;
const timers=new Map();
function runDue(untilMs){
  while(true){
    let earliest=null;
    for(const [id,entry] of timers){
      if(entry.at<=untilMs&&(!earliest||entry.at<earliest.at))earliest={id,...entry};
    }
    if(!earliest)break;
    timers.delete(earliest.id);nowMs=earliest.at;earliest.fn();
  }
  nowMs=Math.max(nowMs,untilMs);
}
function makeNode(){
  const children=new Set();
  return {children,append(c){children.add(c);c.parent=this;},removeChild(c){children.delete(c);}};
}
function makeCanvas(pixel=0){
  return {pixel,style:{},width:640,height:360,remove(){this.parent?.removeChild(this);},
    getContext:()=>({drawImage(img){this.copied=img.pixel;},getImageData:()=>({data:new Uint8ClampedArray(128*17*4)})})};
}

// 2a: 60 fps with L = 31.5ms (> frameMs = 16.67ms). Hold must install before
// item.end reaches BeginMainFrame (now + 33.33ms), not at expectedDisplayTime + 16.67ms.
{
  timers.clear();nowMs=5000;nextTimer=1;
  const context={
    window:{moviestarScene:{entries:[],applyMotion(){}}},
    document:{createElement:()=>makeCanvas()},
    location:{search:'?request=unit'},URLSearchParams,AbortController,
    performance:{now:()=>nowMs,timeOrigin:0},Date,
    fetch:()=>new Promise(()=>{}),
    setTimeout(cb,ms){const id=nextTimer++;timers.set(id,{at:nowMs+Math.max(0,ms||0),fn:cb});return id;},
    clearTimeout(id){timers.delete(id);},
    requestAnimationFrame:cb=>cb(),console,
  };
  vm.createContext(context);vm.runInContext(STAGE,context);
  vm.runInContext(`
    const makeVideo=start=>({currentTime:start,playbackRate:1,paused:false,seeking:false,readyState:4,
      videoWidth:640,videoHeight:360,style:{},parentElement:makeNode(),
      pause(){this.paused=true;},requestVideoFrameCallback(){return 1;},
      getVideoPlaybackQuality(){return{totalVideoFrames:298,droppedVideoFrames:0};}});
    const a=makeVideo(1),b=makeVideo(2);video=a;
    videos.push(
      {video:a,path:['main'],start:1,end:6,fps:60,rate:1,primary:true,endFrame:makeCanvas(179)},
      {video:b,path:['inset'],start:2,end:7,fps:60,rate:1,primary:false,endFrame:makeCanvas(209)}
    );
    packet={fps:60,source_start:1,source_end:6,samples:Array(300).fill({nodes:[]})};
    videoGroup={pause(){a.pause();b.pause();},synchronize(){},async seek(){return true;}};
    playing=true;readyDone=true;resolveReady(true);
    onFrame(5000,{mediaTime:6-2/60,expectedDisplayTime:5031.5,presentedFrames:299});
    const item=videos[1],media=b;
    const observe=(now,frame)=>{${OBSERVE}};
    observe(5000,{mediaTime:7-2/60,expectedDisplayTime:5031.5,presentedFrames:299});
  `,Object.assign(context,{makeNode,makeCanvas}));
  runDue(5020);
  assert.ok(vm.runInContext('Boolean(frozenFrame)',context),'Primary hold installs before item.end BeginMainFrame at 60fps');
  assert.ok(vm.runInContext('Boolean(videos[1].frozen)',context),'Follower hold installs before item.end BeginMainFrame at 60fps');
  assert.equal(vm.runInContext('playing',context),true,'Playback continues through final scanout');
}

// 2c: Retroactive rVFC (now > frame.expectedDisplayTime) and zero-margin BMF
// race must still install the hold comfortably before BeginMainFrame(N - 1).
for(const priorLead of [true,false]){
  timers.clear();nowMs=1066.9;nextTimer=1;
  const context={
    window:{moviestarScene:{entries:[],applyMotion(){}}},
    document:{createElement:()=>makeCanvas()},
    location:{search:'?request=unit'},URLSearchParams,AbortController,
    performance:{now:()=>nowMs,timeOrigin:0},Date,
    fetch:()=>new Promise(()=>{}),
    setTimeout(cb,ms){const id=nextTimer++;timers.set(id,{at:nowMs+Math.max(0,ms||0),fn:cb});return id;},
    clearTimeout(id){timers.delete(id);},
    requestAnimationFrame:cb=>cb(),console,
  };
  vm.createContext(context);vm.runInContext(STAGE,context);
  vm.runInContext(`
    const makeVideo=start=>({currentTime:start,playbackRate:1,paused:false,seeking:false,readyState:4,
      videoWidth:640,videoHeight:360,style:{},parentElement:makeNode(),
      pause(){this.paused=true;},requestVideoFrameCallback(){return 1;},
      getVideoPlaybackQuality(){return{totalVideoFrames:147,droppedVideoFrames:0};}});
    const a=makeVideo(1),b=makeVideo(2);video=a;
    videos.push(
      {video:a,path:['main'],start:1,end:6,fps:30,rate:1,primary:true,endFrame:makeCanvas(179)},
      {video:b,path:['inset'],start:2,end:7,fps:30,rate:1,primary:false,endFrame:makeCanvas(209)}
    );
    packet={fps:30,source_start:1,source_end:6,samples:Array(150).fill({nodes:[]})};
    videoGroup={pause(){a.pause();b.pause();},synchronize(){},async seek(){return true;}};
    playing=true;readyDone=true;resolveReady(true);
    const item=videos[1],media=b;
    const observe=(now,frame)=>{${OBSERVE}};
    globalThis.observeInset=observe;
  `,Object.assign(context,{makeNode,makeCanvas}));
  if(priorLead){
    // Earlier synchronized callbacks establish +16.7ms compositor lead.
    vm.runInContext(`
      onFrame(1066.9,{mediaTime:6-4/30,expectedDisplayTime:1083.6,presentedFrames:146});
      observeInset(1066.9,{mediaTime:7-4/30,expectedDisplayTime:1083.6,presentedFrames:146});
    `,context);
  }
  // Last unsuppressed frame (N-3, remaining=100ms, scanout=1116.9ms -> final
  // scanout=1183.57ms, BeginMainFrame(N-1)=1166.9ms):
  // - primary receives non-retroactive rVFC at now=1100.2 (lead=+16.7ms)
  // - inset receives retroactive rVFC one vsync late at now=1133.5 (lead=-16.6ms)
  nowMs=1100.2;
  vm.runInContext(`onFrame(1100.2,{mediaTime:6-3/30,expectedDisplayTime:1116.9,presentedFrames:147});`,context);
  nowMs=1133.5;
  vm.runInContext(`observeInset(1133.5,{mediaTime:7-3/30,expectedDisplayTime:1116.9,presentedFrames:147});`,context);
  // Both holds must fire with lead margin before BeginMainFrame(N-1) at 1166.9ms
  // (and well after BeginMainFrame(N-2) at 1133.5ms).
  runDue(1162);
  assert.ok(vm.runInContext('Boolean(frozenFrame)',context),
    `Primary hold must install before BeginMainFrame(N-1) with macrotask margin (priorLead=${priorLead})`);
  assert.ok(vm.runInContext('Boolean(videos[1].frozen)',context),
    `Retroactive inset hold must install before BeginMainFrame(N-1) (priorLead=${priorLead})`);
  assert.equal(vm.runInContext('playing',context),true,'Playback continues through final scanout');
}

// 2b: Unheld item.end callback arriving before endPictureTimer fires must
// install holdEndPicture immediately, avoid sampling live out-of-trim pixels,
// and exclude item.end from metrics.frames / metrics.video_frames.
{
  timers.clear();nowMs=5000;nextTimer=1;
  const sampledSources=[];
  const sampleCtx={
    drawImage(img,sx){if(sx===0)sampledSources.push(img.pixel);},
    getImageData:()=>({data:new Uint8ClampedArray(128*17*4)}),
  };
  let created=0;
  const context={
    window:{moviestarScene:{entries:[],applyMotion(){}}},
    document:{createElement(){
      created++;
      if(created===1)return {width:0,height:0,getContext:()=>sampleCtx};
      return makeCanvas();
    }},
    location:{search:'?audit=1'},URLSearchParams,AbortController,
    performance:{now:()=>nowMs,timeOrigin:0},Date,
    fetch:()=>new Promise(()=>{}),
    setTimeout(cb,ms){const id=nextTimer++;timers.set(id,{at:nowMs+Math.max(0,ms||0),fn:cb});return id;},
    clearTimeout(id){timers.delete(id);},
    requestAnimationFrame:cb=>cb(),console,
  };
  vm.createContext(context);vm.runInContext(STAGE,context);
  vm.runInContext(`
    const makeVideo=(start,pixel)=>({pixel,tagName:'VIDEO',currentTime:start,playbackRate:1,paused:false,seeking:false,readyState:4,
      videoWidth:640,videoHeight:360,style:{},parentElement:makeNode(),
      pause(){this.paused=true;},requestVideoFrameCallback(){return 1;},
      getVideoPlaybackQuality(){return{totalVideoFrames:150,droppedVideoFrames:0};}});
    const a=makeVideo(6,180),b=makeVideo(7,210);video=a;
    videos.push(
      {video:a,path:['main'],start:1,end:6,fps:30,rate:1,primary:true,endFrame:makeCanvas(179),beforePlay:{totalVideoFrames:0,droppedVideoFrames:0}},
      {video:b,path:['inset'],start:2,end:7,fps:30,rate:1,primary:false,endFrame:makeCanvas(209),beforePlay:{totalVideoFrames:0,droppedVideoFrames:0}}
    );
    packet={fps:30,source_start:1,source_end:6,samples:Array(150).fill({nodes:[]})};
    videoGroup={pause(){a.pause();b.pause();},synchronize(){},async seek(){return true;}};
    playing=true;readyDone=true;resolveReady(true);
    onFrame(5000,{mediaTime:6.0,expectedDisplayTime:5031.5,presentedFrames:151});
    const item=videos[1],media=b;
    const observe=(now,frame)=>{${OBSERVE}};
    observe(5000,{mediaTime:7.0,expectedDisplayTime:5031.5,presentedFrames:151});
  `,Object.assign(context,{makeNode,makeCanvas}));
  const metrics=context.window.moviestarLiveStage.metrics;
  assert.ok(vm.runInContext('Boolean(frozenFrame)',context),'Primary hold installs synchronously on unheld item.end callback');
  assert.ok(vm.runInContext('Boolean(videos[1].frozen)',context),'Follower hold installs synchronously on unheld item.end callback');
  assert.deepEqual(sampledSources,[],'Live out-of-trim video pixels must never be sampled');
  assert.equal(metrics.frames.length,0,'Out-of-trim primary callback must not enter metrics.frames');
  assert.equal((metrics.video_frames??[]).length,0,'Out-of-trim callbacks must not enter metrics.video_frames');
  assert.equal(metrics.held_decoder_frames?.length,2,'Both read-ahead callbacks are retained in held_decoder_frames');
}
'''
    observe=stage.split('const observe=(now,frame)=>{',1)[1].split('\n      };',1)[0]
    result=subprocess.run(['node','-e','const STAGE='+json.dumps(stage)+',OBSERVE='+json.dumps(observe)+';\n'+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node is required')
def test_play_clears_held_end_canvases_and_tracks_finish_settle_seek():
    stage=stage_script()
    script=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
function makeNode(){
  const children=new Set();
  return {children,append(c){children.add(c);c.parent=this;},removeChild(c){children.delete(c);}};
}
function setup(){
  const canvases=[];
  const context={
    window:{moviestarScene:{entries:[],applyMotion(){}}},
    document:{createElement(){
      const c={style:{},width:0,height:0,removed:false,
        remove(){this.removed=true;this.parent?.removeChild(this);},
        getContext:()=>({drawImage(){},getImageData:()=>({data:new Uint8ClampedArray(128*17*4)})})};
      canvases.push(c);return c;
    }},
    location:{search:'?request=unit'},URLSearchParams,AbortController,
    performance:{now:()=>1,timeOrigin:0},Date,
    fetch:()=>new Promise(()=>{}),clearTimeout(){},setTimeout:()=>1,
    requestAnimationFrame:cb=>cb(),console,
  };
  vm.createContext(context);vm.runInContext(STAGE,context);
  vm.runInContext(`
    const makeVideo=start=>({currentTime:start,playbackRate:1,paused:true,seeking:false,readyState:4,
      videoWidth:640,videoHeight:360,style:{},parentElement:makeNode(),
      pause(){this.paused=true;},async play(){this.paused=false;},
      getVideoPlaybackQuality(){return{totalVideoFrames:150,droppedVideoFrames:0};}});
    const a=makeVideo(5.95),b=makeVideo(6.95);video=a;
    audio={state:'running',currentTime:5,async resume(){},getOutputTimestamp:()=>({contextTime:1,performanceTime:1})};
    videos.push(
      {video:a,path:['main'],start:1,end:6,fps:30,rate:1,primary:true,endFrame:{}},
      {video:b,path:['inset'],start:2,end:7,fps:30,rate:1,primary:false,endFrame:{}}
    );
    packet={fps:30,source_start:1,source_end:6,samples:Array(150).fill({nodes:[]})};
    readyDone=true;resolveReady(true);
  `,Object.assign(context,{makeNode}));
  return context;
}

const flush=()=>new Promise(resolve=>setImmediate(resolve));

(async()=>{
  // 3a: Pause inside [finalCommit, end) hold window (this.time = 4.95 < 149/30)
  // and resume play() without seekTo(0): both held canvases must be cleared.
  {
    const ctx=setup();
    const seeks=[];
    ctx.testGroup={plays:0,pause(){},async play(){this.plays++;},async seek(at){seeks.push(at);return true;}};
    vm.runInContext(`
      videoGroup=testGroup;
      playing=true;
      videos.forEach(holdEndPicture);
    `,ctx);
    assert.equal(vm.runInContext('videos[0].video.parentElement.children.size',ctx),1);
    assert.equal(vm.runInContext('videos[1].video.parentElement.children.size',ctx),1);
    const api=ctx.window.moviestarLiveStage;
    api.pause();
    await api.play();
    assert.deepEqual(seeks,[],'Resuming before final frame should not reset to 0');
    assert.equal(ctx.testGroup.plays,1);
    assert.equal(vm.runInContext('frozenFrame',ctx),null,'play() clears primary held canvas');
    assert.equal(vm.runInContext('videos[1].frozen',ctx),null,'play() clears follower held canvas');
    assert.equal(vm.runInContext('videos[0].video.parentElement.children.size',ctx),0);
    assert.equal(vm.runInContext('videos[1].video.parentElement.children.size',ctx),0);
  }

  // 3b: Calling play() while finishScene()'s settle seek is still pending and
  // this.time < 149/30 must await the settle seek, restart at 0, and clear canvases.
  {
    const ctx=setup();
    const seeks=[];let resolveSettle;
    ctx.testGroup={plays:0,pause(){},async play(){this.plays++;},async seek(at){
      seeks.push(at);
      if(seeks.length===1){
        await new Promise(resolve=>resolveSettle=resolve);
        vm.runInContext(`videos[0].video.currentTime=1+${at};videos[1].video.currentTime=2+${at};`,ctx);
        return true;
      }
      vm.runInContext(`videos[0].video.currentTime=1+${at};videos[1].video.currentTime=2+${at};`,ctx);
      return true;
    }};
    vm.runInContext(`videoGroup=testGroup;playing=true;`,ctx);
    const finishingPromise=vm.runInContext('finishScene()',ctx);
    await flush();
    assert.equal(seeks.length,1,'finishScene started its settle seek');
    assert.ok(vm.runInContext('Boolean(frozenFrame)&&Boolean(videos[1].frozen)',ctx));
    const playPromise=ctx.window.moviestarLiveStage.play();
    await flush();
    assert.equal(ctx.testGroup.plays,0,'play() must wait for finishScene settle seek before starting');
    resolveSettle();
    await Promise.all([playPromise,finishingPromise]);
    assert.equal(seeks.length,2,'play() restarts at 0 after finishScene settle');
    assert.equal(seeks[1],0);
    assert.equal(ctx.testGroup.plays,1);
    assert.equal(vm.runInContext('frozenFrame',ctx),null);
    assert.equal(vm.runInContext('videos[1].frozen',ctx),null);
    assert.equal(ctx.window.moviestarLiveStage.time,0);
    assert.equal(ctx.window.moviestarLiveStage.metrics.finished,false);
  }

  // 3c: Manual seek(2) interrupting finishScene(), immediately followed by play(),
  // must play from 2 (not reset to 0) with held canvases cleared.
  {
    const ctx=setup();
    const seeks=[];let cancelSettle,resolveManual;
    ctx.testGroup={plays:0,pause(){},async play(){this.plays++;},async seek(at){
      seeks.push(at);
      if(seeks.length===1)return await new Promise(resolve=>cancelSettle=()=>resolve(false));
      cancelSettle?.();
      await new Promise(resolve=>resolveManual=resolve);
      vm.runInContext(`videos[0].video.currentTime=1+${at};videos[1].video.currentTime=2+${at};`,ctx);
      return true;
    }};
    vm.runInContext(`videoGroup=testGroup;playing=true;`,ctx);
    const finishingPromise=vm.runInContext('finishScene()',ctx);
    await flush();
    const api=ctx.window.moviestarLiveStage;
    const seekPromise=api.seek(2);
    const playPromise=api.play();
    await flush();
    assert.equal(ctx.testGroup.plays,0,'play() waits for the manual seek');
    resolveManual();
    await Promise.all([seekPromise,playPromise,finishingPromise]);
    assert.deepEqual(seeks,[149/30,2],'play() does not override manual seek(2) with seek(0)');
    assert.equal(ctx.testGroup.plays,1);
    assert.equal(vm.runInContext('frozenFrame',ctx),null);
    assert.equal(vm.runInContext('videos[1].frozen',ctx),null);
    assert.equal(api.time,2);
  }

  // 3d: Completed manual seek(2) followed by play() while a superseded
  // finishScene() is still awaiting outputMixer.drain() must play from 2, not 0.
  {
    const ctx=setup();
    const seeks=[];let resolveDrain;
    ctx.testGroup={plays:0,pause(){},async play(){this.plays++;},async seek(at){
      seeks.push(at);
      vm.runInContext(`videos[0].video.currentTime=1+${at};videos[1].video.currentTime=2+${at};`,ctx);
      return true;
    }};
    ctx.testMixer={drain:()=>new Promise(resolve=>resolveDrain=resolve)};
    vm.runInContext(`videoGroup=testGroup;outputMixer=testMixer;playing=true;`,ctx);
    const finishingPromise=vm.runInContext('finishScene()',ctx);
    await flush();
    // settle seek finished, finishScene() is now suspended inside outputMixer.drain()
    assert.equal(vm.runInContext('finishing',ctx),true);
    assert.equal(vm.runInContext('pendingStageSeek',ctx),null);
    const api=ctx.window.moviestarLiveStage;
    await api.seek(2);
    assert.equal(api.time,2);
    assert.equal(vm.runInContext('finishing',ctx),true,'drain() is still pending');
    await api.play();
    resolveDrain();
    await finishingPromise;
    assert.deepEqual(seeks,[149/30,2],'Superseded finishScene() in drain() must not reset completed seek(2) to 0');
    assert.equal(ctx.testGroup.plays,1);
    assert.equal(vm.runInContext('frozenFrame',ctx),null);
    assert.equal(vm.runInContext('videos[1].frozen',ctx),null);
    assert.equal(api.time,2);
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    result=subprocess.run(['node','-e','const STAGE='+json.dumps(stage)+';\n'+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr
