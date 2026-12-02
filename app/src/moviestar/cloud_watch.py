"""Durable private Cloud watch excerpts; local watch stays account-free."""
from .cloud_inspection_errors import account_error
from .source_clock import MAX_SOURCE_MS, MAX_SOURCE_SECONDS

import json
import math
import re
from urllib.parse import urlsplit
from moviestar.cloud_media_transfer import save_mp4
from moviestar.cloud_renders import _storage_target
from pathlib import Path
from urllib.request import Request, build_opener
from urllib.error import HTTPError, URLError
from http.client import HTTPException

import click
from moviestar import cloud as service
from moviestar.account import _CLIENT_MARKER, _NoRedirectHandler
from moviestar.cloud_creation_state import creation_request, CreationBusy, CreationStateError
from moviestar.timecodes import parse_timecode


def _job(body, asset, job_id=None, from_ms=None, to_ms=None):
    job = body.get('job')
    if (not isinstance(job, dict) or not isinstance(job.get('id'), str)
            or not service._UUID.fullmatch(job['id']) or job.get('asset_id') != asset
            or job.get('state') not in ('queued', 'running', 'succeeded', 'failed', 'cancelled')
            or type(job.get('from_ms')) is not int or type(job.get('to_ms')) is not int
            or not 0 <= job['from_ms'] < job['to_ms'] <= MAX_SOURCE_MS
            or ('clock' in job and job['clock'] != 'source')
            or (job_id is not None and job['id'] != job_id)
            or (from_ms is not None and (job['from_ms'], job['to_ms']) != (from_ms, to_ms))):
        service._fail('cloud watch', 'invalid_response', 'Preserve the original request key and retry; the watch outcome is uncertain.')
    # This endpoint always extracts the selected asset's original-file clock,
    # including retained jobs from services predating explicit clock metadata.
    # Project edit/result clocks are outside this API. Do not rewrite receipts.
    return {**job, 'clock': 'source'}


def _check(status, body, **fields):
    if status not in (200, 202):
        account_error('cloud watch',body,**fields)
        error = body.get('error', {})
        code = error.get('code', 'watch_unavailable') if isinstance(error, dict) else 'watch_unavailable'
        allowed = {'credential_invalid', 'not_found', 'invalid_request', 'idempotency_conflict', 'queue_busy', 'asset_not_ready', 'timestamp_out_of_range', 'unsupported_asset', 'watch_limit', 'watch_unavailable', 'artifact_unavailable', 'account_consent_required', 'account_setup_required'}
        service._fail('cloud watch', code if code in allowed else 'watch_unavailable',
                      'Retry with the same asset, range and request key. Reconnect if credentials expired.', **fields)


