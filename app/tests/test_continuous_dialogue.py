"""Pinned composition dialogue over the existing cut-aware source resolver."""
import copy
import pytest
from moviestar.spec import empty_spec,append_cut,append_trim,append_revision,pop_revision,SpecValidationError,validate_spec
from moviestar.logical_clips import prepare_clips,clip_summary,digest
from moviestar.resolved import resolve_project


def fixture():
    p={'sources':[dict(id=s,path='/tmp/'+s+'.mp4',duration={'seconds':60},width=320,height=180,audio_codec='aac') for s in 'abc']}
    spec=empty_spec(p['sources']);spec=append_cut(spec,'a',20,25,60);spec=append_trim(spec,'a',15,55,60)
    clips=[dict(clip_id=cid,selection=dict(source_id=s,time_space='source_result',from_ms=a,to_ms=b)) for cid,s,a,b in [('opening','a',0,10000),('broll','b',0,4000),('detail','c',0,3000),('closing','a',30000,33000)]]
    pin=digest(spec['sources'][0])
    candidate=prepare_clips(spec,p,dict(type='join',clips=clips,dialogue=dict(decision='reanchor',anchor_clip_id='opening',source_edit_state_id=pin)))
    return p,spec,candidate,pin


def refs(ids,**extra):return dict(type='join',clips=[dict(clip_id=i) for i in ids],**extra)


def audio(p,s):
    out=[]
    for span in resolve_project(p,s).spans:
        for a,b in span.audio.slices:
            if out and out[-1][0]==span.audio.source_id and out[-1][2]==a:out[-1]=(span.audio.source_id,out[-1][1],b)
            else:out.append((span.audio.source_id,a,b))
    return out


def test_pin_starts_at_result_zero_survives_reorder_and_whole_undo():
    p,before,s,pin=fixture();assert audio(p,s)==[('a',15,20),('a',25,40)]
    saved=append_revision(before,s,'concat');moved=prepare_clips(saved,p,refs(['broll','opening','detail','closing']))
    assert audio(p,moved)==audio(p,s)
    assert moved['composition_dialogue']==s['composition_dialogue']
    restored,_=pop_revision(append_revision(saved,moved,'concat'));assert restored==saved
    assert pop_revision(saved)[0]==before


def test_missing_decision_rejects_anchor_reselection_and_removal_without_mutating():
    p,_,s,_=fixture();before=copy.deepcopy(s)
    with pytest.raises(SpecValidationError,match='preserve'):prepare_clips(s,p,refs(['broll','detail','closing']))
    request=refs(['opening','broll','detail','closing']);request['clips'][0]['selection']=dict(source_id='a',time_space='source_result',from_ms=1000,to_ms=9000)
    with pytest.raises(SpecValidationError,match='keep|reanchor'):prepare_clips(s,p,request)
    assert s==before
    kept=prepare_clips(s,p,{**request,'dialogue':{'decision':'keep'}})
    assert audio(p,kept)==[('a',15,20),('a',25,38)]
    # Compare to the before-command clip, not its older intentional audio anchor.
    assert audio(p,prepare_clips(kept,p,refs(['broll','opening','detail','closing'])))==audio(p,kept)


def test_removing_every_picture_of_audio_source_preserves_pin_and_undo():
    p,_,s,_=fixture();request=refs(['broll','detail'],dialogue={'decision':'preserve'})
    kept=prepare_clips(s,p,request)
    assert kept['composition_dialogue']['anchor_binding']=='source_snapshot'
    assert kept['composition_dialogue']['anchor_clip_id'] is None
    assert kept['composition_dialogue']['anchor_origin_clip_id']=='opening'
    assert audio(p,kept)==[('a',15,20),('a',25,27)]
    assert pop_revision(append_revision(s,kept,'concat'))[0]==s
    with pytest.raises(SpecValidationError,match='preserve'):prepare_clips(s,p,refs(['broll','detail'],dialogue={'decision':'keep'}))


def test_reanchor_exact_retained_source_edit_not_latest_and_rejects_unknown():
    p,_,s,old=fixture();s=append_revision(s,append_cut(s,'a',1,2,60),'cut');new=digest(s['sources'][0]);assert old!=new
    # Old pin survives the changed current source and remains explicitly selectable.
    old_again=prepare_clips(s,p,refs(['opening','broll','detail','closing'],dialogue=dict(decision='reanchor',anchor_clip_id='opening',source_edit_state_id=old)))
    assert audio(p,old_again)==[('a',15,20),('a',25,40)]
    new_again=prepare_clips(s,p,refs(['opening','broll','detail','closing'],dialogue=dict(decision='reanchor',anchor_clip_id='opening',source_edit_state_id=new)))
    assert audio(p,new_again)==[('a',15,16),('a',17,20),('a',25,41)]
    with pytest.raises(SpecValidationError,match='snapshot'):prepare_clips(s,p,refs(['opening'],dialogue=dict(decision='reanchor',anchor_clip_id='opening',source_edit_state_id='sha256:'+'0'*64)))


