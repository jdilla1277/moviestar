"""Durable Cloud asset screenshots; local screenshot stays account-free."""
from .cloud_inspection_errors import account_error
from .ocr import OCR_DEFAULT_LANGUAGE, SCREENSHOT_BATCH_MAX_TIMESTAMPS
from .source_clock import MAX_SOURCE_MS, MAX_SOURCE_SECONDS

import json
import math
import re
from pathlib import Path
from urllib.request import Request, build_opener
from urllib.error import HTTPError, URLError
from http.client import HTTPException

import click
from moviestar import cloud as service
from moviestar.account import _CLIENT_MARKER, _NoRedirectHandler
from moviestar.cloud_creation_state import creation_request, CreationBusy, CreationStateError
from moviestar.timecodes import parse_timecode

_OCR_LANG = re.compile(r'^[a-z]{2,8}(?:_[a-zA-Z0-9]{1,8})*$')
_SRT_COMMA_TIMECODE = re.compile(r'^\s*\d{1,2}:\d{2}:\d{2},\d{3}\s*$')


def _parse_at_ms(raw_at):
    tokens = []
    for item in raw_at:
        raw = str(item)
        if _SRT_COMMA_TIMECODE.match(raw):
            raise ValueError("Comma milliseconds (SRT format) are not supported; use '.' instead of ',' (e.g. 00:00:01.250).")
        for part in raw.split(','):
            stripped = part.strip()
            if stripped:
                tokens.append(stripped)
    if not tokens:
        raise ValueError('Provide at least one timestamp with --at.')
    if len(tokens) > SCREENSHOT_BATCH_MAX_TIMESTAMPS:
        raise ValueError(f'At most {SCREENSHOT_BATCH_MAX_TIMESTAMPS} timestamps per screenshot request.')
    parsed = []
    for token in tokens:
        seconds = parse_timecode(token)
        if not math.isfinite(seconds) or seconds < 0 or seconds > MAX_SOURCE_SECONDS:
            raise ValueError('Timestamp must be at nonnegative, representable source times.')
        at_ms = round(seconds * 1000)
        if abs(seconds * 1000 - at_ms) > 0.000001:
            raise ValueError('Use millisecond precision.')
        parsed.append(at_ms)
    return parsed


def _job(body, asset, job_id=None, at_ms=None, at_ms_list=None):
    job = body.get('job')
    if (not isinstance(job, dict) or not isinstance(job.get('id'), str)
            or not service._UUID.fullmatch(job['id']) or job.get('asset_id') != asset
            or job.get('state') not in ('queued', 'running', 'succeeded', 'failed', 'cancelled')
            or type(job.get('at_ms')) is not int or not 0 <= job['at_ms'] <= MAX_SOURCE_MS
            or (job_id is not None and job['id'] != job_id)
            or (at_ms is not None and job['at_ms'] != at_ms)):
        service._fail('cloud screenshot', 'invalid_response', 'Preserve the original request key and retry; the screenshot outcome is uncertain.')
    returned_list = job.get('at_ms_list')
    if returned_list is not None:
        if (not isinstance(returned_list, list) or not 1 <= len(returned_list) <= SCREENSHOT_BATCH_MAX_TIMESTAMPS
                or any(type(v) is not int or not 0 <= v <= MAX_SOURCE_MS for v in returned_list)):
            service._fail('cloud screenshot', 'invalid_response', 'Preserve the original request key and retry; the screenshot outcome is uncertain.')
    if at_ms_list is not None and returned_list != at_ms_list:
        service._fail('cloud screenshot', 'invalid_response', 'Preserve the original request key and retry; the screenshot outcome is uncertain.')
    return job


def _check(status, body, **fields):
    if status not in (200, 202):
        account_error('cloud screenshot', body, **fields)
        error = body.get('error', {})
        code = error.get('code', 'screenshot_unavailable') if isinstance(error, dict) else 'screenshot_unavailable'
        allowed = {'credential_invalid', 'not_found', 'invalid_request', 'idempotency_conflict', 'queue_busy', 'asset_not_ready', 'timestamp_out_of_range', 'unsupported_asset', 'screenshot_limit', 'ocr_unavailable', 'screenshot_unavailable'}
        service._fail('cloud screenshot', code if code in allowed else 'screenshot_unavailable',
                      'Retry with the same asset, timestamp and request key. Reconnect if credentials expired.', **fields)


