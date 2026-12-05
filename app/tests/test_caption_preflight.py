"""All placed highlighted cues are checked before any video is encoded."""
from copy import deepcopy
import json

import pytest
from click.testing import CliRunner

from moviestar.cli import cli
from moviestar.project import save_project
from moviestar.spec import save_spec
from tests.test_spatial_captions import caption_project


def long_project(caption_project, tmp_path, monkeypatch):
    spec, project = deepcopy(caption_project)
    spec['composition'] = spec['composition'][:1]
    spec['composition'][0]['slots'][0]['source_to'] = '0:02:40.000'
    spec['spatial']['scenes'].pop('second')
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'not decoded during caption preflight')
    spec['sources'][0]['path'] = str(source)
    project['sources'][0].update(path=str(source), duration={'seconds': 160})
    template = spec['overlays'][0]
    from moviestar.cli import _overlay_style_envelope
    template['style'] = _overlay_style_envelope(preset='caption-default', css=None)
    spec['overlays'] = [
        dict(template, id='early', text='Ready', **{'from':'0:00:00.000','to':'0:00:01.000'},
             highlight={'mode':'spoken-word'},
             tokens=[{'text':'Ready','from':'0:00:00.000','to':'0:00:01.000'}]),
        dict(template, id='late', text='Two words', **{'from':'0:02:28.250','to':'0:02:29.000'},
             highlight={'mode':'spoken-word'},
             tokens=[{'text':'Two words','from':'0:02:28.250','to':'0:02:29.000'}]),
        dict(template, id='later', text='Missing timing', **{'from':'0:02:30.000','to':'0:02:31.000'},
             highlight={'mode':'spoken-word'}, tokens=None),
    ]
    save_spec(spec, cwd=tmp_path)
    save_project(project, cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    return spec, project


@pytest.mark.parametrize('command,extra', [('export', []), ('watch', ['--from','148','--to','152'])])
@pytest.mark.parametrize('dry_run', [False, True])
def test_late_bad_cues_fail_together_before_encoder(
        caption_project, tmp_path, monkeypatch, command, extra, dry_run):
    long_project(caption_project, tmp_path, monkeypatch)
    from moviestar import cli as commands

    def no_encoder(*args, **kwargs):
        pytest.fail('invalid captions reached video render/encoder preparation')

    monkeypatch.setattr(commands, '_render_scene_video_artifacts', no_encoder)
    monkeypatch.setattr(commands, 'run_ffprobe', no_encoder)
    before = (tmp_path / 'moviestar/spec.json').read_bytes()
    output = tmp_path / 'existing.mp4'; output.write_bytes(b'previous output')
    result = CliRunner().invoke(cli, [command, *extra, '--out', str(output),
                                    '--video-encoder', 'x264', *(['--dry-run'] if dry_run else [])])
    assert result.exit_code == 1, result.output
    response = json.loads(result.stdout)
    assert 'diagnostics' in response, response
    errors = response['diagnostics']
    assert {error['overlay_id'] for error in errors} == {'late', 'later'}
    assert all(error['code'] == 'invalid_caption_tokens' for error in errors)
    assert all(error['track'] == 'captions' and error['path'] == ['first','subtitles','words']
               for error in errors)
    assert (tmp_path / 'moviestar/spec.json').read_bytes() == before
    assert output.read_bytes() == b'previous output'


@pytest.mark.parametrize('command', ['overlays', 'spec', 'model'])
@pytest.mark.parametrize('dry_run', [False, True])
def test_authoring_rejects_all_bad_cues_atomically(caption_project, tmp_path, monkeypatch, command, dry_run):
    spec, _ = long_project(caption_project, tmp_path, monkeypatch)
    data = {'overlays':spec['overlays']} if command == 'overlays' else (
        spec['spatial'] if command == 'model' else spec)
    path = tmp_path / 'replacement.json'; path.write_text(json.dumps(data))
    before = {name:(tmp_path/'moviestar'/name).read_bytes() for name in ['spec.json','project.json']}
    args = (['overlays','set'] if command == 'overlays' else
            ['spec','--edit'] if command == 'spec' else ['composition','model','apply'])
    result = CliRunner().invoke(cli, [*args, str(path), *(['--dry-run'] if dry_run else [])])
    assert result.exit_code == 1, result.output
    response = json.loads(result.stdout)
    assert {d['overlay_id'] for d in response['diagnostics']} == {'late','later'}, response
    assert all((tmp_path/'moviestar'/name).read_bytes() == content for name,content in before.items())


def bad_record():
    return {'id':'bad','track':'captions','kind':'caption','text':'Two words',
        'from':'0:00:00.250','to':'0:00:01.000','highlight':{'mode':'spoken-word'},
        'tokens':[{'text':'Two words','from':'0:00:00.250','to':'0:00:01.000'}],
        'position':{'preset':'bottom'},'style':{'preset':'plain'}}


@pytest.mark.parametrize('mutation,field', [
    ('multiword','tokens[0].text'),('text','text'),('missing','tokens'),
    ('missing_time','tokens[0].to'),('reversed','tokens[0].to'),
    ('nan','tokens[0].from'),('infinity','tokens[0].from'),('negative','tokens[0].from'),
])
def test_canonical_token_errors_are_specific(mutation, field):
    from moviestar.spatial_caption import caption_token_errors
    cue = bad_record()
    cue.update(text='Two', tokens=[{'text':'Two','from':'0:00:00.250','to':'0:00:01.000'}])
    if mutation == 'multiword':cue['tokens'][0]['text']='Two words'
    elif mutation == 'text':cue['text']='Other'
    elif mutation == 'missing':cue['tokens']=None
    elif mutation == 'missing_time':cue['tokens'][0].pop('to')
    elif mutation == 'reversed':cue['tokens'][0]['to']='0:00:00.100'
    else:cue['tokens'][0]['from']={'nan':float('nan'),'infinity':float('inf'),'negative':-1}[mutation]
    assert field in {d['field'] for d in caption_token_errors(cue)}


def test_existing_zero_length_overlap_and_clipping_semantics_are_preserved():
    from moviestar.spatial_caption import caption_token_errors, highlight_state
    cue=bad_record();cue.update(text='Hello, world! Gap', tokens=[
        {'text':'Hello,','from':'0:00:00.000','to':'0:00:00.750'},
        {'text':'world!','from':'0:00:00.500','to':'0:00:02.000'},
        {'text':'Gap','from':'0:00:00.600','to':'0:00:00.600'}])
    assert caption_token_errors(cue) == []
    state=highlight_state(cue,.8)
    assert state['active_word'] == 1
    assert state['word_windows'] == [
        {'word_index':0,'from_s':.25,'to_s':.75}, {'word_index':1,'from_s':.75,'to_s':1}]


@pytest.mark.parametrize('mode,invalid', [('auto',False),('none',False),('spoken-word',True)])
def test_inherited_mode_controls_plain_cues(caption_project, mode, invalid):
    from moviestar.caption_preflight import caption_diagnostics
    spec,project=caption_project
    cue=bad_record();cue['highlight']={'mode':'none'};cue['tokens']=None;spec['overlays']=[cue]
    parent=spec['spatial']['scenes']['first']['layout']['children'][0]
    parent['style']={'highlight_mode':mode}
    issues=caption_diagnostics(project,spec,0,2)
    assert bool(issues) is invalid
    if invalid:
        assert issues[0]['path'] == ['first','subtitles','words']


def test_forced_plain_unused_and_unbound_tracks_do_not_fail(caption_project):
    from moviestar.caption_preflight import caption_diagnostics
    spec,project=caption_project;spec['overlays']=[bad_record()]
    parent=spec['spatial']['scenes']['first']['layout']['children'][0]
    parent['style']={'highlight_mode':'none'}
    assert caption_diagnostics(project,spec,0,2) == []
    parent['style']={'highlight_mode':'spoken-word'}
    parent['bindings']={'track':{'empty':True}}
    assert caption_diagnostics(project,spec,0,2) == []
    parent['bindings']={}
    assert caption_diagnostics(project,spec,0,2) == []


def test_format_rules_and_repeated_component_occurrences(caption_project):
    from moviestar.caption_preflight import caption_diagnostics
    spec,project=caption_project;cue=bad_record();cue['highlight']={'mode':'none'};spec['overlays']=[cue]
    nodes=spec['spatial']['scenes']['first']['layout']['children']
    nodes[0]['format_rules']=[{'id':'portrait','when':{'orientation':'portrait'},'style':{'highlight_mode':'spoken-word'}}]
    duplicate=deepcopy(nodes[0]);duplicate['instance_id']='other';nodes.append(duplicate)
    assert caption_diagnostics(project,spec,0,2) == []
    spec['composition_canvas'].update(width=360,height=640,aspect_ratio='9:16')
    issues=caption_diagnostics(project,spec,0,2)
    assert {tuple(d['path']) for d in issues} == {('first','subtitles','words'),('first','other','words')}


def test_nested_forwarded_caption_bindings(caption_project):
    from moviestar.caption_preflight import caption_diagnostics
    spec,project=caption_project;spec['overlays']=[bad_record()]
    spec['spatial']['definitions']['wrapper']={
        'name':'Wrapper','inputs':[{'name':'captions','type':'caption','default':{'track':'captions'}}],
        'children':[{'instance_id':'nested','definition_id':'subtitles',
                     'bindings':{'track':{'forward':'captions'}}}]}
    outer=spec['spatial']['scenes']['first']['layout']['children'][0]
    outer['definition_id']='wrapper';outer['bindings']={}
    issues=caption_diagnostics(project,spec,0,2)
    assert issues and all(d['path']==['first','subtitles','nested','words']for d in issues)


def test_legacy_planner_rejects_the_same_invalid_word_record():
    from moviestar.overlays import plan_overlays
    from moviestar.spatial_caption import highlight_state
    from moviestar.cli import _overlay_style_envelope
    cue=bad_record()
    cue['style']=_overlay_style_envelope(preset='caption-default',css=None)
    for render in [lambda:plan_overlays([cue],(640,360),0,2), lambda:highlight_state(cue,.5)]:
        with pytest.raises(ValueError,match='one token per word'):
            render()


def test_attachment_clipping_reorder_removal_and_selected_range(caption_project):
    from moviestar.caption_preflight import caption_diagnostics
    spec,project=caption_project;cue=bad_record();cue['scene']='second';spec['overlays']=[cue]
    assert caption_diagnostics(project,spec,0,2) == []
    issues=caption_diagnostics(project,spec,2,4)
    assert issues[0]['result_range'] == {'from_s':2.25,'to_s':3.0}
    spec['composition'].reverse()
    issues=caption_diagnostics(project,spec,0,2)
    assert issues[0]['result_range'] == {'from_s':.25,'to_s':1.0}
    spec['composition'][0]['slots'][0]['source_to']='0:00:00.500'
    issues=caption_diagnostics(project,spec,0,.5)
    assert issues[0]['result_range'] == {'from_s':.25,'to_s':.5}
    spec['composition'].pop(0);spec['spatial']['scenes'].pop('second')
    assert caption_diagnostics(project,spec) == []


def test_selected_early_window_ignores_bad_late_cues(caption_project, tmp_path, monkeypatch):
    from moviestar.caption_preflight import caption_diagnostics
    spec,project=long_project(caption_project,tmp_path,monkeypatch)
    assert caption_diagnostics(project,spec,0,10) == []


@pytest.mark.parametrize('preset_incoming', [False, True])
def test_transition_context_checks_both_participants_but_not_later_cues(caption_project, preset_incoming):
    from moviestar.caption_preflight import caption_diagnostics
    from moviestar.resolved import resolve_project
    from moviestar.spatial_video import _context_range
    spec,project=caption_project
    spec['composition'][1]['transition_in']={'type':'dip-black','duration':1.0}
    if preset_incoming:
        spec['spatial']['scenes'].pop('second')
    spec['overlays']=[
        dict(bad_record(), id=identity, **{'from':left,'to':right})
        for identity,left,right in [
            ('outgoing','0:00:01.750','0:00:02.000'),
            ('incoming','0:00:02.000','0:00:02.250'),
            ('unrelated','0:00:03.500','0:00:04.000')]]
    timeline=resolve_project(project,spec)
    # Rendering a selected slice still prepares the complete transition.
    assert caption_diagnostics(project,spec,1.5,1.6) == []
    left,right=_context_range(spec,timeline,1.5,1.6)
    assert (left,right)==(1.5,2.5)
    diagnostics=caption_diagnostics(project,spec,left,right)
    assert {d['overlay_id'] for d in diagnostics}=={'outgoing','incoming'}
    assert {d['scene_id'] for d in diagnostics}=={'first','second'}


def test_spec_only_draft_stays_authorable_but_explicit_bad_words_fail(caption_project,tmp_path,monkeypatch):
    spec,_=caption_project;save_spec(spec,cwd=tmp_path);monkeypatch.chdir(tmp_path)
    path=tmp_path/'design.json';path.write_text(json.dumps(spec['spatial']))
    valid=CliRunner().invoke(cli,['composition','model','apply',str(path),'--dry-run'])
    assert valid.exit_code==0,(valid.output,valid.exception)
    spec['overlays']=[bad_record()];save_spec(spec,cwd=tmp_path)
    invalid=CliRunner().invoke(cli,['composition','model','apply',str(path),'--dry-run'])
    assert invalid.exit_code==1
    assert json.loads(invalid.stdout)['reason']=='invalid_caption_tokens'


@pytest.mark.parametrize('dry_run', [False, True])
def test_model_apply_reports_corrupt_metadata_without_writing(caption_project,tmp_path,monkeypatch,dry_run):
    spec,_=caption_project
    save_spec(spec,cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    metadata=tmp_path/'moviestar/project.json'
    metadata.write_text('{"sources":')
    design=tmp_path/'design.json';design.write_text(json.dumps(spec['spatial']))
    before=(tmp_path/'moviestar/spec.json').read_bytes()
    result=CliRunner().invoke(cli,['composition','model','apply',str(design),
                                  *(['--dry-run'] if dry_run else [])])
    assert result.exit_code==1
    assert result.stdout.startswith('{'), (result.output,result.exception)
    response=json.loads(result.stdout)
    assert response['command']=='composition model apply'
    assert 'project.json' in response['error']
    assert (tmp_path/'moviestar/spec.json').read_bytes()==before
    assert metadata.read_text()=='{"sources":'


def test_cascade_preflight_agrees_with_actual_frame_preparation(caption_project):
    from moviestar.caption_preflight import caption_diagnostics
    from moviestar.spatial_model import compile_spatial_frame
    from moviestar.spatial_layout import prepare_layout_frame
    from moviestar.resolved import resolve_project
    spec,project=caption_project;cue=bad_record();cue['highlight']={'mode':'none'};spec['overlays']=[cue]
    parent=spec['spatial']['scenes']['first']['layout']['children'][0]
    parent['style']={'highlight_mode':'spoken-word'}
    for override in ['none','spoken-word','auto']:
        spec['spatial']['definitions']['subtitles']['children'][0]['style']['highlight_mode']=override
        frame=compile_spatial_frame(spec,resolve_project(project,spec),.5)
        measured=prepare_layout_frame(frame,{'width':640,'height':360})
        actual={tuple(d['path']) for d in measured['diagnostics']
                if d['code']=='invalid_caption_tokens' and d.get('severity')=='error'}
        checked={tuple(d['path'])for d in caption_diagnostics(project,spec,0,2)}
        assert checked==actual


def test_corrected_long_project_exports_complete_frames_and_word_colors(
        caption_project, tmp_path, monkeypatch):
    import subprocess
    import av
    import numpy as np
    from moviestar.spatial_layout import browser_available
    if not browser_available():pytest.skip('Chrome and Node required')
    spec,project=long_project(caption_project,tmp_path,monkeypatch)
    source=tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',
        'color=c=black:s=16x16:r=10:d=160','-c:v','libx264','-preset','ultrafast','-an',str(source)],
        check=True,capture_output=True,timeout=20)
    project['sources'][0].update(width=16,height=16,fps=10,audio_codec=None)
    save_project(project,cwd=tmp_path)
    # A real requested window outside both bad cues remains reviewable.
    for extra in [['--dry-run'], []]:
        early=CliRunner().invoke(cli,['watch','--from','0','--to','1',
            '--out',str(tmp_path/'early.mp4'),'--video-encoder','x264',*extra])
        assert early.exit_code==0,early.output
    spec['overlays'][1]['tokens']=[
        {'text':'Two','from':'0:02:28.250','to':'0:02:28.600'},
        {'text':'words','from':'0:02:28.600','to':'0:02:29.000'}]
    spec['overlays'][2]['highlight']={'mode':'none'}
    replacement=tmp_path/'corrected-overlays.json'
    replacement.write_text(json.dumps({'overlays':spec['overlays']}))
    original=(tmp_path/'moviestar/spec.json').read_bytes()
    for extra in [['--dry-run'], []]:
        repaired=CliRunner().invoke(cli,['overlays','set',str(replacement),*extra])
        assert repaired.exit_code==0,repaired.output
        if extra:
            assert (tmp_path/'moviestar/spec.json').read_bytes()==original
    before=(tmp_path/'moviestar/spec.json').read_bytes()
    output=tmp_path/'complete.mp4'
    result=CliRunner().invoke(cli,['export','--out',str(output),'--video-encoder','x264'])
    assert result.exit_code==0,result.output
    selected={};count=0
    with av.open(str(output))as container:
        assert float(container.streams.video[0].duration*container.streams.video[0].time_base)==pytest.approx(160)
        for index,frame in enumerate(container.decode(video=0)):
            assert float(frame.time)==pytest.approx(index/10,abs=1e-4)
            if index in {1483,1488,1490}:selected[index]=frame.to_ndarray(format='rgb24')
            count+=1
    assert count==1600
    def yellow(rgb):return (rgb[:,:,0]>180)&(rgb[:,:,1]>150)&(rgb[:,:,2]<130)
    first,second=yellow(selected[1483]),yellow(selected[1488])
    assert first.sum()>30 and second.sum()>30
    assert np.where(second)[1].mean()>np.where(first)[1].mean()+10
    assert yellow(selected[1490]).sum()==0
    assert (tmp_path/'moviestar/spec.json').read_bytes()==before
