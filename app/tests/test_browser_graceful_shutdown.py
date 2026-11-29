"""Profile cleanup follows graceful Chrome shutdown, with bounded fallback."""
import json
from pathlib import Path
import subprocess
import pytest


def test_graceful_browser_exit_finishes_profile_writes_before_removal():
    module=(Path(__file__).parents[1]/'src/moviestar/spatial_browser_lifecycle.mjs').as_uri()
    script=r'''
import assert from 'node:assert/strict';
const {stopBrowser}=await import(MODULE);
let finish,writing=true,requested=false;const signals=[];
const child={exitCode:null,signalCode:null,kill(signal){signals.push(signal);this.signalCode=signal;finish();}};
const exited=new Promise(r=>finish=r);
const error=await stopBrowser(child,exited,'owned-profile',()=>{
 assert.equal(writing,false,'Profile removal must follow the graceful writer drain');
},()=>{
 requested=true;setTimeout(()=>{writing=false;child.exitCode=0;finish();},30);
});
assert.equal(error,null);assert.equal(requested,true);assert.deepEqual(signals,[]);
'''
    result=subprocess.run(['node','--input-type=module','-e','const MODULE='+json.dumps(module)+';'+script],capture_output=True,text=True,timeout=5)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.parametrize('mode', ['reject', 'hang'])
def test_broken_graceful_close_forces_exit_and_preserves_cleanup_errors(mode):
    module=(Path(__file__).parents[1]/'src/moviestar/spatial_browser_lifecycle.mjs').as_uri()
    script=r'''
import assert from 'node:assert/strict';const {stopBrowser}=await import(MODULE);
let finish;const events=[];
const child={exitCode:null,signalCode:null,kill(signal){events.push(signal);this.signalCode=signal;finish();}};
const exited=new Promise(r=>finish=r),failure=Object.assign(new Error('profile denied'),{code:'EACCES'});
const error=await stopBrowser(child,exited,'owned-profile',()=>{
 events.push('remove');assert.equal(child.signalCode,'SIGTERM');throw failure;
},()=>{events.push('request');return MODE==='reject'?Promise.reject(Error('CDP closed')):new Promise(()=>{});});
assert.equal(error,failure);assert.deepEqual(events,['request','SIGTERM','remove']);
'''
    result=subprocess.run(['node','--input-type=module','-e','const MODULE='+json.dumps(module)+';const MODE='+json.dumps(mode)+';'+script],capture_output=True,text=True,timeout=5)
    assert result.returncode==0,result.stdout+result.stderr


def test_shutdown_failure_retains_owned_process_and_signal_evidence():
    module=(Path(__file__).parents[1]/'src/moviestar/spatial_browser_lifecycle.mjs').as_uri()
    script=r'''
import assert from 'node:assert/strict';const {stopBrowser}=await import(MODULE);
const child={pid:12345,exitCode:null,signalCode:null,kill:()=>false};
let removed=false;
const error=await stopBrowser(child,new Promise(()=>{}),'owned-profile',()=>{removed=true;},undefined,
  {inspectProcess:pid=>({pid,state:'D',start_time_ticks:'123',parent_pid:process.pid})});
assert.ok(error);assert.equal(removed,false);
assert.equal(error.diagnostics.pid,12345);
assert.deepEqual(error.diagnostics.signals.map(s=>[s.signal,s.sent]),[['SIGTERM',false],['SIGKILL',false]]);
assert.equal(error.diagnostics.process.state,'D');
assert.equal(error.diagnostics.process.start_time_ticks,'123');
assert.equal(error.diagnostics.exit_code,null);assert.equal(error.diagnostics.signal_code,null);
assert.match(error.message,/did not exit after SIGKILL/);
assert.match(error.message,/shutdown=/);
assert.equal(error.diagnostics.exit_observed,null);
assert.equal(error.diagnostics.graceful_close,'not_requested');
assert.deepEqual(error.diagnostics.signals.map(s=>s.process.state),['D','D']);
assert.deepEqual(error.diagnostics.waits.map(w=>w.wake),['deadline','deadline']);
assert.ok(error.diagnostics.waits[0].budget_ms<=2000);
assert.equal(error.diagnostics.waits[1].budget_ms,1000);
assert.deepEqual(JSON.parse(error.message.split('shutdown=')[1]),error.diagnostics);
'''
    result=subprocess.run(['node','--input-type=module','-e','const MODULE='+json.dumps(module)+';'+script],capture_output=True,text=True,timeout=8)
    assert result.returncode==0,result.stdout+result.stderr


