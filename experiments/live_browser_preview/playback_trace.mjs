// Opt-in evidence for playback failures; never changes playback or its gates.
import {writeFile} from 'node:fs/promises';
import {gzipSync} from 'node:zlib';

export async function withPlaybackTrace(browser,path,play,{maxTraceBytes=64*1024*1024,traceTimeoutMs=10000}={}){
 let complete,timer,result,playError,traceError;
 const done=new Promise(resolve=>complete=resolve);
 const listener=event=>{
  const message=JSON.parse(event.data);
  if(message.method==='Tracing.tracingComplete')complete(message.params.stream);
 };
 browser.socket.addEventListener('message',listener);
 try{
  await browser.send('Tracing.start',{transferMode:'ReturnAsStream',traceConfig:{
   recordMode:'recordContinuously',traceBufferSizeInKb:32768,
   includedCategories:['media','webaudio','toplevel','cc','viz','renderer_host','disabled-by-default-renderer.scheduler']}});
  try{result=await play();}catch(error){playError=error;}
  try{
   const deadline=performance.now()+traceTimeoutMs;
   const bounded=async operation=>{
    try{return await Promise.race([operation,new Promise((_,reject)=>{
     timer=setTimeout(()=>reject(Error('Playback trace collection timed out')),Math.max(0,deadline-performance.now()));
    })]);}finally{clearTimeout(timer);}
   };
   await bounded(browser.send('Tracing.end'));
   const stream=await bounded(done);
   const chunks=[];let bytes=0,readError;
   try{
    while(true){
     if(performance.now()>=deadline)throw Error('Playback trace collection timed out');
     const part=await bounded(browser.send('IO.read',{handle:stream,size:1024*1024}));
     const chunk=Buffer.from(part.data,part.base64Encoded?'base64':'utf8');
     bytes+=chunk.length;
     if(bytes>maxTraceBytes)throw Error('Playback trace exceeds retained-byte limit');
     chunks.push(chunk);
     if(part.eof)break;
    }
   }catch(error){readError=error;}
   try{await browser.send('IO.close',{handle:stream});}
   catch(error){if(readError)throw new AggregateError([readError,error],`Trace read failed: ${readError.message}; close failed: ${error.message}`);throw error;}
   if(readError)throw readError;
   await writeFile(path,gzipSync(Buffer.concat(chunks)));
  }catch(error){traceError=error;}
 }finally{
  clearTimeout(timer);browser.socket.removeEventListener('message',listener);
 }
 if(playError&&traceError)throw new AggregateError([playError,traceError],`Playback failed: ${playError.message}; trace collection failed: ${traceError.message}`);
 if(playError)throw playError;
 if(traceError)throw traceError;
 return result;
}
