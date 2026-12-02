"""Scene-local dialogue/cues share the canonical result clock, never a new cut model."""
from copy import deepcopy
from pathlib import Path
import pytest
from moviestar.audio_surface import default_audio_mix, resolve_audio_mix, normalize_audio_document, persisted_audio_mix
from moviestar.resolved import resolve_project, resolve_overlays
from moviestar.spec import validate_spec, SpecValidationError
from moviestar.spatial_model import compile_spatial_frame
from tests.test_spatial_captions import caption_project


def mix():
    audio = default_audio_mix()
    audio['tracks'] = [dict(id='dialogue', kind='voiceover', path=str(Path('/tmp/dialogue.wav').resolve()),
        scene='second', at='0:00:00.250', source_from='0:00:00.000', source_to='0:00:01.000',
        gain_db=0, muted=False, loop=False, fade_in=0, fade_out=0, ducking=None)]
    return audio


def resolve(audio, spec, project):
    timeline = resolve_project(project, spec)
    return resolve_audio_mix(audio, result_duration=timeline.duration_s, timeline=timeline,
        base_dir=Path('/'), probe_audio=lambda _: dict(duration_seconds=2))


@pytest.mark.parametrize('change,start,end,reason', [
    ('none',2.25,3.25,None), ('reorder',.25,1.25,None),
    ('shorten-first',1.25,2.25,None), ('shorten-owned',2.25,2.5,None),
    ('remove-owned',0,0,'scene_removed'), ('past-owned-end',2.1,2.1,'outside_scene'),
])
def test_dialogue_follows_scene_and_clips_without_changing_intent(caption_project, change, start, end, reason):
    spec, project = caption_project
    if change=='reorder': spec['composition'].reverse()
    if change=='shorten-first': spec['composition'][0]['slots'][0]['source_to']='0:00:01.000'
    if change=='shorten-owned': spec['composition'][1]['slots'][0]['source_to']='0:00:00.500'
    if change=='past-owned-end': spec['composition'][1]['slots'][0]['source_to']='0:00:00.100'
    if change=='remove-owned': spec['composition'].pop()
    audio=mix(); before=deepcopy(audio)
    result=resolve(audio,spec,project); track=result['tracks'][0]
    assert track['placed_range']['from']['seconds']==pytest.approx(start)
    assert track['placed_range']['to']['seconds']==pytest.approx(end)
    assert track.get('inactive_reason')==reason
    assert audio==before and persisted_audio_mix(result)==before


def test_attached_caption_and_word_tokens_resolve_in_frame(caption_project):
    spec, project=caption_project
    spec['overlays']=[dict(spec['overlays'][0],scene='second',tokens=[
        {'text':'First','from':'0:00:00.250','to':'0:00:00.750'}])]
    before=deepcopy(spec)
    validate_spec(spec)
    timeline=resolve_project(project,spec)
    record=resolve_overlays(timeline,spec['overlays']).records[0]
    assert record['from']=='0:00:02.250'
    assert record['tokens'][0]['from']=='0:00:02.250'
    frame=compile_spatial_frame(spec,timeline,2.5)
    assert frame['children'][0]['children'][0]['caption']['text']=='First line'
    assert spec==before
    spec['composition'].reverse()
    assert resolve_overlays(resolve_project(project,spec),spec['overlays']).records[0]['from']=='0:00:00.250'
    spec['composition'].pop(0)
    resolved=resolve_overlays(resolve_project(project,spec),spec['overlays'])
    assert not resolved.records and resolved.detached[0]['scene']=='second'


@pytest.mark.parametrize('bad',[None,'',42,True,{}])
def test_invalid_attachment_is_rejected_before_saving(caption_project,bad):
    spec,_=caption_project
    spec['audio_mix']=mix();spec['audio_mix']['tracks'][0]['scene']=bad
    with pytest.raises(SpecValidationError,match='scene'): validate_spec(spec)