def test_real_child_without_exit_ack_keeps_profile_and_reports_linux_state(tmp_path):
    module=(Path(__file__).parents[1]/'src/moviestar/spatial_browser_lifecycle.mjs').as_uri()
    script=r'''
import assert from 'node:assert/strict';import {spawn}from'node:child_process';import{once}from'node:events';
const {stopBrowser,inspectOwnedProcess}=await import(MODULE);
const child=spawn(process.execPath,['-e',"process.on('SIGTERM',()=>{});console.log('ready');setInterval(()=>{},1000)"],{stdio:['ignore','pipe','pipe']});
const exited=new Promise(r=>child.once('exit',r));const kill=child.kill.bind(child);let removed=false;
try{
 await once(child.stdout,'data');
 // Deliberately prevent the last signal reaching this test-owned child.
 // This exercises the failure evidence without pretending to reproduce a Chrome/kernel cause.
 child.kill=signal=>signal==='SIGKILL'?false:kill(signal);
 const error=await stopBrowser(child,exited,'owned-profile',()=>{removed=true;});
 assert.equal(removed,false);assert.equal(error.diagnostics.profile_removed,false);
 assert.equal(error.diagnostics.pid,child.pid);
 assert.deepEqual(error.diagnostics.signals.map(s=>[s.signal,s.sent]),[['SIGTERM',true],['SIGKILL',false]]);
 if(process.platform==='linux'){
  assert.equal(error.diagnostics.process.parent_pid,process.pid);
  assert.match(error.diagnostics.process.start_time_ticks,/^\d+$/);
  assert.ok(['R','S'].includes(error.diagnostics.process.state));
  assert.match(error.diagnostics.owner_process.SigBlk,/^[\da-f]+$/i);
 }else assert.equal(error.diagnostics.process.reason,'non_linux');
}finally{kill('SIGKILL');await exited;child.stdout.destroy();child.stderr.destroy();}
assert.equal(inspectOwnedProcess(-1).available,false);
'''
    result=subprocess.run(['node','--input-type=module','-e','const MODULE='+json.dumps(module)+';'+script],
                          cwd=tmp_path,capture_output=True,text=True,timeout=9)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.mark.parametrize('mode', ['success', 'observer_error'])
def test_shutdown_observation_preserves_success_and_original_cleanup_error(mode):
    module=(Path(__file__).parents[1]/'src/moviestar/spatial_browser_lifecycle.mjs').as_uri()
    script=r'''
import assert from 'node:assert/strict';const {stopBrowser}=await import(MODULE);
let finish,report;const original=new Error('profile denied');
const child={exitCode:null,signalCode:null,kill(signal){this.signalCode=signal;finish();return true;}};
const error=await stopBrowser(child,new Promise(r=>finish=r),'owned-profile',()=>{
 if(MODE==='observer_error')throw original;
},()=>Promise.reject(Error('CDP unavailable')),{onDiagnostics:value=>{
 report=value;if(MODE==='observer_error')throw Error('observer failed');
}});
assert.equal(error,MODE==='observer_error'?original:null);
assert.equal(report.graceful_close,'rejected');
assert.equal(report.exit_observed.signal_code,'SIGTERM');
assert.equal(report.profile_removed,MODE==='success');
assert.equal(report.signals.length,1);assert.equal(report.signals[0].sent,true);
'''
    result=subprocess.run(['node','--input-type=module','-e','const MODULE='+json.dumps(module)+';const MODE='+json.dumps(mode)+';'+script],capture_output=True,text=True,timeout=5)
    assert result.returncode==0,result.stdout+result.stderr
