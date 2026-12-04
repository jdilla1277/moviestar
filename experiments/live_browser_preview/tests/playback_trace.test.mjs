import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,readFile,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {gunzipSync} from 'node:zlib';
import {withPlaybackTrace} from '../playback_trace.mjs';

async function fixture(t,{readError=false,closeError=false,hang=false}={}){
 const out=await mkdtemp(join(tmpdir(),'playback-trace-'));t.after(()=>rm(out,{recursive:true,force:true}));
 const socket=new EventTarget(),calls=[];let reads=0;
 const browser={socket,send:async(method,params)=>{
  calls.push({method,params});
  if(method==='Tracing.end')socket.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({method:'Tracing.tracingComplete',params:{stream:'trace'}})}));
  if(method==='IO.close'&&closeError)throw Error('close failed');
  if(method==='IO.read'){
   if(hang)return new Promise(()=>{});
   if(readError)throw Error('stream failed');
   return ++reads===1?{data:'{"traceEvents":',eof:false}:{data:Buffer.from('[{"name":"DrawFrame"}]}').toString('base64'),base64Encoded:true,eof:true};
  }
  return {};
 }};
 return {browser,calls,path:join(out,'trace.json.gz')};
}
test('retains a complete trace without changing the playback result',async t=>{
 const f=await fixture(t),result={finished:true};
 assert.equal(await withPlaybackTrace(f.browser,f.path,async()=>result),result);
 assert.deepEqual(JSON.parse(gunzipSync(await readFile(f.path))),{traceEvents:[{name:'DrawFrame'}]});
 assert.deepEqual(f.calls.map(c=>c.method),['Tracing.start','Tracing.end','IO.read','IO.read','IO.close']);
 assert.equal(f.calls[0].params.traceConfig.traceBufferSizeInKb,32768);
});
test('retains the trace and original playback error on a failed playback',async t=>{
 const f=await fixture(t),failure=Error('Playback timed out');
 await assert.rejects(withPlaybackTrace(f.browser,f.path,async()=>{throw failure;}),error=>error===failure);
 assert.equal(JSON.parse(gunzipSync(await readFile(f.path))).traceEvents.length,1);
});
test('closes the trace stream and preserves both errors when collection also fails',async t=>{
 const f=await fixture(t,{readError:true}),failure=Error('Playback timed out');
 await assert.rejects(withPlaybackTrace(f.browser,f.path,async()=>{throw failure;}),error=>
  error instanceof AggregateError&&error.errors[0]===failure&&error.errors[1].message==='stream failed');
 assert.equal(f.calls.at(-1).method,'IO.close');
});

test('retains read and close failures together',async t=>{
 const f=await fixture(t,{readError:true,closeError:true});
 await assert.rejects(withPlaybackTrace(f.browser,f.path,async()=>true),error=>
  error instanceof AggregateError&&error.errors.map(e=>e.message).join(',')==='stream failed,close failed');
});
test('bounds retained bytes and still closes an oversized stream',async t=>{
 const f=await fixture(t);
 await assert.rejects(withPlaybackTrace(f.browser,f.path,async()=>true,{maxTraceBytes:4}),/retained-byte limit/);
 assert.equal(f.calls.at(-1).method,'IO.close');
});
test('bounds the whole stream drain and closes a stalled stream',async t=>{
 const f=await fixture(t,{hang:true});
 await assert.rejects(withPlaybackTrace(f.browser,f.path,async()=>true,{traceTimeoutMs:20}),/collection timed out/);
 assert.equal(f.calls.at(-1).method,'IO.close');
});