def test_scene_context_is_required_for_attached_audio():
    from moviestar.audio_surface import AudioSurfaceValidationError
    with pytest.raises(AudioSurfaceValidationError):
        resolve_audio_mix(mix(),result_duration=4,base_dir=Path('/'),probe_audio=lambda _:dict(duration_seconds=2))


from tests.test_spatial_composed_editing import composed_interview, _command, _frame, _nodes
import json
import shutil
import subprocess
import numpy as np


@pytest.mark.parametrize('change,voice_at,duration', [
    ('reorder',.5,6),('shorten-first',2.5,5),('shorten-owned',3.5,3.75),('remove-owned',None,3)])
def test_cli_composed_edit_keeps_attached_speech_captions_music_and_undo(
        composed_interview,tmp_path,change,voice_at,duration):
    root=tmp_path/'edit';shutil.copytree(composed_interview,root)
    _command(root,'audio','dump','--out','mix.json')
    document=json.loads((root/'mix.json').read_text())
    document['audio_mix']['tracks'][0].update(scene='reply',at='0.5')
    document['audio_mix']['tracks'][1]['ducking']={'under':['voice'],'preset':'speech'}
    (root/'mix.json').write_text(json.dumps(document))
    _command(root,'audio','set','mix.json')
    (root/'reply.srt').write_text('1\n00:00:00,000 --> 00:00:03,000\nBob replies.\n')
    _command(root,'captions','import','reply.srt','--scene','reply')
    from moviestar.spec import load_spec
    from moviestar.project import load_project
    from moviestar.cli import _audio_probe_file
    from moviestar.ffmpeg import build_mix_audio_command
    original=load_spec(root)
    scene_doc=json.loads((root/'scenes-640x360.json').read_text())
    if change=='reorder':scene_doc['scenes'].reverse()
    elif change=='shorten-first':scene_doc['scenes'][0]['slots'][0]['to']='3'
    elif change=='shorten-owned':scene_doc['scenes'][1]['slots'][0]['to']='2.75'
    else:scene_doc['scenes'].pop()
    (root/'change.json').write_text(json.dumps(scene_doc))
    prior=(root/'moviestar/spec.json').read_bytes()
    _command(root,'scenes','set','change.json','--dry-run')
    assert (root/'moviestar/spec.json').read_bytes()==prior
    output=_command(root,'scenes','set','change.json')
    current=load_spec(root);timeline=resolve_project(load_project(root),current)
    assert timeline.duration_s==duration
    assert current['audio_mix']==original['audio_mix'] and current['overlays']==original['overlays']
    assert output['audio_scene_attachments'][0]['id']=='voice'
    assert any(w['code']=='result_clock_changed_audio_review_required' for w in output['warnings'])
    state=resolve_audio_mix(current['audio_mix'],result_duration=duration,timeline=timeline,
        base_dir=root,probe_audio=_audio_probe_file)
    voice=state['tracks'][0]
    if voice_at is None:
        assert voice['inactive_reason']=='scene_removed'
        assert output['overlays_detached'][0]['scene']=='reply'
    else:
        assert voice['placed_range']['from']['seconds']==voice_at
        assert voice['placed_range']['to']['seconds']==min(voice_at+1,duration)
        frame,_=_frame(root,voice_at+.1)
        caption=next(n['caption'] for n in _nodes(frame['children']) if n.get('type')=='caption')
        assert caption['text']=='Bob replies.'
    # Render actual mix with distinct 660Hz speech / 220Hz music and measure placement.
    base=root/'base.mp4';out=root/'mixed.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-i',str(composed_interview/'media/alice.mp4'),
                    '-t',str(duration),'-c:v','copy','-an',str(base)],check=True,timeout=15)
    subprocess.run(build_mix_audio_command(str(base),str(out),state,duration,source_audio_available=False),
                   check=True,capture_output=True,timeout=30)
    pcm=subprocess.run(['ffmpeg','-v','error','-i',str(out),'-t',str(duration),'-f','f32le','-ac','1',
                        '-ar','48000','pipe:1'],check=True,capture_output=True).stdout
    samples=np.frombuffer(pcm,dtype='<f4')
    def amplitude(at,hz):
        window=samples[round(at*48000):round(at*48000)+2400]
        return abs(np.dot(window,np.exp(-2j*np.pi*hz*np.arange(len(window))/48000)))*2/len(window)
    assert amplitude(.1,220)>.01
    if voice_at is None:assert amplitude(.6,660)<.001
    else:
        assert amplitude(voice_at+.1,660)>.1
        assert amplitude(voice_at-.2,660)<.001
    _command(root,'undo')
    assert load_spec(root)==original


