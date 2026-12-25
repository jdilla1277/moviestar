"""Read a trusted portable saved spec or project an audio patch, without IO.

The service owns revision authority, dependency authorization and persistence.
All timeline/audio meaning comes from the existing public engine.
"""
from __future__ import annotations
import copy
import math
import re
from pathlib import Path
from uuid import UUID

from moviestar.edit_validation import EditValidationError, _sources, _integer, _resolved
from moviestar.spec import validate_spec, set_audio_mix, append_revision, append_trim, pop_revision, REVISION_FIELDS, SpecValidationError
from moviestar.resolved import resolve_project, ResolvedProjectError
from moviestar.audio_surface import (
    AUDIO_DUCKING_PRESETS,
    AUDIO_KINDS,
    AUDIO_MASTERING_DEFAULT_MODE,
    AUDIO_MASTERING_DEFAULT_TRUE_PEAK_DBTP,
    AUDIO_MASTERING_MODES,
    AUDIO_MASTERING_TARGET_MAX_LUFS,
    AUDIO_MASTERING_TARGET_MIN_LUFS,
    AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP,
    AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP,
    AudioSurfaceValidationError,
    resolve_audio_mix,
)
from moviestar.timecodes import parse_timecode

_MAX_AUDIO_TRACKS = 32
_TRACK_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
_TRACK_ADD_KEYS = {'id', 'kind', 'asset_id', 'reference_id', 'at_ms', 'source_from_ms',
                   'source_to_ms', 'gain_db', 'muted', 'fade_in_ms', 'fade_out_ms'}
_TRACK_ADD_OPTIONAL_KEYS = {'loop', 'ducking'}
_TRACK_UPDATE_KEYS = {'kind', 'at_ms', 'source_from_ms', 'source_to_ms', 'gain_db',
                      'muted', 'fade_in_ms', 'fade_out_ms', 'loop', 'ducking'}
_UNSUPPORTED_TRACK_KEYS = {'scene'}
_SPATIAL_CUSTOMIZATION_OPS = frozenset({'property_set', 'child_add', 'child_remove', 'child_move'})


def format_ms_timecode(ms: int) -> str:
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f'{hours}:{minutes:02d}:{seconds:02d}.{millis:03d}'


def _uuid(value, field):
    try:
        if not isinstance(value, str):
            raise ValueError()
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise EditValidationError('invalid_edit', 'Supply a valid UUID.', field) from None


def _valid_track_id(value, field):
    if not isinstance(value, str) or value == 'source' or not _TRACK_ID.fullmatch(value):
        raise EditValidationError('invalid_edit', 'Use a non-reserved track id of 1-64 ASCII characters.', field)
    return value


def _parse_ducking(value, field, *, track_id=None):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {'under', 'preset'}:
        raise EditValidationError('invalid_edit', 'Supply ducking as null or {under, preset}.', field)
    under = value['under']
    if not isinstance(under, list) or not 1 <= len(under) <= _MAX_AUDIO_TRACKS + 1:
        raise EditValidationError('invalid_edit', 'Supply ducking.under as a non-empty array of sidechain ids.', f'{field}.under')
    seen = set()
    for target in under:
        if not isinstance(target, str) or (target != 'source' and not _TRACK_ID.fullmatch(target)):
            raise EditValidationError('invalid_edit', 'Every ducking.under entry must be "source" or a valid track id.', f'{field}.under')
        if target in seen:
            raise EditValidationError('invalid_edit', 'ducking.under sidechain ids must be unique.', f'{field}.under')
        if track_id is not None and target == track_id:
            raise EditValidationError('invalid_edit', 'A track cannot duck under itself.', f'{field}.under')
        seen.add(target)
    preset = value['preset']
    if not isinstance(preset, str) or preset not in AUDIO_DUCKING_PRESETS:
        raise EditValidationError('invalid_edit', f"Use ducking.preset from: {', '.join(sorted(AUDIO_DUCKING_PRESETS))}.", f'{field}.preset')
    return {'under': list(under), 'preset': preset}


