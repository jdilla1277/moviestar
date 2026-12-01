"""Real JS coordinator cancellation tests, independent of browser timing."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which('node'), reason='Node required')
@pytest.mark.parametrize('action', ['play', 'pause', 'seek', 'dispose', 'failure'])
def test_two_video_playback_waits_for_both_seeks_and_cancels_owned_work(action):
    module = (Path(__file__).parents[1]/'src/moviestar/preview_native_videos.mjs').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const {createVideoGroup}=await import(MODULE);
function video(){return {currentTime:0,readyState:4,seeking:false,paused:true,plays:0,listeners:new Map(),
 addEventListener(k,f){this.listeners.set(k,f);},removeEventListener(k){this.listeners.delete(k);},
 play(){this.plays++;this.paused=false;return Promise.resolve();},pause(){this.paused=true;},
 removeAttribute(){this.removed=true;},load(){},cancelVideoFrameCallback(){}};}
const a=video(),b=video();a.currentTime=1;b.currentTime=4;
const group=createVideoGroup([{video:a,start:1,end:6},{video:b,start:4,end:9}]);
const seeking=group.seek(2),play=group.play();await Promise.resolve();
assert.equal(a.plays+b.plays,0,'Both first frames must be sought before playback');
assert.equal(a.currentTime,3.00001);assert.equal(b.currentTime,6.00001);
if(ACTION==='pause')group.pause();
if(ACTION==='dispose')group.dispose();
if(ACTION==='seek'){
 const next=group.seek(1);a.listeners.get('seeked')?.();b.listeners.get('seeked')?.();await next;
}
if(ACTION==='failure'){
 a.play=()=>Promise.reject(Error('decoder failed'));
}
a.listeners.get('seeked')?.();b.listeners.get('seeked')?.();
await seeking;
if(ACTION==='failure'){await assert.rejects(play,/decoder failed/);assert.equal(a.paused,true);assert.equal(b.paused,true);}
else await play;
if(ACTION==='play')assert.equal(a.plays+b.plays,2);
else assert.equal(a.paused&&b.paused,true);
assert.equal(a.listeners.size+b.listeners.size,0,'No abandoned seek listeners');
if(ACTION!=='dispose'){group.pause();group.dispose();}
assert.equal(a.removed&&b.removed,true,'Both decoders are released');
'''
    prefix = f'const MODULE={json.dumps(module)},ACTION={json.dumps(action)};\n'
    result = subprocess.run(['node', '--input-type=module', '-e', prefix+script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node required')
@pytest.mark.parametrize('action', ['play', 'pause', 'dispose', 'seek'])
@pytest.mark.parametrize('delayed', ['a', 'b'])
def test_both_audio_clock_play_promises_are_owned_and_cancelable(action, delayed):
    module = (Path(__file__).parents[1]/'src/moviestar/preview_native_videos.mjs').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const {createVideoGroup}=await import(MODULE);let release;
const make=()=>({currentTime:1,playbackRate:1,plays:0,paused:true,
 play(){this.plays++;this.paused=false;return Promise.resolve();},pause(){this.paused=true;},removeAttribute(){},load(){}});
const a=make(),b=make(),slow=DELAYED==='a'?a:b;
slow.play=function(){this.plays++;this.paused=false;return new Promise(r=>release=r);};
const group=createVideoGroup([{video:a,start:1,end:6,primary:true},{video:b,start:1,end:6}]);
const play=group.play();await new Promise(r=>setImmediate(r));
assert.equal(a.plays,1);assert.equal(b.plays,1,'Both audio-clock pipelines start together');
if(ACTION==='pause')group.pause();
if(ACTION==='dispose')group.dispose();
if(ACTION==='seek')await group.seek(0);
release();await play;
assert.equal(a.paused&&b.paused,ACTION!=='play','Canceled startup cannot restart either video');
group.dispose();
'''
    prefix = f'const MODULE={json.dumps(module)},ACTION={json.dumps(action)},DELAYED={json.dumps(delayed)};\n'
    result = subprocess.run(['node', '--input-type=module', '-e', prefix+script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node required')
def test_startup_does_not_report_drift_against_a_paused_voice_clock():
    module = (Path(__file__).parents[1]/'src/moviestar/preview_native_videos.mjs').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const {createVideoGroup}=await import(MODULE);
const clock={start:1,video:{currentTime:1,paused:true}},follower={start:2,video:{currentTime:2.2,paused:false,seeking:false}};
const group=createVideoGroup([clock,follower]);
assert.doesNotThrow(()=>group.synchronize(clock),'Do not compare running time against a paused clock');
clock.video.paused=false;assert.throws(()=>group.synchronize(clock),/lost synchronization/,'Real running drift still fails');
'''
    result = subprocess.run(['node', '--input-type=module', '-e', f'const MODULE={json.dumps(module)};\n'+script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout+result.stderr


@pytest.mark.skipif(not shutil.which('node'), reason='Node required')
@pytest.mark.parametrize('cancel', [False, True])
@pytest.mark.parametrize('source_offset', [0, .02])
def test_prepared_frame_seek_waits_for_destination_pixels_not_only_seeked(cancel, source_offset):
    module = (Path(__file__).parents[1]/'src/moviestar/preview_native_videos.mjs').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const {createVideoGroup}=await import(MODULE);
let callback,visible=120,nextId=0;
const video={currentTime:4,playbackRate:1,paused:true,listeners:new Map(),
 pause(){},removeAttribute(){},load(){},
 addEventListener(k,f){this.listeners.set(k,f);},removeEventListener(k){this.listeners.delete(k);},
 requestVideoFrameCallback(fn){callback=fn;return ++nextId;},cancelVideoFrameCallback(){callback=null;}};
const group=createVideoGroup([{video,start:4+SOURCE_OFFSET,end:7+SOURCE_OFFSET,fps:30}]);
let settled=false;
const pending=group.seek(89/30,{presented:true}).then(ok=>{settled=true;return ok;});
// A seeked event can precede the destination's presentation. Copying a held
// canvas here would preserve the starting barcode 120 instead of frame 209.
video.listeners.get('seeked')();await new Promise(r=>setImmediate(r));
assert.equal(settled,false,'Preparing held pixels must wait beyond seeked');
callback(0,{mediaTime:4});await new Promise(r=>setImmediate(r));
assert.equal(settled,false,'A stale presentation is not the requested frame');
callback(0,{mediaTime:7});await new Promise(r=>setImmediate(r));
assert.equal(settled,false,'A future neighboring frame is not the seek frame');
callback(0,{mediaTime:208/30});await new Promise(r=>setImmediate(r));
assert.equal(settled,false,'The preceding neighboring frame is not the seek frame');
if(CANCEL){group.dispose();assert.equal(await pending,false);assert.equal(callback,null);}
else{
 visible=209;callback(0,{mediaTime:209/30});
 assert.equal(await pending,true);const heldPixels=visible;
 assert.equal(heldPixels,209,'The saved final canvas uses destination pixels');
 assert.equal(callback,null,'The owned readiness callback is released');group.dispose();
}
assert.equal(video.listeners.size,0);
'''
    prefix=f'const MODULE={json.dumps(module)},CANCEL={json.dumps(cancel)},SOURCE_OFFSET={json.dumps(source_offset)};\n'
    result=subprocess.run(['node','--input-type=module','-e',prefix+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.parametrize('action', ['complete', 'pause', 'dispose'])
def test_three_picture_startup_waits_for_all_presentations_and_restores_first_pixels(action):
    module = (Path(__file__).parents[1] / 'src/moviestar/preview_native_videos.mjs').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const {createVideoGroup}=await import(MODULE);
Object.defineProperty(globalThis,'performance',{value:{timeOrigin:1000,now:()=>100}});
const entries=Array.from({length:3},(_,index)=>{
 const callbacks=new Map(),listeners=new Map();let next=0,frames=0;
 const video={currentTime:index+1,paused:true,playbackRate:1,seeking:false,
  getVideoPlaybackQuality:()=>({totalVideoFrames:frames,droppedVideoFrames:0}),
  play(){this.paused=false;return Promise.resolve();},pause(){this.paused=true;},
  requestVideoFrameCallback(fn){callbacks.set(++next,fn);return next;},cancelVideoFrameCallback(id){callbacks.delete(id);},
  addEventListener(k,fn){listeners.set(k,fn);},removeEventListener(k){listeners.delete(k);},removeAttribute(){},load(){}};
 return{video,start:index+1,fps:30,rate:1,path:['scene',String(index)],callbacks,listeners,
  emit(point){const [id,fn]=callbacks.entries().next().value;callbacks.delete(id);video.currentTime=point.mediaTime;frames++;fn(0,point);}};
});
const group=createVideoGroup(entries);let settled=false;
const measuring=group.measureStartup().then(result=>{settled=true;return result;});measuring.catch(()=>{});
await new Promise(r=>setImmediate(r));
assert.deepEqual(entries.map(e=>e.callbacks.size),[1,1,1],'Every decoder must produce its own presentation evidence');
for(let i=0;i<2;i++)entries[i].emit({mediaTime:entries[i].start+1/30,expectedDisplayTime:100+[20,50][i]+1000/30});
await new Promise(r=>setImmediate(r));assert.equal(settled,false,'A fast primary cannot publish readiness for two listeners');
if(ACTION!=='complete'){
 group[ACTION]();assert.equal(await measuring,null);assert.ok(entries.every(e=>e.video.paused&&e.callbacks.size===0));
}else{
 entries[2].emit({mediaTime:entries[2].start+1/30,expectedDisplayTime:100+80+1000/30});
 await new Promise(r=>setImmediate(r));assert.equal(settled,false,'Restore all three first pictures before readiness');
 for(const entry of entries){entry.listeners.get('seeked')();entry.emit({mediaTime:entry.start,expectedDisplayTime:250});}
 const measured=await measuring;assert.ok(Math.abs(measured.lead-.08)<1e-9,'Reserve the slowest actual presentation lead');
 assert.equal(measured.pictures.length,3);assert.equal(measured.preparation_frames,3);assert.equal(measured.preparation_drops,0);
 assert.ok(entries.every(e=>e.video.paused&&Math.abs(e.video.currentTime-e.start)<.0001&&e.callbacks.size===0));
 group.dispose();
}
'''
    result = subprocess.run(['node', '--input-type=module', '-e',
        'const MODULE=' + json.dumps(module) + ';const ACTION=' + json.dumps(action) + ';\n' + script],
        capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('outcome',['resolved','canceled','rejected'])
def test_transport_audit_preserves_delayed_play_and_seek_presentation(outcome):
    module = (Path(__file__).parents[1]/'src/moviestar/preview_native_videos.mjs').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const {createVideoGroup}=await import(MODULE);
let now=100,release,reject,callback;const events=[],listeners=new Map();
Object.defineProperty(globalThis,'performance',{value:{timeOrigin:1000,now:()=>now}});
const video={currentTime:1,paused:true,seeking:false,readyState:4,playbackRate:1,
 play(){this.paused=false;return new Promise((r,j)=>{release=r;reject=j;});},pause(){this.paused=true;},
 addEventListener(k,f){listeners.set(k,f);},removeEventListener(k){listeners.delete(k);},
 requestVideoFrameCallback(f){callback=f;return 1;},cancelVideoFrameCallback(){callback=null;},
 removeAttribute(){},load(){}};
const group=createVideoGroup([{video,start:1,fps:30,path:['scene','picture']}],{onTransport:e=>events.push(e)});
const started=group.play();await new Promise(r=>setImmediate(r));
assert.equal(events[0].kind,'play-request');assert.equal(events[0].at,1100);
now=250;video.currentTime=1.15;
if(OUTCOME==='canceled')group.pause();
if(OUTCOME==='rejected'){reject(Error('decoder unavailable'));await assert.rejects(started,/decoder unavailable/);}
else{release();await started;assert.equal(events[1].canceled,OUTCOME==='canceled');}
assert.equal(events[1].kind,OUTCOME==='rejected'?'play-rejected':'play-resolved');assert.equal(events[1].at,1250);
assert.equal(events[1].current_time,1.15);assert.deepEqual(events[1].path,['scene','picture']);
const seek=group.seek(0,{presented:true});now=270;listeners.get('seeked')();
assert.equal(events.at(-1).kind,'seeked');
now=300;callback(now,{mediaTime:1,expectedDisplayTime:305,presentedFrames:7});await seek;
assert.equal(events.at(-1).kind,'seek-ready');assert.equal(events.at(-1).frame.media_time,1);
assert.equal(events.at(-1).frame.display_epoch,1305);
group.dispose();
'''
    result=subprocess.run(['node','--input-type=module','-e','const MODULE='+json.dumps(module)+';const OUTCOME='+json.dumps(outcome)+';\n'+script],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stdout+result.stderr
