"""Stream private media into an atomic, non-overwriting verified local file."""
import hashlib
import os
from pathlib import Path
import tempfile


def save_mp4(response, out, expected_bytes, expected_sha256=None):
    target=out.expanduser().absolute()
    if os.path.lexists(target):
        raise FileExistsError(str(target))
    if not target.parent.is_dir():
        raise OSError('Missing output directory')
    temporary=None
    try:
        fd,name=tempfile.mkstemp(prefix='.moviestar-',suffix='.part',dir=target.parent)
        temporary=Path(name)
        with os.fdopen(fd,'wb') as output:
            if response.status!=200 or response.headers.get_content_type()!='video/mp4':
                raise ValueError('Unexpected media response')
            length=response.headers.get('Content-Length')
            if length is not None and length!=str(expected_bytes):
                raise ValueError('Unexpected media length')
            digest=hashlib.sha256();size=0;prefix=b''
            while part:=response.read(65536):
                size+=len(part)
                if size>expected_bytes:
                    raise ValueError('Oversized media')
                if len(prefix)<12:prefix=(prefix+part)[:12]
                digest.update(part);output.write(part)
            if (size!=expected_bytes or prefix[4:8]!=b'ftyp'
                    or expected_sha256 is not None and digest.hexdigest()!=expected_sha256):
                raise ValueError('Media integrity mismatch')
            output.flush();os.fsync(output.fileno())
        os.link(temporary,target)
    finally:
        if temporary is not None:
            try:temporary.unlink(missing_ok=True)
            except OSError:pass  # A leftover private part does not invalidate a verified published file.
    return str(target)
