"""Retime real preview/export frames and restore the prior timing with one undo."""
import json
from pathlib import Path
import selectors
import subprocess
import sys

from click.testing import CliRunner
import pytest

from moviestar.cli import cli
from moviestar.local_preview import read_snapshot
from moviestar.native_preview import compile_snapshot
from moviestar.resolved import resolve_project
from moviestar.spatial_layout import _chrome_path, browser_available, prepare_layout_frame
from moviestar.spatial_model import compile_spatial_frame, edit_spatial_model, spatial_state_id
from moviestar.spec import load_spec, save_spec
from tests.test_spatial_easing import eased_project
from tests.test_live_browser_preview import live_project


@pytest.fixture
def shortened(eased_project):
    spec, project, root = eased_project
    for node in spec['spatial']['scenes']['scene']['layout']['children']:
        for track in node['motion'].values():
            track[-1]['at'] = 6
    spec['composition'][0]['duration'] = 6
    save_spec(spec, cwd=root)
    original, _ = compile_snapshot(read_snapshot(root, 0, 6))
    # This edit deliberately leaves visual keyframes alone; retiming is opt-in.
    spec['composition'][0]['duration'] = 3
    save_spec(spec, cwd=root)
    spec = load_spec(root)
    request = {'op': 'scene.retime_motion', 'target': {'scene_id': 'scene'},
               'from_duration_s': 6, 'expected_state_id': spatial_state_id(spec)}
    retimed, report = edit_spatial_model(spec, request)
    return spec, project, root, request, retimed, report, original


def test_retimed_native_frames_match_original_at_twice_the_new_scene_time(shortened):
    before, _, root, _, after, _, original = shortened
    unchanged, _ = compile_snapshot(read_snapshot(root, 0, 3))
    save_spec(after, cwd=root)
    retimed, _ = compile_snapshot(read_snapshot(root, 0, 3))
    assert len(retimed['samples']) == 90
    for index in (0, 15, 30, 45, 60, 89):
        for now, prior in zip(retimed['samples'][index]['nodes'], original['samples'][index*2]['nodes']):
            # Canonical frame clocks round to microseconds: doubling a rounded
            # short-frame time can differ from the old grid by one microsecond.
            for property in ('translate_x', 'translate_y'):
                assert float(now['motion'][property][:-2]) == pytest.approx(
                    float(prior['motion'][property][:-2]), abs=.0002)
            for property in ('scale', 'opacity'):
                assert now['motion'][property] == pytest.approx(prior['motion'][property], abs=.000001)
    assert retimed['samples'][45] != unchanged['samples'][45]
    assert after['composition'] == before['composition']


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
def test_native_seek_updates_after_retime_and_undo_without_changing_scene_length(shortened, tmp_path):
    before, project, root, request, after, _, _ = shortened
    request_file = root/'retime.json'; request_file.write_text(json.dumps(request))
    references = []
    for spec in (before, after):
        timeline = resolve_project(project, spec)
        references.append([{'at': at, 'nodes': [{'path': n['path'], 'motion': n['motion']}
            for n in prepare_layout_frame(compile_spatial_frame(spec, timeline, at), timeline.canvas)['nodes']]}
            for at in (0, .5, 1.5, 89/30)])
    helper = (Path(__file__).parents[2]/'experiments/live_browser_preview/browser.mjs').as_uri()
    with (tmp_path/'server.log').open('w') as log:
        server = subprocess.Popen([sys.executable,'-m','moviestar.cli','preview','--workspace',str(root),
            '--mode','native','--from','0','--to','3','--port','0','--no-open'],
            stdout=subprocess.PIPE, stderr=log, text=True)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(server.stdout, selectors.EVENT_READ); assert selector.select(20)
                ready = json.loads(server.stdout.readline())
            values = {'HELPER':helper,'CHROME':str(_chrome_path()),'OUT':str(tmp_path/'browser'),
                'URL':ready['url'],'REFERENCES':references,'PYTHON':sys.executable,'ROOT':str(root),'REQUEST':str(request_file)}
            script = r'''
import assert from 'node:assert/strict';import{spawnSync}from'node:child_process';
const{Browser}=await import(HELPER),b=await Browser.launch(CHROME,OUT);
async function verify(expected){
 for(const sample of expected){
  await b.evaluate('window.moviestarLive.stage.seek('+sample.at+')');
  const state=await b.evaluate('window.moviestarLive.stage.snapshot()');
  for(const n of sample.nodes){
   const box=state.boxes.find(box=>JSON.stringify(box.path)===JSON.stringify(n.path));
   assert.ok(Math.abs(box.rect.x-20-parseFloat(n.motion.translate_x))<.02,JSON.stringify({box,n}));
   assert.ok(Math.abs(box.rect.width-40*n.motion.scale)<.02);
   assert.ok(Math.abs(box.opacity-n.motion.opacity)<.00001);
  }
 }
}
async function edit(args){
 const previous=await b.evaluate('window.moviestarLive.current.request_id');
 const result=spawnSync(PYTHON,['-m','moviestar.cli',...args],{cwd:ROOT,encoding:'utf8'});
 assert.equal(result.status,0,result.stdout+result.stderr);
 await b.wait('window.moviestarLive.is_current&&window.moviestarLive.current.request_id!=='+JSON.stringify(previous),15000);
}
try{
 await b.send('Page.navigate',{url:URL});await b.wait('window.moviestarLive?.is_current',20000);
 await verify(REFERENCES[0]);
 await edit(['composition','model','edit',REQUEST]);await verify(REFERENCES[1]);
 await edit(['undo']);await verify(REFERENCES[0]);
}finally{await b.close();}
'''
            result = subprocess.run(['node','--input-type=module','-e', ''.join('const '+k+'='+json.dumps(v)+';'for k,v in values.items())+script],capture_output=True,text=True,timeout=60)
            assert result.returncode == 0, result.stdout+result.stderr
        finally:
            server.terminate()
            try:server.wait(timeout=9)
            except subprocess.TimeoutExpired:server.kill();server.wait()
    assert load_spec(root) == before


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
def test_encoded_retimed_frames_match_native_geometry_and_opacity(shortened, monkeypatch):
    import av
    _, _, root, _, after, _, _ = shortened
    save_spec(after, cwd=root); packet, _ = compile_snapshot(read_snapshot(root, 0, 3))
    monkeypatch.chdir(root)
    result = CliRunner().invoke(cli,['export','--out','retimed.mp4','--video-encoder','x264','--quiet'])
    assert result.exit_code == 0, result.output
    with av.open(str(root/'retimed.mp4')) as movie:
        frames = 0
        for index,frame in enumerate(movie.decode(video=0)):
            frames += 1
            if index not in (0, 15, 30, 45, 60, 89):continue
            pixels = frame.to_ndarray(format='rgb24')
            for row,node in enumerate(packet['samples'][index]['nodes']):
                m = node['motion']; x = round(20+float(m['translate_x'][:-2])+20*m['scale']); y = round(20+80*row+20*m['scale'])
                assert abs(int(pixels[y,x,1])-255*m['opacity']) < 12, (index,node['path'])
                assert int(pixels[y,x,0]) < 12 and int(pixels[y,x,2]) < 12
        assert frames == 90