def _download_jpeg(url, credential):
    req = Request(url, headers={'Authorization': 'Bearer ' + credential, 'x-moviestar-client': _CLIENT_MARKER, 'Accept': 'image/jpeg'})
    with build_opener(_NoRedirectHandler()).open(req, timeout=30) as response:
        if response.status != 200 or response.headers.get_content_type() != 'image/jpeg':
            raise ValueError('Invalid image response')
        image = response.read(1048577)
    if len(image) > 1048576 or not image.startswith(b'\xff\xd8') or not image.endswith(b'\xff\xd9'):
        raise ValueError('Invalid image')
    return image


def register_screenshot_commands(cloud):
    @cloud.command('screenshot')
    @click.argument('asset_id')
    @click.option('--at', 'at_values', required=True, multiple=True, help='Seconds, M:SS, or HH:MM:SS.mmm; millisecond precision. Repeat or comma-separate up to 24 timestamps.')
    @click.option('--ocr', is_flag=True, help='Run opt-in Tesseract OCR and return grouped lines/blocks, words, normalized boxes (0-1), and confidence.')
    @click.option('--ocr-boxed', 'ocr_boxed', is_flag=True, help='Implies --ocr and replaces each clean image with a boxed/annotated image (1 image per frame).')
    @click.option('--ocr-language', 'ocr_language', default=None, help='Optional Tesseract language code (requires --ocr or --ocr-boxed; default eng).')
    @click.option('--idempotency-key', help='Retain this key on retries; generated and saved if omitted.')
    def screenshot(asset_id, at_values, ocr, ocr_boxed, ocr_language, idempotency_key):
        """Request one frame or a batch of up to 24 frames of a ready Cloud video.

        Retry the identical command after an uncertain reply. Use screenshot-show
        to poll/reopen the job and save private JPEG(s) after reconnecting.
        """
        command = 'cloud screenshot'
        try:
            timestamps = _parse_at_ms(at_values)
        except ValueError as error:
            service._fail(command, 'invalid_request', str(error))
        ocr_enabled = bool(ocr or ocr_boxed)
        if ocr_language is not None:
            if not ocr_enabled or not _OCR_LANG.fullmatch(ocr_language):
                service._fail(command, 'invalid_request', 'Provide a valid --ocr-language code together with --ocr or --ocr-boxed.')
        if not service._UUID.fullmatch(asset_id) or (idempotency_key is not None and not service._KEY.fullmatch(idempotency_key)):
            service._fail(command, 'invalid_request', 'Use an asset UUID and a valid retry key.')
        asset_id = asset_id.lower()
        endpoint, credential = service._connection(command)
        url = endpoint.removesuffix('/account/cloud') + f'/assets/{asset_id}/screenshot'
        is_batch = len(timestamps) > 1
        payload = {'at_ms_list': timestamps} if is_batch else {'at_ms': timestamps[0]}
        if ocr_enabled:
            payload['ocr'] = True
            if ocr_boxed:
                payload['ocr_boxed'] = True
            if ocr_language is not None and ocr_language != OCR_DEFAULT_LANGUAGE:
                payload['ocr_language'] = ocr_language
        fingerprint = (
            str(timestamps[0])
            if not is_batch and not ocr_enabled
            else json.dumps(payload, sort_keys=True)
        )
        try:
            with creation_request(url, credential, fingerprint, idempotency_key) as pending:
                pending.save()
                status, body = service._request(url, credential, payload=payload, key=pending.key)
                _check(status, body, idempotency_key=pending.key)
                job = _job(
                    body,
                    asset_id,
                    at_ms=timestamps[0],
                    at_ms_list=timestamps if is_batch else None,
                )
                if body.get('idempotency_key') != pending.key:
                    service._fail(command, 'invalid_response', 'Retry the same command to recover the screenshot.', idempotency_key=pending.key)
                # Keep the saved key even after success: repeated inspection reopens
                # this execution. A new key explicitly requests a fresh execution.
                click.echo(json.dumps({'command': command, 'job': job, 'idempotency_key': pending.key}, indent=2))
        except (CreationBusy, CreationStateError):
            service._fail(command, 'request_state_unavailable', 'Wait for an active request or repair local retry state while retaining its key.')

    @cloud.command('screenshot-show')
    @click.argument('asset_id')
    @click.argument('job_id')
    @click.option('--out', type=click.Path(path_type=Path), help='Save a completed single-frame private JPEG; never overwrites an existing file.')
    @click.option('--out-dir', 'out_dir', type=click.Path(path_type=Path), help='Save completed batch (or single) private JPEGs; existing differing files are never overwritten.')
    @click.option('--start-index', 'start_index', default=0, type=click.IntRange(0, SCREENSHOT_BATCH_MAX_TIMESTAMPS - 1), help='Read batch metadata starting at this frame index; no new work.')
    def show(asset_id, job_id, out, out_dir, start_index):
        """Reopen status/image(s) using durable IDs without creating work."""
        command = 'cloud screenshot-show'
        if out is not None and out_dir is not None:
            service._fail(command, 'invalid_request', 'Use either --out (single frame) or --out-dir (batch), not both.')
        if not all(service._UUID.fullmatch(i) for i in (asset_id, job_id)):
            service._fail(command, 'invalid_request', 'Use the original asset and job UUIDs.')
        asset_id, job_id = asset_id.lower(), job_id.lower()
        endpoint, credential = service._connection(command)
        url = endpoint.removesuffix('/account/cloud') + f'/assets/{asset_id}/screenshots/{job_id}'
        status, body = service._request(url + (f'?start_index={start_index}' if start_index else ''), credential)
        _check(status, body)
        job = _job(body, asset_id, job_id)
        is_batch = isinstance(job.get('at_ms_list'), list)
        result = {'command': command, 'job': job}
        if out is not None:
            if is_batch:
                service._fail(command, 'invalid_request', 'Multi-timestamp screenshot jobs require --out-dir instead of --out.', job=job)
            if job['state'] != 'succeeded':
                service._fail(command, 'result_not_ready', 'Poll these same IDs until the screenshot succeeds.', job=job)
            try:
                image = _download_jpeg(url + '/image', credential)
                with out.open('xb') as output:
                    output.write(image)
                result['out'] = str(out.resolve())
            except (HTTPError, URLError, HTTPException, OSError, ValueError):
                service._fail(command, 'image_unavailable', 'Choose a new output filename and retry these same IDs; the server result is retained.')
        elif out_dir is not None:
            if job['state'] != 'succeeded':
                service._fail(command, 'result_not_ready', 'Poll these same IDs until the screenshot succeeds.', job=job)
            saved = []
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                if not is_batch:
                    image = _download_jpeg(url + '/image', credential)
                    path = out_dir / f"screenshot_00_{job['at_ms']}ms.jpg"
                    if path.exists() or path.is_symlink():
                        if path.is_symlink() or path.stat().st_size != len(image) or path.read_bytes() != image:
                            raise ValueError('Existing output differs')
                    else:
                        with path.open('xb') as output:
                            output.write(image)
                    saved.append({'index': 0, 'at_ms': job['at_ms'], 'path': str(path.resolve())})
                else:
                    current_job = job
                    while True:
                        frames = current_job.get('result', {}).get('frames')
                        if not isinstance(frames, list):
                            raise ValueError('Invalid batch frames metadata')
                        for frame in frames:
                            idx = frame['index']
                            at_ms = frame['at_ms']
                            image = _download_jpeg(url + f'/images/{idx}', credential)
                            if len(image) != frame['file_size_bytes']:
                                raise ValueError('Invalid image bytes')
                            path = out_dir / f'screenshot_{idx:02d}_{at_ms}ms.jpg'
                            if path.exists() or path.is_symlink():
                                if path.is_symlink() or path.stat().st_size != len(image) or path.read_bytes() != image:
                                    raise ValueError('Existing output differs')
                            else:
                                with path.open('xb') as output:
                                    output.write(image)
                            entry = {'index': idx, 'at_ms': at_ms, 'path': str(path.resolve())}
                            if 'image_mode' in frame:
                                entry['image_mode'] = frame['image_mode']
                            saved.append(entry)
                        next_index = current_job.get('result', {}).get('frame_page', {}).get('next_index')
                        if next_index is None:
                            break
                        p_status, p_body = service._request(url + f'?start_index={next_index}', credential)
                        _check(p_status, p_body)
                        current_job = _job(p_body, asset_id, job_id)
                        if current_job.get('state') != 'succeeded':
                            raise ValueError('Changed retained batch screenshot')
            except (HTTPError, URLError, HTTPException, OSError, ValueError, KeyError, TypeError):
                service._fail(command, 'image_unavailable', 'Retained server result and completed local files are safe. Retry these IDs; use a new folder if existing files differ.', job=job, saved=saved)
            result['saved'] = saved
        click.echo(json.dumps(result, indent=2))
