"""Named easing belongs to the outgoing key, on the canonical scene clock."""
from copy import deepcopy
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
from moviestar.spatial_model import compile_spatial_frame
from moviestar.spatial_motion import SpatialMotionError, sample_motion, validate_motion
from moviestar.spec import SpecValidationError, load_spec, save_spec, validate_spec
from tests.test_live_browser_preview import live_project
from tests.test_spatial_layout import _project


@pytest.mark.parametrize('easing,quarter,midpoint', [
    ('linear', .25, .5), ('ease-in', .0934646507, .3153568126),
    ('ease-out', .3781381308, .6846431874), ('ease-in-out', .1291619310, .5),
])
def test_named_easing_samples_css_curves_without_changing_saved_intent(easing, quarter, midpoint):
    tracks = {key: [{'at': 1, 'value': start, 'easing': easing}, {'at': 3, 'value': end}]
              for key, start, end in [('translate_x', '-100%', '0%'),
                                     ('translate_y', 0, 100), ('scale', 1, 2), ('opacity', 0, 1)]}
    before = deepcopy(tracks)
    for at, progress in [(0, 0), (1, 0), (1.5, quarter), (2, midpoint), (3, 1), (4, 1)]:
        result = sample_motion(tracks, at, 'card.motion')
        assert float(result['translate_x'][:-1]) == pytest.approx(-100 + 100 * progress, abs=1e-7)
        assert float(result['translate_y'][:-2]) == pytest.approx(100 * progress, abs=1e-7)
        assert result['scale'] == pytest.approx(1 + progress, abs=1e-9)
        assert result['opacity'] == pytest.approx(progress, abs=1e-9)
    assert tracks == before


def test_outgoing_easing_changes_per_segment_and_omission_stays_linear():
    track = [{'at': 0, 'value': 0, 'easing': 'ease-in'},
             {'at': 2, 'value': 1, 'easing': 'ease-out'},
             {'at': 4, 'value': 0}, {'at': 6, 'value': 1, 'easing': 'ease-in-out'}]
    for at, expected in [(1, .3153568126), (2, 1), (3, .3153568126), (4, 0), (5, .5), (6, 1), (7, 1)]:
        assert sample_motion({'opacity': track}, at, 'motion')['opacity'] == pytest.approx(expected, abs=1e-9)
    assert sample_motion({'scale': [{'at': 2, 'value': 1.5, 'easing': 'ease-out'}]}, 0, 'motion')['scale'] == 1.5


@pytest.mark.parametrize('easing', [None, True, 1, [], {}, 'ease', 'bounce', 'cubic-bezier(0,0,1,1)'])
@pytest.mark.parametrize('kind', ['motion', 'media_motion'])
def test_invalid_easing_is_rejected_at_addressed_key_before_save(easing, kind):
    spec = _project()
    leaf = spec['spatial']['definitions']['pair']['children'][0]
    leaf[kind] = {'scale': [{'at': 0, 'value': 1, 'easing': easing}]}
    with pytest.raises(SpecValidationError, match=rf'{kind}.*scale.*0.*easing'):
        validate_spec(spec)


def test_easing_does_not_relax_keyframe_schema_or_clocks():
    for frame in [{'at': 0, 'value': 1, 'easing': 'ease-in', 'duration': 2},
                  {'at': 0, 'easing': 'ease-out'}, {'value': 1, 'easing': 'linear'}]:
        with pytest.raises(SpatialMotionError):
            validate_motion({'scale': [frame]}, 'card.motion')
    with pytest.raises(SpatialMotionError, match='strictly increasing'):
        validate_motion({'scale': [{'at': 0, 'value': 1, 'easing': 'ease-in'}, {'at': 0, 'value': 2}]}, 'card.motion')


