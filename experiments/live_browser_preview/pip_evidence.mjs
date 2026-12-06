// Generated-fixture picture acceptance. rVFC callbacks are samples, not a
// presentation count: https://wicg.github.io/video-rvfc/
import assert from 'node:assert/strict';

const key=path=>JSON.stringify(path);
const barcode=frame=>((frame%240)+240)%240;
const pixelDistance=(a,b)=>Math.min(Math.abs(a-b),240-Math.abs(a-b));
// Sampling coverage, not an AV/synchronization tolerance. At 30 fps this
// permits four-frame gaps from coalescing plus deliberate callback thinning.
const maximumObservationGapMs=150;

// This function is also installed verbatim in the fixture's browser frames.
// Record final-frame suppression before general callback thinning can hide it.
export function callbackSuppressionReason({running,mediaTime,lastDeliveredMediaTime,count,stride,omitFinal}){
  if(!running)return null;
  if(omitFinal&&Math.abs(mediaTime-Math.floor(mediaTime)-29/30)<1e-5)return 'end';
  // This is the positive control's artificial suppression, not production
  // playback: stop thinning when Chrome has already coalesced notifications.
  if(Number.isFinite(lastDeliveredMediaTime)&&mediaTime-lastDeliveredMediaTime>=2/30-1e-6)return null;
  return stride>1&&count%stride!==1?'stride':null;
}

export function assertPipPlayback(segments){
  assert.ok(segments.length>0,'Playback segments are required');
  const report=[];
  for(const segment of segments){
    const {fps,media,before,after,quality,frames}=segment;
    assert.ok(Number.isFinite(fps)&&fps>0,'A finite source frame rate is required');
    assert.equal(media.length,2,'Both PiP pictures are required');
    const expected=new Set(media.map(m=>key(m.path)));
    assert.equal(expected.size,2,'Distinct PiP paths are required');
    for(const list of [before.videos,after.videos,quality]){
      assert.equal(list.length,2,'Complete boundary/quality evidence is required');
      assert.deepEqual(new Set(list.map(v=>key(v.path))),expected,'Complete boundary/quality paths are required');
    }
    assert.ok(frames.every(f=>expected.has(key(f.path))),'No unknown picture observations');
    const clocks=[];
    for(const item of media){
      const path=key(item.path),start=item.source_start,end=item.source_end;
      assert.ok(Number.isFinite(start)&&Number.isFinite(end)&&end>start,'Finite source boundaries are required');
      const count=Math.round((end-start)*fps),first=Math.round(start*fps);
      assert.ok(count>=2,'Moving-picture evidence requires at least two frames');
      const initial=before.videos.find(v=>key(v.path)===path),final=after.videos.find(v=>key(v.path)===path);
      assert.equal(initial.source.number,barcode(first),'Correct prepared first picture');
      assert.ok(Math.abs(initial.media_time-start)<1e-3&&initial.paused&&!initial.seeking&&initial.ready_state>=2,
        'The first picture must be prepared at its source start');
      assert.equal(final.source.number,barcode(first+count-1),'Correct held final picture');
      assert.ok(final.paused&&!final.seeking&&final.ready_state>=2,'The final picture must be held');
      const q=quality.find(v=>key(v.path)===path);
      assert.equal(q.dropped_frames,0,'No dropped picture frames');
      // The first source frame is already displayed before play(). Require
      // coverage of all remaining presentations, independent of callback loss.
      assert.ok(Number.isInteger(q.total_frames)&&q.total_frames>=count-1,'Complete presentation coverage');
      const samples=frames.filter(f=>key(f.path)===path);
      assert.ok(samples.length>=2,'Advancing pixel observations are required');
      let previous=-1,anchor;
      const clock=[];
      for(const frame of samples){
        assert.ok([frame.media_time,frame.number,frame.presented_frames,frame.display_time].every(Number.isFinite),
          'Observation values must be finite');
        const at=(frame.media_time-start)*fps,index=Math.round(at);
        assert.ok(Math.abs(at-index)<1e-4&&index>=0&&index<count,'Observation lies on the selected source frame grid');
        assert.ok(index>previous,'Pixel observations advance monotonically');
        assert.ok(Number.isInteger(frame.number)&&frame.number>=0&&frame.number<240,'Valid source pixel number');
        assert.ok(pixelDistance(frame.number,barcode(first+index))<=1,'Sampled pixel matches its source clock within one frame');
        assert.ok(Number.isInteger(frame.presented_frames),'Integer presentation counter required');
        anchor??={index,counter:frame.presented_frames};
        assert.equal(frame.presented_frames-anchor.counter,index-anchor.index,'Complete presentation progression between observations');
        clock.push({index,origin:frame.display_time-(frame.media_time-start)*1000});
        previous=index;
      }
      const gaps=[clock[0].index,count-1-clock.at(-1).index,
        ...clock.slice(1).map((s,i)=>s.index-clock[i].index)];
      const maximumGapMs=Math.max(...gaps)*1000/fps;
      assert.ok(maximumGapMs<=maximumObservationGapMs+1e-6,
        'Insufficient temporal observation coverage: a picture has an unobserved interval exceeding 150ms');
      clocks.push(clock);
      report.push({path:item.path,expected_frames:count,presented_frames:q.total_frames,observations:samples.length,
        maximum_observation_gap_ms:maximumGapMs});
    }
    // Compare the pictures at corresponding source positions. A shared shift
    // of both display clocks is not a difference between the two pictures;
    // the separate audio/cue assertion retains the AV timing limit.
    const [left,right]=clocks,from=Math.max(left[0].index,right[0].index),
      to=Math.min(left.at(-1).index,right.at(-1).index);
    assert.ok(to>from,'Overlapping advancing picture-clock observations are required');
    const positions=[...new Set(clocks.flatMap(clock=>clock.map(s=>s.index)))];
    function originAt(clock,index){
      // Interpolate paired observations. Outside that interval, use the
      // nearest measured boundary only to reject unsupported edge evidence.
      if(index<clock[0].index)return clock[0].origin;
      if(index>clock.at(-1).index)return clock.at(-1).origin;
      const upper=clock.findIndex(s=>s.index>=index),b=clock[upper];
      if(b.index===index)return b.origin;
      const a=clock[upper-1],fraction=(index-a.index)/(b.index-a.index);
      return a.origin+(b.origin-a.origin)*fraction;
    }
    assert.ok(positions.filter(index=>index<from||index>to).every(index=>Math.abs(originAt(left,index)-originAt(right,index))<=50+1e-6),
      'Insufficient evidence for an unpaired picture clock at a playback boundary');
    assert.ok(positions.filter(index=>index>=from&&index<=to).every(index=>Math.abs(originAt(left,index)-originAt(right,index))<=50+1e-6),
      'Both picture display clocks remain synchronized within 50ms throughout playback');
  }
  return report;
}
