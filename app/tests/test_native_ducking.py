"""Ducking seeks must retain compressor history without full-project decoding."""
import subprocess

import numpy as np
import pytest

from moviestar.audio_surface import default_audio_mix, resolve_audio_mix
from moviestar.cli import _audio_probe_file
from moviestar.ffmpeg import _build_mix_layer_graph, _finish_mix_graph
from moviestar.native_audio import prepare_audio, preparation_start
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
    assert sum(p['duration'] for p in job['source_pieces']) == 3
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
def test_ducking_window_matches_full_export_pcm(tmp_path, nested, start, rate, codec="pcm_f32le", independent_delay=0):
    duration = 18
    source, voice, bed = [tmp_path/(n+('.m4a' if codec=='aac' and n!='source' else '.wav'))
                          for n in ('source','voice','bed')]
    # Attacks, release tails, sustained speech at the seek point, and stereo
    # polarity expose reset compressors and omitted/duplicated source routing.
    for path, expression in [(source, '0.4*sin(2*PI*220*t)*lt(mod(t,3),2)|0.3*sin(2*PI*330*t)*lt(mod(t,3),2)'),
                             (voice, '0.3*sin(2*PI*440*t)|0.2*sin(2*PI*550*t)'),
                             (bed, '0.15*sin(2*PI*880*t)|-0.1*sin(2*PI*660*t)')]:
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i', f"aevalsrc='{expression}':s={48000 if path==source else rate}:d={duration}",
                        *(['-af',f'asetpts=PTS+{independent_delay}/TB'] if independent_delay and path!=source else []),
                        '-c:a','pcm_f32le' if path==source else codec,str(path)], check=True, timeout=10)
    intent = default_audio_mix()
    intent['source_audio'].update(gain_db=-3, fade_in=.2, fade_out=.5)
    intent['tracks'] = [{'id':'bed','kind':'music','path':str(bed), 'at':.25,
                         'source_from':.125, 'source_to':17.875, 'gain_db':-3,
                         'fade_in':.2, 'fade_out':.5,
                         'ducking':{'under':['voice' if nested else 'source'],'preset':'speech'}}]
    if nested:
        intent['tracks'].append({'id':'voice','kind':'voiceover','path':str(voice),'at':10.25 if start>10 else .5,
            'source_from':.25,'source_to':7.75 if start>10 else 17.75,'ducking':{'under':['source'],'preset':'speech'}})
    mix = resolve_audio_mix(intent,result_duration=duration,base_dir=tmp_path,probe_audio=_audio_probe_file)
    # Same bounded warm-up policy as descriptor preparation; no early media
    # is decoded on a late seek. Align to export's 1024-sample layer blocks.
    prep = preparation_start(mix, start)
    assert start-prep <= (10 if nested else 5)+.064
    window = 2
    actual_path = prepare_audio({'mix':mix,'result_duration':duration,'window_start':start,'duration':window,
        'preparation_start':prep,
        'source_pieces':[{'path':str(source),'source_start':prep,'duration':start+window-prep}]},tmp_path/'native')
    graph = _build_mix_layer_graph(mix,duration,source_audio_available=True)
    parts, label = _finish_mix_graph(graph)
    inputs = ['-i',str(source)] + [arg for p in graph['track_inputs'] for arg in ('-i',p)]
    full = subprocess.check_output(['ffmpeg','-v','error',*inputs,'-filter_complex',';'.join(parts),
        '-map',f'[{label}]','-f','f32le','-'],timeout=15)
    raw = subprocess.check_output(['ffmpeg','-v','error','-i',str(actual_path),'-f','f32le','-'],timeout=10)
    expected = np.frombuffer(full,dtype='<f4').reshape(-1,2)[round(start*48000):round((start+window)*48000)]
    actual = np.frombuffer(raw,dtype='<f4').reshape(-1,2)
    assert actual.shape == expected.shape
    assert abs(actual-expected).max() < 1e-5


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
    assert plane['preparation_range'] == {'from':job['preparation_start'],'to':102}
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
