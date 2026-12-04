"""Public per-camera transcription and lossless caption authoring contract."""
import json
from tests.test_spatial_captions import caption_project

import pytest
from click.testing import CliRunner
from moviestar.cli import cli


def invoke(*args, ok=True):
    result = CliRunner().invoke(cli, list(args))
    assert (result.exit_code == 0) is ok, result.output
    return json.loads(result.stdout)


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_selected_camera_and_dry_run(loaded_project, test_video, tmp_path, monkeypatch):
    loaded_project([test_video, test_video])
    root = tmp_path / 'moviestar'
    scenes = {'canvas': '640x360', 'scenes': [
        dict(id=name, name=name, layout='single', audio_from=source,
             slots=[dict(slot='main', source=source, **{'from': '0', 'to': '1'})])
        for name, source in [('intro', 'src_0'), ('reply', 'src_1')]]}
    (tmp_path / 'scenes.json').write_text(json.dumps(scenes))
    invoke('scenes', 'set', 'scenes.json')
    (tmp_path / 'first.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nFirst camera\n')
    (tmp_path / 'second.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nSecond camera\n')
    invoke('retranscribe', '--captions', 'first.srt')
    before = snapshot(root)
    data = invoke('retranscribe', '--source', 'src_1', '--captions', 'second.srt', '--dry-run')
    assert data['source']['id'] == 'src_1'
    assert data['method'] == 'caption-import'
    assert data['requires_download'] is None
    assert snapshot(root) == before
    invoke('retranscribe', '--source', 'missing', '--captions', 'second.srt', ok=False)
    assert snapshot(root) == before
    invoke('retranscribe', '--source', 'src_1', '--captions', 'second.srt')
    after = snapshot(root)
    assert after['transcripts/src_0.json'] == before['transcripts/src_0.json']
    assert json.loads(after['transcripts/src_1.json'])['text'] == 'Second camera'
    assert all(after[k] == v for k, v in before.items() if k != 'project.json')
    monkeypatch.setattr('moviestar.cli.model_download_requirement', lambda _: {'model': 'tiny'})
    plan = invoke('retranscribe', '--source', 'src_1', '--model', 'tiny', '--range', '0', '1', '--dry-run')
    assert plan['requires_download'] == {'model': 'tiny'}
    assert plan['ranges'] == [[0.0, 1.0]]
    assert snapshot(root) == after
    calls = []
    def recognize(path, source_id, **kwargs):
        calls.append((path, source_id))
        return {'source_id': source_id, 'backend': 'faster-whisper', 'model': 'tiny',
                'text': 'Recognized', 'duration': {'seconds': 1},
                'words': [{'text': 'Recognized', 'start': {'seconds': .1}, 'end': {'seconds': .9}}],
                'segments': []}
    monkeypatch.setattr('moviestar.cli.model_download_requirement', lambda _: None)
    monkeypatch.setattr('moviestar.cli.transcribe_file', recognize)
    invoke('retranscribe', '--source', 'src_1', '--model', 'tiny')
    assert calls == [(str(test_video), 'src_1')]
    recognized = snapshot(root)
    assert json.loads(recognized['transcripts/src_1.json'])['text'] == 'Recognized'
    assert all(recognized[k] == v for k, v in after.items()
               if k not in {'project.json', 'transcripts/src_1.json'})


def document():
    return {'version': 1, 'clock': 'scene', 'timing_provenance': 'user-supplied', 'cues': [
        {'text': 'Hello there', 'start': 0.125, 'end': 1.75, 'words': [
            {'text': 'Hello', 'start': 0.125, 'end': 0.625},
            {'text': 'there', 'start': 0.75, 'end': 1.75}]}]}


def test_json_import_scene_roundtrip_and_correction(caption_project, tmp_path, monkeypatch):
    from moviestar.project import save_project
    from moviestar.spec import save_spec, load_spec
    from moviestar.resolved import resolve_project, resolve_overlays
    spec, project = caption_project
    spec["overlays"] = []
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'moviestar').mkdir()
    save_project(project)
    save_spec(spec)
    path = tmp_path / 'words.json'
    path.write_text(json.dumps(document()))
    invoke('captions', 'import', str(path), '--scene', 'first', '--track', 'other')
    before = snapshot(tmp_path / 'moviestar')
    plan = invoke('captions', 'import', str(path), '--scene', 'second', '--highlight', 'spoken-word', '--dry-run')
    assert snapshot(tmp_path / 'moviestar') == before
    applied = invoke('captions', 'import', str(path), '--scene', 'second', '--highlight', 'spoken-word')
    assert applied['overlays'] == plan['overlays']
    assert applied['caption_import']['timing_provenance'] == 'user-supplied'
    saved = load_spec()
    cue = saved['overlays'][-1]
    assert cue['text'] == 'Hello there'
    assert cue['tokens'][0]['from'] == '0:00:00.125'
    resolved = resolve_overlays(resolve_project(project, saved), saved['overlays'])
    assert resolved.records[-1]['tokens'][0]['from'] == '0:00:02.125'
    # A cue-scoped split with explicit timing, without editing another cue.
    invoke('overlays', 'dump', '--out', 'edit.json')
    edits = json.loads((tmp_path / 'edit.json').read_text())
    target = next(o for o in edits['overlays'] if o['id'] == cue['id'])
    target['text'] = 'Hel lo there'
    target['tokens'][0:1] = [dict(text='Hel', **{'from': '.125', 'to': '.375'}),
                            dict(text='lo', **{'from': '.375', 'to': '.625'})]
    (tmp_path / 'edit.json').write_text(json.dumps(edits))
    invoke('overlays', 'set', 'edit.json', '--dry-run')
    invoke('overlays', 'set', 'edit.json')
    assert load_spec()['overlays'][-1]['text'] == 'Hel lo there'
    assert load_spec()['overlays'][0]['text'] == 'Hello there'
    # Merge the two authored tokens, preserving their complete timing span.
    target['text'] = 'Hello there'
    target['tokens'][0:2] = [dict(text='Hello', **{'from': '.125', 'to': '.625'})]
    (tmp_path / 'edit.json').write_text(json.dumps(edits))
    invoke('overlays', 'set', 'edit.json', '--dry-run')
    invoke('overlays', 'set', 'edit.json')
    assert load_spec()['overlays'][-1]['tokens'][0]['to'] == '0:00:00.625'
    assert load_spec()['overlays'][0]['text'] == 'Hello there'