@pytest.fixture
def eased_project(live_project):
    spec, project, root = live_project
    spec['composition'][0].update(slots=[], duration=2.5, audio_from=None)
    spec['overlays'] = []
    children = []
    for index, easing in enumerate(('linear', 'ease-in', 'ease-out', 'ease-in-out')):
        def track(a, b):
            return [{'at': 0, 'value': a, **({'easing': easing} if index else {})}, {'at': 2, 'value': b}]
        children.append({'id': easing, 'type': 'shape',
            'layout': {'position': 'absolute', 'left': 20, 'top': 20 + index * 80, 'width': 40, 'height': 40},
            'style': {'background_color': '#00ff00'},
            'motion': {'translate_x': track(0, 200), 'scale': track(1, 1.25), 'opacity': track(.2, 1)}})
    spec['spatial'] = {'definitions': {}, 'scenes': {'scene': {'layout': {
        'background_color': '#000000', 'children': children}}}}
    save_spec(spec, cwd=root)
    return spec, project, root


def test_native_packet_samples_same_eased_scene_clock_after_trim_and_reorder(eased_project):
    spec, project, root = eased_project
    second = deepcopy(spec['composition'][0]); second.update(id='second', name='Second', duration=1)
    spec['composition'].insert(0, second)
    spec['spatial']['scenes']['second'] = deepcopy(spec['spatial']['scenes']['scene'])
    save_spec(spec, cwd=root)
    packet, _ = compile_snapshot(read_snapshot(root, 1, 3))
    timeline = resolve_project(project, spec)
    for index in (0, 15, 30, 45, 59):
        frame = compile_spatial_frame(spec, timeline, 1 + index / 30)
        nodes = prepare_layout_frame(frame, packet['canvas'])['nodes']
        assert [n['motion'] for n in packet['samples'][index]['nodes']] == [n['motion'] for n in nodes]
    assert packet['samples'][15]['nodes'][1]['motion']['scale'] < 1.0625
    # Shortening clips the clock; it does not silently stretch the authored curve.
    spec['composition'][1]['duration'] = 1
    save_spec(spec, cwd=root)
    short, _ = compile_snapshot(read_snapshot(root, 1, 2))
    assert short['samples'] == packet['samples'][:30]