def test_clipped_caption_keeps_word_identity_and_bounds_highlights(caption_project):
    spec, project=caption_project
    cue=dict(spec['overlays'][0],scene='second',text='First line',to='0:00:01.250',
        highlight={'mode':'spoken-word'},tokens=[
            {'text':'First','from':'0:00:00.250','to':'0:00:00.750'},
            {'text':'line','from':'0:00:00.750','to':'0:00:01.250'}])
    spec['overlays']=[cue]
    spec['composition'][1]['slots'][0]['source_to']='0:00:00.500'
    frame=compile_spatial_frame(spec,resolve_project(project,spec),2.3)
    caption=frame['children'][0]['children'][0]['caption']['cues'][0]
    assert caption['active_word']==0 and 'word_error' not in caption
    assert caption['word_windows']==[{'word_index':0,'from_s':2.25,'to_s':2.5}]
    assert len(resolve_overlays(resolve_project(project,spec),spec['overlays']).records[0]['tokens'])==2


def test_audio_add_and_overlay_dump_roundtrip_keep_scene(composed_interview,tmp_path):
    root=tmp_path/'roundtrip';shutil.copytree(composed_interview,root)
    added=_command(root,'audio','add',str(composed_interview/'voice.wav'),'--as','attached',
        '--kind','voiceover','--scene','reply','--at','.25')
    assert added['audio_mix']['tracks'][-1]['scene']=='reply'
    _command(root,'overlays','dump','--out','cues.json')
    document=json.loads((root/'cues.json').read_text())
    document['overlays'][0]['scene']='intro'
    (root/'cues.json').write_text(json.dumps(document))
    _command(root,'overlays','set','cues.json')
    _command(root,'overlays','dump','--out','again.json')
    assert json.loads((root/'again.json').read_text())['overlays'][0]['scene']=='intro'


def test_native_packet_uses_attached_audio_and_caption_clock(composed_interview,tmp_path):
    from moviestar.local_preview import read_snapshot
    from moviestar.native_preview import compile_snapshot
    root=tmp_path/'native';shutil.copytree(composed_interview,root)
    _command(root,'audio','dump','--out','mix.json')
    document=json.loads((root/'mix.json').read_text())
    document['audio_mix']['tracks']=document['audio_mix']['tracks'][:1]
    document['audio_mix']['tracks'][0].update(scene='reply',at='.5')
    (root/'mix.json').write_text(json.dumps(document));_command(root,'audio','set','mix.json')
    packet,jobs=compile_snapshot(read_snapshot(root,3,6))
    audio=next(job for job in jobs.values() if job.get('kind')=='audio_job')
    track=audio['mix']['tracks'][0]
    assert track['scene']=='reply' and track['placed_range']['from']['seconds']==3.5
    assert track['at']=='0:00:00.500'
    from moviestar.native_audio import prepare_audio
    prepared=prepare_audio(audio,root/'prepared')
    decoded=subprocess.run(['ffmpeg','-v','error','-i',str(prepared),'-f','f32le','-ac','1',
                            '-ar','48000','pipe:1'],check=True,capture_output=True).stdout
    samples=np.frombuffer(decoded,dtype='<f4')
    assert len(samples)==3*48000
    def amplitude(at):
        window=samples[round(at*48000):round(at*48000)+4800]
        return abs(np.dot(window,np.exp(-2j*np.pi*660*np.arange(len(window))/48000)))*2/len(window)
    assert amplitude(.1)<.001 and amplitude(.6)>.1


