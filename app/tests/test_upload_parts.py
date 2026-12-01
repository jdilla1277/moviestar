import io

import pytest

from moviestar.upload_parts import multipart_parts, put_parts


def grant():
    return {'method':'MULTIPART','parts':[
        {'number':1,'offset':0,'size_bytes':3,'url':'https://test.r2.cloudflarestorage.com/a?part=1','headers':{'Content-Length':'3'}},
        {'number':2,'offset':3,'size_bytes':2,'url':'https://test.r2.cloudflarestorage.com/a?part=2','headers':{'Content-Length':'2'}}]}


def test_streams_exact_reserved_ranges_without_credentials_or_loading_the_file(monkeypatch):
    sent=[]
    class Reply:
        status=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
    class Opener:
        def open(self,request,timeout):
            payload=b''
            while chunk:=request.data.read(2):payload+=chunk
            sent.append((request.full_url,dict(request.header_items()),payload))
            return Reply()
    monkeypatch.setattr('moviestar.upload_parts.build_opener',lambda *args:Opener())
    parts=multipart_parts(grant(),5)
    assert put_parts(parts,io.BytesIO(b'abcde'))==200
    assert [s[2] for s in sent]==[b'abc',b'de']
    assert all(set(s[1])=={'Content-length'} for s in sent)


@pytest.mark.parametrize('change',[
    lambda g:g['parts'][0].update(offset=1),lambda g:g['parts'][1].update(size_bytes=3),
    lambda g:g['parts'][0].update(url='https://evil.invalid/a'),
    lambda g:g['parts'][0]['headers'].update(Authorization='secret'),
    lambda g:g['parts'][0].update(size_bytes=True),lambda g:g['parts'].reverse()])
def test_rejects_all_invalid_part_instructions_before_any_transfer(change):
    value=grant();change(value)
    with pytest.raises(ValueError):multipart_parts(value,5)
