"""Durable dense Cloud video inspection, without a local media dependency."""
from .cloud_inspection_errors import account_error
from .ocr import OCR_DEFAULT_LANGUAGE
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
from moviestar.timecodes import parse_timecode, format_timecode

COMMAND = 'cloud inspect'
_OCR_LANG = re.compile(r'^[a-z]{2,8}(?:_[a-zA-Z0-9]{1,8})*$')

def _fail(code, hint, **fields):
    service._fail(COMMAND, code, hint, **fields)

def _milliseconds(value):
    seconds = parse_timecode(value)
    if not math.isfinite(seconds) or not 0 <= seconds <= MAX_SOURCE_SECONDS:
        raise ValueError('Use a finite source time at nonnegative, representable source times.')
    ms = round(seconds * 1000)
    if abs(seconds * 1000 - ms) > 0.000001:
        raise ValueError('Use millisecond precision.')
    return ms

def _check(status, body, **fields):
    if status not in (200, 202):
        account_error('cloud inspect',body,**fields)
        error = body.get('error', {})
        code = error.get('code') if isinstance(error, dict) else None
        allowed = {'credential_invalid', 'account_setup_required', 'account_consent_required', 'not_found', 'invalid_request', 'idempotency_conflict', 'queue_busy', 'asset_not_ready', 'range_out_of_bounds', 'unsupported_asset', 'inspect_limit', 'ocr_unavailable', 'inspect_unavailable'}
        _fail(code if code in allowed else 'inspect_unavailable',
              'Retain the asset, range, options, and request key. Retry after service recovery; reconnect if authorization expired.', **fields)

def _job(body, asset, job_id=None, options=None):
    job = body.get('job')
    if (not isinstance(job, dict) or not isinstance(job.get('id'), str)
            or not service._UUID.fullmatch(job['id']) or job.get('asset_id') != asset
            or job.get('state') not in ('queued', 'running', 'succeeded', 'failed', 'cancelled')
            or (job_id is not None and job['id'] != job_id)
            or (options is not None and job.get('options') != options)):
        _fail('invalid_response', 'Preserve the original request key and job IDs; the inspection outcome is uncertain.')
    return job

def _frames(job):
    """Validate the entire manifest before creating files or making image reads."""
    try:
        result, options = job['result'], job['options']
        frames = result['thumbnails']
        page=result.get('frame_page')
        first=page['from_index'] if page is not None else 0
        total=page['total'] if page is not None else len(frames)
        if type(first) is not int or type(total) is not int or not 0<=first<=total:
            raise ValueError()
        if page is not None and (page['returned_count']!=len(frames) or page['next_index']!=(first+len(frames) if first+len(frames)<total else None)):
            raise ValueError()
        start, end, interval, width = (options[k] for k in ('from_ms', 'to_ms', 'interval_ms', 'width'))
        if not all(type(v) is int for v in (start, end, interval, width)):
            raise ValueError()
        if not (0 <= start < end <= MAX_SOURCE_MS and 1 <= interval <= end-start
                and 16 <= width <= 640):
            raise ValueError()
        if (not isinstance(frames, list) or len(frames) > 240
                or result['mode'] != 'visual_inspect' or result['range'] != {'from_ms': start, 'to_ms': end}
                or result['sampling']['returned_frames'] != total or total>math.ceil((end-start)/interval) or first+len(frames)>total
                or result['sampling']['interval_ms'] != interval or result['sampling']['scale_width'] != width):
            raise ValueError()
        basis = result['sampling'].get('time_basis', 'nominal_source_time')
        if basis not in ('nominal_source_time', 'decoded_source_time'):
            raise ValueError()
        decoded = basis == 'decoded_source_time'
        if not decoded and result['sampling'].get('strategy') not in (None, 'local_inspect_fps'):
            raise ValueError()
        if decoded and result['sampling'].get('strategy') != 'source_frame_at_or_before':
            raise ValueError()
        previous = -1
        for index, frame in enumerate(frames,first):
            requested = frame.get('requested_at_ms') if decoded else frame['at_ms']
            if (frame['index'] != index or type(requested) is not int or requested != start + index*interval or requested >= end
                    or type(frame['at_ms']) is not int or not 0 <= frame['at_ms'] <= MAX_SOURCE_MS or frame['at_ms'] < previous
                    or (not decoded and 'requested_at_ms' in frame)
                    or (decoded and frame.get('timecode') != format_timecode(frame['at_ms']/1000)['text'])
                    or frame['width'] != width or frame['mime_type'] != 'image/jpeg'
                    or type(frame['file_size_bytes']) is not int or not 4 <= frame['file_size_bytes'] <= 262144):
                raise ValueError()
            previous = frame['at_ms']
        return frames
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        _fail('invalid_response', 'Inspection image metadata is invalid. Reopen these same IDs after service recovery.')

