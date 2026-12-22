"""Remote edit reads, engine-backed validation, retained saves and atomic undo."""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path

import click

from moviestar.audio_surface import (
    AUDIO_MASTERING_MODES,
    AUDIO_MASTERING_TARGET_MAX_LUFS,
    AUDIO_MASTERING_TARGET_MIN_LUFS,
    AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP,
    AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP,
)

_CONTRACT = 'cloud-editing-v1'
_HINTS = {
    'invalid_request': 'Use a project UUID and a JSON request with contract_version, expected_base_revision and operation only (at most 4096 bytes).',
    'edits_unavailable': 'Inspect cloud capabilities for the connected environment and operation readiness. Single-source trims, undo, and dialogue controls are self-serve under account allowances; mastering, layered audio tracks, and audio-only inspection remain in private preview (email hello@jdilla.xyz with subject "moviestar agentic preview access", or see /docs/cloud/roadmap). Unavailable saving does not imply validation is unavailable.',
    'invalid_response': 'The service returned an incompatible edit response. Update the CLI or retry later.',
    'cloud_unavailable': 'The read or dry run could not be confirmed. No save was requested; retry the same read or validation.',
}


def _fail(code, message=None):
    click.echo(json.dumps({'error': {'code': code, 'message': message or _HINTS[code], 'details': {},
                                   'retryable': code in ('edits_unavailable', 'cloud_unavailable')}}, indent=2))
    raise click.exceptions.Exit(1)


def _capability(command, endpoint, credential, action):
    from moviestar.cloud import _request, _CONTRACT as projects_contract
    status, body = _request(endpoint + '/capabilities', credential)
    if status != 200:
        _service_error(body)
    if (body.get('contract_version') != projects_contract or body.get('project_access') != 'owner_only'
            or not isinstance(body.get('operations'), list) or not all(isinstance(x, str) for x in body['operations'])):
        _fail('invalid_response')
    value = body.get('editing')
    if not isinstance(value, dict) or value.get('contract_version') != _CONTRACT:
        _fail('edits_unavailable')
    if action and value.get(action + '_available') is not True:
        _fail('edits_unavailable')
    return {
        **value,
        **({'rendering': body['rendering']} if isinstance(body.get('rendering'), dict) else {}),
        **({'audio_inspection': body['audio_inspection']} if isinstance(body.get('audio_inspection'), dict) else {}),
    }


_ALLOWED_ERRORS = {
    'edits_unavailable', 'personal_cloud_unavailable', 'engine_unavailable', 'cloud_unavailable', 'credential_invalid',
    'account_setup_required', 'account_consent_required', 'not_found', 'invalid_request', 'request_too_large',
    'invalid_edit', 'unsupported_feature', 'unsupported_edit_state', 'unsupported_edit_inputs',
    'edit_limit_exceeded', 'source_metadata_unavailable', 'revision_conflict', 'edit_inputs_changed',
    'nothing_to_undo', 'idempotency_conflict', 'capacity_exceeded', 'edit_authority_withdrawn',
    'engine_version_unavailable', 'preview_access_required',
}


def _valid_service_error(error):
    return (isinstance(error, dict) and set(error) == {'code', 'message', 'details', 'retryable'}
            and error['code'] in _ALLOWED_ERRORS and isinstance(error['message'], str)
            and isinstance(error['details'], dict) and type(error['retryable']) is bool)


def _service_error(body, **extra):
    error = body.get('error')
    if _valid_service_error(error):
        # Preserve the service's common error envelope across CLI/API/MCP.
        click.echo(json.dumps({**({'request_id':body['request_id']} if isinstance(body.get('request_id'),str) else {}), 'error':error,**extra}, indent=2))
        raise click.exceptions.Exit(1)
    _fail('cloud_unavailable')


def _tc_valid(value):
    return (isinstance(value, dict) and isinstance(value.get('text'), str) and bool(value['text'])
            and type(value.get('seconds')) in (int, float) and math.isfinite(value['seconds']) and value['seconds'] >= 0)


def _range_valid(value):
    return isinstance(value, dict) and all(_tc_valid(value.get(k)) for k in ('from', 'to', 'duration'))


