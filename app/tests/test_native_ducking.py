"""Ducking seeks must retain compressor history without full-project decoding."""
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from moviestar.audio_surface import default_audio_mix
from moviestar.ffmpeg import _build_mix_layer_graph, _finish_mix_graph, AUDIO_MIX_LIMITER_LIMIT
from moviestar.native_audio import compile_audio, prepare_audio, preparation_start
from moviestar.native_preview import compile_snapshot
from moviestar.local_preview import read_snapshot
from moviestar.spec import save_spec
from tests.test_native_audio import dialogue_project
from tests.test_native_pip import pip_project
from tests.test_live_browser_preview import live_project


def test_ducking_admission_retains_history_and_identity(pip_project, monkeypatch):
    from moviestar import cli
    original_probe = cli._audio_probe_file
    monkeypatch.setattr(cli, '_audio_probe_file', lambda p: {'sample_rate':48000}
        if str(p).endswith('.mp4') else original_probe(p))
    spec, _, root = dialogue_project(pip_project)
    spec['audio_mix']['source_audio']['muted'] = False
    spec['audio_mix']['tracks'][0]['ducking'] = {'under': ['source'], 'preset': 'speech'}
    save_spec(spec, cwd=root)
    before = (root/'moviestar/spec.json').read_bytes()
    packet, jobs = compile_snapshot(read_snapshot(root, 1, 3))
    plane = packet['audio_plane']; job = jobs[plane['job']]
    assert plane['tracks'][0]['ducking']['under'] == ['source']
    assert plane['duration'] == job['duration'] == 2
    assert job['preparation_start'] == 0
    assert sum(p['duration'] for p in job['source_pieces']) == pytest.approx(3.005)
    assert (root/'moviestar/spec.json').read_bytes() == before
    spec['audio_mix']['tracks'][0]['gain_db'] = -9
    save_spec(spec, cwd=root)
    changed, _ = compile_snapshot(read_snapshot(root, 1, 3))
    assert changed['audio_plane']['job'] != plane['job']
    spec['audio_mix']['tracks'][0]['gain_db'] = -3
    save_spec(spec, cwd=root)
    restored, _ = compile_snapshot(read_snapshot(root, 1, 3))
    assert restored['audio_plane']['job'] == plane['job']


@pytest.mark.parametrize('rate', [44100, 48000])
@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('start', [0, 1.125, 14.125, 16])
def test_ducking_window_matches_full_export_pcm(tmp_path, nested, start, rate, codec="pcm_f32le", independent_delay=0,
                                               source_gain=-3, source_fade_out=.5, continuous_source=False):
    duration = 18
    source, voice, bed = [tmp_path/(n+('.m4a' if codec=='aac' and n!='source' else '.wav'))
                          for n in ('source','voice','bed')]
    # Attacks, release tails, sustained speech at the seek point, and stereo
    # polarity expose reset compressors and omitted/duplicated source routing.
    gate = '' if continuous_source else '*lt(mod(t,3),2)'
    for path, expression in [(source, f'0.4*sin(2*PI*220*t){gate}|0.3*sin(2*PI*330*t){gate}'),
                             (voice, '0.3*sin(2*PI*440*t)|0.2*sin(2*PI*550*t)'),
                             (bed, '0.15*sin(2*PI*880*t)|-0.1*sin(2*PI*660*t)')]:
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i', f"aevalsrc='{expression}':s={48000 if path==source else rate}:d={duration}",
                        *(['-af',f'asetpts=PTS+{independent_delay}/TB'] if independent_delay and path!=source else []),
                        '-c:a','pcm_f32le' if path==source else codec,str(path)], check=True, timeout=10)
    intent = default_audio_mix()
    intent['source_audio'].update(gain_db=source_gain, fade_in=.2, fade_out=source_fade_out)
    intent['tracks'] = [{'id':'bed','kind':'music','path':str(bed), 'at':.25,
                         'source_from':.125, 'source_to':17.875, 'gain_db':-3,
                         'fade_in':.2, 'fade_out':.5,
                         'ducking':{'under':['voice' if nested else 'source'],'preset':'speech'}}]
    if nested:
        intent['tracks'].append({'id':'voice','kind':'voiceover','path':str(voice),'at':10.25 if start>10 else .5,
            'source_from':.25,'source_to':7.75 if start>10 else 17.75,'ducking':{'under':['source'],'preset':'speech'}})
    # Exercise the planner too: every routed sample needed by the bounded mix
    # must actually be decoded, rather than padded with silence by the graph.
    route = SimpleNamespace(source_id='source', slices=[(0, duration)], speed=1)
    span = SimpleNamespace(start_s=0, end_s=duration, audio=route)
    timeline = SimpleNamespace(duration_s=duration, spans_overlapping=lambda left, right: [span])
    snapshot = {'root':tmp_path, 'spec':{'audio_mix':intent, 'sources':[{'id':'source','path':str(source)}]},
                'project':{'sources':[{'id':'source','audio_codec':'pcm_f32le'}]}}
    def fail(reason):
        pytest.fail(reason)
    window = 2
    _, (_, job) = compile_audio(snapshot, timeline, start, start+window, fail)
    mix = job['mix']
    # Same bounded warm-up policy as descriptor preparation; no early media
    # is decoded on a late seek. Align to export's 1024-sample layer blocks.
    prep = job['preparation_start']
    assert start-prep <= (10 if nested else 5)+.064
    actual_path = prepare_audio(job,tmp_path/'native')
    graph = _build_mix_layer_graph(mix,duration,source_audio_available=True)
    parts, label = _finish_mix_graph(graph)
    inputs = ['-i',str(source)] + [arg for p in graph['track_inputs'] for arg in ('-i',p)]
    full = subprocess.check_output(['ffmpeg','-v','error',*inputs,'-filter_complex',';'.join(parts),
        '-map',f'[{label}]','-f','f32le','-'],timeout=15)
    (tmp_path/'full-reference.f32').write_bytes(full)
    raw = subprocess.check_output(['ffmpeg','-v','error','-i',str(actual_path),'-f','f32le','-'],timeout=10)
    expected = np.frombuffer(full,dtype='<f4').reshape(-1,2)[round(start*48000):round((start+window)*48000)]
    actual = np.frombuffer(raw,dtype='<f4').reshape(-1,2)
    assert actual.shape == expected.shape
    if source_gain == 12:
        assert .4*10**(source_gain/20) > 1
        assert np.max(np.abs(expected)) <= AUDIO_MIX_LIMITER_LIMIT+1e-6
        assert np.max(np.abs(expected[-240:])) > .9
    assert abs(actual-expected).max() < 1e-5