def register_inspect_commands(cloud):
    @cloud.command('inspect')
    @click.argument('asset_id')
    @click.option('--from', 'from_tc', required=True, help='Original-source start: seconds, M:SS, or H:MM:SS.mmm.')
    @click.option('--to', 'to_tc', required=True, help='Exclusive original-source end.')
    @click.option('--interval', default='0.5', show_default=True, help='Seconds between frames; large collections are returned in pages.')
    @click.option('--width', default=640, type=click.IntRange(16, 640), show_default=True, help='Thumbnail width in pixels.')
    @click.option('--ocr', is_flag=True, help='Run opt-in Tesseract OCR at readable resolution (up to 1920px) before downscaling thumbnails.')
    @click.option('--ocr-boxed', 'ocr_boxed', is_flag=True, help='Implies --ocr and replaces each clean thumbnail with a boxed/annotated thumbnail (1 image per frame).')
    @click.option('--ocr-language', 'ocr_language', default=None, help='Optional Tesseract language code (requires --ocr or --ocr-boxed; default eng).')
    @click.option('--idempotency-key', help='Retain this key for retries; generated and saved when omitted.')
    def inspect(asset_id, from_tc, to_tc, interval, width, ocr, ocr_boxed, ocr_language, idempotency_key):
        """Request sampled frames for a section of a ready Cloud video.

        Returns a durable job immediately. Poll/reopen with inspect-show; add
        --out-dir there to save the private JPEGs. No local video, FFmpeg,
        transcription, or editing workspace is needed. Local inspect stays local.
        """
        try:
            start, end, step = map(_milliseconds, (from_tc, to_tc, interval))
            if not (0 <= start < end <= MAX_SOURCE_MS and 1 <= step <= end-start):
                raise ValueError('Use an increasing source range and a positive sample interval.')
        except ValueError as error:
            _fail('invalid_request', str(error))
        ocr_enabled = bool(ocr or ocr_boxed)
        if ocr_language is not None:
            if not ocr_enabled or not _OCR_LANG.fullmatch(ocr_language):
                _fail('invalid_request', 'Provide a valid --ocr-language code together with --ocr or --ocr-boxed.')
        if not service._UUID.fullmatch(asset_id) or (idempotency_key is not None and not service._KEY.fullmatch(idempotency_key)):
            _fail('invalid_request', 'Use an asset UUID and valid retry key.')
        asset_id = asset_id.lower()
        endpoint, credential = service._connection(COMMAND)
        url = endpoint.removesuffix('/account/cloud') + f'/assets/{asset_id}/inspect'
        options = {'from_ms': start, 'to_ms': end, 'interval_ms': step, 'width': width}
        if ocr_enabled:
            options['ocr'] = True
            options['ocr_boxed'] = bool(ocr_boxed)
            options['ocr_language'] = ocr_language or OCR_DEFAULT_LANGUAGE
        try:
            with creation_request(url, credential, json.dumps(options, sort_keys=True), idempotency_key) as pending:
                pending.save()
                status, body = service._request(url, credential, payload=options, key=pending.key)
                _check(status, body, idempotency_key=pending.key)
                job = _job(body, asset_id, options=options)
                if body.get('idempotency_key') != pending.key:
                    _fail('invalid_response', 'Retry the identical request to recover its job.', idempotency_key=pending.key)
                click.echo(json.dumps({'command': COMMAND, 'job': job, 'idempotency_key': pending.key,
                                       'hint': f"Reopen without new work: moviestar cloud inspect-show {asset_id} {job['id']}"}, indent=2))
        except (CreationBusy, CreationStateError):
            _fail('request_state_unavailable', 'Wait for the active request, retaining its retry key.')

    @cloud.command('inspect-show')
    @click.argument('asset_id')
    @click.argument('job_id')
    @click.option('--out-dir', type=click.Path(path_type=Path), help='Save private timestamped JPEGs; existing different files are never overwritten.')
    @click.option('--start-index',default=0,type=click.IntRange(0,2147483646),help='Read metadata starting at this retained frame index; no new work.')
    def show(asset_id, job_id, out_dir, start_index):
        """Read a retained job and optionally save all its completed frames.

        Repeat these same IDs after reconnecting. An interrupted download can
        resume in the same folder; completed identical files are preserved.
        """
        if not all(service._UUID.fullmatch(i) for i in (asset_id, job_id)):
            _fail('invalid_request', 'Use the original asset and job UUIDs.')
        asset_id, job_id = asset_id.lower(), job_id.lower()
        endpoint, credential = service._connection(COMMAND)
        url = endpoint.removesuffix('/account/cloud') + f'/assets/{asset_id}/inspections/{job_id}'
        status, body = service._request(url+(f'?start_index={start_index}' if start_index else ''), credential)
        _check(status, body)
        job = _job(body, asset_id, job_id)
        result = {'command': 'cloud inspect-show', 'job': job}
        if out_dir is not None:
            if job['state'] != 'succeeded':
                _fail('result_not_ready', 'Poll the same IDs until the inspection succeeds.', job=job)
            frames = _frames(job)
            saved = []
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                while True:
                    for frame in frames:
                        request = Request(url + f"/images/{frame['index']}", headers={'Authorization': 'Bearer '+credential, 'x-moviestar-client': _CLIENT_MARKER, 'Accept': 'image/jpeg'})
                        with build_opener(_NoRedirectHandler()).open(request, timeout=30) as response:
                            if response.status != 200 or response.headers.get_content_type() != 'image/jpeg':
                                raise ValueError('Invalid image response')
                            image = response.read(262145)
                        if len(image) != frame['file_size_bytes'] or not image.startswith(b'\xff\xd8') or not image.endswith(b'\xff\xd9'):
                            raise ValueError('Invalid image bytes')
                        path = out_dir / f"inspect_{frame['index']:04d}_{frame['at_ms']}ms.jpg"
                        if path.exists() or path.is_symlink():
                            if path.is_symlink() or path.stat().st_size != len(image) or path.read_bytes() != image:
                                raise ValueError('Existing output differs')
                        else:
                            with path.open('xb') as output:
                                output.write(image)
                        saved.append({'index': frame['index'], 'at_ms': frame['at_ms'],
                                      **({'requested_at_ms': frame['requested_at_ms']} if 'requested_at_ms' in frame else {}),
                                      **({'image_mode': frame['image_mode']} if 'image_mode' in frame else {}),
                                      'time_basis': job['result']['sampling'].get('time_basis', 'nominal_source_time'),
                                      'path': str(path.resolve())})
                    next_index=job['result'].get('frame_page',{}).get('next_index')
                    if next_index is None:break
                    status,page_body=service._request(url+f'?start_index={next_index}',credential)
                    _check(status,page_body)
                    page_job=_job(page_body,asset_id,job_id,job['options'])
                    if (page_job.get('state')!='succeeded' or page_job.get('result',{}).get('sampling')!=job['result']['sampling']
                            or page_job.get('result',{}).get('frame_page',{}).get('from_index')!=next_index):
                        raise ValueError('Changed retained frame collection')
                    frames=_frames(page_job)
                    if not frames:raise ValueError('Empty continuation page')
                    job=page_job
            except (HTTPError, URLError, HTTPException, OSError, ValueError):
                _fail('images_unavailable', 'Retained server result and completed local files are safe. Retry these IDs; use a new folder if existing files differ.', job=job, saved=saved)
            result['saved'] = saved
        click.echo(json.dumps(result, indent=2))