def _validate_ducking_graph(tracks, field):
    valid = {'source', *(t['id'] for t in tracks)}
    graph = {}
    for track in tracks:
        tid = track['id']
        ducking = track.get('ducking')
        if not ducking:
            graph[tid] = []
            continue
        for target in ducking['under']:
            if target == tid:
                raise EditValidationError('invalid_edit', 'A track cannot duck under itself.', field)
            if target not in valid:
                raise EditValidationError('invalid_edit', f"Unknown ducking sidechain {target!r}.", field)
        graph[tid] = [target for target in ducking['under'] if target != 'source']
    done = set()
    def visit(node, active):
        if node in active:
            cycle = active[active.index(node):] + [node]
            raise EditValidationError('invalid_edit', f"Ducking cycle detected: {' -> '.join(cycle)}.", field)
        if node in done:
            return
        active.append(node)
        for child in graph.get(node, []):
            visit(child, active)
        active.pop()
        done.add(node)
    for node in graph:
        visit(node, [])


def parse_audio_source(value):
    allowed = {'type', 'gain_db', 'muted', 'fade_in_ms', 'fade_out_ms'}
    if (not isinstance(value, dict) or value.get('type') != 'audio_source'
            or not {'type'} < set(value) <= allowed):
        raise EditValidationError('invalid_edit', 'Supply audio_source with gain_db, muted, fade_in_ms and/or fade_out_ms only.')
    patch = {}
    if 'gain_db' in value:
        g = value['gain_db']
        if type(g) not in (int, float) or not math.isfinite(g) or not -60 <= g <= 24:
            raise EditValidationError('invalid_edit', 'Use finite gain from -60 through 24 dB.', 'operation.gain_db')
        patch['gain_db'] = 0.0 if type(g) is float and g == 0 else g
    if 'muted' in value:
        if type(value['muted']) is not bool:
            raise EditValidationError('invalid_edit', 'Use a boolean mute control.', 'operation.muted')
        patch['muted'] = value['muted']
    fade_ms = {}
    for ms_key, spec_key in (('fade_in_ms', 'fade_in'), ('fade_out_ms', 'fade_out')):
        if ms_key in value:
            ms = _integer(value[ms_key], 0, 86400000, f'operation.{ms_key}')
            fade_ms[ms_key] = ms
            patch[spec_key] = ms / 1000
    return patch, fade_ms


def parse_audio_track_add(value):
    if not isinstance(value, dict) or set(value) != {'type', 'track'} or value.get('type') != 'audio_track_add':
        raise EditValidationError('invalid_edit', 'Supply audio_track_add with a track object only.')
    track = value['track']
    if not isinstance(track, dict):
        raise EditValidationError('invalid_edit', 'Supply a track object.', 'operation.track')
    if set(track) & _UNSUPPORTED_TRACK_KEYS:
        raise EditValidationError('unsupported_feature', 'Scene-attached audio tracks require Cloud scene compositions, which are not supported in this slice.', 'operation.track')
    keys = set(track)
    if not (_TRACK_ADD_KEYS <= keys <= (_TRACK_ADD_KEYS | _TRACK_ADD_OPTIONAL_KEYS)):
        raise EditValidationError('invalid_edit', 'Supply exact audio_track_add track fields (plus optional loop/ducking) only.', 'operation.track')
    track_id = _valid_track_id(track['id'], 'operation.track.id')
    if track['kind'] not in AUDIO_KINDS:
        raise EditValidationError('invalid_edit', 'Use kind music, voiceover or other.', 'operation.track.kind')
    asset_id = _uuid(track['asset_id'], 'operation.track.asset_id')
    reference_id = _uuid(track['reference_id'], 'operation.track.reference_id')
    at_ms = _integer(track['at_ms'], 0, 86400000, 'operation.track.at_ms')
    source_from_ms = _integer(track['source_from_ms'], 0, 86400000, 'operation.track.source_from_ms')
    source_to_ms = (None if track['source_to_ms'] is None
                    else _integer(track['source_to_ms'], 1, 86400000, 'operation.track.source_to_ms'))
    if source_to_ms is not None and source_to_ms <= source_from_ms:
        raise EditValidationError('invalid_edit', 'source_to_ms must be greater than source_from_ms.', 'operation.track.source_to_ms')
    gain_db = track['gain_db']
    if type(gain_db) not in (int, float) or not math.isfinite(gain_db) or not -60 <= gain_db <= 24:
        raise EditValidationError('invalid_edit', 'Use finite gain from -60 through 24 dB.', 'operation.track.gain_db')
    gain_db = 0.0 if type(gain_db) is float and gain_db == 0 else gain_db
    if type(track['muted']) is not bool:
        raise EditValidationError('invalid_edit', 'Use a boolean mute control.', 'operation.track.muted')
    fade_in_ms = _integer(track['fade_in_ms'], 0, 86400000, 'operation.track.fade_in_ms')
    fade_out_ms = _integer(track['fade_out_ms'], 0, 86400000, 'operation.track.fade_out_ms')
    loop = False
    if 'loop' in track:
        if type(track['loop']) is not bool:
            raise EditValidationError('invalid_edit', 'Use a boolean loop control.', 'operation.track.loop')
        loop = track['loop']
    ducking = _parse_ducking(track.get('ducking'), 'operation.track.ducking', track_id=track_id) if 'ducking' in track else None
    return {
        'asset_id': asset_id,
        'reference_id': reference_id,
        'at_ms': at_ms,
        'source_from_ms': source_from_ms,
        'source_to_ms': source_to_ms,
        'fade_in_ms': fade_in_ms,
        'fade_out_ms': fade_out_ms,
        'loop': loop,
        'spec_track': {
            'id': track_id,
            'kind': track['kind'],
            'path': f'asset:{asset_id}',
            'at': format_ms_timecode(at_ms),
            'source_from': format_ms_timecode(source_from_ms),
            'source_to': None if source_to_ms is None else format_ms_timecode(source_to_ms),
            'gain_db': gain_db,
            'muted': track['muted'],
            'loop': loop,
            'fade_in': fade_in_ms / 1000,
            'fade_out': fade_out_ms / 1000,
            'ducking': ducking,
        },
    }


