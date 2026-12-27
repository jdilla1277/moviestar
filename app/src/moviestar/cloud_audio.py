"""Exact-version Cloud audio-only inspection; ordinary local audio inspect stays local."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

import click

from moviestar import cloud as service
from moviestar.account import _NoRedirectHandler
from moviestar.audio_surface import (
    AUDIO_MASTERING_MODES,
    AUDIO_MASTERING_TARGET_MAX_LUFS,
    AUDIO_MASTERING_TARGET_MIN_LUFS,
    AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP,
    AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP,
)
from moviestar.cloud_creation_state import CreationBusy, CreationStateError, creation_request
from moviestar.timecodes import parse_timecode

PROFILE = 'audio-inspection-pcm-v1'
_HASH = re.compile(r'^[a-f0-9]{64}$')
_LAYER_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
_MAX_MS = 9007199254740991


def fail(code, message, **fields):
    click.echo(json.dumps({
        'error': {
            'code': code,
            'message': message,
            'details': {},
            'retryable': code in ('submission_unconfirmed', 'audio_inspection_unavailable', 'queue_busy'),
        },
        **fields,
    }, indent=2))
    raise click.exceptions.Exit(1)


def _valid_error(error):
    return (isinstance(error, dict) and set(error) == {'code', 'message', 'details', 'retryable'}
            and isinstance(error['code'], str) and isinstance(error['message'], str)
            and isinstance(error['details'], dict) and type(error['retryable']) is bool)


def checked(status, body, **fields):
    if status in (200, 202):
        return
    error = body.get('error')
    if _valid_error(error):
        click.echo(json.dumps({
            'error': error,
            **({'request_id': body['request_id']} if isinstance(body.get('request_id'), str) else {}),
            **fields,
        }, indent=2))
        raise click.exceptions.Exit(1)
    fail('audio_inspection_unavailable', 'Reopen the same IDs; no new audio inspection was requested.', **fields)


def ids(*values):
    if any(not isinstance(v, str) or not service._UUID.fullmatch(v) for v in values):
        fail('invalid_request', 'Use the exact project, saved revision or audio inspection job UUIDs.')
    return [v.lower() for v in values]


def parse_result_ms(value, label):
    try:
        seconds = parse_timecode(str(value))
    except Exception:
        fail('invalid_request', f'Use non-negative seconds or timecode with millisecond precision for {label}.')
    if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds < 0:
        fail('invalid_request', f'Use non-negative seconds or timecode for {label}.')
    exact = seconds * 1000.0
    ms = int(round(exact))
    if abs(exact - ms) > 1e-6 or not 0 <= ms <= _MAX_MS:
        fail('invalid_request', f'{label} must resolve to an exact integer millisecond value.')
    return ms


def valid_artifact_summary(value):
    if not isinstance(value, dict):
        return False
    return (value.get('content_type') == 'audio/wav'
            and value.get('codec') == 'pcm_f32le'
            and value.get('sample_rate') == 48000
            and value.get('channels') == 2
            and type(value.get('sample_count')) is int and value['sample_count'] >= 1
            and type(value.get('size_bytes')) is int and 44 <= value['size_bytes'] <= _MAX_MS
            and isinstance(value.get('sha256'), str) and _HASH.fullmatch(value['sha256']) is not None)


def _valid_mastering_request(value):
    if not isinstance(value, dict) or not value:
        return False
    allowed = {'target_lufs', 'true_peak_dbtp', 'mode'}
    if not set(value) <= allowed:
        return False
    if 'target_lufs' in value:
        t = value['target_lufs']
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t):
            return False
        if not AUDIO_MASTERING_TARGET_MIN_LUFS <= float(t) <= AUDIO_MASTERING_TARGET_MAX_LUFS:
            return False
    if 'true_peak_dbtp' in value:
        tp = value['true_peak_dbtp']
        if isinstance(tp, bool) or not isinstance(tp, (int, float)) or not math.isfinite(tp):
            return False
        if not AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP <= float(tp) <= AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP:
            return False
    if 'mode' in value and value['mode'] not in AUDIO_MASTERING_MODES:
        return False
    return True


def _format_cli_float(value):
    compact = f'{value:g}'
    return compact if float(compact) == value else repr(value)


def _mastering_matches(actual, expected):
    if actual is None and expected is None:
        return True
    if not isinstance(actual, dict) or not isinstance(expected, dict):
        return False
    if set(actual) != set(expected):
        return False
    for key, exp_val in expected.items():
        act_val = actual[key]
        if key == 'mode':
            if act_val != exp_val:
                return False
        elif abs(float(act_val) - float(exp_val)) > 1e-6:
            return False
    return True


def valid_audio_job(value, project, job=None, revision=None, from_ms=None, to_ms=None,
                    solo_layer=None, check_solo=False, mastering=None, bypass_mastering=False,
                    check_mastering=False):
    if not isinstance(value, dict):
        return False
    if (not isinstance(value.get('id'), str) or not service._UUID.fullmatch(value['id'])
            or value.get('project_id') != project or (job is not None and value['id'] != job)):
        return False
    if (not isinstance(value.get('revision_id'), str) or not service._UUID.fullmatch(value['revision_id'])
            or (revision is not None and value['revision_id'] != revision)):
        return False
    if value.get('profile') != PROFILE:
        return False
    req = value.get('request')
    req_keys = set(req) if isinstance(req, dict) else set()
    base_keys = {'revision_id', 'from_ms', 'to_ms', 'profile'}
    if (not isinstance(req, dict)
            or not base_keys <= req_keys <= (base_keys | {'solo_layer', 'mastering', 'bypass_mastering'})
            or req.get('revision_id') != value['revision_id']
            or req.get('profile') != PROFILE
            or type(req.get('from_ms')) is not int or type(req.get('to_ms')) is not int
            or not 0 <= req['from_ms'] < req['to_ms'] <= _MAX_MS):
        return False
    if 'solo_layer' in req and (not isinstance(req['solo_layer'], str) or _LAYER_ID.fullmatch(req['solo_layer']) is None):
        return False
    if 'bypass_mastering' in req and req['bypass_mastering'] is not True:
        return False
    if 'mastering' in req and not _valid_mastering_request(req['mastering']):
        return False
    if 'bypass_mastering' in req and 'mastering' in req:
        return False
    if 'solo_layer' in req and 'mastering' in req:
        return False
    if from_ms is not None and req['from_ms'] != from_ms:
        return False
    if to_ms is not None and req['to_ms'] != to_ms:
        return False
    if check_solo:
        if solo_layer is None and 'solo_layer' in req:
            return False
        if solo_layer is not None and req.get('solo_layer') != solo_layer:
            return False
    elif solo_layer is not None and req.get('solo_layer') != solo_layer:
        return False
    if check_mastering:
        if not _mastering_matches(req.get('mastering'), mastering):
            return False
        if bool(req.get('bypass_mastering', False)) is not bool(bypass_mastering):
            return False
    state = value.get('state')
    if state not in ('queued', 'running', 'succeeded', 'failed', 'cancelled'):
        return False
    if state == 'succeeded':
        return valid_artifact_summary(value.get('artifact'))
    return value.get('artifact') is None


def _same_origin(left, right):
    return (left.scheme, left.netloc) == (right.scheme, right.netloc)


def _storage_target(url, connected):
    local = (connected.scheme == 'http' and connected.hostname in ('localhost', '127.0.0.1', '::1')
             and _same_origin(url, connected))
    return ((local or (url.scheme == 'https' and url.hostname
                       and url.hostname.endswith('.r2.cloudflarestorage.com') and url.port in (None, 443)))
            and not (url.username or url.password or url.fragment))


def _save_outputs(project_id, job_id, body, out_dir, endpoint, credential):
    job = body['job']
    report = body.get('report')
    artifact = job['artifact']
    if (not isinstance(report, dict)
            or not isinstance(report.get('artifact'), dict)
            or report['artifact'].get('sha256') != artifact['sha256']
            or report['artifact'].get('size_bytes') != artifact['size_bytes']
            or report.get('solo_layer') != job['request'].get('solo_layer')):
        fail('invalid_response', 'The audio inspection report did not match the verified WAV artifact identity.')
    req_bypass = bool(job['request'].get('bypass_mastering', False))
    req_mastering = job['request'].get('mastering')
    rep_mastering = report.get('mastering')
    if req_bypass and rep_mastering is not None:
        fail('invalid_response', 'The audio inspection report included mastering despite --no-mastering.')
    if req_mastering is not None:
        if (not isinstance(rep_mastering, dict)
                or rep_mastering.get('final_encoded_acceptance') is not None
                or report['artifact'].get('selection') != 'mastered_mix'):
            fail('invalid_response', 'The audio inspection report did not match the requested mastering audition.')
        if ('target_lufs' in req_mastering
                and (isinstance(rep_mastering.get('target_lufs'), bool)
                     or not isinstance(rep_mastering.get('target_lufs'), (int, float))
                     or abs(float(rep_mastering['target_lufs']) - float(req_mastering['target_lufs'])) > 1e-3)):
            fail('invalid_response', 'The audio inspection report mastering target_lufs did not match the request.')
        if ('true_peak_dbtp' in req_mastering
                and (isinstance(rep_mastering.get('true_peak_limit_dbtp'), bool)
                     or not isinstance(rep_mastering.get('true_peak_limit_dbtp'), (int, float))
                     or abs(float(rep_mastering['true_peak_limit_dbtp']) - float(req_mastering['true_peak_dbtp'])) > 1e-3)):
            fail('invalid_response', 'The audio inspection report mastering true_peak_limit_dbtp did not match the request.')
        if 'mode' in req_mastering and rep_mastering.get('mode') != req_mastering['mode']:
            fail('invalid_response', 'The audio inspection report mastering mode did not match the request.')
    elif rep_mastering is not None:
        expected_selection = 'solo_layer' if job['request'].get('solo_layer') is not None else 'mastered_mix'
        if (not isinstance(rep_mastering, dict)
                or rep_mastering.get('final_encoded_acceptance') is not None
                or report['artifact'].get('selection') != expected_selection
                or rep_mastering.get('mode') not in AUDIO_MASTERING_MODES):
            fail('invalid_response', 'The audio inspection report mastering block was malformed.')

    target_dir = out_dir.expanduser().absolute()
    if target_dir.is_symlink() or (target_dir.exists() and not target_dir.is_dir()):
        fail('destination_exists', 'Choose a directory path for --out-dir; existing files are never overwritten.')
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        fail('destination_unavailable', 'Could not prepare --out-dir. Choose a writable directory.')
    wav_path = target_dir / 'section.wav'
    report_path = target_dir / 'report.json'
    if os.path.lexists(wav_path) or os.path.lexists(report_path):
        fail('destination_exists', 'section.wav or report.json already exists in --out-dir; existing files are never overwritten.')

    status, dl = service._request(
        endpoint + f'/projects/{project_id}/audio-inspections/{job_id}/download',
        credential,
        payload={},
    )
    checked(status, dl)
    grant = dl.get('download')
    if (dl.get('project_id') != project_id or dl.get('revision_id') != job['revision_id']
            or dl.get('content_type') != 'audio/wav'
            or dl.get('size_bytes') != artifact['size_bytes']
            or dl.get('sha256') != artifact['sha256']
            or not isinstance(grant, dict) or grant.get('method') != 'GET'
            or grant.get('required_headers') != {}
            or not isinstance(grant.get('url'), str) or not isinstance(grant.get('expires_at'), str)):
        fail('invalid_response', 'The audio inspection download grant did not match the verified WAV artifact.')

    connected = urlsplit(endpoint)
    wav_temp = None
    report_temp = None
    wav_linked = False
    try:
        parsed_url = urlsplit(grant['url'])
        expires = datetime.fromisoformat(grant['expires_at'].replace('Z', '+00:00'))
        if expires.utcoffset() is None or not 0 < (expires - datetime.now(timezone.utc)).total_seconds() <= 604800 + 60:
            raise ValueError('Expired or invalid grant')
        if not _storage_target(parsed_url, connected):
            raise ValueError('Invalid private storage URL')

        fd, wav_name = tempfile.mkstemp(prefix='.audio-inspection-', suffix='.wav.part', dir=target_dir)
        wav_temp = Path(wav_name)
        sha = hashlib.sha256()
        size = 0
        header = bytearray()
        req = Request(grant['url'])
        with os.fdopen(fd, 'wb') as out_stream, build_opener(_NoRedirectHandler()).open(req, timeout=120) as response:
            if response.status != 200 or response.headers.get_content_type() != 'audio/wav':
                raise ValueError('Unexpected audio transfer')
            length = response.headers.get('Content-Length')
            if length is not None and length != str(artifact['size_bytes']):
                raise ValueError('Unexpected audio length')
            while chunk := response.read(65536):
                size += len(chunk)
                if size > artifact['size_bytes']:
                    raise ValueError('Audio transfer exceeded verified size')
                if len(header) < 12:
                    header.extend(chunk[:12 - len(header)])
                sha.update(chunk)
                out_stream.write(chunk)
            out_stream.flush()
            os.fsync(out_stream.fileno())
        if (size != artifact['size_bytes'] or sha.hexdigest() != artifact['sha256']
                or len(header) < 12 or bytes(header[:4]) not in (b'RIFF', b'RF64')
                or bytes(header[8:12]) != b'WAVE'):
            raise ValueError('Audio verification failed')

        rfd, report_name = tempfile.mkstemp(prefix='.audio-inspection-', suffix='.json.part', dir=target_dir)
        report_temp = Path(report_name)
        report_bytes = (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + '\n').encode('utf-8')
        with os.fdopen(rfd, 'wb') as rep_stream:
            rep_stream.write(report_bytes)
            rep_stream.flush()
            os.fsync(rep_stream.fileno())

        os.link(wav_temp, wav_path)
        wav_linked = True
        os.link(report_temp, report_path)
        return {'wav': str(wav_path), 'report': str(report_path)}
    except FileExistsError:
        if wav_linked:
            wav_path.unlink(missing_ok=True)
        fail('destination_exists', 'section.wav or report.json appeared before publication; existing files are never overwritten.')
    except (HTTPError, URLError, HTTPException, OSError, ValueError):
        if wav_linked:
            wav_path.unlink(missing_ok=True)
        fail('download_failed', 'The verified WAV or report could not be saved. Reopen the same job ID to retry without creating new work.')
    finally:
        for temp_path in (wav_temp, report_temp):
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass


def register_audio(cloud):
    @cloud.group()
    def audio():
        """Inspect and audition saved Cloud audio mixes without rendering video."""

    @audio.command('inspect')
    @click.argument('project_id')
    @click.option('--revision', required=True, help='Exact immutable saved revision; never inferred from latest.')
    @click.option('--from', 'from_tc', required=True, help='Start on the finished-video result clock (seconds or timecode).')
    @click.option('--to', 'to_tc', required=True, help='Exclusive end on the finished-video result clock (seconds or timecode).')
    @click.option('--solo', 'solo_layer', default=None, help="Audition one layer in isolation ('source' or a track ID) with full post-effects processing, including ducking from other layers.")
    @click.option('--loudness-target', type=float, default=None, help='Audition whole-program mastering to integrated LUFS (e.g. -14, range -70 to -5) without mutating the saved revision.')
    @click.option('--loudness-true-peak', type=float, default=None, help='True-peak ceiling in dBTP for mastering audition (default -1.5, range -9.0 to 0.0; requires --loudness-target unless the revision has saved audio_mix.mastering).')
    @click.option('--loudness-mode', type=click.Choice(list(AUDIO_MASTERING_MODES)), default=None, help="Mastering mode for audition: 'linear' (dynamics-preserving constant gain) or 'dynamic' (4x-oversampled true-peak limiter); requires --loudness-target unless the revision has saved audio_mix.mastering.")
    @click.option('--no-mastering', is_flag=True, help='Bypass saved audio_mix.mastering to audition the pre-mastering mix.')
    @click.option('--dry-run', is_flag=True, help='Plan execution from saved metadata only; no processing, measurements, job or reservation.')
    @click.option('--idempotency-key', help='Retain on retries. Generated and saved before sending if omitted. Not valid with --dry-run.')
    def inspect_cmd(
        project_id,
        revision,
        from_tc,
        to_tc,
        solo_layer,
        loudness_target,
        loudness_true_peak,
        loudness_mode,
        no_mastering,
        dry_run,
        idempotency_key,
    ):
        """Measure and audition a section of an exact saved Cloud revision.

        Supports layered mixes (up to 32 fixed-time tracks, repeated assets,
        looping, speech ducking, source fades, and optional mastering audition).
        Processes full authored audio before cropping to --from/--to so
        compressor/ducking, loop phase, limiter, fade, and whole-program
        mastering state match the whole mix; no video frames render.
        Pass --solo LAYER_ID to audition one layer's post-effects signal
        ('source' or an active track ID) while still measuring every layer.
        Pass --loudness-target/--loudness-true-peak/--loudness-mode to audition
        linear or dynamic PCM mastering without mutating the revision, or
        --no-mastering to bypass saved audio_mix.mastering for before/after
        comparison. PCM audition runs before AAC encoding; delivered AAC
        loudness and true-peak acceptance are verified on rendered MP4s.

        Use --dry-run to validate the exact revision, window, optional --solo
        layer, and mastering options with zero bytes, jobs or usage
        reservations. Real submissions are self-serve on eligible accounts under
        plan allowances (inspect cloud edits capabilities or see
        /docs/cloud/roadmap for current boundaries) and return a durable job;
        poll and download with 'moviestar cloud audio inspect-show PROJECT JOB'.
        After an uncertain reply, repeat the identical command/key.
        """
        project_id, revision = ids(project_id, revision)
        from_ms = parse_result_ms(from_tc, '--from')
        to_ms = parse_result_ms(to_tc, '--to')
        if not 0 <= from_ms < to_ms:
            fail('invalid_request', 'Use a result-time window with 0 <= --from < --to.')
        if solo_layer is not None and (not isinstance(solo_layer, str) or _LAYER_ID.fullmatch(solo_layer) is None):
            fail('invalid_request', "Use 'source' or a valid track ID for --solo.")
        has_explicit_mastering = any(
            v is not None for v in (loudness_target, loudness_true_peak, loudness_mode)
        )
        if no_mastering and has_explicit_mastering:
            fail('invalid_request', '--no-mastering cannot be combined with --loudness-target, --loudness-true-peak, or --loudness-mode.')
        if solo_layer is not None and has_explicit_mastering:
            fail('invalid_request', '--solo cannot be combined with --loudness-target, --loudness-true-peak, or --loudness-mode; solo auditions an isolated pre-sum layer before mastering.')
        mastering_intent = None
        if has_explicit_mastering:
            mastering_intent = {}
            if loudness_target is not None:
                if not math.isfinite(loudness_target) or not AUDIO_MASTERING_TARGET_MIN_LUFS <= loudness_target <= AUDIO_MASTERING_TARGET_MAX_LUFS:
                    fail('invalid_request', f'--loudness-target must be a finite value between {AUDIO_MASTERING_TARGET_MIN_LUFS} and {AUDIO_MASTERING_TARGET_MAX_LUFS} LUFS.')
                mastering_intent['target_lufs'] = float(loudness_target)
            if loudness_true_peak is not None:
                if not math.isfinite(loudness_true_peak) or not AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP <= loudness_true_peak <= AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP:
                    fail('invalid_request', f'--loudness-true-peak must be a finite value between {AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP} and {AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP} dBTP.')
                mastering_intent['true_peak_dbtp'] = float(loudness_true_peak)
            if loudness_mode is not None:
                mastering_intent['mode'] = str(loudness_mode)
        if dry_run and idempotency_key is not None:
            fail('invalid_request', 'Dry-run planning creates no durable job and does not accept --idempotency-key.')
        if idempotency_key is not None and not service._KEY.fullmatch(idempotency_key):
            fail('invalid_request', 'Use a retry key containing 1–128 letters, digits, underscores or hyphens.')

        endpoint, credential = service._connection('cloud audio inspect')
        intent = {'revision_id': revision, 'from_ms': from_ms, 'to_ms': to_ms, 'profile': PROFILE}
        if solo_layer is not None:
            intent['solo_layer'] = solo_layer
        if mastering_intent is not None:
            intent['mastering'] = mastering_intent
        if no_mastering:
            intent['bypass_mastering'] = True

        if dry_run:
            url = endpoint + f'/projects/{project_id}/audio-inspections/validate'
            status, body = service._request(url, credential, payload=intent, timeout=30)
            checked(status, body)
            if (body.get('status') != 'would_process' or body.get('project_id') != project_id
                    or body.get('revision_id') != revision or body.get('measurements') is not None
                    or body.get('solo_layer') != solo_layer):
                fail('invalid_response', 'The service returned an incompatible audio inspection validation response.')
            if no_mastering and body.get('mastering') is not None:
                fail('invalid_response', 'The service returned mastering despite --no-mastering.')
            if mastering_intent is not None:
                val_mastering = body.get('mastering')
                if body.get('selection') != 'mastered_mix' or not isinstance(val_mastering, dict):
                    fail('invalid_response', 'The service returned an incompatible mastering validation response.')
                if ('target_lufs' in mastering_intent
                        and (isinstance(val_mastering.get('target_lufs'), bool)
                             or not isinstance(val_mastering.get('target_lufs'), (int, float))
                             or abs(float(val_mastering['target_lufs']) - float(mastering_intent['target_lufs'])) > 1e-3)):
                    fail('invalid_response', 'The service mastering validation target_lufs did not match the request.')
                if ('true_peak_dbtp' in mastering_intent
                        and (isinstance(val_mastering.get('true_peak_dbtp'), bool)
                             or not isinstance(val_mastering.get('true_peak_dbtp'), (int, float))
                             or abs(float(val_mastering['true_peak_dbtp']) - float(mastering_intent['true_peak_dbtp'])) > 1e-3)):
                    fail('invalid_response', 'The service mastering validation true_peak_dbtp did not match the request.')
                if 'mode' in mastering_intent and val_mastering.get('mode') != mastering_intent['mode']:
                    fail('invalid_response', 'The service mastering validation mode did not match the request.')
            elif body.get('mastering') is not None:
                val_mastering = body['mastering']
                expected_selection = 'solo_layer' if solo_layer is not None else 'mastered_mix'
                if (not isinstance(val_mastering, dict)
                        or body.get('selection') != expected_selection
                        or val_mastering.get('mode') not in AUDIO_MASTERING_MODES):
                    fail('invalid_response', 'The service returned an incompatible mastering validation response.')
            click.echo(json.dumps(body, indent=2))
            return

        url = endpoint + f'/projects/{project_id}/audio-inspections'
        try:
            with creation_request(url, credential, json.dumps(intent, sort_keys=True), idempotency_key) as pending:
                pending.save()
                status, body = service._request(url, credential, payload=intent, key=pending.key, timeout=270)
                extra_flags = []
                if solo_layer is not None:
                    extra_flags.append(f'--solo {solo_layer}')
                if loudness_target is not None:
                    extra_flags.append(f'--loudness-target {_format_cli_float(loudness_target)}')
                if loudness_true_peak is not None:
                    extra_flags.append(f'--loudness-true-peak {_format_cli_float(loudness_true_peak)}')
                if loudness_mode is not None:
                    extra_flags.append(f'--loudness-mode {loudness_mode}')
                if no_mastering:
                    extra_flags.append('--no-mastering')
                extra_suffix = (' ' + ' '.join(extra_flags)) if extra_flags else ''
                recovery = (f'moviestar cloud audio inspect {project_id} --revision {revision} '
                            f'--from {from_tc} --to {to_tc}{extra_suffix} --idempotency-key {pending.key}')
                if status not in (200, 202):
                    if status == 0 or status >= 500:
                        fail('submission_unconfirmed',
                             'The outcome is unknown. Retry this exact command/key to recover the original audio inspection job.',
                             idempotency_key=pending.key, recovery_command=recovery)
                    error = body.get('error')
                    if status == 403 and _valid_error(error) and error['code'] == 'preview_access_required' and not pending.recovering:
                        extra = {}
                        try:
                            pending.resolve()
                        except CreationStateError:
                            extra['recovery_warning'] = 'The service rejected this request as private preview, but local pending state could not be cleared.'
                        checked(status, body, **extra)
                    if isinstance(error, dict) and error.get('code') == 'idempotency_conflict':
                        checked(status, body, idempotency_key=pending.key,
                                hint='Recover the original project/revision/window/solo/mastering options/key. Use a new key only to deliberately request different work.')
                    checked(status, body, idempotency_key=pending.key, recovery_command=recovery)
                if (body.get('status') != 'accepted' or body.get('idempotency_key') != pending.key
                        or type(body.get('replayed')) is not bool
                        or not valid_audio_job(body.get('job'), project_id, revision=revision,
                                               from_ms=from_ms, to_ms=to_ms,
                                               solo_layer=solo_layer, check_solo=True,
                                               mastering=mastering_intent,
                                               bypass_mastering=no_mastering,
                                               check_mastering=True)):
                    fail('submission_unconfirmed',
                         'No matching durable receipt was confirmed. Retain this revision/window/key and retry.',
                         idempotency_key=pending.key, recovery_command=recovery)
                click.echo(json.dumps(body, indent=2))
        except (CreationBusy, CreationStateError):
            fail('request_state_unavailable', 'Preserve the existing retry key and repair local request state before retrying.')

    @audio.command('inspect-show')
    @click.argument('project_id')
    @click.argument('job_id')
    @click.option('--out-dir', type=click.Path(path_type=Path), help='Download verified section.wav and report.json into this directory; never overwrites.')
    def inspect_show(project_id, job_id, out_dir):
        """Reopen or poll a durable audio inspection job without creating work.

        When succeeded, exposes the exact revision, structured report and verified
        WAV metadata. Pass --out-dir to download section.wav and report.json after
        verifying exact byte length, WAV header and SHA-256.
        """
        project_id, job_id = ids(project_id, job_id)
        endpoint, credential = service._connection('cloud audio inspect-show')
        status, body = service._request(endpoint + f'/projects/{project_id}/audio-inspections/{job_id}', credential)
        checked(status, body)
        if (not valid_audio_job(body.get('job'), project_id, job=job_id)
                or body.get('revision_id') != body['job']['revision_id']):
            fail('invalid_response', 'Reopen the original project/job IDs; response identities were inconsistent.')
        if out_dir is None:
            click.echo(json.dumps(body, indent=2))
            return
        job = body['job']
        if job['state'] in ('failed', 'cancelled'):
            fallback = 'audio_inspection_cancelled' if job['state'] == 'cancelled' else 'audio_inspection_failed'
            fail(job.get('failure_code') or fallback,
                 'This audio inspection job ended without an artifact. Review the failure before deliberately requesting new work.',
                 job=job)
        if job['state'] != 'succeeded':
            fail('inspection_not_ready', 'Poll these same IDs until the audio inspection job succeeds.', job=job)
        saved = _save_outputs(project_id, job_id, body, out_dir, endpoint, credential)
        click.echo(json.dumps({**body, 'files_saved': True, 'saved_files': saved}, indent=2))

    @audio.command('inspect-cancel')
    @click.argument('project_id')
    @click.argument('job_id')
    def inspect_cancel(project_id, job_id):
        """Fence an unfinished audio inspection job without changing saved edits."""
        project_id, job_id = ids(project_id, job_id)
        endpoint, credential = service._connection('cloud audio inspect-cancel')
        status, body = service._request(
            endpoint + f'/projects/{project_id}/audio-inspections/{job_id}/cancel',
            credential,
            payload={},
        )
        checked(status, body)
        if not valid_audio_job(body.get('job'), project_id, job=job_id):
            fail('invalid_response', 'Reopen the same audio inspection job to confirm cancellation.')
        click.echo(json.dumps(body, indent=2))
