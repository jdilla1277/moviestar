"""Strict word-caption interchange on the project's millisecond clock."""
import math

from moviestar.source_clock import MAX_SOURCE_SECONDS


def timing_provenance(transcript):
    if transcript.get('timing_provenance'):
        return transcript['timing_provenance']
    if transcript.get('captions') and transcript.get('transcribed_ranges'):
        return 'mixed-recognized-and-imported'
    if transcript.get('backend') == 'faster-whisper':
        return 'recognized'
    captions = transcript.get('captions') or {}
    if captions:
        tagged = captions.get('cues_with_word_timing', 0)
        if not tagged:
            return 'sentence-estimated'
        return 'inline-supplied' if tagged == captions.get('cues') else 'mixed-inline-and-estimated'
    return 'unspecified'


def parse_word_captions(document, *, scene=None, spec=None):
    """Return cues and provenance; never drop, guess, or round words."""
    def fail(where, message):
        raise ValueError(f'{where}: {message}')

    def seconds(value, where):
        if native and isinstance(value, dict):
            value = value.get('seconds')
        if (isinstance(value, bool) or not isinstance(value, (float, int))
                or not 0 <= value <= MAX_SOURCE_SECONDS or not math.isfinite(value)):
            fail(where, f'expected finite numeric seconds between 0 and {MAX_SOURCE_SECONDS}')
        if value < 0 or not math.isclose(value * 1000, round(value * 1000), abs_tol=1e-7, rel_tol=0):
            fail(where, 'use non-negative seconds at millisecond precision; supply explicit corrected timings')
        return value

    if not isinstance(document, dict):
        fail('cues', 'expected a JSON object')
    offset = 0
    native = 'source_id' in document and 'words' in document
    if native:
        provenance = timing_provenance(document)
        if not isinstance(provenance, str):
            fail('cues', 'timing_provenance must be a string')
        words = document['words']
        if not isinstance(words, list):
            fail('cues', 'transcript words must be a list')
        if not scene:
            fail('cues', 'source-clock transcripts require --scene; use result-clock JSON otherwise')
        owned = next(s for s in spec['composition'] if s['id'] == scene)
        slots = [s for s in owned['slots'] if s.get('source') == document['source_id']]
        source = next((s for s in spec['sources'] if s['id'] == document['source_id']), {})
        if source.get('operations'):
            fail('cues', 'native transcript import requires untrimmed, uncut source intent; use explicit scene-clock JSON otherwise')
        if len(slots) != 1:
            fail('cues', 'source transcript needs one matching normal-speed scene slot; use explicit scene-clock JSON otherwise')
        from moviestar.timecodes import parse_timecode
        offset = parse_timecode(slots[0]['source_from'])
        from moviestar.motion import PacingResolutionError, resolve_pacing
        try:
            paced_scene = resolve_pacing([owned], spec.get('motion')).scenes[0]
        except PacingResolutionError as exc:
            fail('cues', f'cannot resolve scene pacing: {exc}; use explicit scene-clock JSON otherwise')
        for segment in paced_scene.segments:
            mapped = segment.slot(slots[0]['slot'])
            # The importer only subtracts the source offset. Every segment
            # must retain that identity map, including pacing inherited
            # from peer slots. Match the resolver's six-decimal precision.
            if (mapped.held or not all(math.isclose(a, b, abs_tol=1e-6, rel_tol=0) for a, b in (
                    (mapped.source_from_s - offset, segment.result_local_from_s),
                    (mapped.source_to_s - offset, segment.result_local_to_s)))):
                fail('cues', 'native transcript import requires an identity source-to-scene mapping; pacing changes word times; use explicit scene-clock JSON otherwise')
        if 'text' in document:
            if (not isinstance(document['text'], str)
                    or not all(isinstance(w, dict) and isinstance(w.get('text'), str) for w in words)
                    or document['text'].split() != [w['text'] for w in words]):
                fail('cues', 'transcript text must match every supplied word; correct words and text together')
        cues = []
        for i in range(0, len(words), 8):
            group = words[i:i+8]
            if not all(isinstance(w, dict) and isinstance(w.get('text'), str) for w in group):
                fail(f'cue {i//8}', 'each word must be an object with text')
            cues.append(dict(text=' '.join(w['text'] for w in group),
                             start=group[0].get('start'), end=group[-1].get('end'), words=group))
    else:
        if type(document.get('version')) is not int or document['version'] != 1 or document.get('clock') != ('scene' if scene else 'result'):
            fail('cues', 'expected version: 1 and clock: scene with --scene, result otherwise')
        provenance = document.get('timing_provenance')
        if not isinstance(provenance, str) or provenance not in {'recognized', 'aligned', 'user-supplied', 'sentence-estimated'}:
            fail('cues', 'timing_provenance must be recognized, aligned, user-supplied or sentence-estimated')
        cues = document.get('cues')
    if not isinstance(cues, list) or not cues:
        fail('cues', 'expected a non-empty list')
    result = []
    for i, cue in enumerate(cues):
        where = f'cue {i}'
        if not isinstance(cue, dict) or not isinstance(cue.get('text'), str) or not cue['text'].strip():
            fail(where, 'expected non-empty text')
        start = seconds(cue.get('start'), where + '.start') - offset
        end = seconds(cue.get('end'), where + '.end') - offset
        if start < 0 or end <= start:
            fail(where, 'end must exceed start and scene-local start must be non-negative; transcribe the scene range or supply explicit scene-clock JSON')
        words = cue.get('words')
        if not isinstance(words, list) or not words:
            fail(where, 'expected non-empty words list')
        tokens = []
        previous = start
        for j, word in enumerate(words):
            loc = f'{where}.words[{j}]'
            if not isinstance(word, dict) or not isinstance(word.get('text'), str) or len(word['text'].split()) != 1:
                fail(loc, 'expected one non-empty word in text')
            a = seconds(word.get('start'), loc + '.start') - offset
            b = seconds(word.get('end'), loc + '.end') - offset
            if a < previous or b <= a or b > end:
                fail(loc, 'require ordered, non-overlapping words within cue, end > start; supply explicit split/merge timings, never remove text')
            tokens.append(dict(text=word['text'], from_s=a, to_s=b))
            previous = b
        if cue['text'].split() != [t['text'] for t in tokens]:
            fail(where, 'text must match all words exactly in order (whitespace excepted)')
        result.append(dict(text=cue['text'], from_s=start, to_s=end, tokens=tokens))
    return result, provenance