@pytest.mark.parametrize('rate', [44100, 48000])
@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('start', [14.125, 15.998, 16])
def test_limiter_active_window_matches_full_export_pcm(tmp_path, nested, start, rate):
    # Interior end, <5 ms before project end, and exact project end. Keep the
    # source above the limiter ceiling through the final sample in every case.
    test_ducking_window_matches_full_export_pcm(tmp_path,nested,start,rate,
        source_gain=12,source_fade_out=0,continuous_source=start!=14.125)


def test_preparation_budget_rejects_before_creating_files(tmp_path):
    with pytest.raises(ValueError, match='bounded budget'):
        prepare_audio({'duration':10,'window_start':100,'preparation_start':0},tmp_path/'never')
    assert not (tmp_path/'never').exists()


def test_history_budget_does_not_grow_with_project_length():
    mix = {'tracks':[{'id':'bed','muted':False,'ducking':{'preset':'speech','under':['source']}}]}
    for start in (100, 10000, 100000):
        prep = preparation_start(mix,start)
        assert 5 <= start-prep < 5.064
        assert round(prep*48000)%1024 == 0
        assert prep*1000 == pytest.approx(round(prep*1000),abs=1e-6)


def test_unqualified_routed_sample_rate_keeps_explicit_fallback(pip_project, monkeypatch):
    from moviestar import cli
    from moviestar.native_preview import NativePreviewUnsupported
    spec, _, root = dialogue_project(pip_project)
    spec['audio_mix']['source_audio']['muted'] = False
    spec['audio_mix']['tracks'][0]['ducking'] = {'under':['source'],'preset':'speech'}
    save_spec(spec,cwd=root)
    original_probe = cli._audio_probe_file
    monkeypatch.setattr(cli, '_audio_probe_file', lambda p: {'sample_rate':44100}
        if str(p).endswith('.mp4') else original_probe(p))
    with pytest.raises(NativePreviewUnsupported,match='48 kHz.*rendered'):
        compile_snapshot(read_snapshot(root,1,3))


def test_late_seek_plans_bounded_source_history(live_project, monkeypatch):
    from moviestar import cli
    from moviestar.project import save_project
    from moviestar.timecodes import format_timecode
    spec, project, root = dialogue_project(live_project)
    project['sources'][0]['duration'] = format_timecode(600)
    spec['composition'][0]['slots'][0]['source_to'] = '0:10:00.000'
    spec['spatial']['scenes']['scene']['layout']['children'][0]['bindings']['clip']['source']['end'] = 600
    spec['audio_mix']['source_audio']['muted'] = False
    spec['audio_mix']['tracks'][0].update(at='0:01:40.000',ducking={'under':['source'],'preset':'speech'})
    save_project(project,cwd=root);save_spec(spec,cwd=root)
    original_probe = cli._audio_probe_file
    monkeypatch.setattr(cli, '_audio_probe_file', lambda p: {'sample_rate':48000}
        if str(p).endswith('.mp4') else original_probe(p))
    packet,jobs = compile_snapshot(read_snapshot(root,100,102))
    plane=packet['audio_plane'];job=jobs[plane['job']]
    assert plane['preparation_range'] == {'from':job['preparation_start'],'to':102.005}
    assert 94.9 < job['preparation_start'] < 95.1
    assert sum(p['duration'] for p in job['source_pieces']) < 7.1
    assert all(p['source_start'] > 95 for p in job['source_pieces'])
    assert plane['duration'] == 2


@pytest.mark.parametrize('rate', [44100,48000])
@pytest.mark.parametrize('nested', [False, True])
def test_compressed_music_seek_matches_full_export_pcm(tmp_path, nested, rate):
    test_ducking_window_matches_full_export_pcm(tmp_path,nested,14.125,rate,codec='aac')


def test_positive_container_origin_keeps_canonical_placement(tmp_path):
    test_ducking_window_matches_full_export_pcm(tmp_path,False,0,44100,codec='aac',independent_delay=.2)
