"""Derived captions remain current through structural edits and individual undo."""
from copy import deepcopy
import json

import pytest
from click.testing import CliRunner

from moviestar.cli import cli, _caption_cache_fingerprint
from moviestar.project import load_project
from moviestar.spec import load_spec, save_spec
from moviestar.timecodes import parse_timecode
from tests.conftest import inject_synthetic_transcript, make_segment, make_word


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def scenes(order):
    args = ['scenes', 'set', '--canvas', '640x360']
    for name, start, end in order:
        args += ['--scene', f'{name}=single', '--slot', f'{name}:main=src_0',
                 '--from', str(start), '--to', str(end)]
    invoke(*args)


def words(spec):
    return [(token['text'], parse_timecode(token['from']), parse_timecode(token['to']))
            for cue in spec['overlays'] if cue['track'] == 'captions'
            for token in cue.get('tokens', [])]


@pytest.fixture
def edited_captions(test_video, loaded_project, tmp_path):
    loaded_project(test_video, frames=False)
    transcript = [make_word(text, start, start + .1)
                  for text, start in [('Alpha', .1), ('Bravo', .6),
                                      ('Charlie', 1.1), ('Delta', 1.6)]]
    inject_synthetic_transcript(tmp_path, transcript,
                                [make_segment('Alpha Bravo Charlie Delta', 0, 2)])
    order = [('first', 0, .5), ('second', .5, 1), ('third', 1, 2)]
    scenes(order)
    invoke('captions', 'generate', '--highlight', 'spoken-word', '--style', 'caption-default')
    invoke('captions', 'generate', '--track', 'frozen')
    invoke('captions', 'materialize', '--track', 'frozen')
    imported = tmp_path / 'translation.srt'
    imported.write_text('1\n00:00:00,000 --> 00:00:01,000\nTranslation\n')
    invoke('captions', 'import', str(imported), '--track', 'translated')
    invoke('overlays', 'add', '--text', 'Speaker', '--scene', 'third',
           '--from', '0', '--to', '.5', '--track', 'labels')
    original = load_spec()
    states = [deepcopy(original)]
    for order in [ [('first', 0, .3), ('second', .5, 1), ('third', 1, 2)],
                   [('first', 0, .3), ('third', 1, 2)],
                   [('third', 1, 2), ('first', 0, .3)] ]:
        scenes(order)
        # Reading reopens the project and refreshes in memory, without saving.
        from moviestar.cli import _load_or_init_spec
        states.append(deepcopy(_load_or_init_spec(load_project())))
    expected_words = [
        [('Alpha', .1, .2), ('Bravo', .6, .7), ('Charlie', 1.1, 1.2), ('Delta', 1.6, 1.7)],
        [('Alpha', .1, .2), ('Bravo', .4, .5), ('Charlie', .9, 1), ('Delta', 1.4, 1.5)],
        [('Alpha', .1, .2), ('Charlie', .4, .5), ('Delta', .9, 1)],
        [('Charlie', .1, .2), ('Delta', .6, .7), ('Alpha', 1.1, 1.2)],
    ]
    for state, expected in zip(states, expected_words):
        assert words(state) == expected
    return tmp_path, original, states


def test_each_undo_persists_current_cues_and_fingerprint(edited_captions):
    root, original, states = edited_captions
    project_bytes = (root / 'moviestar/project.json').read_bytes()
    for expected in reversed(states[:-1]):
        before = (root / 'moviestar/spec.json').read_bytes()
        invoke('undo', '--dry-run')
        assert (root / 'moviestar/spec.json').read_bytes() == before
        invoke('undo')
        restored = load_spec(root)
        # Inspect durable state directly, before any reader can repair it.
        assert words(restored) == words(expected)
        recipe = next(r for r in restored['captions'] if r['track'] == 'captions')
        assert recipe['cache_fingerprint'] == _caption_cache_fingerprint(
            load_project(root), restored, recipe)
        assert restored['composition'] == expected['composition']
        assert [c for c in restored['overlays'] if c['track'] != 'captions'] == [
            c for c in original['overlays'] if c['track'] != 'captions']
        assert restored['captions'] == expected['captions']
        assert len(restored['revisions']) == len(expected['revisions'])
        assert (root / 'moviestar/project.json').read_bytes() == project_bytes
    restored = load_spec(root)
    # Re-derivation may move the derived track after the unchanged overlays.
    # Cue content, styling, timing and authored state must all be restored.
    for state in (restored, original):
        for cue in state['overlays']:
            if cue['track'] == 'captions':
                cue.pop('id')  # Derived IDs may change around other tracks.
        state['overlays'].sort(key=lambda cue: (cue['track'], cue.get('from', ''), cue['text']))
    assert restored == original