@pytest.mark.parametrize('change', ['zero', 'nan', 'missing', 'mismatch', 'precision', 'huge', 'bad-provenance'])
def test_rejected_word_import_is_atomic(loaded_project, test_video, tmp_path, change):
    loaded_project(test_video)
    doc = document(); doc['clock'] = 'result'
    if change == 'zero': doc['cues'][0]['words'][0]['end'] = .125
    if change == 'nan': doc['cues'][0]['words'][0]['end'] = float('nan')
    if change == 'missing': del doc['cues'][0]['words'][0]['text']
    if change == 'mismatch': doc['cues'][0]['text'] = 'Lost word'
    if change == 'huge': doc['cues'][0]['words'][0]['end'] = 10**1000
    if change == 'bad-provenance': doc['timing_provenance'] = []
    if change == 'precision': doc['cues'][0]['words'][0]['start'] = .1251
    (tmp_path / 'words.json').write_text(json.dumps(doc))
    before = snapshot(tmp_path / 'moviestar')
    for flags in [('--dry-run',), ()]:
        result = invoke('captions', 'import', 'words.json', *flags, ok=False)
        assert 'cue' in result['error'].lower()
        assert snapshot(tmp_path / 'moviestar') == before


def test_native_transcript_preserves_words_and_source_offset(caption_project):
    from moviestar.word_captions import parse_word_captions, timing_provenance
    from moviestar.timecodes import format_timecode
    spec, _ = caption_project
    spec['composition'][1]['slots'][0].update(source_from='0:00:01.000', source_to='0:00:03.000')
    transcript = {'source_id': 'camera', 'backend': 'faster-whisper', 'words': [
        {'text': 'Hello', 'start': format_timecode(1.125), 'end': format_timecode(1.625)},
        {'text': 'there', 'start': format_timecode(1.75), 'end': format_timecode(2.75)}]}
    cues, provenance = parse_word_captions(transcript, scene='second', spec=spec)
    assert provenance == 'recognized'
    assert cues[0]['text'] == 'Hello there'
    assert cues[0]['tokens'] == [dict(text='Hello', from_s=.125, to_s=.625), dict(text='there', from_s=.75, to_s=1.75)]
    transcript['words'][0]['end'] = format_timecode(1.125)
    with pytest.raises(ValueError, match=r'cue 0.words\[0\].*end > start'):
        parse_word_captions(transcript, scene='second', spec=spec)
    assert timing_provenance({'captions': {'cues': 2, 'cues_with_word_timing': 0}}) == 'sentence-estimated'
    assert timing_provenance({'captions': {'cues': 2, 'cues_with_word_timing': 1}}) == 'mixed-inline-and-estimated'


def test_import_decoded_highlight_boundaries(caption_project, tmp_path, monkeypatch):
    import av
    import numpy as np
    from moviestar.project import save_project
    from moviestar.spec import save_spec, load_spec
    from moviestar.spatial_model import compile_spatial_frame
    from moviestar.resolved import resolve_project
    from moviestar.spatial_render import render_spatial_frame
    from moviestar.spatial_layout import browser_available
    if not browser_available():
        pytest.skip('Chrome and Node required')
    spec, project = caption_project
    spec['overlays'] = []
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'moviestar').mkdir()
    save_project(project); save_spec(spec)
    (tmp_path / 'words.json').write_text(json.dumps(document()))
    invoke('captions', 'import', 'words.json', '--scene', 'second', '--highlight', 'spoken-word')
    spec = load_spec(); timeline = resolve_project(project, spec)
    frames = []
    for at, expected in [(2.624, 0), (2.625, None), (2.75, 1)]:
        frame = compile_spatial_frame(spec, timeline, at)
        cue = frame['children'][0]['children'][0]['caption']['cues'][0]
        assert cue['active_word'] == expected
        path = tmp_path / f'{at}.png'
        render_spatial_frame(spec, frame, {'width': 640, 'height': 360}, output_path=path)
        with av.open(str(path)) as video:
            frames.append(next(video.decode(video=0)).to_ndarray(format='rgb24'))
    assert np.count_nonzero(frames[0] != frames[1]) > 10
    assert np.count_nonzero(frames[1] != frames[2]) > 10


def test_native_transcript_text_mismatch_never_loses_words(caption_project):
    from moviestar.word_captions import parse_word_captions
    spec, _ = caption_project
    with pytest.raises(ValueError, match='transcript text must match every supplied word'):
        parse_word_captions({'source_id': 'camera', 'backend': 'faster-whisper',
                             'text': 'Hello there', 'words': [
                                 {'text': 'Hello', 'start': .1, 'end': .4}]},
                            scene='second', spec=spec)
