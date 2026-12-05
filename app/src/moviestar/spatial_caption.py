"""Word states for caption elements on the canonical result clock.

DOM captions retain literal whitespace and the element's layout/typography.
Color-only word changes never introduce a second layout or timing system.
"""
import re
import math
from moviestar.captions import caption_text_matches_tokens
from moviestar.timecodes import parse_timecode


def caption_token_errors(record):
    """Canonical word/text validity; zero-length words remain supported gaps.

    Words outside the visible cue and overlapping/out-of-order windows retain
    the renderer's existing clipping and chronological scheduling semantics.
    """
    errors = []
    def error(field, message, index=None):
        errors.append({'field': field, 'message': message,
                       **({'token_index': index} if index is not None else {})})
    tokens = record.get('tokens')
    if not isinstance(tokens, list) or not tokens:
        error('tokens', 'Spoken-word highlighting requires word-timed tokens.')
        return errors
    text = record.get('text', '')
    words = re.findall(r'\S+', text)
    if len(words) != len(tokens):
        error('tokens', f'Text has {len(words)} words but {len(tokens)} tokens; supply one token per word.')
    for index, token in enumerate(tokens):
        if not isinstance(token, dict):
            error(f'tokens[{index}]', 'Expected a word-token object.', index)
            continue
        if not isinstance(token.get('text'), str) or len(token['text'].split()) != 1:
            error(f'tokens[{index}].text', 'Expected exactly one non-empty word, including its punctuation.', index)
        bounds = {}
        for field in ('from', 'to'):
            value = token.get(field)
            try:
                if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                    raise ValueError()
                number = parse_timecode(str(value))
                if not math.isfinite(number) or number < 0:
                    raise ValueError()
                bounds[field] = number
            except (ValueError, TypeError, OverflowError):
                error(f'tokens[{index}].{field}', 'Expected a finite, non-negative word time.', index)
        if len(bounds) == 2 and bounds['to'] < bounds['from']:
            error(f'tokens[{index}].to', 'Word end must not precede its start; zero-duration gaps are allowed.', index)
    if all(isinstance(token, dict) for token in tokens) and not caption_text_matches_tokens(text, tokens):
        error('text', 'Cue text and word-token text differ; correct them together.')
    return errors


def require_caption_tokens(record):
    errors = caption_token_errors(record)
    if errors:
        raise ValueError(f"{errors[0]['field']}: {errors[0]['message']} "
                         'Regenerate captions with word timing or correct the cue text and tokens together.')


def highlight_state(record, at, *, force=False):
    if not force and (record.get('highlight') or {}).get('mode') != 'spoken-word':
        return {}
    text = record['text']; tokens = record.get('tokens')
    words = list(re.finditer(r'\S+', text))
    require_caption_tokens(record)
    start, end = parse_timecode(record['from']), parse_timecode(record['to'])
    timed = sorted(enumerate(tokens), key=lambda item: parse_timecode(item[1]['from']))
    cursor, active, windows = start, None, []
    for index, token in timed:
        left, right = parse_timecode(token['from']), parse_timecode(token['to'])
        if right <= left:
            continue  # Zero-duration words remain visible but never light up.
        left, right = max(start, left, cursor), min(end, right)
        if right > left:
            windows.append({'word_index': index, 'from_s': left, 'to_s': right})
            if left <= at < right:
                active = index
        cursor = max(cursor, right)
    return {'active_word': active, 'highlight_color': (record.get('highlight') or {}).get('color') or '#ffe94a',
        'word_spans': [{'start': word.start(), 'end': word.end()} for word in words],
        'word_windows': windows}
