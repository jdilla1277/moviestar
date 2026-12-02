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


def test_retries_only_failed_ranges_and_skips_provider_confirmed_parts(monkeypatch):
    sent=[]
    class Reply:
        def __init__(self,status):self.status=status
        def __enter__(self):return self
        def __exit__(self,*args):pass
    class Opener:
        def open(self,request,timeout):
            sent.append(request.data.read())
            return Reply(503 if len(sent)==1 else 200)
    monkeypatch.setattr('moviestar.upload_parts.build_opener',lambda *args:Opener())
    monkeypatch.setattr('time.sleep',lambda _:None)
    parts=grant()['parts'];parts[0]['completed']=True
    assert put_parts(parts,io.BytesIO(b'abcde'))==200
    assert sent==[b'de',b'de']


def test_completed_flag_must_be_boolean():
    value=grant();value['parts'][0]['completed']='yes'
    with pytest.raises(ValueError):multipart_parts(value,5)


def test_file_ranges_run_with_bounded_parallelism_and_resume(monkeypatch,tmp_path):
    from threading import Barrier, Lock
    from moviestar.upload_parts import put_file_parts
    file=tmp_path/'source';file.write_bytes(b'abcdef')
    parts=[{'number':i+1,'offset':i*2,'size_bytes':2,'url':f'https://test.r2.cloudflarestorage.com/a?part={i+1}','headers':{'Content-Length':'2'}} for i in range(3)]
    barrier=Barrier(3);lock=Lock();sent=[]
    class Reply:
        status=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
    class Opener:
        def open(self,request,timeout):
            barrier.wait(timeout=5)
            with lock:sent.append(request.data.read())
            return Reply()
    monkeypatch.setattr('moviestar.upload_parts.build_opener',lambda *args:Opener())
    assert put_file_parts(parts,file,6)==200
    assert sorted(sent)==[b'ab',b'cd',b'ef']
    parts[0]['completed']=True;parts[1]['completed']=True;parts[2]['completed']=True
    assert put_file_parts(parts,file,6)==200
    assert len(sent)==3


def test_large_instruction_response_is_bounded_and_ordinary_response_limit_is_preserved():
    import json
    from moviestar.upload_parts import decode_upload_json, UPLOAD_RESPONSE_BYTES
    value={'upload':{'method':'MULTIPART','parts':[{'url':'x'*1500} for _ in range(746)]}}
    assert decode_upload_json(json.dumps(value).encode())==value
    assert decode_upload_json(json.dumps({'data':'x'*65536}).encode())=={}
    assert decode_upload_json(b' '* (UPLOAD_RESPONSE_BYTES+1))=={}


def test_replacement_hash_survives_a_partial_part_retry(monkeypatch,tmp_path):
    from moviestar.replacement import Source
    file=tmp_path/'original.mp4';file.write_bytes(b'abcde')
    sent=[]
    class Reply:
        def __init__(self,status):self.status=status
        def __enter__(self):return self
        def __exit__(self,*args):pass
    class Opener:
        def open(self,request,timeout):
            if not sent:
                sent.append(request.data.read(1));return Reply(503)
            sent.append(request.data.read());return Reply(200)
    monkeypatch.setattr('moviestar.upload_parts.build_opener',lambda *args:Opener())
    monkeypatch.setattr('time.sleep',lambda _:None)
    with file.open('rb') as stream:
        source=Source(file,stream)
        assert put_parts(grant()['parts'],source)==200
        assert source.remaining==0
        assert source.sent_hash.hexdigest()==source.sha256
    assert sent==[b'a',b'abc',b'de']