def test_mismatched_scene_clock_is_rejected(caption_project):
    from moviestar.audio_surface import AudioSurfaceValidationError
    spec,project=caption_project
    with pytest.raises(AudioSurfaceValidationError):
        resolve_audio_mix(mix(),result_duration=1,timeline=resolve_project(project,spec),
                          base_dir=Path('/'),probe_audio=lambda _:dict(duration_seconds=2))


def test_fixed_audio_warning_does_not_require_caption_overlays(composed_interview,tmp_path):
    from moviestar.spec import load_spec,save_spec
    root=tmp_path/'fixed';shutil.copytree(composed_interview,root)
    spec=load_spec(root);spec['overlays']=[];save_spec(spec,cwd=root,record=False)
    document=json.loads((root/'scenes-640x360.json').read_text());document['scenes'].reverse()
    (root/'reorder.json').write_text(json.dumps(document))
    result=_command(root,'scenes','set','reorder.json')
    warning=next(w for w in result['warnings'] if w['code']=='result_clock_changed_audio_review_required')
    assert warning['affected_track_ids']==['voice','music']


@pytest.mark.parametrize('command', [['audio','add','voice.wav','--as','bad','--kind','voiceover'],
                                    ['captions','import','captions.srt']])
def test_new_attachments_require_known_scene_id(composed_interview,tmp_path,command):
    import sys
    root=tmp_path/'bad-id';shutil.copytree(composed_interview,root)
    before=(root/'moviestar/spec.json').read_bytes()
    result=subprocess.run([sys.executable,'-m','moviestar.cli',*command,'--scene','typo'],
                          cwd=root,capture_output=True,text=True,timeout=30)
    assert result.returncode==1 and 'Unknown scene ID' in result.stdout
    assert (root/'moviestar/spec.json').read_bytes()==before


def test_scene_shortening_keeps_authored_fades_and_loop_intent(caption_project):
    spec,project=caption_project
    audio=mix();audio['tracks'][0].update(loop=True,fade_in=2,fade_out=2)
    spec['composition'][1]['slots'][0]['source_to']='0:00:00.500'
    result=resolve(audio,spec,project)
    assert result['tracks'][0]['placed_range']['duration']['seconds']==.25
    assert result['tracks'][0]['fade_in']==result['tracks'][0]['fade_out']==2
    assert persisted_audio_mix(result)==audio


@pytest.mark.parametrize('change,expected,visibility',[
    ('import',(2.25,3.0),'visible'),('reorder',(.25,1.0),'visible'),
    ('rename',(2.25,3.0),'visible'),('clip',(2.25,2.5),'clipped'),('outside',None,'inactive'),('remove',None,'inactive')])