def _resolved_track_valid(res, spec_t):
    try:
        if not isinstance(res, dict) or not isinstance(spec_t, dict):
            return False
        for key in ('id', 'kind', 'path', 'at', 'source_from'):
            if not isinstance(spec_t.get(key), str) or not spec_t[key] or res.get(key) != spec_t[key]:
                return False
        if spec_t['source_to'] is not None and (not isinstance(spec_t['source_to'], str) or not spec_t['source_to']):
            return False
        if res.get('source_to') != spec_t['source_to']:
            return False
        for key in ('muted', 'loop'):
            if type(spec_t.get(key)) is not bool or type(res.get(key)) is not bool or res[key] != spec_t[key]:
                return False
        for key in ('gain_db', 'fade_in', 'fade_out'):
            sv, rv = spec_t.get(key), res.get(key)
            if (type(sv) not in (int, float) or type(rv) not in (int, float)
                    or not math.isfinite(sv) or not math.isfinite(rv) or sv != rv):
                return False
            if key != 'gain_db' and sv < 0:
                return False
        if ('scene' in spec_t or 'scene' in res) and res.get('scene') != spec_t.get('scene'):
            return False
        sd, rd = spec_t.get('ducking'), res.get('ducking')
        if sd is None:
            if rd is not None:
                return False
        else:
            if not isinstance(sd, dict) or not isinstance(rd, dict):
                return False
            if rd.get('under') != sd.get('under') or rd.get('preset') != sd.get('preset'):
                return False
        media = res.get('media')
        return (_range_valid(res.get('placed_range')) and _range_valid(res.get('source_range'))
                and isinstance(media, dict) and _tc_valid(media.get('duration')) and media['duration']['seconds'] > 0)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _valid_saved_mastering(value):
    if not isinstance(value, dict) or set(value) != {'target_lufs', 'true_peak_dbtp', 'mode'}:
        return False
    t, tp, mode = value['target_lufs'], value['true_peak_dbtp'], value['mode']
    if (type(t) not in (int, float) or not math.isfinite(t)
            or not AUDIO_MASTERING_TARGET_MIN_LUFS <= t <= AUDIO_MASTERING_TARGET_MAX_LUFS):
        return False
    if (type(tp) not in (int, float) or not math.isfinite(tp)
            or not AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP <= tp <= AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP):
        return False
    return isinstance(mode, str) and mode in AUDIO_MASTERING_MODES


def _saved_mix_read_valid(revision, *, manifest=None):
    """Check read evidence, without resolving audio or inventing defaults."""
    from moviestar.cloud import _UUID
    try:
        spec, resolved = revision['spec'], revision['resolved']
        saved, mix = spec['audio_mix'], resolved['audio_mix']
        controls = mix['source_audio']
        if (controls != saved['source_audio'] or any(type(c['muted']) is not bool
                or any(type(c[k]) not in (int, float) or not math.isfinite(c[k])
                       for k in ('gain_db', 'fade_in', 'fade_out'))
                for c in (controls, saved['source_audio']))):
            return False
        saved_m, res_m = saved.get('mastering'), mix.get('mastering')
        if saved_m is None:
            if res_m is not None:
                return False
        else:
            if not _valid_saved_mastering(saved_m) or not _valid_saved_mastering(res_m) or res_m != saved_m:
                return False
        tracks, original = mix['tracks'], saved['tracks']
        if not isinstance(tracks, list) or not isinstance(original, list) or len(tracks) != len(original):
            return False
        identities = [t['id'] for t in tracks]
        if (not all(isinstance(i, str) and i for i in identities)
                or len(set(identities)) != len(identities)
                or identities != [t['id'] for t in original]
                or not all(_resolved_track_valid(res_t, spec_t) for res_t, spec_t in zip(tracks, original))):
            return False
        if tracks:
            dep_manifest = revision.get('dependency_manifest') if manifest is None else manifest
            if not isinstance(dep_manifest, list):
                return False
            pinned_audio = {d.get('asset_id') for d in dep_manifest
                            if isinstance(d, dict) and d.get('role') == 'audio_track'
                            and isinstance(d.get('asset_id'), str) and bool(_UUID.fullmatch(d['asset_id']))}
            for spec_t in original:
                path = spec_t.get('path')
                if not isinstance(path, str) or not path.startswith('asset:') or path[6:] not in pinned_audio:
                    return False
        available = resolved['source_audio_availability']
        return (type(resolved['track_count']) is int and resolved['track_count'] == len(tracks)
                and isinstance(available, dict)
                and all(v in ('stream_reported', 'no_stream_in_metadata', 'unreported') for v in available.values())
                and isinstance(resolved['routing'], list)
                and all(r['source_id'] is None or r['source_id'] in available for r in resolved['routing'])
                and resolved['loudness'] is None and resolved['loudness_status'] == 'not_measured')
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _canonical_zero(value):
    return 0 if type(value) is float and value == 0 and math.copysign(1.0, value) < 0 else value


