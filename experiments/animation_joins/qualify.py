"""Issue #392 local qualification. Run with the spatial extra and macOS say.

Generated media stays in --out, never in the repository. Each invocation must
use a fresh directory so first failures and command output cannot be replaced.
"""
import argparse
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import selectors
import subprocess
import sys
import traceback

import av
import numpy as np

from moviestar.local_preview import read_snapshot
from moviestar.native_preview import compile_snapshot, NativePreviewUnsupported
from moviestar.spec import load_spec
from moviestar.spatial_layout import _chrome_path
from moviestar.timecodes import format_timecode


def authored_state(spec):
    """Live caption recipes are intent; their fingerprint/cue overlays are cache.

    See spec.upsert_caption_recipe. Preserve frozen/imported overlays, all recipe
    intent, and the complete revision journal. Timing is independently checked
    through fresh CLI resolution and decoded exports, never by this projection.
    """
    state = deepcopy(spec)
    live = set()
    for recipe in state.get('captions', []):
        if not recipe.get('frozen'):
            live.add(recipe['track'])
            recipe.pop('cache_fingerprint', None)
    state['overlays'] = [overlay for overlay in state.get('overlays', [])
                         if not (overlay.get('kind') == 'caption' and overlay.get('track') in live)]
    return state


class Qualification:
    def __init__(self, out):
        source = Path(__file__).resolve()
        repo = source.parents[2]
        status = subprocess.check_output(
            ['git', 'status', '--porcelain', '--untracked-files=all'], cwd=repo, text=True)
        if status:
            raise RuntimeError('Qualification requires a clean source tree; commit or remove '
                               'tracked edits and untracked files first:\n' + status)
        self.out = out.resolve()
        self.out.mkdir(parents=True, exist_ok=False)
        self.commands = []
        (self.out / 'runner.py').write_bytes(source.read_bytes())
        self.report = {
            'candidate_sha': subprocess.check_output(
                ['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip(),
            'dirty_diff': '',  # Dirty tracked and untracked source is rejected above.
            'human_viewing': 'unverified', 'human_listening': 'unverified',
            'cloud_deployment': 'not exercised; local qualification only',
            'checks': [],
        }

    def run(self, args, cwd=None, binary=False):
        index = len(self.commands)
        command = {'argv': list(map(str, args)), 'cwd': str(cwd or Path.cwd()),
                   'returncode': None, 'outcome': 'running', 'timeout_s': 180}
        self.commands.append(command)
        (self.out / 'commands.json').write_text(json.dumps(self.commands, indent=2))
        try:
            p = subprocess.run(args, cwd=cwd, capture_output=True, timeout=180)
        except subprocess.TimeoutExpired as error:
            command['outcome'] = 'timeout'
            (self.out / f'{index:04d}.stdout').write_bytes(error.stdout or b'')
            (self.out / f'{index:04d}.stderr').write_bytes(error.stderr or b'')
            raise
        else:
            command.update(returncode=p.returncode, outcome='exited')
            (self.out / f'{index:04d}.stdout').write_bytes(p.stdout)
            (self.out / f'{index:04d}.stderr').write_bytes(p.stderr)
        finally:
            (self.out / 'commands.json').write_text(json.dumps(self.commands, indent=2))
        assert p.returncode == 0, (args, p.stdout[-2000:], p.stderr[-2000:])
        return p.stdout if binary else p.stdout.decode()

    def cli(self, root, *args):
        return json.loads(self.run([sys.executable, '-m', 'moviestar.cli', *args], root))

    def document(self, root, name, data, *command):
        (root / name).write_text(json.dumps(data, indent=2))
        return self.cli(root, *command, name)

    def setup(self):
        # Three audible words, each delayed by .3s in a three-second source
        # passage. Transcript timings below are authored cue intervals, not ASR.
        for index, word in enumerate(['Opening', 'Middle', 'Closing']):
            speech = self.out / f'{word}.aiff'
            self.run(['say', '-v', 'Samantha', '-r', '150', '-o', str(speech), word])
            self.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                      f'color=c={ ["red", "blue", "gray"][index]}:s=320x180:r=30:d=3',
                      '-i', str(speech), '-af', 'adelay=300:all=1,apad', '-t', '3',
                      '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                      str(self.out / f'{index}.mp4')])
        (self.out / 'concat.txt').write_text(''.join(f"file '{i}.mp4'\n" for i in range(3)))
        # AAC concat priming otherwise shifts the first video PTS away from
        # zero. Normalize this controlled fixture before authoring source 0.
        self.run(['ffmpeg', '-v', 'error', '-f', 'concat', '-safe', '0', '-i',
                  str(self.out / 'concat.txt'), '-vf', 'setpts=PTS-STARTPTS',
                  '-af', 'asetpts=PTS-STARTPTS', '-t', '9', '-c:v', 'libx264',
                  '-c:a', 'aac', str(self.out / 'dialogue.mp4')])
        self.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                  'sine=frequency=180:sample_rate=48000:duration=9', str(self.out / 'music.wav')])

    def project(self, canvas):
        root = self.out / canvas
        root.mkdir()
        self.cli(root, 'load', str(self.out / 'dialogue.mp4'), '--as', 'dialogue',
                 '--no-transcribe', '--no-frames')
        scenes = {'canvas': canvas, 'scenes': [
            {'id': name, 'name': name, 'layout': 'single', 'audio_from': 'dialogue',
             'slots': [{'slot': 'main', 'source': 'dialogue', 'from': str(i*3), 'to': str(i*3+3)}]}
            for i, name in enumerate(['opening', 'middle', 'closing'])]}
        self.document(root, 'scenes.json', scenes, 'scenes', 'set')
        # Inject a documented synthetic source transcript; everything derived
        # from it (including refresh after edits) uses public caption commands.
        project_path = root / 'moviestar/project.json'
        project = json.loads(project_path.read_text())
        source = project['sources'][0]
        words = [{'text': word, 'start': {'text': '', 'seconds': i*3+.3},
                  'end': {'text': '', 'seconds': i*3+1.6}, 'probability': 1., 'speaker': None}
                 for i, word in enumerate(['Opening', 'Middle', 'Closing'])]
        transcript = {'source_id': source['id'], 'source_path': source['path'],
                      'model': 'synthetic', 'backend': 'synthetic', 'language': 'en',
                      'text': 'Opening Middle Closing', 'duration': source['duration'],
                      'words': words, 'segments': [{k: v for k, v in w.items()
                                                   if k in ('text', 'start', 'end')} for w in words]}
        folder = root / 'moviestar/transcripts'
        folder.mkdir(exist_ok=True)
        (folder / 'dialogue.json').write_text(json.dumps(transcript))
        source['transcript'] = {'model': 'synthetic', 'source': 'synthetic', 'path': 'transcripts/dialogue.json'}
        source.pop('transcription_skipped_reason', None)
        project_path.write_text(json.dumps(project))
        self.cli(root, 'captions', 'generate', '--highlight', 'none')
        model = {'definitions': {}, 'scenes': {}}
        for i, name in enumerate(['opening', 'middle', 'closing']):
            model['scenes'][name] = {'layout': {'background_color': '#000000', 'children': [
                {'id': 'picture', 'type': 'video', 'content': {
                    'asset_id': 'dialogue', 'source': {'start': i*3, 'end': i*3+3}},
                 'layout': {'position': 'absolute', 'left': 0, 'top': 0, 'width': '100%', 'height': 160}},
                {'id': 'marker', 'type': 'shape',
                 'layout': {'position': 'absolute', 'left': 20, 'top': 170, 'width': 20, 'height': 20},
                 'style': {'background_color': '#00ff00'},
                 'motion': {'translate_x': [{'at': 0, 'value': 0}, {'at': 3, 'value': 60}]}},
                {'id': 'label', 'type': 'text', 'content': {'text': name.title()},
                 'layout': {'position': 'absolute', 'left': 10, 'top': 210, 'width': 300, 'height': 40},
                 'style': {'font_size': 24, 'color': '#ffffff'}},
                {'id': 'words', 'type': 'caption', 'content': {'track': 'captions'},
                 'layout': {'position': 'absolute', 'left': 10, 'top': 270, 'width': 300, 'height': 50},
                 'style': {'font_size': 24, 'color': '#ffffff'}}]}}
        self.document(root, 'model.json', model, 'composition', 'model', 'apply')
        self.cli(root, 'audio', 'add', str(self.out / 'music.wav'), '--as', 'music',
                 '--kind', 'music', '--gain-db', '-12', '--duck-under', 'source')
        return root, scenes

    def audio(self, path):
        data = self.run(['ffmpeg', '-v', 'error', '-i', str(path), '-vn', '-ac', '1',
                         '-ar', '48000', '-f', 'f32le', 'pipe:1'], binary=True)
        return np.frombuffer(data, dtype='<f4')

    def native_browser(self, root, stage, duration):
        args = [sys.executable, '-m', 'moviestar.cli', 'preview', '--workspace', str(root),
                '--mode', 'native', '--from', '0', '--to', str(duration), '--port', '0', '--no-open']
        log = root / f'{stage}-native.stderr'
        with log.open('w') as stderr:
            server = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=stderr, text=True)
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(server.stdout, selectors.EVENT_READ)
                    assert selector.select(30), 'Native preview did not start'
                    ready = json.loads(server.stdout.readline())
                (root / f'{stage}-native-command.json').write_text(json.dumps(
                    {'argv': args, 'ready': ready}, indent=2))
                helper = (Path(__file__).resolve().parents[1] / 'live_browser_preview/browser.mjs').as_uri()
                script = '''
import assert from 'node:assert/strict';
const {Browser}=await import(HELPER), b=await Browser.launch(CHROME, OUT);
try {
 await b.send('Page.navigate',{url:URL});
 await b.wait('window.moviestarLive?.is_current',30000);
 await b.evaluate('window.moviestarLive.stage.seek(0)');
 await b.click('#play');
 await b.wait('window.moviestarLive.stage.time>='+END,15000);
 await b.click('#pause');
 const snapshot=await b.evaluate('window.moviestarLive.stage.snapshot()');
 assert.ok(snapshot.time>=END,JSON.stringify(snapshot));
 console.log(JSON.stringify(snapshot));
} finally {await b.close();}
'''
                constants = {'HELPER': helper, 'CHROME': str(_chrome_path()),
                             'OUT': str(root / f'{stage}-browser'), 'URL': ready['url'],
                             'END': duration-.2}
                result = self.run(['node', '--input-type=module', '-e',
                    ''.join('const '+k+'='+json.dumps(v)+';' for k, v in constants.items()) + script])
                (root / f'{stage}-native-browser.json').write_text(result)
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                server.stdout.close()

    def verify(self, root, stage, expected):
        """Expected is explicit (scene, source-start, duration), independent of resolver."""
        duration = sum(row[2] for row in expected)
        samples = sorted(set([0, duration-1/30] + [
            at for start in np.cumsum([0]+[r[2] for r in expected[:-1]])
            for at in (float(start), float(start)+.5, float(start)+1.5)] + [
                float(t)-1/30 for t in np.cumsum([r[2] for r in expected])]))
        expected_frames = {}
        for at in samples:
            start = 0
            for name, source, length in expected:
                if at < start + length - 1e-8:
                    break
                start += length
            local = at-start
            frame = self.cli(root, 'composition', 'model', 'frame',
                             '--at', format_timecode(at)['text'])['frame']
            assert frame['scene_id'] == name, (stage, at, frame)
            nodes = {n['occurrence_path'][-1]: n for n in frame['children']}
            assert abs(nodes['picture']['media']['source_time_s'] - (source + local)) < .0011
            assert nodes['label']['content']['text'] == name.title()
            caption = name.title() if .3 <= local < 1.6 else ''
            assert nodes['words']['caption']['text'] == caption, (stage, at, nodes['words'])
            expected_frames[round(at*30)] = (local, name)
        # Complete mix is intentionally ineligible for native, never approximated.
        try:
            compile_snapshot(read_snapshot(root, 0, duration))
        except NativePreviewUnsupported as error:
            assert 'ducking' in str(error), str(error)
        else:
            raise AssertionError('Ducked native preview unexpectedly accepted')
        # Supported dialogue-only native window: remove bed via public commands
        # and undo it immediately. Keep the full project/mix exactly intact.
        before = load_spec(root)
        self.cli(root, 'audio', 'dump', '--out', 'native-mix.json')
        mix = json.loads((root / 'native-mix.json').read_text())
        mix['audio_mix']['tracks'] = []
        self.document(root, 'native-mix.json', mix, 'audio', 'set')
        packet, _ = compile_snapshot(read_snapshot(root, 0, duration))
        native_samples = [sample for segment in packet.get('segments', [{'packet': packet}])
                          for sample in segment['packet']['samples']]
        assert len(native_samples) == round(duration*30)
        for index, (local, name) in expected_frames.items():
            nodes = native_samples[index]['nodes']
            marker = next(n for n in nodes if n['path'][-1] == 'marker')
            assert abs(float(marker['motion']['translate_x'][:-2]) - local*20) < 1e-7
        self.native_browser(root, stage, duration)
        self.cli(root, 'undo')
        assert load_spec(root) == before
        output = root / f'{stage}.mp4'
        self.cli(root, 'export', '--out', str(output), '--video-encoder', 'x264', '--quiet')
        count = 0
        join = expected[0][2]
        join_frames = {}
        with av.open(str(output)) as movie:
            for index, frame in enumerate(movie.decode(video=0)):
                assert abs(float(frame.time)-index/30) < 1e-6
                count += 1
                if round((join-.2)*30) <= index < round((join+.2)*30):
                    join_frames[index] = frame.to_ndarray(format='rgb24')
                if index in expected_frames:
                    local, name = expected_frames[index]
                    pixels = frame.to_ndarray(format='rgb24')
                    width, height = map(int, root.name.split('x'))
                    assert pixels.shape == (height, width, 3)
                    x = round(30+local*20)
                    assert pixels[180, x, 1] > 230 and pixels[180, x, 0] < 20
                    dominant = {'opening': 0, 'middle': 2}.get(name)
                    if dominant is not None:
                        assert pixels[80, 80, dominant] > 200
                    encoder = av.CodecContext.create('png', 'w')
                    encoder.width, encoder.height = frame.width, frame.height
                    encoder.pix_fmt = 'rgb24'
                    encoder.time_base = Fraction(1, 30)
                    encoder.thread_count = 1
                    png = av.VideoFrame.from_ndarray(pixels, format='rgb24')
                    (root / f'{stage}-{index:03d}.png').write_bytes(
                        b''.join(bytes(p) for p in encoder.encode(png)))
        assert count == round(duration*30), (stage, count, duration)
        review = root / f'{stage}-join.mp4'
        self.cli(root, 'watch', '--from', format_timecode(join-.2)['text'],
                 '--to', format_timecode(join+.2)['text'], '--out', str(review),
                 '--video-encoder', 'x264')
        with av.open(str(review)) as movie:
            reviewed = 0
            for index, frame in enumerate(movie.decode(video=0)):
                actual = frame.to_ndarray(format='rgb24').astype(float)
                reference = join_frames[round((join-.2)*30)+index].astype(float)
                assert np.sqrt(np.mean((actual-reference)**2)) < 5, (stage, index)
                reviewed += 1
            assert reviewed == 12
        audio = self.audio(output)
        assert duration*48000 <= len(audio) <= duration*48000+2048
        start = 0
        audio_metrics = []
        for name, source, length in expected:
            # Independent source-to-result waveform alignment despite AAC and
            # low-level ducked music. A one-frame clock error fails correlation.
            source_index = round((source+.3)*48000)
            result_index = round((start+.3)*48000)
            original = self.source_audio[source_index:source_index+48000]
            actual = audio[result_index:result_index+48000]
            correlation = float(np.corrcoef(original, actual)[0, 1])
            assert correlation > .95, (stage, name, correlation)
            # Fit the source waveform plus the known music sinusoid. This
            # separates voiced low frequencies from the bed without assuming
            # that dialogue is spectrally silent at 180 Hz.
            def music_amplitude(local):
                n = round((start+local)*48000)
                end = n+7200
                source_n = round((source+local)*48000)
                phase = 2*np.pi*180*np.arange(n, end)/48000
                basis = np.column_stack((self.source_audio[source_n:source_n+7200],
                                         np.sin(phase), np.cos(phase)))
                fitted = np.linalg.lstsq(basis, audio[n:end], rcond=None)[0]
                return float(np.linalg.norm(fitted[1:]))
            speaking, silent = music_amplitude(.6), music_amplitude(1.8)
            assert silent > .02 and speaking < silent*.8, (stage, name, speaking, silent)
            audio_metrics.append({'scene': name, 'source_correlation': correlation,
                                  'music_speaking': speaking, 'music_silent': silent})
            start += length
        self.report['checks'].append({'canvas': root.name, 'stage': stage, 'expected': deepcopy(expected),
            'decoded_frames': count, 'sampled_frames': sorted(expected_frames),
            'audio_samples': len(audio), 'audio_metrics': audio_metrics, 'rendered_join_frames': reviewed,
            'native': 'dialogue-only packet checked and browser played; full ducked mix rejected',
            'sha256': hashlib.sha256(output.read_bytes()).hexdigest()})
        self.save()

    def save(self):
        (self.out / 'results.json').write_text(json.dumps(self.report, indent=2))

    def qualify(self, canvases=None):
        self.setup()
        self.source_audio = self.audio(self.out / 'dialogue.mp4')
        for canvas in canvases or ['640x360', '360x640']:
            root, scenes = self.project(canvas)
            expected = [('opening', 0, 3), ('middle', 3, 3), ('closing', 6, 3)]
            self.verify(root, 'original', expected)
            snapshots = []
            for stage in ['shorten', 'remove', 'reorder']:
                snapshots.append((load_spec(root), deepcopy(expected)))
                (root / f'{stage}-before.json').write_text(json.dumps(snapshots[-1][0], indent=2))
                if stage == 'shorten':
                    scenes['scenes'][0]['slots'][0]['to'] = '2'
                    expected[0] = ('opening', 0, 2)
                elif stage == 'remove':
                    scenes['scenes'].pop(1)
                    expected.pop(1)
                else:
                    scenes['scenes'].reverse()
                    expected.reverse()
                self.document(root, f'{stage}.json', scenes, 'scenes', 'set')
                self.verify(root, stage, expected)
            for index, (before, expected) in enumerate(reversed(snapshots)):
                self.cli(root, 'undo')
                restored = load_spec(root)
                (root / f'undo-{index+1}-restored.json').write_text(json.dumps(restored, indent=2))
                assert authored_state(restored) == authored_state(before), \
                    'Exact authored state and history must return after each undo'
                self.verify(root, f'undo-{index+1}', expected)
        self.report['automated_status'] = 'passed'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--canvas', action='append', choices=['640x360', '360x640'],
                        help='Qualify only this canvas; repeat for both (default: both).')
    args = parser.parse_args()
    qualification = Qualification(args.out)
    try:
        qualification.qualify(args.canvas)
    except BaseException:
        qualification.report['first_failure'] = traceback.format_exc()
        raise
    finally:
        qualification.save()