def parse_audio_track_update(value):
    if not isinstance(value, dict) or set(value) != {'type', 'track_id', 'patch'} or value.get('type') != 'audio_track_update':
        raise EditValidationError('invalid_edit', 'Supply audio_track_update with track_id and patch only.')
    track_id = _valid_track_id(value['track_id'], 'operation.track_id')
    raw_patch = value['patch']
    if not isinstance(raw_patch, dict):
        raise EditValidationError('invalid_edit', 'Supply a patch object.', 'operation.patch')
    if set(raw_patch) & _UNSUPPORTED_TRACK_KEYS:
        raise EditValidationError('unsupported_feature', 'Scene-attached audio tracks require Cloud scene compositions, which are not supported in this slice.', 'operation.patch')
    if not raw_patch or not set(raw_patch) <= _TRACK_UPDATE_KEYS:
        raise EditValidationError('invalid_edit', 'Supply at least one supported audio_track_update patch field only.', 'operation.patch')
    patch = {}
    if 'kind' in raw_patch:
        if raw_patch['kind'] not in AUDIO_KINDS:
            raise EditValidationError('invalid_edit', 'Use kind music, voiceover or other.', 'operation.patch.kind')
        patch['kind'] = raw_patch['kind']
    if 'at_ms' in raw_patch:
        patch['at_ms'] = _integer(raw_patch['at_ms'], 0, 86400000, 'operation.patch.at_ms')
    if 'source_from_ms' in raw_patch:
        patch['source_from_ms'] = _integer(raw_patch['source_from_ms'], 0, 86400000, 'operation.patch.source_from_ms')
    if 'source_to_ms' in raw_patch:
        patch['source_to_ms'] = (None if raw_patch['source_to_ms'] is None
                                 else _integer(raw_patch['source_to_ms'], 1, 86400000, 'operation.patch.source_to_ms'))
    if 'gain_db' in raw_patch:
        g = raw_patch['gain_db']
        if type(g) not in (int, float) or not math.isfinite(g) or not -60 <= g <= 24:
            raise EditValidationError('invalid_edit', 'Use finite gain from -60 through 24 dB.', 'operation.patch.gain_db')
        patch['gain_db'] = 0.0 if type(g) is float and g == 0 else g
    if 'muted' in raw_patch:
        if type(raw_patch['muted']) is not bool:
            raise EditValidationError('invalid_edit', 'Use a boolean mute control.', 'operation.patch.muted')
        patch['muted'] = raw_patch['muted']
    if 'fade_in_ms' in raw_patch:
        patch['fade_in_ms'] = _integer(raw_patch['fade_in_ms'], 0, 86400000, 'operation.patch.fade_in_ms')
    if 'fade_out_ms' in raw_patch:
        patch['fade_out_ms'] = _integer(raw_patch['fade_out_ms'], 0, 86400000, 'operation.patch.fade_out_ms')
    if 'loop' in raw_patch:
        if type(raw_patch['loop']) is not bool:
            raise EditValidationError('invalid_edit', 'Use a boolean loop control.', 'operation.patch.loop')
        patch['loop'] = raw_patch['loop']
    if 'ducking' in raw_patch:
        patch['ducking'] = _parse_ducking(raw_patch['ducking'], 'operation.patch.ducking', track_id=track_id)
    return {'track_id': track_id, 'patch': patch}