def _normalize_proposal(proposal):
    base = proposal.get('expected_base_revision')
    op = proposal.get('operation')
    if isinstance(op, dict) and op.get('type') == 'audio_source' and 'gain_db' in op:
        op = {**op, 'gain_db': _canonical_zero(op['gain_db'])}
    elif isinstance(op, dict) and op.get('type') == 'audio_mastering':
        op = dict(op)
        for key in ('target_lufs', 'true_peak_dbtp'):
            if key in op:
                op[key] = _canonical_zero(op[key])
    elif isinstance(op, dict) and op.get('type') == 'audio_track_add' and isinstance(op.get('track'), dict):
        track = dict(op['track'])
        for key in ('asset_id', 'reference_id'):
            if isinstance(track.get(key), str):
                track[key] = track[key].lower()
        if 'gain_db' in track:
            track['gain_db'] = _canonical_zero(track['gain_db'])
        op = {**op, 'track': track}
    elif isinstance(op, dict) and op.get('type') == 'audio_track_update' and isinstance(op.get('patch'), dict):
        patch = dict(op['patch'])
        if 'gain_db' in patch:
            patch['gain_db'] = _canonical_zero(patch['gain_db'])
        op = {**op, 'patch': patch}
    return {**proposal, 'expected_base_revision': base.lower() if isinstance(base, str) else None, 'operation': op}


def _mastering_matches_op(spec_mix, res_mix, operation):
    if operation.get('clear') is True:
        return spec_mix.get('mastering') is None and res_mix.get('mastering') is None
    sm, rm = spec_mix.get('mastering'), res_mix.get('mastering')
    if not _valid_saved_mastering(sm) or not _valid_saved_mastering(rm) or sm != rm:
        return False
    for key in ('target_lufs', 'true_peak_dbtp', 'mode'):
        if key not in operation:
            continue
        ov = operation[key]
        if key == 'mode':
            if sm['mode'] != ov:
                return False
        else:
            if type(ov) not in (int, float) or not math.isfinite(ov) or sm[key] != ov:
                return False
    return True


def _source_controls_match_op(controls, operation):
    for k, v in operation.items():
        if k == 'type':
            continue
        if k in ('fade_in_ms', 'fade_out_ms'):
            spec_k = 'fade_in' if k == 'fade_in_ms' else 'fade_out'
            cv = controls.get(spec_k)
            if type(v) is not int or type(cv) not in (int, float) or not math.isfinite(cv) or cv != v / 1000:
                return False
        elif k == 'muted':
            if type(controls.get(k)) is not bool or controls[k] != v:
                return False
        elif k == 'gain_db':
            cv = controls.get(k)
            if type(v) not in (int, float) or type(cv) not in (int, float) or not math.isfinite(cv) or cv != v:
                return False
        else:
            return False
    return True


def _track_matches_add(track, req_track):
    from moviestar.saved_edit_validation import format_ms_timecode
    try:
        asset_id = req_track['asset_id'].lower()
        at = format_ms_timecode(req_track['at_ms'])
        source_from = format_ms_timecode(req_track['source_from_ms'])
        source_to = None if req_track['source_to_ms'] is None else format_ms_timecode(req_track['source_to_ms'])
        fade_in = req_track['fade_in_ms'] / 1000
        fade_out = req_track['fade_out_ms'] / 1000
        expected_loop = req_track.get('loop', False)
        expected_ducking = req_track.get('ducking', None)
        return (isinstance(track, dict) and track.get('id') == req_track['id']
                and track.get('kind') == req_track['kind']
                and track.get('path') == f'asset:{asset_id}'
                and track.get('at') == at and track.get('source_from') == source_from
                and track.get('source_to') == source_to
                and type(track.get('gain_db')) in (int, float) and math.isfinite(track['gain_db']) and track['gain_db'] == req_track['gain_db']
                and type(track.get('muted')) is bool and track['muted'] == req_track['muted']
                and type(track.get('loop')) is bool and track['loop'] == expected_loop
                and track.get('ducking') == expected_ducking
                and type(track.get('fade_in')) in (int, float) and math.isfinite(track['fade_in']) and track['fade_in'] == fade_in
                and type(track.get('fade_out')) in (int, float) and math.isfinite(track['fade_out']) and track['fade_out'] == fade_out)
    except (KeyError, TypeError, ValueError):
        return False


def _resolved_track_matches_add(res_track, spec_track, req_track):
    return (_track_matches_add(spec_track, req_track)
            and _resolved_track_valid(res_track, spec_track)
            and res_track['placed_range']['from']['text'] == spec_track['at']
            and res_track['source_range']['from']['text'] == spec_track['source_from']
            and (spec_track['source_to'] is None or res_track['source_range']['to']['text'] == spec_track['source_to']))