def register_watch_commands(cloud):
    @cloud.command('watch')
    @click.argument('asset_id')
    @click.option('--from', 'from_tc', required=True, help='Source time: seconds, M:SS, or HH:MM:SS.mmm.')
    @click.option('--to', 'to_tc', required=True, help='Exclusive end on the selected source clock.')
    @click.option('--idempotency-key', help='Retain this key on retries; generated and saved if omitted.')
    def watch(asset_id, from_tc, to_tc, idempotency_key):
        """Request a bounded excerpt of a ready Cloud video, including available audio; returns a durable job ID.

        Responses identify job.clock as "source" and job.asset_id as the
        selected file, including when that file is a saved render. Project
        trims/compositions are not applied to this asset clock.

        Retry the identical command after an uncertain reply. Use watch-show
        to poll/reopen the job and save its private MP4 after reconnecting.
        """
        command = 'cloud watch'
        try:
            times = [parse_timecode(t) for t in (from_tc, to_tc)]
            if not all(math.isfinite(t) and 0 <= t <= MAX_SOURCE_SECONDS for t in times):
                raise ValueError('Use finite timestamps at nonnegative, representable source times.')
            from_ms, to_ms = [round(t*1000) for t in times]
            if any(abs(t*1000-ms)>0.000001 for t, ms in zip(times, (from_ms, to_ms))):
                raise ValueError('Use millisecond precision.')
            if not 0 < to_ms-from_ms:
                raise ValueError('Use an increasing source range.')
        except ValueError as error:
            service._fail(command, 'invalid_request', str(error))
        if not service._UUID.fullmatch(asset_id) or (idempotency_key is not None and not service._KEY.fullmatch(idempotency_key)):
            service._fail(command, 'invalid_request', 'Use an asset UUID and a valid retry key.')
        asset_id = asset_id.lower()
        endpoint, credential = service._connection(command)
        url = endpoint.removesuffix('/account/cloud') + f'/assets/{asset_id}/watch'
        try:
            with creation_request(url, credential, f"{from_ms}:{to_ms}", idempotency_key) as pending:
                pending.save()
                status, body = service._request(url, credential, payload={'from_ms': from_ms, 'to_ms': to_ms}, key=pending.key)
                _check(status, body, idempotency_key=pending.key)
                job = _job(body, asset_id, from_ms=from_ms,to_ms=to_ms)
                if body.get('idempotency_key') != pending.key:
                    service._fail(command, 'invalid_response', 'Retry the same command to recover the watch.', idempotency_key=pending.key)
                # Keep the saved key even after success: repeated inspection reopens
                # this execution. A new key explicitly requests a fresh execution.
                click.echo(json.dumps({'command': command, 'job': job, 'idempotency_key': pending.key}, indent=2))
        except (CreationBusy, CreationStateError):
            service._fail(command, 'request_state_unavailable', 'Wait for an active request or repair local retry state while retaining its key.')

    @cloud.command('watch-show')
    @click.argument('asset_id')
    @click.argument('job_id')
    @click.option('--out', type=click.Path(path_type=Path), help='Save the completed private MP4; never overwrites an existing file.')
    def show(asset_id, job_id, out):
        """Reopen status/media using durable IDs without creating work."""
        command = 'cloud watch-show'
        if not all(service._UUID.fullmatch(i) for i in (asset_id, job_id)):
            service._fail(command, 'invalid_request', 'Use the original asset and job UUIDs.')
        asset_id, job_id = asset_id.lower(), job_id.lower()
        endpoint, credential = service._connection(command)
        url = endpoint.removesuffix('/account/cloud') + f'/assets/{asset_id}/watches/{job_id}'
        status, body = service._request(url, credential)
        _check(status, body)
        job = _job(body, asset_id, job_id)
        result = {'command': command, 'job': job}
        if out is not None:
            if job['state'] != 'succeeded':
                service._fail(command, 'result_not_ready', 'Poll these same IDs until the watch succeeds.', job=job)
            if job.get('artifact_available') is False:
                service._fail(command, 'artifact_unavailable', 'The saved result remains, but its private media is unavailable. Reopening never extracts again; use a new request key only to request new work.', job=job)
            metadata = job.get('result')
            expected_bytes = metadata.get('file_size_bytes') if isinstance(metadata, dict) else None
            if type(expected_bytes) is not int or not 12 <= expected_bytes <= MAX_SOURCE_MS:
                service._fail(command, 'invalid_response', 'The saved result has no valid media length. Reopen these same IDs; no new extraction is scheduled.', job=job)
            req = Request(url+'/media', headers={'Authorization': 'Bearer '+credential, 'x-moviestar-client': _CLIENT_MARKER, 'Accept': 'video/mp4'})
            try:
                digest=metadata.get('sha256')
                if digest is not None and (not isinstance(digest,str) or not re.fullmatch('[a-f0-9]{64}',digest)):
                    raise ValueError('Invalid retained media hash')
                opener=build_opener(_NoRedirectHandler())
                try:
                    response=opener.open(req,timeout=30)
                except HTTPError as redirect:
                    location=redirect.headers.get('Location')
                    allowed=(redirect.code==303 and digest is not None and location
                             and _storage_target(urlsplit(location),urlsplit(endpoint))
                             and redirect.headers.get('X-Moviestar-Media-Bytes')==str(expected_bytes)
                             and redirect.headers.get('X-Moviestar-Media-Sha256')==digest)
                    redirect.close()
                    if not allowed:raise ValueError('Invalid private media handoff') from None
                    # Only the first-party request receives the account credential.
                    # Storage gets its short-lived URL and no forwarded headers.
                    response=opener.open(Request(location),timeout=60)
                with response:
                    result['out']=save_mp4(response,out,expected_bytes,digest)
                result['file_saved']=True
            except HTTPError as error:
                service._fail(command, 'artifact_unavailable' if error.code == 410 else 'media_unavailable', 'Reopen these same IDs with current credentials; no new extraction is scheduled. Expired retained media needs an explicit new request key.')
            except FileExistsError:
                service._fail(command, 'output_exists', 'Choose a new output filename and retry these same IDs; the existing file is unchanged and no new extraction is scheduled.', job=job)
            except (URLError, HTTPException, OSError, ValueError):
                service._fail(command, 'media_unavailable', 'The media transfer could not be completed or saved. Retry these same IDs; the server result is retained and no new extraction is scheduled.')
        click.echo(json.dumps(result, indent=2))