def test_cli_easing_dry_run_validation_persistence_saved_layout_and_undo(eased_project, monkeypatch):
    from moviestar.spatial_saved_layouts import save_layout
    spec, _, root = eased_project
    monkeypatch.chdir(root)
    request = {'op': 'instance.customize', 'target': {'occurrence_path': ['scene', 'linear']},
        'property': 'motion.translate_x', 'value': [{'at': 0, 'value': 0, 'easing': 'ease-in-out'}, {'at': 2, 'value': 200}]}
    path = root / 'edit.json'; path.write_text(json.dumps(request)); runner = CliRunner()
    before = (root / 'moviestar/spec.json').read_bytes()
    for flag in [True, False]:
        invalid = {**request, 'value': [{'at': 0, 'value': 0, 'easing': 'typo'}]}
        path.write_text(json.dumps(invalid))
        result = runner.invoke(cli, ['composition', 'model', 'edit', str(path), *(['--dry-run'] if flag else [])])
        assert result.exit_code != 0 and 'easing' in result.output
        assert (root / 'moviestar/spec.json').read_bytes() == before
    path.write_text(json.dumps(request))
    result = runner.invoke(cli, ['composition', 'model', 'edit', str(path), '--dry-run'])
    assert result.exit_code == 0, result.output
    assert (root / 'moviestar/spec.json').read_bytes() == before
    result = runner.invoke(cli, ['composition', 'model', 'edit', str(path)])
    assert result.exit_code == 0, result.output
    saved = load_spec(root)
    assert saved['spatial']['scenes']['scene']['layout']['children'][0]['motion']['translate_x'] == request['value']
    arranged, _ = save_layout(saved, 'eased', 'scene')
    assert arranged['spatial']['layouts']['eased']['layout']['children'][0]['motion']['translate_x'] == request['value']
    result = runner.invoke(cli, ['undo'])
    assert result.exit_code == 0, result.output
    assert load_spec(root)['spatial'] == spec['spatial']


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
def test_easing_matches_browser_css_oracle_and_native_stage(eased_project, tmp_path):
    spec, project, root = eased_project
    references = []
    timeline = resolve_project(project, spec)
    for at in (0, .5, 1, 1.5, 2, 2.4):
        nodes = prepare_layout_frame(compile_spatial_frame(spec, timeline, at), {'width': 640, 'height': 360})['nodes']
        references.append({'at': at, 'nodes': [{'id': n['path'][-1], 'motion': n['motion']} for n in nodes]})
    helper = (Path(__file__).parents[2] / 'experiments/live_browser_preview/browser.mjs').as_uri()
    with (tmp_path / 'server.log').open('w') as log:
        server = subprocess.Popen([sys.executable, '-m', 'moviestar.cli', 'preview', '--workspace', str(root),
            '--mode', 'native', '--from', '0', '--to', '2.5', '--port', '0', '--no-open'],
            stdout=subprocess.PIPE, stderr=log, text=True)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(server.stdout, selectors.EVENT_READ)
                assert selector.select(20), 'Preview server did not start'
                ready = json.loads(server.stdout.readline())
            values = {'HELPER': helper, 'CHROME': str(_chrome_path()), 'OUT': str(tmp_path/'browser'),
                      'URL': ready['url'], 'REFERENCES': references}
            script = r'''
import assert from 'node:assert/strict';
const {Browser}=await import(HELPER),b=await Browser.launch(CHROME,OUT);
try{
 const oracle=await b.evaluate(`(()=>{const box=document.createElement('div');document.body.append(box);const out=[];
 for(const easing of ['linear','ease-in','ease-out','ease-in-out']){
  const a=box.animate([{transform:'translateX(0px)',opacity:.2},{transform:'translateX(200px)',opacity:1}],{duration:2000,easing,fill:'both'});a.pause();
  for(const at of [0,.5,1,1.5,2]){a.currentTime=at*1000;const c=getComputedStyle(box);out.push({easing,at,x:new DOMMatrix(c.transform).m41,opacity:Number(c.opacity)});}a.cancel();
 }return out;})()`);
 for(const expected of REFERENCES.filter(r=>r.at<=2))for(const node of expected.nodes){
  const css=oracle.find(o=>o.easing===node.id&&o.at===expected.at);
  assert.ok(Math.abs(css.x-parseFloat(node.motion.translate_x))<.002,JSON.stringify({css,node}));
  assert.ok(Math.abs(css.opacity-node.motion.opacity)<.00001);
 }
 await b.send('Page.navigate',{url:URL});await b.wait('window.moviestarLive?.is_current',20000);
 for(const expected of REFERENCES){
  await b.evaluate('window.moviestarLive.stage.seek('+expected.at+')');
  const state=await b.evaluate('window.moviestarLive.stage.snapshot()');
  for(const node of expected.nodes){
   const box=state.boxes.find(box=>box.path.at(-1)===node.id);
   assert.ok(Math.abs(box.rect.x-(20+parseFloat(node.motion.translate_x)))<.02,JSON.stringify({box,node}));
   assert.ok(Math.abs(box.rect.width-40*node.motion.scale)<.02);
   assert.ok(Math.abs(box.opacity-node.motion.opacity)<.00001);
  }
 }
 await b.evaluate('window.moviestarLive.stage.seek(0)');await b.click('#play');
 await b.wait('window.moviestarLive.stage.time>=.6',3000);await b.click('#pause');
 const playing=await b.evaluate('window.moviestarLive.stage.snapshot()');
 const linear=playing.boxes.find(b=>b.path.at(-1)==='linear'),easeIn=playing.boxes.find(b=>b.path.at(-1)==='ease-in');
 assert.ok(easeIn.rect.x<linear.rect.x,'Playback must keep the eased marker behind the linear marker');
}finally{await b.close();}
'''
            result = subprocess.run(['node', '--input-type=module', '-e', ''.join('const '+k+'='+json.dumps(v)+';' for k,v in values.items())+script],
                capture_output=True, text=True, timeout=50)
            assert result.returncode == 0, result.stdout + result.stderr
        finally:
            server.terminate()
            try: server.wait(timeout=9)
            except subprocess.TimeoutExpired: server.kill(); server.wait()