def test_authored_caption_break_survives_structural_undo(edited_captions):
    root, _, _ = edited_captions
    for _ in range(3):
        invoke('undo')
    invoke('captions', 'break', '--at-word', 'Delta')
    original = load_spec(root)
    assert next(r for r in original['captions'] if r['track'] == 'captions')['edits']
    scenes([('first', 0, .3), ('third', 1, 2)])
    invoke('undo')
    restored = load_spec(root)
    assert restored['captions'] == original['captions']
    assert words(restored) == words(original)
    assert [c['text'] for c in invoke('captions', 'dump')['cues']] == [
        'Alpha', 'Bravo', 'Charlie', 'Delta']


def test_undo_restores_words_after_a_valid_empty_derivation(edited_captions):
    root, _, states = edited_captions
    scenes([('first', 0, .05)])
    assert invoke('captions', 'dump')['cues'] == []
    invoke('undo')
    assert words(load_spec(root)) == words(states[-1])


def test_style_undo_and_rule_removal_restore_original_visual_state(edited_captions):
    from moviestar.spatial_model import spatial_state_id

    root, _, _ = edited_captions
    for _ in range(3):
        invoke('undo')
    original = load_spec(root)
    rule = invoke('captions', 'rules', 'add', '--replace', 'Alpha=Really')['rule']['id']
    invoke('captions', 'generate', '--highlight', 'spoken-word',
           '--highlight-color', '#65ffb2')
    invoke('undo')
    invoke('captions', 'rules', 'remove', rule)
    assert spatial_state_id(load_spec(root)) == spatial_state_id(original)


def poisoned_undo(edited_captions, structured):
    """Retain the old on-disk failure to qualify reader defenses independently."""
    root, _, states = edited_captions
    invoke('undo')
    spec = load_spec(root)
    spec['captions'] = deepcopy(states[1]['captions'])
    spec['overlays'] = deepcopy(states[1]['overlays'])
    if structured:
        spec['spatial'] = {'scenes': {
            scene['id']: {'layout': {'background_color': '#000000', 'children': [
                {'id': 'subs', 'type': 'caption', 'content': {'track': 'captions'},
                 'layout': {'width': '100%', 'height': 100, 'padding': 16},
                 'style': {'font_size': 24, 'line_height': 1.6, 'color': '#ffffff'}}]}}
            for scene in spec['composition']}}
    path = root / 'moviestar/spec.json'
    save_spec(spec, cwd=root, command='spec')
    assert 'Bravo' in [w[0] for w in words(spec)]
    return root, states[2], path.read_bytes()


@pytest.mark.parametrize('structured', [False, True])
def test_readers_refresh_old_undo_caches_without_writing(edited_captions, structured):
    from moviestar.local_preview import read_snapshot
    from moviestar.native_preview import compile_snapshot
    from moviestar.resolved import resolve_project
    from moviestar.spatial_inspection import spatial_frame_context

    root, expected, before = poisoned_undo(edited_captions, structured)
    dump = invoke('captions', 'dump')
    assert [cue['text'] for cue in dump['cues']] == ['Alpha', 'Charlie Delta']
    assert dump['stale'] is False
    for _ in range(2):
        spec, project = load_spec(root), load_project(root)
        timeline = resolve_project(project, spec)
        if structured:
            fresh, frame, _ = spatial_frame_context(project, spec, timeline, .45, timeline.canvas)
            assert words(fresh) == words(expected)
            assert not any(d['code'] == 'stale_caption_track' for d in frame['diagnostics'])
            assert frame['children'][0]['caption']['text'] == 'Charlie Delta'
        packet, jobs = compile_snapshot(read_snapshot(root, 0, 1.3))
        if structured:
            child = packet['segments'][1]['packet']
            assert child['samples'][4]['nodes'][0]['caption']['text'] == 'Charlie Delta'
        else:
            text = {plan['text'] for job in jobs.values() if job.get('kind') == 'caption_job'
                    for plan in job['plans'] if plan['track'] == 'captions'}
            assert text == {'Alpha', 'Charlie Delta'}
        assert (root / 'moviestar/spec.json').read_bytes() == before


