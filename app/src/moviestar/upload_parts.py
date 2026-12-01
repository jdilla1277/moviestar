"""Bounded storage transfers for account-admitted originals of any file size."""
from http.client import HTTPException
import os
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


def put_parts(parts, stream):
    """Upload already validated instructions; the service verifies completion."""
    try:
        for part in parts:
            body = _PartStream(stream, part['size_bytes'])
            request = Request(part['url'], method='PUT', headers=part['headers'], data=body)
            try:
                response = build_opener(_NoRedirectHandler()).open(request, timeout=900)
            except HTTPError as error:
                response = error
            with response:
                if not 200 <= response.status < 300:
                    return response.status
            if body.remaining:
                return 0
        return 200
    except (URLError, HTTPException, OSError):
        return 0


def put_file_parts(parts, file, size):
    """Keep file-open/size failures inside the caller's retryable transfer flow."""
    try:
        with file.open('rb') as stream:
            if os.fstat(stream.fileno()).st_size != size:
                return 0
            return put_parts(parts, stream)
    except OSError:
        return 0