def test_coverage_cannot_loop_or_pad_and_tampered_pin_is_rejected():
    p,_,s,_=fixture();before=copy.deepcopy(s)
    request=refs(['opening','broll','detail','closing']);request['clips'][1]['selection']=dict(source_id='b',time_space='source_result',from_ms=0,to_ms=50000)
    with pytest.raises(SpecValidationError,match='coverage|enough'):prepare_clips(s,p,request)
    assert s==before
    bad=copy.deepcopy(s);bad['composition_dialogue']['source_snapshot']['operations']=[]
    with pytest.raises(SpecValidationError,match='snapshot|pin'):validate_spec(bad)


def test_per_clip_restores_clip_audio_and_legacy_missing_field_undo_is_exact():
    p,before,s,_=fixture();before.pop('composition_dialogue',None)
    restored,_=pop_revision(append_revision(before,s,'concat'));assert restored==before
    own=prepare_clips(s,p,refs(['opening','broll','detail','closing'],dialogue={'decision':'per_clip'}))
    assert own['composition_audio_from'] is None and own['composition_dialogue'] is None
    assert {r.source_id for r in [span.audio for span in resolve_project(p,own).spans]}=={'a','b','c'}


def test_explicit_old_snapshot_selection_and_noop_journal_are_stable():
    p,_,s,old=fixture();s=append_revision(s,append_cut(s,'a',1,2,60),'cut')
    request=refs(['opening','broll','detail','closing'],dialogue={'decision':'keep'})
    request['clips'][0]['selection']=dict(source_id='a',time_space='source_result',source_edit_state_id=old,from_ms=0,to_ms=10000)
    same=prepare_clips(s,p,request)
    assert same==s
    assert append_revision(s,same,'concat')==s
    request['dialogue']={'decision':'reanchor','anchor_clip_id':'opening','source_edit_state_id':old}
    assert prepare_clips(s,p,request)==s


def test_invalid_decisions_unknown_keys_and_missing_audio_are_explicit():
    p,_,s,_=fixture()
    for choice in [None,{'decision':'unknown'},{'decision':'keep','gain_db':2},{'decision':'reanchor','anchor_clip_id':'opening'},{'decision':'reanchor','anchor_clip_id':True,'source_edit_state_id':digest(s['sources'][0])}]:
        with pytest.raises(SpecValidationError):prepare_clips(s,p,refs(['opening'],dialogue=choice))
    p['sources'][0]['audio_codec']=None
    with pytest.raises(SpecValidationError,match='audio stream'):prepare_clips(s,p,refs(['opening'],dialogue={'decision':'reanchor','anchor_clip_id':'opening','source_edit_state_id':digest(s['sources'][0])}))


