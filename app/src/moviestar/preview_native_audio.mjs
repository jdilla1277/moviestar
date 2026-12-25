// Sample the display before scheduling PCM. A source boundary just after a
// refresh otherwise waits an entire refresh before its picture can be drawn.
// Actual submission timestamps and observed presentation uncertainty stay raw.
async function displayCadence(active,deadline){
  const stamps=[];
  while(stamps.length<4){
    const stamp=await new Promise((resolve,reject)=>{
      let timer,frame;
      const finish=(value,error)=>{clearTimeout(timer);cancelAnimationFrame(frame);error?reject(error):resolve(value);};
      const check=()=>{
        if(!active()){finish(null);return;}
        if(performance.now()>=deadline){finish(null,Error('Native display clock did not start'));return;}
        timer=setTimeout(check,10);
      };
      frame=requestAnimationFrame(stamp=>finish(stamp));check();
    });
    if(stamp===null||!active())return null;
    const previous=stamps.at(-1);
    if(!Number.isFinite(stamp)||stamp<previous)throw Error('Invalid native display clock: '+stamp+' after '+previous);
    // Two callbacks can describe the same refresh. Wait for four distinct
    // samples under the original deadline so no zero gap enters the estimate.
    if(stamp===previous)continue;
    stamps.push(stamp);
  }
  const gaps=stamps.slice(1).map((stamp,i)=>stamp-stamps[i]),base=Math.min(...gaps);
  const period=(stamps.at(-1)-stamps[0])/gaps.reduce((n,gap)=>n+Math.round(gap/base),0);
  return{stamp:stamps.at(-1),period};
}

// One lossless, bounded result-window mix. Picture cuts never restart it.
export function createPreparedAudio(context,destination,signal,duration){
  let buffer=null,plane=null,source=null,generation=0,disposed=false,offset=0,startedAt=0,lastStart=null,ended=false;
  const api={
    async prepare(next,requestSignal){
      requestSignal?.throwIfAborted();if(disposed)throw Error('Superseded');
      let prepared=null,settled=false;
      if(next){
        if(!(next.duration>0&&next.duration<=10)||(duration!==undefined&&Math.abs(next.duration-duration)>1e-6)||next.sample_rate!==48000||next.channels!==2)
          throw Error('Unsupported native audio window');
        const response=await fetch('assets/'+next.asset,{cache:'no-store',signal:requestSignal});
        if(!response.ok)throw Error('Prepared audio is no longer retained');
        const bytes=await response.arrayBuffer();
        if(bytes.byteLength>next.duration*48000*8+4096)throw Error('Native audio exceeds its bounded window');
        prepared=await context.decodeAudioData(bytes);
        if(prepared.numberOfChannels!==2||prepared.sampleRate!==48000
            ||Math.abs(prepared.duration-next.duration)>1/48000+1e-6)
          throw Error('Prepared audio does not match the result window');
      }
      requestSignal?.throwIfAborted();
      return{
        commit(){
          requestSignal?.throwIfAborted();if(disposed||settled)throw Error('Superseded');
          api.pause();buffer=prepared;prepared=null;plane=next;offset=0;lastStart=null;settled=true;
        },
        cancel(){if(!settled){prepared=null;settled=true;}}
      };
    },
    async play(at,{pictureLead=0,presentationLead,displayFps,displayOrigin=0}={}){
      api.pause();if(!buffer||disposed)return;
      const attempt=generation,active=()=>!disposed&&!signal?.aborted&&attempt===generation;
      await context.resume();if(!active())return;
      const deadline=performance.now()+2000;
      while(context.getOutputTimestamp().contextTime<=0||context.getOutputTimestamp().performanceTime<=0){
        if(!active())return;if(performance.now()>deadline)throw Error('Audio output clock did not start');
        await new Promise(resolve=>setTimeout(resolve,10));
      }
      if(!active())return;
      if(presentationLead!==undefined&&(!Number.isFinite(presentationLead)||presentationLead<0||presentationLead>.25))
        throw Error('Unsupported measured picture startup');
      const lead=presentationLead??Math.max(0,Math.min(1/24,pictureLead));
      // Video seeks use a tiny epsilon to select the intended image. PCM has
      // an exact sample grid: fractional offsets/start times interpolate the
      // otherwise lossless mix, including measured picture-startup leads.
      offset=Math.round(Math.max(0,Math.min(buffer.duration,at))*context.sampleRate)/context.sampleRate;
      if(offset>=buffer.duration)return;
      if(displayFps!==undefined&&(!Number.isFinite(displayFps)||displayFps<24||displayFps>60))
        throw Error('Unsupported native display frame rate');
      if(!Number.isFinite(displayOrigin))throw Error('Unsupported native display source origin');
      const display=displayFps===undefined?null:await displayCadence(active,deadline);
      if(!active())return;
      const displayOutput=display?context.getOutputTimestamp():null;
      if(displayOutput&&!(displayOutput.contextTime>0&&displayOutput.performanceTime>0))throw Error('Audio output clock is unavailable');
      source=context.createBufferSource();source.buffer=buffer;source.connect(destination);
      const playing=source;source.onended=()=>{if(source===playing){source.disconnect();source=null;offset=buffer.duration;ended=true;}};
      destination.port?.postMessage({kind:'capture'});
      // Schedule ahead of the rendering thread: starting at currentTime can
      // reach it one quantum late, while the master clock records the earlier
      // requested time. Keep the authored offset and reserve dispatch time.
      let scheduled=context.currentTime+(presentationLead===undefined ? .05 : Math.max(.05,lead+.01));
      if(display){
        const stamp=displayOutput;
        const earliest=stamp.performanceTime+(scheduled-stamp.contextTime)*1000;
        // Seek offsets remain on the PCM grid. Align the next source-frame
        // boundary, including offsets between source frames, just before RAF.
        const sourceFrame=(displayOrigin+offset)*displayFps;
        const untilFrame=Math.max(0,Math.ceil(sourceFrame-1e-7)-sourceFrame)*1000/displayFps;
        const edge=display.stamp+Math.ceil((earliest+untilFrame+1-display.stamp)/display.period)*display.period-1;
        scheduled=stamp.contextTime+(edge-stamp.performanceTime-untilFrame)/1000;
      }
      startedAt=Math.round(scheduled*context.sampleRate)/context.sampleRate;
      lastStart={context_time:startedAt,offset};
      source.start(startedAt,offset);
      // Ordinary playback keeps its existing half-frame allowance. A silent
      // speed picture instead uses its measured presentation startup. Samples,
      // offsets and the authored playback rate are unchanged.
      while(context.getOutputTimestamp().contextTime+lead+1/context.sampleRate<startedAt){
        if(!active())return;
        if(performance.now()>deadline)throw Error('Prepared audio did not reach the output clock');
        await new Promise(resolve=>setTimeout(resolve,1));
      }
    },
    outputTimeAt(displayEpoch){
      if((!source&&!ended)||!lastStart||disposed)return null;
      const stamp=context.getOutputTimestamp();
      if(!(stamp.contextTime>0&&stamp.performanceTime>0))return null;
      return Math.min(buffer.duration,lastStart.offset+stamp.contextTime+(displayEpoch-performance.timeOrigin-stamp.performanceTime)/1000-startedAt);
    },
    pause(){
      ended=false;++generation;
      if(source){offset=Math.min(buffer.duration,offset+Math.max(0,context.currentTime-startedAt));
        source.onended=null;source.stop();source.disconnect();source=null;}
    },
    seek(at){api.pause();offset=buffer?Math.max(0,Math.min(buffer.duration,at)):0;lastStart=null;},
    snapshot(){return{prepared:Boolean(buffer),playing:Boolean(source),asset:plane?.asset,
      duration:buffer?.duration,sample_rate:buffer?.sampleRate,channels:buffer?.numberOfChannels,
      time:source?Math.min(buffer.duration,offset+Math.max(0,context.currentTime-startedAt)):offset,
      started_context_time:lastStart?.context_time,started_offset:lastStart?.offset,
      result_duration:plane?.result_duration,source_audio:plane?.source_audio,tracks:plane?.tracks,source_ranges:plane?.source_ranges};},
    dispose(){if(disposed)return;api.pause();disposed=true;buffer=null;plane=null;signal?.removeEventListener('abort',abort);}
  };
  const abort=()=>api.dispose();signal?.addEventListener('abort',abort,{once:true});
  if(signal?.aborted)api.dispose();
  return api;
}