def _track_matches_patch(track, res_track, patch):
    from moviestar.saved_edit_validation import format_ms_timecode
    try:
        if not isinstance(track, dict) or not _resolved_track_valid(res_track, track):
            return False
        for k, v in patch.items():
            if k == 'kind':
                if track.get('kind') != v:
                    return False
            elif k == 'at_ms':
                if track.get('at') != format_ms_timecode(v) or res_track['placed_range']['from']['text'] != format_ms_timecode(v):
                    return False
            elif k == 'source_from_ms':
                if track.get('source_from') != format_ms_timecode(v) or res_track['source_range']['from']['text'] != format_ms_timecode(v):
                    return False
            elif k == 'source_to_ms':
                expected = None if v is None else format_ms_timecode(v)
                if track.get('source_to') != expected:
                    return False
                if expected is not None and res_track['source_range']['to']['text'] != expected:
                    return False
            elif k == 'gain_db':
                if type(track.get('gain_db')) not in (int, float) or not math.isfinite(track['gain_db']) or track['gain_db'] != v:
                    return False
            elif k in ('muted', 'loop'):
                if type(track.get(k)) is not bool or track[k] != v:
                    return False
            elif k in ('fade_in_ms', 'fade_out_ms'):
                spec_k = 'fade_in' if k == 'fade_in_ms' else 'fade_out'
                tv = track.get(spec_k)
                if type(tv) not in (int, float) or not math.isfinite(tv) or tv != v / 1000:
                    return False
            elif k == 'ducking':
                if track.get('ducking') != v:
                    return False
            else:
                return False
        return True
    except (KeyError, TypeError, ValueError):
        return False


def _has_audio_dep(manifest, asset_id, reference_id):
    return (isinstance(manifest, list) and any(
        isinstance(d, dict) and d.get('role') == 'audio_track'
        and d.get('asset_id') == asset_id and d.get('reference_id') == reference_id
        for d in manifest))


def _audio_projection_valid(body, request):
    from moviestar.spec import REVISION_LIMIT
    try:
        spec=body['candidate']['spec'];resolved=body['projected_resolved']
        changes=body['changes'];depth=body['current_undo_remaining']
        projected_depth=min(REVISION_LIMIT,depth+int(changes))
        normalized = _normalize_proposal(request)
        manifest = body['candidate'].get('dependency_manifest')
        if not (0<=depth<=REVISION_LIMIT and body['normalized_request']==normalized and body['current_revision']==normalized['expected_base_revision']
                and set(body['effects'])=={'saved_revisions','activity_events','processing_jobs','customer_usage'}
                and all(type(v)is int and v==0 for v in body['effects'].values())
                and _saved_mix_read_valid({'spec':spec,'resolved':resolved}, manifest=manifest)
                and body['changed_fields']==(['audio_mix']if changes else [])
                and type(resolved['undo_remaining'])is int and resolved['undo_remaining']==projected_depth
                and isinstance(spec['revisions'],list) and len(spec['revisions'])==projected_depth):
            return False
        op_type = normalized['operation'].get('type')
        tracks=spec['audio_mix']['tracks'];rtracks=resolved['audio_mix']['tracks']
        if op_type=='audio_track_add':
            req_track=normalized['operation']['track']
            return (changes is True and len(tracks)>=1 and len(rtracks)==len(tracks)
                    and _resolved_track_matches_add(rtracks[-1],tracks[-1],req_track)
                    and _has_audio_dep(manifest,req_track['asset_id'],req_track['reference_id']))
        if op_type=='audio_track_update':
            tid=normalized['operation']['track_id'];patch=normalized['operation']['patch']
            idx=next((i for i,t in enumerate(tracks) if t.get('id')==tid),None)
            return idx is not None and _track_matches_patch(tracks[idx],rtracks[idx],patch)
        if op_type=='audio_track_remove':
            tid=normalized['operation']['track_id']
            return changes is True and all(t.get('id')!=tid for t in tracks) and all(t.get('id')!=tid for t in rtracks)
        if op_type=='audio_mastering':
            return _mastering_matches_op(spec['audio_mix'], resolved['audio_mix'], normalized['operation'])
        return _source_controls_match_op(spec['audio_mix']['source_audio'], normalized['operation'])
    except (KeyError,TypeError,ValueError):return False


def _response(status, body, project, validate, selected=None, request=None):
    from moviestar.cloud import _UUID
    if status != 200:
        _service_error(body)
    current = body.get('current_revision', 'missing')
    saved = isinstance(current, str) and bool(_UUID.fullmatch(current))
    if (body.get('contract_version') != _CONTRACT or body.get('project_id') != project
            or (current is not None and not saved)
            or body.get('status') != ('would_apply' if validate else 'opened' if saved else 'no_saved_edit')):
        _fail('invalid_response')
    if validate and request and request['operation'].get('type') in ('audio_source','audio_mastering','audio_track_add','audio_track_update','audio_track_remove') and not _audio_projection_valid(body,request):
        _fail('invalid_response')
    if validate:
        depth = body.get('current_undo_remaining')
        if type(body.get('changes')) is not bool or type(depth) is not int or depth < 0 or (not saved and depth != 0) or not isinstance(body.get('projected_resolved'),dict) or 'revision' in body:
            _fail('invalid_response')
    elif saved:
        revision = body.get('revision')
        if not isinstance(revision, dict) or revision.get('id') != (selected or current) or not _saved_mix_read_valid(revision):
            _fail('invalid_response')
    elif body.get('revision', 'missing') is not None or 'baseline' not in body:
        _fail('invalid_response')
    click.echo(json.dumps(body, indent=2))