def parse_audio_track_remove(value):
    if not isinstance(value, dict) or set(value) != {'type', 'track_id'} or value.get('type') != 'audio_track_remove':
        raise EditValidationError('invalid_edit', 'Supply audio_track_remove with track_id only.')
    return {'track_id': _valid_track_id(value['track_id'], 'operation.track_id')}


def parse_audio_mastering(value):
    allowed = {'type', 'target_lufs', 'true_peak_dbtp', 'mode', 'clear'}
    if (not isinstance(value, dict) or value.get('type') != 'audio_mastering'
            or not {'type'} < set(value) <= allowed):
        raise EditValidationError(
            'invalid_edit',
            'Supply audio_mastering with target_lufs/true_peak_dbtp/mode, or clear: true only.',
        )
    if 'clear' in value:
        if value['clear'] is not True or set(value) != {'type', 'clear'}:
            raise EditValidationError(
                'invalid_edit',
                'Use clear: true alone to remove saved audio_mix.mastering.',
                'operation.clear',
            )
        return {'clear': True}
    patch = {}
    if 'target_lufs' in value:
        t = value['target_lufs']
        if (type(t) not in (int, float) or not math.isfinite(t)
                or not AUDIO_MASTERING_TARGET_MIN_LUFS <= t <= AUDIO_MASTERING_TARGET_MAX_LUFS):
            raise EditValidationError(
                'invalid_edit',
                f'Use finite target_lufs from {AUDIO_MASTERING_TARGET_MIN_LUFS:g} through {AUDIO_MASTERING_TARGET_MAX_LUFS:g} LUFS.',
                'operation.target_lufs',
            )
        patch['target_lufs'] = 0.0 if type(t) is float and t == 0 else t
    if 'true_peak_dbtp' in value:
        tp = value['true_peak_dbtp']
        if (type(tp) not in (int, float) or not math.isfinite(tp)
                or not AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP <= tp <= AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP):
            raise EditValidationError(
                'invalid_edit',
                f'Use finite true_peak_dbtp from {AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP:g} through {AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP:g} dBTP.',
                'operation.true_peak_dbtp',
            )
        patch['true_peak_dbtp'] = 0.0 if type(tp) is float and tp == 0 else tp
    if 'mode' in value:
        m = value['mode']
        if not isinstance(m, str) or m not in AUDIO_MASTERING_MODES:
            raise EditValidationError(
                'invalid_edit',
                f"Use mode from: {', '.join(AUDIO_MASTERING_MODES)}.",
                'operation.mode',
            )
        patch['mode'] = m
    return patch


def _validate_track_ms_bounds(at_ms, source_from_ms, source_to_ms, fade_in_ms, fade_out_ms,
                              audio_duration_ms, result_duration_ms, *, loop=False, prefix='operation.track'):
    if at_ms >= result_duration_ms:
        raise EditValidationError('invalid_edit', f'at_ms must be before result duration {result_duration_ms} ms.', f'{prefix}.at_ms')
    effective_to_ms = audio_duration_ms if source_to_ms is None else source_to_ms
    if source_to_ms is not None and source_to_ms <= source_from_ms:
        raise EditValidationError('invalid_edit', 'source_to_ms must be greater than source_from_ms.', f'{prefix}.source_to_ms')
    if source_from_ms >= effective_to_ms:
        raise EditValidationError('invalid_edit', 'source_from_ms must be before effective source end.', f'{prefix}.source_from_ms')
    if effective_to_ms > audio_duration_ms:
        raise EditValidationError('invalid_edit', f'source_to_ms cannot exceed audio duration {audio_duration_ms} ms.', f'{prefix}.source_to_ms')
    placed_ms = (result_duration_ms - at_ms) if loop else min(effective_to_ms - source_from_ms, result_duration_ms - at_ms)
    if fade_in_ms > placed_ms:
        raise EditValidationError('invalid_edit', f'fade_in_ms cannot exceed placed duration {placed_ms} ms.', f'{prefix}.fade_in_ms')
    if fade_out_ms > placed_ms:
        raise EditValidationError('invalid_edit', f'fade_out_ms cannot exceed placed duration {placed_ms} ms.', f'{prefix}.fade_out_ms')


