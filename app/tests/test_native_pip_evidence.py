"""Acceptance controls use generated observations, without launching a browser."""
from pathlib import Path
import subprocess


def test_pip_evidence_distinguishes_missing_callbacks_from_broken_playback():
    module = (Path(__file__).parents[2]/'experiments/live_browser_preview/pip_evidence.mjs').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const {assertPipPlayback,callbackSuppressionReason}=await import(MODULE);
for(const count of [1,2,3,4]){
 assert.equal(callbackSuppressionReason({running:true,mediaTime:1+29/30,count,stride:2,omitFinal:true}),'end');
}
assert.equal(callbackSuppressionReason({running:true,mediaTime:1.2,count:2,stride:2,omitFinal:true}),'stride');
assert.equal(callbackSuppressionReason({running:true,mediaTime:1.2,lastDeliveredMediaTime:1.1,count:2,stride:2,omitFinal:true}),null,
 'Do not compound browser callback coalescing with deliberate thinning');
assert.equal(callbackSuppressionReason({running:false,mediaTime:1+29/30,count:2,stride:2,omitFinal:true}),null);
assert.equal(callbackSuppressionReason({running:true,mediaTime:1.2,count:1,stride:2,omitFinal:true}),null);
function fixture(){
 const media=[{path:['main'],source_start:1,source_end:2},{path:['inset'],source_start:2,source_end:3}];
 return [{fps:30,media,
  before:{videos:media.map(m=>({path:m.path,source:{number:m.source_start*30},media_time:m.source_start,paused:true,seeking:false,ready_state:4}))},
  after:{videos:media.map(m=>({path:m.path,source:{number:m.source_end*30-1},paused:true,seeking:false,ready_state:4}))},
  quality:media.map(m=>({path:m.path,total_frames:30,dropped_frames:0})),
  frames:media.flatMap(m=>Array.from({length:29},(_,i)=>({path:m.path,media_time:m.source_start+(i+1)/30,
    number:m.source_start*30+i+1,presented_frames:5+i+1,display_time:1000+(i+1)*1000/30}))) }];
}
assert.equal(assertPipPlayback(fixture()).length,2);
const sparse=fixture();sparse[0].frames=sparse[0].frames.filter(f=>(f.number%30)%3!==2);
assert.equal(sparse[0].frames.filter(f=>f.path[0]==='inset').length,19);
assert.equal(assertPipPlayback(sparse).length,2,'Correct playback must survive sparse callbacks, including an absent final callback');
const coalesced=fixture();coalesced[0].frames=coalesced[0].frames.filter(f=>f.number%4===1);
assert.equal(assertPipPlayback(coalesced).length,2,'Browser coalescing plus deliberate thinning can leave four-frame gaps');
const shared=fixture();shared[0].frames.forEach(f=>{if(f.number%30>15)f.display_time+=100;});
assert.equal(assertPipPlayback(shared).length,2,'Shared clock movement is not a difference between the two pictures');
const interleaved=fixture();interleaved[0].frames=interleaved[0].frames.filter(f=>(f.number%2)===(f.path[0]==='inset'?1:0));
interleaved[0].frames.forEach(f=>f.display_time+=(f.number%30)*4);
assert.equal(assertPipPlayback(interleaved).length,2,'Compare sparse disjoint callbacks at corresponding source positions');
const inside=fixture();inside[0].frames.forEach(f=>{if(f.path[0]==='inset')f.display_time+=49.9;});
assert.equal(assertPipPlayback(inside).length,2,'The existing 50ms picture synchronization limit is unchanged');
function rejects(change,pattern){const evidence=fixture();change(evidence[0]);assert.throws(()=>assertPipPlayback(evidence),pattern);}
// Review regression: an early-ending stream must not hide late drift.
rejects(s=>{s.frames=s.frames.filter(f=>f.path[0]!=='main'||f.number<=40);
 s.frames.forEach(f=>{if(f.path[0]==='inset'&&f.number>=80)f.display_time+=200;});},/temporal observation coverage/i);
rejects(s=>s.frames=s.frames.filter(f=>f.number%30<=10),/temporal observation coverage/i);
rejects(s=>s.frames=s.frames.filter(f=>f.number%30>=10),/temporal observation coverage/i);
rejects(s=>s.frames=s.frames.filter(f=>f.path[0]!=='main'||f.number<=40||f.number>=50),/temporal observation coverage/i);
rejects(s=>s.frames=s.frames.filter(f=>f.path[0]!=='main'||f.number<=40||f.number>=45),/temporal observation coverage/i);
rejects(s=>{s.frames=s.frames.filter(f=>f.path[0]!=='main'||f.number<58);
 s.frames.forEach(f=>{if(f.path[0]==='inset'&&f.number>=88)f.display_time+=200;});},/unpaired picture clock/i);
rejects(s=>s.frames.forEach(f=>{if(f.path[0]==='inset')f.number=60;}),/pixel/);
rejects(s=>s.frames.forEach(f=>{if(f.path[0]==='inset')f.number-=2;}),/pixel/);
rejects(s=>s.frames.forEach(f=>{if(f.path[0]==='inset')f.display_time+=100;}),/synchron/);
rejects(s=>s.frames.forEach(f=>{if(f.path[0]==='inset')f.display_time+=50.1;}),/synchron/);
rejects(s=>s.frames.forEach(f=>{if(f.number%30>15)f.display_time+=f.path[0]==='inset'?40:-40;}),/synchron/);
rejects(s=>s.quality[1].total_frames=12,/presentation coverage/);
rejects(s=>s.quality[1].dropped_frames=1,/dropped/);
rejects(s=>s.frames=s.frames.filter(f=>f.path[0]!=='inset'),/observations/);
rejects(s=>s.frames=s.frames.filter(f=>f.path[0]!=='inset'||f.number===61),/observations/);
rejects(s=>s.frames.forEach(f=>{if(f.path[0]==='inset'&&f.number>65)f.presented_frames--;}),/presentation progression/);
rejects(s=>s.frames.forEach(f=>{if(f.path[0]==='inset'&&f.number>65)f.presented_frames++;}),/presentation progression/);
rejects(s=>s.before.videos[1].source.number++,/first picture/);
rejects(s=>s.after.videos[1].source.number--,/final picture/);
rejects(s=>s.after.videos[1].paused=false,/held/);
rejects(s=>s.quality.pop(),/quality/);
rejects(s=>s.frames[2].display_time+=100,/display clock/);
rejects(s=>s.frames[2].media_time=NaN,/finite/);
rejects(s=>s.frames.push({...s.frames[0],path:['unknown']}),/unknown/);
rejects(s=>s.frames=s.frames.filter(f=>f.path[0]==='inset'?f.number%30>27:f.number%30<3),/temporal observation coverage/i);
'''.replace('MODULE', repr(module))
    result = subprocess.run(['node', '--input-type=module', '-e', script],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout+result.stderr