def _confirmed_mutation(body, project, key, proposal):
    """Do not acknowledge/forget a write on a partial or unrelated HTTP 200."""
    from moviestar.cloud import _UUID
    revision, current = body.get('revision'), body.get('current_revision')
    status, proof, effects = body.get('status'), body.get('verification'), body.get('effects')
    normalized = _normalize_proposal(proposal)
    if ('revision' not in body or 'current_revision' not in body
        or body.get('contract_version') != _CONTRACT or body.get('project_id') != project
        or status not in ('committed','unchanged') or body.get('idempotency_key') != key
        or type(body.get('replayed')) is not bool or body.get('changes') is not (status=='committed')
        or body.get('normalized_request') != normalized
        or not isinstance(body.get('request_sha256'),str) or not re.fullmatch(r'[a-f0-9]{64}',body['request_sha256'])
        or body.get('canonical_format') != 'postgres-jsonb-text-v1'
        or (current is not None and (not isinstance(current,str) or not _UUID.fullmatch(current)))
        or not isinstance(proof,dict) or proof.get('format') != 'cloud-edit-state-proof-1'
        or proof.get('saved_state') != ('read_back_match' if status=='committed' else 'unchanged')
        or not isinstance(effects,dict) or set(effects)!={'saved_revisions','activity_events','processing_jobs','customer_usage'}):
        return False
    count = 1 if status=='committed' and not body['replayed'] else 0
    if any(type(effects[k]) is not int or effects[k] != v for k,v in
           {'saved_revisions':count,'activity_events':count,'processing_jobs':0,'customer_usage':0}.items()):
        return False
    op_type = normalized['operation'].get('type')
    if revision is None:
        return status=='unchanged' and (op_type not in ('audio_source','audio_mastering','audio_track_add','audio_track_update','audio_track_remove') or (op_type=='audio_mastering' and normalized['operation'].get('clear') is True))
    if op_type=='audio_source':
        if not _saved_mix_read_valid(revision):return False
        if not _source_controls_match_op(revision['spec']['audio_mix']['source_audio'], normalized['operation']):return False
    elif op_type=='audio_mastering':
        if not _saved_mix_read_valid(revision):return False
        if not _mastering_matches_op(revision['spec']['audio_mix'], revision['resolved']['audio_mix'], normalized['operation']):return False
    elif op_type=='audio_track_add':
        if status!='committed' or not _saved_mix_read_valid(revision):return False
        req_track=normalized['operation'].get('track')
        tracks=revision['spec']['audio_mix']['tracks'];rtracks=revision['resolved']['audio_mix']['tracks']
        if (len(tracks)<1 or len(rtracks)!=len(tracks)
            or not _resolved_track_matches_add(rtracks[-1],tracks[-1],req_track)
            or not _has_audio_dep(revision.get('dependency_manifest'),req_track['asset_id'],req_track['reference_id'])):
            return False
    elif op_type=='audio_track_update':
        if not _saved_mix_read_valid(revision):return False
        tid=normalized['operation'].get('track_id');patch=normalized['operation'].get('patch')
        tracks=revision['spec']['audio_mix']['tracks'];rtracks=revision['resolved']['audio_mix']['tracks']
        idx=next((i for i,t in enumerate(tracks) if t.get('id')==tid),None)
        if idx is None or not _track_matches_patch(tracks[idx],rtracks[idx],patch):
            return False
    elif op_type=='audio_track_remove':
        if status!='committed' or not _saved_mix_read_valid(revision):return False
        tid=normalized['operation'].get('track_id')
        tracks=revision['spec']['audio_mix']['tracks'];rtracks=revision['resolved']['audio_mix']['tracks']
        if any(t.get('id')==tid for t in tracks) or any(t.get('id')==tid for t in rtracks):
            return False
    return (isinstance(revision,dict) and isinstance(revision.get('id'),str) and bool(_UUID.fullmatch(revision['id']))
            and isinstance(revision.get('spec'),dict) and isinstance(revision.get('resolved'),dict)
            and (body['replayed'] or revision['id']==current))


