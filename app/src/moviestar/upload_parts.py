"""Bounded storage transfers for account-admitted originals of any file size."""
from http.client import HTTPException
import os
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from moviestar.account import _NoRedirectHandler


def multipart_parts(grant, size, origin=None):
    # Import here: the legacy upload client also consumes this module.
    from moviestar.upload import _safe_signed_url
    if (not isinstance(grant, dict) or grant.get('method') != 'MULTIPART'
            or not isinstance(grant.get('parts'), list) or not 1 <= len(grant['parts']) <= 10000):
        raise ValueError('Invalid multipart grant')
    offset = 0
    for i, part in enumerate(grant['parts']):
        if (not isinstance(part, dict) or type(part.get('number')) is not int or part['number'] != i+1
                or ('completed' in part and type(part['completed']) is not bool)
                or type(part.get('offset')) is not int or part['offset'] != offset
                or type(part.get('size_bytes')) is not int or not 1 <= part['size_bytes'] <= 5*1024**3
                or not _safe_signed_url(part.get('url')) or part.get('headers') != {'Content-Length': str(part['size_bytes'])}):
            raise ValueError('Invalid multipart part')
        if origin is not None:
            from urllib.parse import urlsplit
            from moviestar.download import _origin
            target=urlsplit(part['url'])
            if (target.scheme=='http' and _origin(part['url'])!=_origin(origin)) or (target.scheme=='https' and target.port not in {None,443}):
                raise ValueError('Invalid multipart origin')
        offset += part['size_bytes']
        if offset > size:
            raise ValueError('Invalid multipart size')
    if offset != size:
        raise ValueError('Incomplete multipart size')
    return grant['parts']


class _PartStream:
    def __init__(self, stream, size):
        self.stream, self.remaining = stream, size

    def read(self, size=-1):
        if not self.remaining:
            return b''
        # HTTP implementations may ask for an unbounded read. Never buffer a
        # whole part, and never consume bytes belonging to the next part.
        block = self.stream.read(min(self.remaining, size if size >= 0 else 1024*1024))
        if not block:
            raise OSError('Original changed during transfer')
        self.remaining -= len(block)
        return block


def put_parts(parts, stream, cancelled=None):
    """Retry a failed range without changing the ordered original/hash stream."""
    try:
        for part in parts:
            start = stream.tell()
            if part.get('completed'):
                body = _PartStream(stream, part['size_bytes'])
                while body.read(1024*1024):
                    pass
                continue
            for attempt in range(4):
                if cancelled is not None and cancelled.is_set():
                    return 0
                if attempt:
                    stream.seek(start)
                    time.sleep(0.5*2**(attempt-1)*(0.5+random.random()))
                body = _PartStream(stream, part['size_bytes'])
                request = Request(part['url'], method='PUT', headers=part['headers'], data=body)
                code = 0
                try:
                    try:
                        response = build_opener(_NoRedirectHandler()).open(request, timeout=900)
                    except HTTPError as error:
                        response = error
                    with response:
                        code = response.status
                    if 200 <= code < 300 and not body.remaining:
                        break
                except (URLError, HTTPException, OSError):
                    code = 0
                if attempt == 3 or code not in {0,408,425,429} and code < 500:
                    return code if not 200 <= code < 300 else 0
        return 200
    except (URLError, HTTPException, OSError):
        return 0


def put_file_parts(parts, file, size):
    """At most three independent range streams; completed parts stay on R2."""
    try:
        before = file.stat()
        stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        if before.st_size != size:
            return 0
        cancelled = Event()
        def transfer(part):
            if cancelled.is_set():
                return 0
            with file.open('rb') as stream:
                current = os.fstat(stream.fileno())
                if stamp != (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns):
                    cancelled.set()
                    return 0
                stream.seek(part['offset'])
                code = put_parts([part], stream, cancelled)
                current = os.fstat(stream.fileno())
                if stamp != (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,current.st_ctime_ns):
                    cancelled.set()
                    return 0
                if not 200 <= code < 300:
                    cancelled.set()
                return code
        pending = [p for p in parts if not p.get('completed')]
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(transfer, pending))
        return next((code for code in results if not 200 <= code < 300), 200)
    except OSError:
        return 0


# A 25 GB account can receive ~746 signed 32 MiB ranges. Ordinary replies keep
# their existing 64 KiB contract; only multipart instruction lists get more room.
UPLOAD_RESPONSE_BYTES = 2*1024*1024


def decode_upload_json(raw):
    if len(raw) > UPLOAD_RESPONSE_BYTES:
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return {}
    if not isinstance(body, dict):
        return {}
    if len(raw) > 65536:
        upload = body.get('upload')
        if (not isinstance(upload, dict) or upload.get('method') != 'MULTIPART'
                or not isinstance(upload.get('parts'), list) or not 1 <= len(upload['parts']) <= 1000):
            return {}
    return body