// Meter the actual final output. Late diagnostic batches keep their original
// audio-clock times; a Pause must not discard samples produced before it.
export async function createMixedOutput(context,metrics,signal,{audit=false,capturePcm=false}={}){
  await context.audioWorklet.addModule('preview_native_cut_meter.mjs');signal.throwIfAborted();
  const node=new AudioWorkletNode(context,'cut-output-meter',{channelCount:2,channelCountMode:'explicit',
    channelInterpretation:'speakers',outputChannelCount:[2],processorOptions:{audit,capturePcm}});
  node.connect(context.destination);
  let nextId=0,disposed=false;const drains=new Map();
  const api={node,
    drain(){return new Promise((resolve,reject)=>{
      if(disposed){reject(Error('Superseded'));return;}
      const id=++nextId,timer=setTimeout(()=>{drains.delete(id);reject(Error('Audio diagnostics did not drain'));},1000);
      drains.set(id,{resolve,reject,timer});node.port.postMessage({kind:'flush',id});
    });},
    dispose(){
      if(disposed)return;disposed=true;
      for(const {reject,timer} of drains.values()){clearTimeout(timer);reject(Error('Superseded'));}drains.clear();
      node.disconnect();node.port.close();signal.removeEventListener('abort',abort);
    }
  };
  node.port.onmessage=({data})=>{
    if(disposed)return;
    if(data.kind==='pcm'){
      const pcm=new Float32Array(data.data);
      metrics.audio_pcm={start_context_time:data.start_context_time,sample_rate:data.sample_rate,
        samples:[Array.from(pcm.subarray(0,data.frames)),Array.from(pcm.subarray(data.capacity,data.capacity+data.frames))]};return;
    }
    if(data.kind==='flushed'){
      const waiting=drains.get(data.id);if(waiting){clearTimeout(waiting.timer);drains.delete(data.id);waiting.resolve();}return;
    }
    for(const item of data.kind==='blocks'?data.blocks:[data]){
      if(!Number.isFinite(metrics.play_context_time)||item.context_time<metrics.play_context_time-1e-6
          ||item.context_time>=(metrics.pause_context_time??Infinity))continue;
      if(item.kind==='block'){(metrics.audio_blocks??=[]).push(item);continue;}
      const stamp=context.getOutputTimestamp();
      metrics.beeps.push({...item,display_time:stamp.performanceTime+(item.context_time-stamp.contextTime)*1000,
        timestamp_available:stamp.performanceTime>0&&stamp.contextTime>0,
        ...(audit?{output_timestamp:{...stamp},timestamp_sampled_at:performance.now()}: {})});
    }
  };
  const abort=()=>api.dispose();signal.addEventListener('abort',abort,{once:true});
  if(signal.aborted)api.dispose();
  return api;
}