def test_camera_and_component_easing_share_native_samples(live_project):
    spec, project, root = live_project
    spec['spatial']['scenes']['scene']['layout']['children'][0]['motion'] = {
        'scale': [{'at': 0, 'value': 1, 'easing': 'ease-out'}, {'at': 2, 'value': 1.2}]}
    spec['spatial']['definitions']['card']['children'][0]['media_motion'] = {
        'scale': [{'at': 0, 'value': 1, 'easing': 'ease-in'}, {'at': 2, 'value': 1.5}],
        'translate_x': [{'at': 0, 'value': '0%', 'easing': 'ease-in-out'}, {'at': 2, 'value': '-25%'}]}
    save_spec(spec, cwd=root)
    packet, _ = compile_snapshot(read_snapshot(root, 0, 2.5))
    timeline = resolve_project(project, spec)
    for index in (0, 15, 30, 45, 60, 74):
        prepared = prepare_layout_frame(compile_spatial_frame(spec, timeline, index / 30), packet['canvas'])
        parent = packet['samples'][index]['nodes'][0]
        assert parent['motion'] == prepared['nodes'][0]['motion']
        assert parent['children'][0]['media_motion'] == prepared['nodes'][0]['children'][0]['media_motion']
    assert packet['samples'][15]['nodes'][0]['children'][0]['media_motion']['scale'] < 1.125


@pytest.mark.parametrize('kind', ['motion', 'media_motion'])
def test_shared_local_reset_and_variation_keep_easing(kind):
    from moviestar.spatial_model import edit_spatial_model
    from tests.test_spatial_motion import _frame
    spec = _project()
    shared = [{'at': 0, 'value': 1, 'easing': 'ease-in'}, {'at': 2, 'value': 2}]
    local = [{**shared[0], 'easing': 'ease-out'}, shared[1]]
    spec['spatial']['definitions']['pair']['children'][0][kind] = {'scale': shared}
    target = {'occurrence_path': ['scene_a', 'listeners', 'left_video']}
    spec, _ = edit_spatial_model(spec, {'op': 'instance.customize', 'target': target,
        'property': kind+'.scale', 'value': local})
    variant, _ = edit_spatial_model(spec, {'op': 'component.save_variation',
        'source': {'occurrence_path': ['scene_a', 'listeners']}, 'new_definition_id': 'eased_pair', 'relink_source': True})
    assert _frame(variant, 1)['children'][0]['children'][0][kind]['scale'] == local
    reset, _ = edit_spatial_model(spec, {'op': 'instance.reset', 'target': target, 'property': kind+'.scale'})
    assert _frame(reset, 1)['children'][0]['children'][0][kind]['scale'] == shared


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')
def test_encoded_easing_matches_native_samples_at_start_middle_and_end(eased_project, monkeypatch):
    import av
    spec, _, root = eased_project
    packet, _ = compile_snapshot(read_snapshot(root, 0, 2.5))
    monkeypatch.chdir(root)
    result = CliRunner().invoke(cli, ['export', '--out', 'easing.mp4', '--video-encoder', 'x264', '--quiet'])
    assert result.exit_code == 0, result.output
    with av.open(str(root / 'easing.mp4')) as movie:
        assert float(movie.streams.video[0].average_rate) == 30
        count = 0
        for index, frame in enumerate(movie.decode(video=0)):
            count += 1
            if index not in (0, 15, 30, 45, 60, 74):
                continue
            pixels = frame.to_ndarray(format='rgb24')
            assert pixels.shape == (360, 640, 3)
            for row, node in enumerate(packet['samples'][index]['nodes']):
                m = node['motion']
                x = round(20 + float(m['translate_x'][:-2]) + 20 * m['scale'])
                y = round(20 + row * 80 + 20 * m['scale'])
                assert abs(int(pixels[y, x, 1]) - 255 * m['opacity']) < 12, (index, node['path'])
                assert int(pixels[y, x, 0]) < 12 and int(pixels[y, x, 2]) < 12
        assert count == 75
    assert load_spec(root)['spatial'] == spec['spatial']