def register_edits(cloud):
    @cloud.group('edits')
    def edits():
        """Read, validate, save and undo Cloud edit settings.

        Owned personal projects with ready owned video references (and attached
        ready owned audio references). An unsaved baseline is labelled
        explicitly; it is not a saved revision. Saved audio mixes support
        gain/mute/fade dry runs, mastering settings (audio_mastering), and
        layered track edits. Separately enabled source controls, mastering
        settings (audio_mastering), and layered tracks (audio_track_add,
        audio_track_update, audio_track_remove) save via apply, alongside
        trim/undo and clip joins when advertised. Use show --revision for exact older state.
        Saved instructions are verified by read-back; rendering is separate.
        These commands do not select or modify a local project.
        """

    @edits.command('capabilities')
    def capabilities():
        """Read supported edit state, operation and availability limits."""
        from moviestar.cloud import _connection
        endpoint, credential = _connection('cloud edits capabilities')
        click.echo(json.dumps(_capability('cloud edits capabilities',endpoint,credential,None),indent=2))

    def run(project, request=None, selected=None):
        from moviestar.cloud import _connection, _request, _UUID
        if not _UUID.fullmatch(project):
            _fail('invalid_request')
        project = project.lower()
        command = 'cloud edits validate' if request is not None else 'cloud edits show'
        endpoint, credential = _connection(command)
        _capability(command,endpoint,credential,'validation' if request is not None else 'read')
        status, body = _request(endpoint+'/projects/'+project+('/revisions/'+selected if selected else '/edit'+('/validate' if request is not None else '')),credential,
                                **({'payload':request} if request is not None else {}))
        _response(status,body,project,request is not None,selected,request)

    @edits.command('show')
    @click.argument('project_id')
    @click.option('--revision',help='Read this exact immutable version; current_revision remains the current pointer.')
    def show(project_id,revision):
        """Read PROJECT_ID's timeline or authoritative saved mix.

        no_saved_edit and null revision mean nothing has been saved. Multiple
        sources do not imply a composition or dialogue/camera selection.
        opened returns revision.spec and revision.resolved.audio_mix/routing for
        a saved mix; reading does not create or update a revision.
        Read source_audio.gain_db and muted for saved dialogue controls; routing
        identifies its source and result-time ranges in milliseconds.
        fade_in/fade_out are seconds. Join source_id through
        revision.dependency_manifest to separate asset_id and reference_id.
        source_audio_availability
        reports stream metadata, not proof of audible speech. Loudness is not
        measured by this read. --revision opens old settings without moving the
        current pointer. No media is downloaded or analyzed.
        """
        from moviestar.cloud import _UUID
        if revision and not _UUID.fullmatch(revision):_fail('invalid_request')
        run(project_id,selected=revision.lower() if revision else None)

    @edits.command('validate')
    @click.argument('project_id')
    @click.option('--request','request_file',required=True,type=click.Path(path_type=Path),help='JSON body, at most 4096 bytes; use source IDs from edits show.')
    def validate(project_id,request_file):
        """Check a trim, clip join, source audio patch or layered track edit without saving.

        Body: {"contract_version":"cloud-editing-v1",
        "expected_base_revision":null,"operation":{"type":"trim",
        "source_id":"ID_FROM_SHOW","time_space":"source_result",
        "from_ms":10000,"to_ms":40000}}.

        Times are integer milliseconds on the edited source clock, initially
        the full source. projected_resolved is a candidate; current_undo_remaining
        describes the unchanged current edit. No revision or Activity is saved.
        saved_candidate means derived from saved state, not saved itself.
        would_apply with changes:false is a no-op: no extra projected undo entry.
        For a saved mix, use its current_revision as expected_base_revision and
        operation {"type":"audio_source","gain_db":-6,"fade_in_ms":250,
        "fade_out_ms":250} or muted:true/false.
        For an unsaved baseline (expected_base_revision:null) or saved mix,
        operation {"type":"audio_track_add","track":{id,kind,asset_id,
        reference_id,at_ms,source_from_ms,source_to_ms,gain_db,muted,
        fade_in_ms,fade_out_ms,loop?,ducking?}} places a ready owned audio
        reference (up to 32 tracks; repeated assets, looping and speech ducking
        supported). On an unsaved baseline (expected_base_revision:null) or
        saved mix, operation {"type":"audio_mastering","target_lufs":-14,
        "true_peak_dbtp":-1.5,"mode":"dynamic"} saves or updates reusable
        audio_mix.mastering (target_lufs is required when setting mastering for
        the first time; omit fields to keep existing values when updating) and
        {"type":"audio_mastering","clear":true} removes saved mastering. On a
        saved mix, {"type":"audio_track_update","track_id":...,
        "patch":{...}} revises a track in place and {"type":"audio_track_remove",
        "track_id":...} removes a track not referenced by another track's ducking.
        Source controls affect routed dialogue, not camera selection; omitted
        controls, tracks, fades and timing are preserved. Inspect candidate
        audio_mix and routing, then show again to confirm unchanged saved state.

        Join operation: {"type":"join","clips":[{"clip_id":"opening",
        "selection":{"source_id":"ID_FROM_SHOW","time_space":"source_result",
        "from_ms":0,"to_ms":10000}}]}. Add selections from other sources or
        another appearance of the same source with a distinct clip_id.
        Reorder using references {"clip_id":"opening"}; these keep the saved
        source spans, even after source edits. Duplicate using a fresh clip_id
        plus duplicate_of. Read projected_resolved.clips for source/result
        ranges and editing_plan for changed joins and preserved settings.
        Generated candidate IDs are provisional. No frames or media are created.

        To keep one dialogue source across picture cuts, add join.dialogue:
        {"decision":"reanchor","anchor_clip_id":"opening",
        "source_edit_state_id":"EXACT_PIN_FROM_AVAILABLE_SOURCE_EDIT_STATES"}.
        show returns baseline.resolved or revision.resolved.available_source_edit_states.
        That exact source edit starts at result zero. Reorders keep it. Changing
        the anchor start/source/edit requires keep, reanchor or per_clip;
        removing it requires preserve, reanchor or per_clip. Preserve detaches
        the visual association, retaining audio even without that source's
        picture. Coverage never loops, pads or selects latest. Undo restores
        the full route and pictures. Read projected_resolved.dialogue and
        editing_plan.dialogue before saving.
        """
        run(project_id,_read_request(request_file))

    @edits.command('apply')
    @click.argument('project_id')
    @click.option('--request','request_file',type=click.Path(path_type=Path),help='Exact cloud-editing-v1 body; trim, join, audio_source, audio_mastering, audio_track_add/update/remove, or undo.')
    @click.option('--recover',is_flag=True,help='Resend the exact pending request and retained key after an uncertain response.')
    @click.option('--idempotency-key',help='Optional explicit retained key; normally generated and saved before sending.')
    @click.option('--abandon-pending',is_flag=True,help='Archive the pending key/body and stop automatic retry locally. Does not undo/cancel a possible server commit.')
    def apply(project_id,request_file,recover,idempotency_key,abandon_pending):
        """Save edit settings or undo one complete command, without rendering.

        Read and validate first. Use the current revision as expected_base_revision,
        or null before the first save. Undo body operation is {"type":"undo"}.
        Single-source trims, undo, and dialogue source controls
        ({"type":"audio_source","gain_db":-6,"fade_in_ms":250,"fade_out_ms":250}
        or muted:true/false) are self-serve on eligible accounts under plan
        allowances. Saved mastering ({"type":"audio_mastering","target_lufs":-14,
        "true_peak_dbtp":-1.5,"mode":"dynamic"} or {"type":"audio_mastering",
        "clear":true}) and layered track saves (audio_track_add,
        audio_track_update, audio_track_remove with up to 32 tracks, repeated
        assets, looping and speech ducking) remain in private preview (email
        hello@jdilla.xyz with subject "moviestar agentic preview access", or see
        /docs/cloud/roadmap); scene attachment requires Cloud scene compositions
        and is not supported yet.
        Omitted settings and source routing stay unchanged.
        A second trim uses the current edited source clock. On a lost response,
        run apply PROJECT_ID --recover; do not refresh the base or invent a key.
        A confirmed command reports saved ranges and exact revision. Its
        verification.output remains not_checked until a separate render check.
        Join saves return exact clip identities and an editing_plan. next_actions
        suggest exact reopen, output reuse and optional changed-join inspection;
        they create no jobs or charges. Another normal invocation after success
        is a NEW command.
        If a rejected request cannot be corrected while pending, explicitly run
        apply PROJECT_ID --abandon-pending. This archives its exact body/key and
        stops local retries only; a previous server save is NOT cancelled or
        undone. Inspect the current edit, then submit a corrected request/new
        base as a new command. The returned recovery command can recover the
        archived original, after resolving any later pending command.
        """
        from moviestar.cloud import _connection,_request,_UUID
        from moviestar.cloud_creation_state import creation_request,CreationStateError,_read,_write
        if (not _UUID.fullmatch(project_id) or (idempotency_key is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',idempotency_key))
                or (abandon_pending and (recover or request_file is not None or idempotency_key is not None))
                or (recover and request_file is not None) or (not recover and not abandon_pending and request_file is None)):
            _fail('invalid_request')
        project=project_id.lower()
        proposal=None if recover or abandon_pending else _read_request(request_file)
        endpoint,credential=_connection('cloud edits apply')
        # Availability must not block recovery: the service checks receipts before
        # writer enrollment/engine availability and before new-write base checks.
        if not abandon_pending:
            _capability('cloud edits apply',endpoint,credential,None)
        try:
            with creation_request(endpoint,credential,project,idempotency_key,recovery_directory='cloud-edit-requests') as pending:
                if not pending.managed:
                    raise CreationStateError('An earlier edit still has a pending retry record. Run apply PROJECT_ID --recover with its original key, or deliberately use --abandon-pending to archive it before submitting a new command.')
                previous=_read(pending.path,project)
                if abandon_pending:
                    if not previous or previous['state']!='pending' or not isinstance(previous.get('request'),dict):
                        raise CreationStateError('No pending edit to abandon.')
                    # Archive durably before changing the active record. Never
                    # interpret a rejection as proof an earlier call rolled back.
                    try:directory=Path(tempfile.mkdtemp(prefix='abandoned-',dir=pending.path.parent))
                    except OSError as error:raise CreationStateError('Could not create a private archive; the pending request is unchanged.') from error
                    record_file=directory/'record.json';request_path=directory/'request.json'
                    _write(record_file,previous);_write(request_path,previous['request'])
                    # Persist the new archive directory's parent entry BEFORE
                    # marking the active request resolved (not just its files).
                    if os.name!='nt':
                        try:
                            fd=os.open(directory.parent,os.O_RDONLY)
                            try:os.fsync(fd)
                            finally:os.close(fd)
                        except OSError as error:raise CreationStateError('Could not durably archive the request; the pending record is unchanged.') from error
                    _write(pending.path,{**previous,'state':'resolved','abandoned':True,'archive_directory':str(directory)})
                    click.echo(json.dumps({'status':'pending_abandoned','project_id':project,'server_outcome':'unknown',
                        'message':'Stopped local retry only. This does not cancel or undo any server save. Read the current edit before submitting a new command.',
                        'recovery':{'idempotency_key':previous['idempotency_key'],'request_file':str(request_path),'record_file':str(record_file),
                            'command':['moviestar','cloud','edits','apply',project,'--request',str(request_path),'--idempotency-key',previous['idempotency_key']]}},indent=2))
                    return
                original=previous.get('request') if pending.recovering and previous else None
                if recover:
                    if not original:raise CreationStateError('No pending edit to recover.')
                    proposal=original
                elif original is not None and original!=proposal:
                    raise CreationStateError('A different edit already has a pending retry record. Run apply PROJECT_ID --recover before submitting another request, or explicitly archive it with --abandon-pending.')
                pending.record['request']=proposal
                pending.save()  # Includes exact body; fsync precedes network IO.
                status,body=_request(endpoint+'/projects/'+project+'/edit/mutations',credential,payload=proposal,key=pending.key)
                valid=status==200 and _confirmed_mutation(body,project,pending.key,proposal)
                if not valid:
                    if status in (400,401,403,404,409,413,422,429,503) and isinstance(body.get('error'),dict):
                        error = body['error']
                        if (status == 403 and _valid_service_error(error)
                                and error['code'] == 'preview_access_required' and not pending.recovering):
                            extra = {}
                            try:
                                pending.resolve()
                            except CreationStateError:
                                extra['recovery_warning'] = 'The service rejected this request as private preview, but local pending state could not be cleared.'
                            _service_error(body, **extra)
                        # Retain pending state on rejection too: retry may have
                        # discovered withdrawal after an earlier successful commit.
                        _service_error(body,recovery={'idempotency_key':pending.key,'request_retained':True,'command':['moviestar','cloud','edits','apply',project,'--recover']})
                    click.echo(json.dumps({'error':{'code':'mutation_unconfirmed','message':'Save outcome is unknown. Retry the exact retained request with --recover; do not change its base or key.',
                        'details':{'idempotency_key':pending.key,'recovery_command':['moviestar','cloud','edits','apply',project,'--recover']},'retryable':True}},indent=2))
                    raise click.exceptions.Exit(1)
                try:pending.resolve()
                except CreationStateError:
                    body={**body,'recovery_warning':'Saved result confirmed; local pending state remains. --recover safely replays this result.'}
                click.echo(json.dumps(body,indent=2))
        except CreationStateError as error:
            _fail('invalid_request',str(error))


def _read_request(request_file):
    try:
        with request_file.open('rb') as stream:raw=stream.read(4097)
        if len(raw)>4096:raise ValueError()
        request=json.loads(raw.decode('utf8'))
        if (not isinstance(request,dict) or set(request)!={'contract_version','expected_base_revision','operation'}
            or request['contract_version']!=_CONTRACT or not isinstance(request['operation'],dict)
            or (request['expected_base_revision'] is not None and not isinstance(request['expected_base_revision'],str))):raise ValueError()
        return request
    except (OSError,ValueError,UnicodeError):_fail('invalid_request')
