"""Validate all placed highlighted cues analytically, without painting frames.

Placement uses the canonical timeline/overlay resolver; effective highlighting
uses the renderer's format/style cascade and expanded occurrence bindings.
Geometry, fonts, footage and editorial quality are intentionally not certified.
"""
from moviestar.resolved import ResolvedProjectError, resolve_project, resolve_overlays
from moviestar.spatial_caption import caption_token_errors
from moviestar.timecodes import parse_timecode


class CaptionPreflightError(ValueError):
    def __init__(self, diagnostics):
        self.diagnostics = diagnostics
        count = len({item['overlay_id'] for item in diagnostics})
        super().__init__(f'{count} highlighted caption cue(s) failed validation. '
                         'Correct the listed text/tokens together or disable spoken-word highlighting.')


def caption_record_diagnostics(records, start, end):
    """Legacy overlay windows have no occurrence-level highlight override."""
    result = []
    for record in records:
        if (record.get('highlight') or {}).get('mode') != 'spoken-word':
            continue
        left, right = max(start, parse_timecode(record['from'])), min(end, parse_timecode(record['to']))
        if right <= left:
            continue
        for problem in caption_token_errors(record):
            result.append({'code':'invalid_caption_tokens', 'severity':'error',
                'overlay_id':record['id'], 'track':record['track'], 'path':['overlays', record['id']],
                'result_range':{'from_s':left, 'to_s':right}, **problem,
                'hint':'Correct cue text and one-word token text/times together, regenerate word timings, or disable spoken-word highlighting.'})
    return result


def _occurrences(spec, scene_id, canvas):
    from moviestar.spatial_model import expand_spatial_scene
    from moviestar.spatial_layout import _resolve_styles, _FRAME_FIELDS

    frame = expand_spatial_scene(spec, scene_id)
    root = {key: value for key, value in frame.items() if key not in _FRAME_FIELDS}
    style = _resolve_styles({'layout': root}, frame.get('format_rules', []), {},
                            canvas, [scene_id], [], root=True)['style']
    def visit(nodes, inherited):
        for node in nodes:
            resolved = _resolve_styles(node.get('base_rules', node), node.get('format_rules', []),
                node.get('local_overrides', {}), canvas, node['occurrence_path'], [])['style']
            mode = resolved.get('--moviestar-highlight-mode', inherited)
            content = node.get('content') or {}
            if node.get('type') == 'caption' and not content.get('empty'):
                yield content.get('track', 'captions'), mode, node['occurrence_path']
            yield from visit(node.get('children', []), mode)
    return list(visit(frame['children'], style.get('--moviestar-highlight-mode', 'auto')))


def caption_diagnostics(project, spec, start=0.0, end=None, *, authoring=False):
    if not spec.get('overlays'):
        return []
    try:
        timeline = resolve_project(project, spec)
    except ResolvedProjectError:
        if not authoring:
            raise
        timeline = None  # Incomplete composition drafts remain authorable.
    end = timeline.duration_s if end is None and timeline else end
    records = resolve_overlays(timeline, spec.get('overlays', [])).records if timeline else []
    structured = (spec.get('spatial') or {}).get('scenes', {})
    groups = {}
    for span in timeline.spans if timeline else []:
        key = span.scene_index
        if key not in groups:
            groups[key] = [span.scene_id, span.scene_start_s, span.scene_end_s]
    diagnostics, checked, placed = [], set(), set()

    def check(record, path, scene_id, left, right):
        identity = record['id'], tuple(path), left, right
        if identity in checked:
            return
        checked.add(identity)
        for problem in caption_token_errors(record):
            diagnostics.append({'code':'invalid_caption_tokens', 'severity':'error',
                'overlay_id':record['id'], 'track':record['track'], 'path':path,
                'scene_id':scene_id, 'result_range':({'from_s':left, 'to_s':right} if left is not None else None),
                **problem, 'hint':'Correct cue text and one-word token text/times together, regenerate word timings, or disable spoken-word highlighting.'})

    for scene_id, scene_start, scene_end in groups.values():
        left, right = max(start, scene_start), min(end, scene_end)
        if right <= left:
            continue
        occurrences = (_occurrences(spec, scene_id, timeline.canvas) if scene_id in structured
                       else [(None, 'auto', [scene_id or 'result', 'overlays'])])
        for record in records:
            cue_left = max(left, parse_timecode(record['from']))
            cue_right = min(right, parse_timecode(record['to']))
            if cue_right <= cue_left:
                continue
            for track, mode, path in occurrences:
                if track is not None and track != record['track']:
                    continue
                placed.add(record['id'])
                effective = (record.get('highlight') or {}).get('mode', 'none') if mode == 'auto' else mode
                if effective == 'spoken-word':
                    check(record, path if track is not None else [*path, record['id']],
                          scene_id, cue_left, cue_right)
    if authoring:
        # Explicit highlighted records are malformed authoring intent even when
        # currently unplaced/detached. Plain unused tracks remain valid drafts.
        for record in spec.get('overlays', []):
            if record['id'] not in placed and (record.get('highlight') or {}).get('mode') == 'spoken-word':
                timing = record.get('timing') or record
                scene_id = timing.get('scene')
                # Detached scene-local intent has no resolved result range.
                check(record, ['overlays', record['id']], scene_id,
                      None if scene_id else parse_timecode(timing['from']),
                      None if scene_id else parse_timecode(timing['to']))
    return diagnostics


def validate_caption_range(project, spec, start=0.0, end=None, *, authoring=False):
    diagnostics = caption_diagnostics(project, spec, start, end, authoring=authoring)
    if diagnostics:
        raise CaptionPreflightError(diagnostics)
