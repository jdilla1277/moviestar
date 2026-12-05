"""Audit exact cue edges in retained CLI outputs against explicit scene starts."""
import argparse
import hashlib
import json
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--landscape', type=Path, required=True)
parser.add_argument('--portrait', type=Path, required=True)
parser.add_argument('--out', type=Path, required=True)
args = parser.parse_args()
roots = [(args.landscape.resolve(), '640x360'), (args.portrait.resolve(), '360x640')]
original = [['opening', 0, 3], ['middle', 3, 3], ['closing', 6, 3]]
shortened = [['opening', 0, 2], ['middle', 3, 3], ['closing', 6, 3]]
removed = [['opening', 0, 2], ['closing', 6, 3]]
reordered = [['closing', 6, 3], ['opening', 0, 2]]
states = dict(original=original, shorten=shortened, remove=removed, reorder=reordered,
              **{'undo-1': removed, 'undo-2': shortened, 'undo-3': original})
audited = []
for root, wanted_canvas in roots:
    report = json.loads((root/'results.json').read_text())
    checks = {row['stage']: row for row in report['checks'] if row['canvas'] == wanted_canvas}
    assert len(checks) == 7, (root.name, list(checks))
    pending = {}
    for index, command in enumerate(json.loads((root/'commands.json').read_text())):
        argv, cwd = command['argv'], Path(command['cwd'])
        if argv[3:6] == ['composition', 'model', 'frame']:
            frame = json.loads((root/f'{index:04d}.stdout').read_text())['frame']
            pending.setdefault(str(cwd), []).append(frame)
        elif argv[3:4] == ['export'] and cwd.name == wanted_canvas:
            stage = Path(argv[argv.index('--out')+1]).stem
            expected = states[stage]
            assert checks[stage]['expected'] == expected, (root, stage, 'incorrect expected-state metadata')
            assert checks[stage]['decoded_frames'] == sum(row[2] for row in expected)*30
            assert [m['scene'] for m in checks[stage]['audio_metrics']] == [row[0] for row in expected]
            frames = pending.pop(str(cwd))
            assert len(frames) == len(checks[stage]['sampled_frames'])
            cue_edges = []
            for frame in frames:
                start = 0
                for scene, source_start, length in expected:
                    if frame['result_time_s'] < start+length-.00001:
                        break
                    start += length
                assert frame['scene_id'] == scene, (root.name, stage, frame['result_time_s'], frame['scene_id'], scene, expected)
                caption = next(n['caption'] for n in frame['children'] if n['type'] == 'caption')
                visible = start+.3 <= frame['result_time_s'] < start+1.6
                assert caption['visible'] == visible
                if visible:
                    assert caption['text'] == scene.title()
                    assert len(caption['cues']) == 1
                    cue = caption['cues'][0]
                    assert abs(cue['from_s']-(start+.3)) < 1e-9
                    assert abs(cue['to_s']-(start+1.6)) < 1e-9
                    assert len(cue['word_windows']) == 1
                    word = cue['word_windows'][0]
                    assert word['from_s'] == cue['from_s'] and word['to_s'] == cue['to_s']
                    cue_edges.append([scene, cue['from_s'], cue['to_s']])
                else:
                    assert caption['text'] == '' and caption['cues'] == []
            audited.append({'evidence': root.name, 'canvas': wanted_canvas, 'stage': stage,
                            'frame_checks': len(frames), 'visible_cue_edges': cue_edges,
                            'expected': expected,
                            'original_report_expected_matches': checks[stage]['expected'] == expected,
                            'candidate_sha': report['candidate_sha']})
assert len(audited) == 14
assert len({row['candidate_sha'] for row in audited}) == 1
result = {'status': 'passed', 'checks': audited,
          'auditor_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
args.out.write_text(json.dumps(result, indent=2))
print('Exact caption cue/word windows passed for', len(audited), 'states')