def test_caption_dump_resolves_owned_cues_and_keeps_editable_local_time(
        caption_project,tmp_path,monkeypatch,change,expected,visibility):
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.project import save_project
    from moviestar.spec import load_spec,save_spec
    spec,project=caption_project
    spec['overlays']=[]
    (tmp_path/'moviestar').mkdir()
    save_project(project,cwd=tmp_path);save_spec(spec,cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    path=tmp_path/'attached.srt';path.write_text('1\n00:00:00,250 --> 00:00:01,000\nAttached cue.\n')
    runner=CliRunner()
    def command(*args):
        result=runner.invoke(cli,list(args));assert result.exit_code==0,result.stdout
        return json.loads(result.stdout)
    command('captions','import',str(path),'--scene','second')
    current=load_spec(tmp_path)
    if change=='reorder':current['composition'].reverse()
    elif change=='rename':current['composition'][1]['name']='Renamed speaker'
    elif change=='clip':current['composition'][1]['slots'][0]['source_to']='0:00:00.500'
    elif change=='outside':current['composition'][1]['slots'][0]['source_to']='0:00:00.100'
    elif change=='remove':current['composition'].pop()
    document={'canvas':'640x360','scenes':[
        {'id':scene['id'],'name':scene['name'],'layout':'single',
         'slots':[{'slot':slot['slot'],'source':slot['source'],
                   'from':slot['source_from'],'to':slot['source_to']} for slot in scene['slots']]}
        for scene in current['composition']]}
    (tmp_path/'scenes.json').write_text(json.dumps(document))
    if change!='import':command('scenes','set','scenes.json')
    before=(tmp_path/'moviestar/spec.json').read_bytes()
    dumped=command('captions','dump');cue=dumped['cues'][0]
    assert cue['scene_id']=='second'
    assert cue['scene']==(None if change=='remove' else 'Renamed speaker' if change=='rename' else 'second')
    assert cue['local_range']['from']['seconds']==.25
    assert cue['local_range']['to']['seconds']==1
    assert cue['visibility']==visibility
    assert cue['follows_timeline_edits'] is True
    if expected:
        assert (cue['result_range']['from']['seconds'],cue['result_range']['to']['seconds'])==expected
    else:
        assert cue['result_range'] is None
        assert cue['inactive_reason']==('scene_removed' if change=='remove' else 'outside_scene')
    assert dumped['follows_timeline_edits'] is True and dumped['stale'] is False
    assert dumped['timing_model']=='scene-local'
    assert 'do not follow timeline edits' not in dumped['hint']
    assert (tmp_path/'moviestar/spec.json').read_bytes()==before
    command('overlays','dump','--out','editable.json')
    editable=json.loads((tmp_path/'editable.json').read_text())['overlays'][0]
    assert editable['scene']=='second' and editable['from']=='0:00:00.250' and editable['to']=='0:00:01.000'


def test_caption_dump_distinguishes_mixed_fixed_and_owned_cues(caption_project,tmp_path,monkeypatch):
    from click.testing import CliRunner
    from moviestar.cli import cli
    from moviestar.project import save_project
    from moviestar.spec import save_spec
    spec,project=caption_project
    owned=dict(spec['overlays'][0],id='owned',scene='second')
    fixed=dict(spec['overlays'][0],id='fixed')
    spec['overlays']=[owned,fixed]
    (tmp_path/'moviestar').mkdir();save_project(project,cwd=tmp_path);save_spec(spec,cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    result=CliRunner().invoke(cli,['captions','dump']);assert result.exit_code==0,result.stdout
    data=json.loads(result.stdout);by_id={cue['id']:cue for cue in data['cues']}
    assert data['timing_model']=='mixed' and data['follows_timeline_edits'] is False
    assert data['scene_attached_cues_count']==data['fixed_cues_count']==1
    assert by_id['owned']['scene_id']=='second' and by_id['owned']['follows_timeline_edits'] is True
    assert by_id['owned']['result_range']['from']['seconds']==2.25
    assert by_id['fixed']['scene']=='first' and by_id['fixed']['follows_timeline_edits'] is False
    assert by_id['fixed']['result_range']['from']['seconds']==.25
    assert 'mixed track' in data['hint']


def test_status_reports_attached_and_mixed_caption_timing(composed_interview,tmp_path):
    root=tmp_path/'status';shutil.copytree(composed_interview,root)
    (root/'owned.srt').write_text('1\n00:00:00,250 --> 00:00:01,000\nAttached cue.\n')
    _command(root,'captions','import','owned.srt','--scene','reply')
    track=next(t for t in _command(root,'status')['overlays']['track_summaries'] if t['track']=='captions')
    assert track['follows_timeline_edits'] is True and track['timing_model']=='scene-local'
    assert track['timing_spaces']==['scene']
    assert track['coverage']['from']['seconds']==3.25
    _command(root,'overlays','dump','--out','cues.json')
    document=json.loads((root/'cues.json').read_text())
    fixed=dict(document['overlays'][0],id='fixed');fixed.pop('scene')
    document['overlays'].append(fixed)
    (root/'cues.json').write_text(json.dumps(document));_command(root,'overlays','set','cues.json')
    track=next(t for t in _command(root,'status')['overlays']['track_summaries'] if t['track']=='captions')
    assert track['follows_timeline_edits'] is False and track['timing_model']=='mixed'
    assert track['timing_spaces']==['result','scene']