def test_saved_cloud_projection_reanchor_preserve_has_no_io_and_whole_undo(tmp_path,monkeypatch):
    from moviestar.edit_validation import prepare_initial_edit
    from moviestar.saved_edit_validation import prepare_saved_edit
    monkeypatch.chdir(tmp_path)
    sources=[dict(source_id=s,asset_id=f'00000000-0000-4000-8000-{i+1:012d}',media=dict(duration_ms=60000,width=320,height=180,audio_codec='aac'))for i,s in enumerate('abc')]
    baseline=prepare_initial_edit(sources)
    pin=next(x['source_edit_state_id'] for x in baseline['resolved']['available_source_edit_states'] if x['source_id']=='a' and x['is_current'])
    operation=dict(type='join',clips=[dict(clip_id=cid,selection=dict(source_id=sid,time_space='source_result',from_ms=0,to_ms=end))for cid,sid,end in [('opening','a',10000),('broll','b',4000),('detail','c',3000),('closing','a',3000)]],dialogue=dict(decision='reanchor',anchor_clip_id='opening',source_edit_state_id=pin))
    prepared=prepare_initial_edit(sources,operation);spec=prepared['candidate_spec']
    read=prepare_saved_edit(sources,spec)
    assert read['resolved']['dialogue']['mode']=='continuous'
    assert read['resolved']['active_source_ids']==['a','b','c']
    retained=prepare_saved_edit(sources,spec,refs(['broll','detail'],dialogue={'decision':'preserve'}))
    assert retained['projected_resolved']['active_source_ids']==['a','b','c']
    assert all(r['source_id']=='a' for r in retained['projected_resolved']['routing'])
    assert retained['projected_resolved']['undo_remaining']==2
    assert prepare_saved_edit(sources,retained['candidate_spec'],{'type':'undo'})['candidate_spec']==spec
    assert prepare_saved_edit(sources,spec,{'type':'undo'})['candidate_spec']==baseline['spec']
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('picture_state',['reordered','preserved'])
def test_render_detached_pinned_cuts_ignore_new_source_edits(tmp_path,monkeypatch,picture_state):
    """Independent tone evidence, not just parity between two engine callers."""
    import json,math,struct,subprocess
    from click.testing import CliRunner
    from moviestar.cli import cli
    monkeypatch.chdir(tmp_path);monkeypatch.setenv('MOVIESTAR_QUIET','1')
    def run(argv):return subprocess.check_output(argv,stderr=subprocess.PIPE)
    paths=[]
    for sid,color in [('a','red'),('b','blue'),('c','green')]:
        file=tmp_path/(sid+'.mp4');paths.append(str(file))
        if sid=='a':
            args=['-f','lavfi','-i','color=c=red:size=160x90:rate=30','-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=0.4','-f','lavfi','-i','sine=frequency=880:sample_rate=48000:duration=0.4','-f','lavfi','-i','sine=frequency=660:sample_rate=48000:duration=1.2','-filter_complex','[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]','-map','0:v','-map','[a]']
        else:args=['-f','lavfi','-i',f'color=c={color}:size=160x90:rate=30','-f','lavfi','-i','sine=frequency=1000:sample_rate=48000']
        run(['ffmpeg','-v','error',*args,'-t','2','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(file)])
    runner=CliRunner()
    def command(argv):
        result=runner.invoke(cli,argv);assert result.exit_code==0,result.output
        return json.loads(result.stdout)
    command(['load',*sum(([p,'--as',s] for p,s in zip(paths,'abc')),[]),'--no-transcribe','--no-frames'])
    command(['cut','--source','a','--from','0.4','--to','0.8'])
    pin=next(v['source_edit_state_id'] for v in command(['status'])['available_source_edit_states'] if v['source_id']=='a' and v['is_current'])
    operation=dict(type='join',clips=[dict(clip_id=s,selection=dict(source_id=s,time_space='source_result',from_ms=0,to_ms=400)) for s in 'abc'],dialogue=dict(decision='reanchor',anchor_clip_id='a',source_edit_state_id=pin))
    operation['clips'].append(dict(clip_id='closing',selection=dict(source_id='a',time_space='source_result',from_ms=800,to_ms=1200)))
    request=tmp_path/'join.json';request.write_text(json.dumps(operation))
    command(['concat','--file',str(request)])
    request.write_text(json.dumps(refs(['closing','b','c','a'])));command(['concat','--file',str(request)])
    if picture_state=='preserved':
        request.write_text(json.dumps(refs(['b','c'],dialogue={'decision':'preserve'})));command(['concat','--file',str(request)])
        # This later edit removes the first .2s from CURRENT A, not the pinned edit.
        command(['cut','--source','a','--from','0','--to','0.2'])
    assert command(['status'])['audio_from_anchor']['seconds']==0
    for preview in [False,True]:
        output=tmp_path/('preview.mp4' if preview else 'final.mp4')
        export=['export',*(['--preview'] if preview else []),'--video-encoder','x264','--quiet','--out',str(output)]
        for response in [command([*export,'--dry-run']),command(export)]:
            assert response['audio_from_anchor']['seconds']==0
            assert response['audio_from_range']['from']['seconds']==0
        raw=run(['ffmpeg','-v','error','-i',str(output),'-map','0:a:0','-ac','1','-ar','8000','-f','f32le','-'])
        pcm=struct.unpack('<'+'f'*(len(raw)//4),raw)
        def amplitude(hz,start,end):
            values=pcm[round(start*8000):round(end*8000)];n=len(values)
            return 2*math.hypot(sum(v*math.cos(2*math.pi*hz*i/8000) for i,v in enumerate(values)),sum(v*math.sin(2*math.pi*hz*i/8000) for i,v in enumerate(values)))/n
        # Correct old pin: 440 until .4s, then 660. The cut-out 880 and
        # picture tracks'1000Hz must be absent; 440 is not duplicated.
        assert .08<amplitude(440,.25,.35)<.18
        assert .08<amplitude(660,.5,.7)<.18
        assert amplitude(880,.5,.7)<.01 and amplitude(1000,.5,.7)<.01
        assert command(['status'])['dialogue']['source_edit_state_id']==pin
