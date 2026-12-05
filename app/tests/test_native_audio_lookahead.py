"""The limiter's future samples obey the same bounded admission as history."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from moviestar.audio_surface import default_audio_mix
from moviestar.native_audio import compile_audio, prepare_audio


@pytest.fixture
def audio_plan(tmp_path, monkeypatch):
    from moviestar import cli
    def unexpected(*args, **kwargs):
        pytest.fail('Audio planning must not decode or launch subprocesses')
    monkeypatch.setattr('subprocess.run', unexpected)
    monkeypatch.setattr('subprocess.Popen', unexpected)
    monkeypatch.setattr(cli, '_audio_probe_file', lambda path:
        {'duration_seconds':5, 'sample_rate':48000, 'channels':2})
    source = tmp_path/'source.wav'; source.write_bytes(b'not decoded by planning')
    route = SimpleNamespace(source_id='source', slices=[(0, 5)], speed=1)
    spans = [SimpleNamespace(start_s=0, end_s=5, audio=route)]
    timeline = SimpleNamespace(duration_s=5,
        spans_overlapping=lambda left, right: [s for s in spans if s.start_s < right and s.end_s > left])
    intent = default_audio_mix()
    intent['source_audio']['gain_db'] = 12
    snapshot = {'root':tmp_path, 'spec':{'audio_mix':intent,
        'sources':[{'id':'source','path':str(source)}]},
        'project':{'sources':[{'id':'source','audio_codec':'pcm_f32le'}]}}
    def plan(start, end):
        def fail(reason):
            raise ValueError(reason)
        plane, (_, job) = compile_audio(snapshot, timeline, start, end, fail)
        return plane, job
    return plan, intent, spans


@pytest.mark.parametrize('end,prepared_end', [(3,3.005), (4.998,5), (5,5)])
def test_future_guard_stops_at_real_project_end(audio_plan, end, prepared_end):
    plan, _, _ = audio_plan
    plane, job = plan(1, end)
    assert plane['preparation_range'] == {'from':1, 'to':prepared_end}
    assert job['preparation_end'] == prepared_end
    assert sum(p['duration'] for p in job['source_pieces']) == pytest.approx(prepared_end-1)
    assert plane['duration'] == job['duration'] == end-1


def test_default_passthrough_keeps_exact_requested_duration(audio_plan):
    plan, intent, _ = audio_plan
    intent['source_audio']['gain_db'] = 0
    plane, job = plan(1, 3)
    assert plane['preparation_range'] == {'from':1, 'to':3}
    assert sum(p['duration'] for p in job['source_pieces']) == 2


def test_guard_decodes_next_routed_span_outside_visible_window(audio_plan):
    plan, _, spans = audio_plan
    spans[0].end_s = 3
    route = SimpleNamespace(source_id='source', slices=[(4, 5)], speed=1)
    spans.append(SimpleNamespace(start_s=3, end_s=5, audio=route))
    _, job = plan(1, 3)
    assert [p['source_start'] for p in job['source_pieces']] == [1, 4]
    assert [p['duration'] for p in job['source_pieces']] == pytest.approx([2, .005])


def test_future_ducking_track_retains_history_without_entering_visible_tracks(audio_plan):
    plan, intent, _ = audio_plan
    intent['tracks'].append({'id':'future','kind':'music','path':'track.wav',
        'at':3.001, 'source_from':0, 'source_to':1,
        'ducking':{'under':['source'], 'preset':'speech'}})
    plane, job = plan(1, 3)
    assert job['preparation_start'] == 0
    assert plane['tracks'] == []


@pytest.mark.parametrize('unsupported', ['third_track','loop','source_clock','span_budget'])
def test_future_guard_does_not_bypass_admission(audio_plan, unsupported):
    plan, intent, spans = audio_plan
    if unsupported in ('third_track','loop'):
        track = {'id':'future','kind':'music','path':'track.wav',
            'at':3.001, 'source_from':0, 'source_to':1}
        if unsupported == 'third_track':
            for identity in ('one','two'):
                current = deepcopy(track); current.update(id=identity, at=0, source_to=5)
                intent['tracks'].append(current)
            reason = 'at most two independent'
        else:
            track['loop'] = True
            reason = 'looping'
        intent['tracks'].append(track)
    else:
        spans[0].end_s = 3
        route = SimpleNamespace(source_id='source', slices=[(0, 2)], speed=2 if unsupported=='source_clock' else 1)
        count = 32 if unsupported=='span_budget' else 1
        for i in range(count):
            spans.append(SimpleNamespace(start_s=3+i*.0001, end_s=3+(i+1)*.0001, audio=route))
        reason = 'span budget' if unsupported=='span_budget' else 'non-held clock'
    with pytest.raises(ValueError, match=reason):
        plan(1, 3)


@pytest.mark.parametrize('prepared_end', [2.006, 1.999])
def test_preparation_rejects_unbounded_or_missing_future_interval(tmp_path, prepared_end):
    with pytest.raises(ValueError, match='bounded budget'):
        prepare_audio({'duration':1, 'window_start':1, 'preparation_start':1,
            'preparation_end':prepared_end, 'result_duration':5}, tmp_path/'never')
    assert not (tmp_path/'never').exists()