def _asset(value):
    try:
        if not isinstance(value, str) or not value.startswith('asset:'):
            raise ValueError()
        return str(UUID(value[6:]))
    except (ValueError, TypeError, AttributeError):
        raise EditValidationError('invalid_edit', 'Saved paths must be symbolic asset UUIDs.', 'spec') from None


def prepare_saved_edit(sources, spec, operation=None, *, audio_assets=None):
    """Return exact saved intent and resolved audio, or an in-memory candidate.

    Audio file durations come only from authorized pinned metadata; the probe
    callback never opens media. The input spec and command journal are untouched.
    """
    sources = _sources(copy.deepcopy(sources))
    spec = copy.deepcopy(spec)
    audio_assets = copy.deepcopy(audio_assets or [])
    if not isinstance(audio_assets, list) or len(audio_assets) > 32:
        raise EditValidationError('invalid_edit', 'Use at most 32 audio dependencies.', 'dependencies')
    assets = {}
    for item in audio_assets:
        try:
            asset = str(UUID(item['asset_id']))
            duration = item['media']['duration_ms']
            if type(duration) is not int or not 1 <= duration <= 86400000 or asset in assets:
                raise ValueError()
            media = item['media']
            for key, bound in [('sample_rate',10000000),('channels',1024)]:
                if media.get(key) is not None and (type(media[key]) is not int or not 1 <= media[key] <= bound):
                    raise ValueError()
            if media.get('audio_codec') is not None and (not isinstance(media['audio_codec'],str) or len(media['audio_codec'])>64):
                raise ValueError()
            assets[asset] = dict(duration_ms=duration, duration_seconds=duration / 1000,
                                 codec=media.get('audio_codec'),
                                 sample_rate=media.get('sample_rate'),channels=media.get('channels'))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise EditValidationError('invalid_edit', 'Use unique audio assets with measured duration.', 'dependencies') from None
    source_by_id = {s['id']: s for s in sources}
    allowed_assets = set(assets) | {_asset(s['path']) for s in sources}
    def portable(value):
        if isinstance(value, dict):
            is_customization = value.get('op') in _SPATIAL_CUSTOMIZATION_OPS
            for key, child in value.items():
                if key == 'path':
                    if (is_customization and isinstance(child, list)
                            and all(isinstance(part, str) and bool(part) for part in child)):
                        continue
                    if _asset(child) not in allowed_assets:
                        raise EditValidationError('invalid_edit', 'A dependency is not pinned.', 'spec')
                else:
                    portable(child)
        elif isinstance(value, list):
            for child in value: portable(child)
    portable(spec)  # Includes restorable journal state; no client/local paths.
    try:
        validate_spec(spec)
        active_ids = {s['id'] for s in spec['sources']}
        if not active_ids <= set(source_by_id):
            raise EditValidationError('invalid_edit', 'Saved sources must match authorized metadata.', 'spec.sources')
        for source in spec['sources']:
            if source['path'] != source_by_id[source['id']]['path']:
                raise EditValidationError('invalid_edit', 'Saved source/asset mapping changed.', 'spec.sources')
        project = {'sources': [dict(s, duration={'seconds':s['duration_ms'] / 1000}) for s in sources if s['id'] in active_ids]}
        from moviestar.logical_clips import clip_summary, supports_clip_projection
        def summarize(value):
            # normalize_audio_document resolves paths before invoking its probe;
            # only the opaque symbolic filename is accepted by this callback.
            def probe(path):
                asset = _asset(Path(path).name)
                if asset not in assets:
                    raise ValueError('Audio dependency metadata is unavailable.')
                return copy.deepcopy(assets[asset])
            active = {s['id'] for s in value['sources']}
            state_project = {'sources': [dict(s, duration={'seconds':s['duration_ms']/1000}) for s in sources if s['id'] in active]}
            unassembled=value.get('composition') is None and len(active)>1
            state_timeline=None if unassembled else resolve_project(state_project,value)
            if unassembled:
                controls=value['audio_mix']['source_audio']
                if value['audio_mix']['tracks'] or controls['fade_in'] or controls['fade_out']:
                    raise ValueError('Assemble a composition before validating timed audio settings.')
                mix=copy.deepcopy(value['audio_mix'])
            else:
                mix = resolve_audio_mix(value['audio_mix'],result_duration=state_timeline.duration_s,
                                        base_dir=Path('/'),probe_audio=probe,timeline=state_timeline)
            for track in mix['tracks']:
                track['path'] = 'asset:' + _asset(Path(track['path']).name)
            spans=state_timeline.spans if state_timeline else []
            active_sources={slot.source_id for span in spans for slot in span.slots}
            active_sources.update(span.audio.source_id for span in spans if span.audio.source_id)
            clips=clip_summary(value) if supports_clip_projection(value) else []
            from moviestar.continuous_dialogue import dialogue_summary,available_source_edit_states
            return dict(dialogue=dialogue_summary(value),available_source_edit_states=available_source_edit_states(value),audio_mix=mix, track_count=len(mix['tracks']),
                        composition=value.get('composition'),canvas=value.get('composition_canvas'),clips=clips,
                        active_source_ids=sorted(active_sources),
                        routing=[dict(scene_id=span.scene_id, result_range_ms=[round(span.start_s*1000),round(span.end_s*1000)],
                                      source_id=span.audio.source_id, routing=span.audio.routing,
                                      source_slices_ms=[[round(a*1000),round(b*1000)] for a,b in span.audio.slices]) for span in spans],
                        sources=_resolved(value,[s for s in sources if s['id'] in active])['sources'],
                        result_duration_ms=None if state_timeline is None else round(state_timeline.duration_s*1000), undo_remaining=len(value['revisions']),
                        source_audio_availability={s['id']:('unreported' if 'audio_codec' not in s else 'stream_reported' if s['audio_codec'] else 'no_stream_in_metadata') for s in sources if s['id'] in active_ids},
                        loudness=None, loudness_status='not_measured')
        prior = spec
        while prior.get('revisions'):
            prior, _ = pop_revision(prior)
            summarize(prior)
        result = dict(origin='saved_revision', spec=spec, resolved=summarize(spec))
        if operation is None:
            return result
        if not isinstance(operation, dict):
            raise EditValidationError('invalid_edit', 'Supply an operation object.')
        kind = operation.get('type')
        result_duration_ms = result['resolved']['result_duration_ms']
        if result_duration_ms is None and kind in ('audio_source', 'audio_mastering', 'audio_track_add', 'audio_track_update', 'audio_track_remove'):
            raise EditValidationError('invalid_edit', 'Assemble clips before editing audio.', 'operation.type')
        if kind == 'trim':
            if set(operation) != {'type','source_id','time_space','from_ms','to_ms'} or operation['time_space'] != 'source_result':
                raise EditValidationError('invalid_edit', 'Trim requires source_id, source_result time_space and integer from_ms/to_ms.')
            source = source_by_id.get(operation['source_id']) if isinstance(operation['source_id'],str) else None
            if source is None or source['id'] not in active_ids:
                raise EditValidationError('invalid_edit', 'Select a source in the current edit.', 'operation.source_id')
            start = _integer(operation['from_ms'],0,86400000,'operation.from_ms')
            end = _integer(operation['to_ms'],1,86400000,'operation.to_ms')
            candidate = append_trim(spec,source['id'],start/1000,end/1000,source['duration_ms']/1000)
            candidate = append_revision(spec,candidate,'trim')
            trimmed_ms = _resolved(candidate, [s for s in sources if s['id'] in active_ids])['result_duration_ms']
            if trimmed_ms is not None:
                sa = candidate['audio_mix']['source_audio']
                if round(sa['fade_in'] * 1000) > trimmed_ms:
                    raise EditValidationError('invalid_edit', f'source_audio fade_in exceeds trimmed duration {trimmed_ms} ms.', 'operation.to_ms')
                if round(sa['fade_out'] * 1000) > trimmed_ms:
                    raise EditValidationError('invalid_edit', f'source_audio fade_out exceeds trimmed duration {trimmed_ms} ms.', 'operation.to_ms')
                for existing_track in candidate['audio_mix']['tracks']:
                    if 'scene' not in existing_track:
                        aid = _asset(existing_track['path'])
                        if aid in assets:
                            try:
                                _validate_track_ms_bounds(
                                    round(parse_timecode(existing_track['at']) * 1000),
                                    round(parse_timecode(existing_track['source_from']) * 1000),
                                    None if existing_track['source_to'] is None else round(parse_timecode(existing_track['source_to']) * 1000),
                                    round(existing_track['fade_in'] * 1000),
                                    round(existing_track['fade_out'] * 1000),
                                    assets[aid]['duration_ms'],
                                    trimmed_ms,
                                    loop=bool(existing_track.get('loop', False)),
                                )
                            except EditValidationError as exc:
                                raise EditValidationError(exc.code, str(exc), 'operation.to_ms') from None
        elif kind == 'join' or kind == 'adopt_clip_ids':
            from moviestar.logical_clips import prepare_clips
            candidate=prepare_clips(spec,project,operation)
            candidate=append_revision(spec,candidate,'concat')
        elif kind == 'undo':
            if set(operation) != {'type'}:
                raise EditValidationError('invalid_edit', 'Undo accepts type only.')
            if not spec['revisions']:
                raise EditValidationError('nothing_to_undo','There is no accepted command to undo.')
            candidate, _ = pop_revision(spec)
        elif kind == 'audio_source':
            patch, fade_ms = parse_audio_source(operation)
            for ms_key, ms in fade_ms.items():
                if ms > result_duration_ms:
                    raise EditValidationError('invalid_edit', f'{ms_key} cannot exceed result duration {result_duration_ms} ms.', f'operation.{ms_key}')
            mix = copy.deepcopy(spec['audio_mix'])
            mix['source_audio'].update(patch)
            candidate = set_audio_mix(spec, mix)
            candidate = append_revision(spec,candidate,'audio source')
        elif kind == 'audio_track_add':
            parsed = parse_audio_track_add(operation)
            existing = spec['audio_mix']['tracks']
            if any(t.get('id') == parsed['spec_track']['id'] for t in existing):
                raise EditValidationError('invalid_edit', f"Track id {parsed['spec_track']['id']!r} already exists.", 'operation.track.id')
            if len(existing) >= _MAX_AUDIO_TRACKS:
                raise EditValidationError('invalid_edit', f'Use at most {_MAX_AUDIO_TRACKS} audio tracks.', 'operation.track')
            if parsed['asset_id'] not in assets:
                raise EditValidationError('invalid_edit', 'Audio dependency metadata is unavailable.', 'operation.track.asset_id')
            _validate_track_ms_bounds(
                parsed['at_ms'], parsed['source_from_ms'], parsed['source_to_ms'],
                parsed['fade_in_ms'], parsed['fade_out_ms'],
                assets[parsed['asset_id']]['duration_ms'],
                result_duration_ms,
                loop=parsed['loop'],
            )
            mix = copy.deepcopy(spec['audio_mix'])
            mix['tracks'].append(parsed['spec_track'])
            _validate_ducking_graph(mix['tracks'], 'operation.track.ducking.under')
            candidate = set_audio_mix(spec, mix)
            candidate = append_revision(spec, candidate, 'audio add')
        elif kind == 'audio_track_update':
            parsed = parse_audio_track_update(operation)
            track_id, patch = parsed['track_id'], parsed['patch']
            mix = copy.deepcopy(spec['audio_mix'])
            idx = next((i for i, t in enumerate(mix['tracks']) if t.get('id') == track_id), None)
            if idx is None:
                raise EditValidationError('invalid_edit', f'Unknown track id {track_id!r}.', 'operation.track_id')
            cur = mix['tracks'][idx]
            if 'scene' in cur:
                raise EditValidationError('unsupported_feature', 'Scene-attached audio tracks cannot be updated in this slice.', 'operation.track_id')
            aid = _asset(cur['path'])
            if aid not in assets:
                raise EditValidationError('invalid_edit', 'Audio dependency metadata is unavailable.', 'operation.track_id')
            at_ms = patch['at_ms'] if 'at_ms' in patch else round(parse_timecode(cur['at']) * 1000)
            source_from_ms = patch['source_from_ms'] if 'source_from_ms' in patch else round(parse_timecode(cur['source_from']) * 1000)
            source_to_ms = (patch['source_to_ms'] if 'source_to_ms' in patch
                            else (None if cur['source_to'] is None else round(parse_timecode(cur['source_to']) * 1000)))
            fade_in_ms = patch['fade_in_ms'] if 'fade_in_ms' in patch else round(cur['fade_in'] * 1000)
            fade_out_ms = patch['fade_out_ms'] if 'fade_out_ms' in patch else round(cur['fade_out'] * 1000)
            loop = patch['loop'] if 'loop' in patch else bool(cur.get('loop', False))
            _validate_track_ms_bounds(
                at_ms, source_from_ms, source_to_ms, fade_in_ms, fade_out_ms,
                assets[aid]['duration_ms'], result_duration_ms, loop=loop, prefix='operation.patch',
            )
            updated = copy.deepcopy(cur)
            if 'kind' in patch:
                updated['kind'] = patch['kind']
            if 'at_ms' in patch:
                updated['at'] = format_ms_timecode(at_ms)
            if 'source_from_ms' in patch:
                updated['source_from'] = format_ms_timecode(source_from_ms)
            if 'source_to_ms' in patch:
                updated['source_to'] = None if source_to_ms is None else format_ms_timecode(source_to_ms)
            if 'gain_db' in patch:
                updated['gain_db'] = patch['gain_db']
            if 'muted' in patch:
                updated['muted'] = patch['muted']
            if 'fade_in_ms' in patch:
                updated['fade_in'] = fade_in_ms / 1000
            if 'fade_out_ms' in patch:
                updated['fade_out'] = fade_out_ms / 1000
            if 'loop' in patch:
                updated['loop'] = loop
            if 'ducking' in patch:
                updated['ducking'] = patch['ducking']
            mix['tracks'][idx] = updated
            _validate_ducking_graph(mix['tracks'], 'operation.patch.ducking.under')
            candidate = set_audio_mix(spec, mix)
            candidate = append_revision(spec, candidate, 'audio update')
        elif kind == 'audio_track_remove':
            parsed = parse_audio_track_remove(operation)
            track_id = parsed['track_id']
            mix = copy.deepcopy(spec['audio_mix'])
            idx = next((i for i, t in enumerate(mix['tracks']) if t.get('id') == track_id), None)
            if idx is None:
                raise EditValidationError('invalid_edit', f'Unknown track id {track_id!r}.', 'operation.track_id')
            for other in mix['tracks']:
                if other.get('id') != track_id and other.get('ducking') and track_id in other['ducking'].get('under', []):
                    raise EditValidationError(
                        'invalid_edit',
                        f"Track {track_id!r} is referenced by ducking on track {other['id']!r}; update ducking first.",
                        'operation.track_id',
                    )
            mix['tracks'].pop(idx)
            candidate = set_audio_mix(spec, mix)
            candidate = append_revision(spec, candidate, 'audio remove')
        elif kind == 'audio_mastering':
            parsed = parse_audio_mastering(operation)
            mix = copy.deepcopy(spec['audio_mix'])
            if parsed.get('clear') is True:
                mix.pop('mastering', None)
            else:
                existing = mix.get('mastering')
                if isinstance(existing, dict):
                    updated = copy.deepcopy(existing)
                else:
                    if 'target_lufs' not in parsed:
                        raise EditValidationError(
                            'invalid_edit',
                            'target_lufs is required when setting audio_mix.mastering for the first time.',
                            'operation.target_lufs',
                        )
                    updated = {
                        'target_lufs': parsed['target_lufs'],
                        'true_peak_dbtp': AUDIO_MASTERING_DEFAULT_TRUE_PEAK_DBTP,
                        'mode': AUDIO_MASTERING_DEFAULT_MODE,
                    }
                for field_key in ('target_lufs', 'true_peak_dbtp', 'mode'):
                    if field_key in parsed:
                        updated[field_key] = parsed[field_key]
                mix['mastering'] = updated
            if mix == spec['audio_mix']:
                candidate = copy.deepcopy(spec)
            else:
                candidate = set_audio_mix(spec, mix)
                candidate = append_revision(spec, candidate, 'audio mastering')
        else:
            raise EditValidationError('unsupported_feature','Supported operations: trim, undo, join, adopt_clip_ids, audio_source, audio_mastering, audio_track_add, audio_track_update, audio_track_remove.')
        changes = candidate != spec
        validate_spec(candidate)
        result.update(changes=changes, changed_fields=[f for f in REVISION_FIELDS if spec.get(f) != candidate.get(f)],
                      current_undo_remaining=len(spec['revisions']), candidate_spec=candidate,
                      projected_resolved=summarize(candidate), warnings=[])
        if (kind in {'join', 'adopt_clip_ids', 'undo'}
                and (spec.get('composition') or candidate.get('composition'))
                and supports_clip_projection(spec) and supports_clip_projection(candidate)):
            from moviestar.logical_clips import clip_change_plan
            result['plan']=clip_change_plan(spec,candidate)
            result['warnings']=result['plan']['warnings']
        return result
    except EditValidationError:
        raise
    except AudioSurfaceValidationError as exc:
        detail = '; '.join(f"{e['path']}: {e['error']}" for e in exc.errors) or str(exc)
        field = exc.errors[0]['path'] if exc.errors else 'spec'
        raise EditValidationError('invalid_edit', detail, field) from None
    except (SpecValidationError, ResolvedProjectError, KeyError, ValueError) as exc:
        raise EditValidationError('invalid_edit', str(exc), 'spec') from None