def test_failed_restored_caption_refresh_preserves_spec_and_journal(edited_captions, monkeypatch):
    import moviestar.cli as commands

    root, _, _ = edited_captions
    before = (root / 'moviestar/spec.json').read_bytes()
    derive = commands._derive_caption_records

    def fail_restored(project, spec, *args, **kwargs):
        if spec['composition'][0]['name'] == 'first':
            commands._error_exit_with_hint('captions refresh', 'Transcript unavailable.',
                                            'Restore the transcript and retry.')
        return derive(project, spec, *args, **kwargs)

    monkeypatch.setattr(commands, '_derive_caption_records', fail_restored)
    for args in [('undo', '--dry-run'), ('undo',)]:
        result = CliRunner().invoke(cli, list(args))
        assert result.exit_code == 1
        problem = json.loads(result.stdout)
        assert 'could not refresh' in problem['error']
        assert problem['hint'] == 'Restore the transcript and retry.'
        assert (root / 'moviestar/spec.json').read_bytes() == before


@pytest.mark.parametrize('command', ['watch', 'export'])
def test_encoded_readers_match_fresh_caption_reference(edited_captions, command):
    import av
    import numpy as np
    import subprocess
    import sys
    from moviestar.local_preview import read_snapshot
    from moviestar.spatial_layout import browser_available

    if not browser_available():
        pytest.skip('Chrome and Node required')
    root, expected, before = poisoned_undo(edited_captions, True)
    extra = ['--from', '0', '--to', '1.3'] if command == 'watch' else []
    actual = root / 'actual.mp4'
    reference = root / 'reference.mp4'

    def render(output):
        if command == 'export':
            invoke(command, *extra, '--out', str(output), '--video-encoder', 'x264')
            return
        # The local rendered-preview worker receives a raw snapshot, without
        # the CLI loader's caption refresh. Exercise that boundary directly.
        folder = root / output.stem
        folder.mkdir()
        request = folder / 'request.json'
        request.write_text(json.dumps(read_snapshot(root, 0, 1.3)))
        result = subprocess.run([sys.executable, '-m', 'moviestar.preview_worker', str(request)],
                                capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, result.stdout + result.stderr
        (folder / 'preview.mp4').replace(output)

    render(actual)
    assert (root / 'moviestar/spec.json').read_bytes() == before
    # Independent known-good cues on the same restored scenes, bypassing the
    # stale cache. The encoded result must agree at every frame, not a sample.
    spec = load_spec(root)
    spec['overlays'] = deepcopy(expected['overlays'])
    spec['captions'] = deepcopy(expected['captions'])
    save_spec(spec, cwd=root, record=False)
    render(reference)

    def decode(path):
        with av.open(str(path)) as container:
            return [(float(frame.time), frame.to_ndarray(format='rgb24'))
                    for frame in container.decode(video=0)]

    actual_frames, reference_frames = decode(actual), decode(reference)
    assert len(actual_frames) == len(reference_frames) == 39
    for index, ((at, pixels), (expected_at, expected_pixels)) in enumerate(
            zip(actual_frames, reference_frames)):
        assert at == pytest.approx(index / 30, abs=1e-4)
        assert at == expected_at
        np.testing.assert_array_equal(pixels, expected_pixels)
    # .45 seconds belongs to Charlie; captions must actually paint, not merely
    # agree because both outputs were empty black frames.
    assert np.count_nonzero(actual_frames[14][1].max(axis=2) > 200) > 30


@pytest.mark.parametrize('command', ['watch', 'export'])
def test_failed_reader_refresh_keeps_previous_output(edited_captions, command):
    root, _, before = poisoned_undo(edited_captions, True)
    (root / 'moviestar/transcripts/src_0.json').unlink()
    output = root / 'previous.mp4'
    output.write_bytes(b'previous valid output sentinel')
    extra = ['--from', '0', '--to', '1.3'] if command == 'watch' else []
    result = CliRunner().invoke(cli, [command, *extra, '--out', str(output),
                                    '--video-encoder', 'x264'])
    assert result.exit_code == 1
    assert 'could not refresh' in json.loads(result.stdout)['error']
    assert output.read_bytes() == b'previous valid output sentinel'
    assert (root / 'moviestar/spec.json').read_bytes() == before
