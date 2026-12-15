import json
import pytest
from click.testing import CliRunner
from moviestar.cli import cli
from moviestar import cloud

P='00000000-0000-4000-8000-000000000001'
R='00000000-0000-4000-8000-000000000002'
J='00000000-0000-4000-8000-000000000003'
A='00000000-0000-4000-8000-000000000004'

@pytest.fixture
def remote(monkeypatch,tmp_path):
    monkeypatch.setenv('MOVIESTAR_ACCOUNT_STATE',str(tmp_path/'account.json'))
    monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','synthetic'))
    calls=[]
    value={'status':'accepted','replayed':False,'idempotency_key':'retained','job':{'id':J,'project_id':P,'revision_id':R,'kind':'preview','state':'queued','artifact_id':None}}
    def request(url,credential,**kwargs):
        calls.append((url,kwargs));return 200,value
    monkeypatch.setattr(cloud,'_request',request)
    return calls,value

def test_submit_uses_exact_revision_kind_and_retained_key(remote):
    calls,value=remote
    result=CliRunner().invoke(cli,['cloud','renders','submit',P,'--revision',R,'--kind','preview','--idempotency-key','retained'])
    assert result.exit_code==0,result.output
    assert json.loads(result.stdout)['job']==value['job']
    assert calls==[('https://service.invalid/api/v1/account/cloud/projects/'+P+'/render-jobs',{'payload':{'revision_id':R,'kind':'preview'},'key':'retained','timeout':270})]

@pytest.mark.parametrize('change',[{'revision_id':A},{'project_id':A},{'kind':'final'},{'state':'succeeded','artifact_id':None}])
def test_submit_does_not_confirm_unrelated_or_incomplete_result(remote,change):
    _,value=remote;value['job'].update(change)
    result=CliRunner().invoke(cli,['cloud','renders','submit',P,'--revision',R,'--idempotency-key','retained'])
    assert result.exit_code!=0
    result=json.loads(result.stdout)
    assert result['error']['code']=='submission_unconfirmed'
    assert result['idempotency_key']=='retained'

def test_unknown_submission_retains_key_and_exact_retry(remote,monkeypatch):
    monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(0,{}))
    result=CliRunner().invoke(cli,['cloud','renders','submit',P,'--revision',R,'--idempotency-key','retained'])
    assert result.exit_code!=0
    result=json.loads(result.stdout)
    assert result['error']['code']=='submission_unconfirmed'
    assert result['idempotency_key']=='retained'
    assert R in result['recovery_command'] and 'retained' in result['recovery_command']

def test_show_does_not_submit_again(remote):
    calls,value=remote;value.pop('status');value.pop('idempotency_key');value.pop('replayed')
    result=CliRunner().invoke(cli,['cloud','renders','show',P,J])
    assert result.exit_code==0,result.output
    assert calls[-1]==('https://service.invalid/api/v1/account/cloud/projects/'+P+'/render-jobs/'+J,{})

def test_rejects_unadvertised_kind_before_connection(remote):
    calls,_=remote
    result=CliRunner().invoke(cli,['cloud','renders','submit',P,'--revision',R,'--kind','review'])
    assert result.exit_code!=0 and calls==[]

def test_final_submit_preserves_kind_and_rejects_wrong_kind_receipt(remote):
    calls,value=remote;value['job']['kind']='final'
    command=['cloud','renders','submit',P,'--revision',R,'--kind','final','--idempotency-key','retained']
    result=CliRunner().invoke(cli,command)
    assert result.exit_code==0,result.output
    assert calls[-1][1]['payload']=={'revision_id':R,'kind':'final'}
    value['job']['kind']='preview'
    result=CliRunner().invoke(cli,command)
    assert json.loads(result.stdout)['error']['code']=='submission_unconfirmed'
    assert '--kind final' in json.loads(result.stdout)['recovery_command']

def test_unknown_final_reply_recovers_final_not_preview(remote,monkeypatch):
    monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(0,{}))
    result=CliRunner().invoke(cli,['cloud','renders','submit',P,'--revision',R,'--kind','final','--idempotency-key','retained'])
    body=json.loads(result.stdout)
    assert body['error']['code']=='submission_unconfirmed'
    assert '--kind final' in body['recovery_command']

def test_conflicting_key_does_not_recommend_repeating_the_conflict(remote,monkeypatch):
    error={'code':'idempotency_conflict','message':'Key belongs to another intent.','details':{},'retryable':False}
    monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(409,{'error':error,'request_id':'synthetic'}))
    result=CliRunner().invoke(cli,['cloud','renders','submit',P,'--revision',R,'--kind','final','--idempotency-key','retained'])
    body=json.loads(result.stdout)
    assert result.exit_code!=0 and body['error']==error
    assert 'recovery_command' not in body
    assert body['idempotency_key']=='retained'
    assert 'original' in body['hint'].lower()

def test_malformed_conflict_is_a_canonical_unavailable_error(remote,monkeypatch):
    monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(409,{'error':'not a canonical error'}))
    result=CliRunner().invoke(cli,['cloud','renders','submit',P,'--revision',R,'--kind','final','--idempotency-key','retained'])
    assert result.exit_code!=0
    assert json.loads(result.stdout)['error']['code']=='renders_unavailable'

def test_artifacts_preserve_exact_safe_sizes_without_client_quality_caps():
    from moviestar.cloud_renders import valid_artifact
    value=dict(id=A,project_id=P,revision_id=R,job_id=J,attempt_id=A,kind='final',engine_version='a'*40,sha256='b'*64,size_bytes=32*1024*1024)
    assert valid_artifact(value,P)
    assert valid_artifact({**value,'kind':'preview'},P)
    assert valid_artifact({**value,'size_bytes':2*1024**3},P)
    assert valid_artifact({**value,'kind':'preview','size_bytes':1024**3},P)
    assert valid_artifact({**value,'kind':'preview','size_bytes':3*1024**3},P)
    assert valid_artifact({**value,'size_bytes':3*1024**3},P)
    assert valid_artifact({**value,'size_bytes':2**53-1},P)
    assert not valid_artifact({**value,'size_bytes':2**53},P)
    assert not valid_artifact({**value,'size_bytes':12.5},P)
    assert not valid_artifact({**value,'size_bytes':True},P)

def test_capabilities_preserve_render_profile_discovery(remote,monkeypatch):
    capability={'contract_version':'m33.3-personal-projects-1','project_access':'owner_only','operations':['projects:read'],
                'rendering':{'contract_version':'personal-preview-1','kinds':['preview'],'available':True,'max_result_ms':30000}}
    monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(200,capability))
    result=CliRunner().invoke(cli,['cloud','capabilities'])
    assert result.exit_code==0,result.output
    assert json.loads(result.stdout)['rendering']==capability['rendering']

def test_capabilities_preserve_source_and_asset_inspection_worker_liveness_blocks(remote,monkeypatch):
    blocks={
        'source_validation':{'contract_version':'cloud-source-validation-v1','available':True,'submission_configured':True,'submission_available':True,'unavailable_reason':None},
        'asset_probe':{'contract_version':'asset-probe-v1','available':True,'submission_available':True,'loudness_available':True,'unavailable_reason':None},
        'asset_screenshot':{'contract_version':'asset-screenshot-v1','available':True,'submission_available':True,'ocr_available':False,'ocr_unavailable_reason':'ocr_worker_unavailable'},
        'asset_storyboard':{'contract_version':'asset-storyboard-v1','available':True,'submission_available':True,'unavailable_reason':None},
        'asset_inspect':{'contract_version':'asset-inspect-v1','available':True,'submission_available':True,'ocr_available':True,'ocr_unavailable_reason':None},
        'asset_skim':{'contract_version':'asset-skim-v1','available':True,'submission_available':False,'unavailable_reason':'worker_unavailable'},
        'asset_watch':{'contract_version':'asset-watch-v1','available':True,'submission_available':True,'unavailable_reason':None},
        'asset_activity':{'contract_version':'asset-visual-activity-v1','available':True,'submission_configured':True,'submission_available':True,'unavailable_reason':None},
        'audio_inspection':{'contract_version':'personal-audio-inspection-1','available':True,'submission_available':False,'unavailable_reason':'worker_unavailable'},
    }
    capability={
        'contract_version':'m33.3-personal-projects-1',
        'project_access':'owner_only',
        'operations':['projects:read'],
        **blocks,
        'unallowlisted_internal_field':{'secret':True},
    }
    monkeypatch.setattr(cloud,'_request',lambda *a,**kw:(200,capability))
    result=CliRunner().invoke(cli,['cloud','capabilities'])
    assert result.exit_code==0,result.output
    parsed=json.loads(result.stdout)
    for key,expected in blocks.items():
        assert parsed.get(key)==expected,f'missing or mismatched capability block: {key}'
    assert 'unallowlisted_internal_field' not in parsed

@pytest.mark.parametrize('corrupt',[False,True])
def test_download_checks_actual_bytes_and_never_forwards_account_credentials(tmp_path,corrupt):
    import hashlib
    import threading
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from moviestar.cloud_renders import download
    from datetime import datetime,timedelta,timezone
    import click
    content=b'\x00\x00\x00\x18ftypisom'+b'fixture-bytes'
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers));self.send_response(200)
            self.send_header('Content-Type','video/mp4');self.send_header('Content-Length',str(len(content)));self.end_headers();self.wfile.write(content)
        def log_message(self,*args):pass
    server=HTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever);thread.start()
    origin=f'http://127.0.0.1:{server.server_port}'
    body={'id':A,'project_id':P,'revision_id':R,'job_id':J,'attempt_id':J,'kind':'preview','engine_version':'b'*40,'content_type':'video/mp4','size_bytes':len(content),'sha256':'0'*64 if corrupt else hashlib.sha256(content).hexdigest(),
          'download':{'method':'GET','url':origin+'/file','required_headers':{},'expires_at':(datetime.now(timezone.utc)+timedelta(seconds=60)).isoformat()}}
    out=tmp_path/'preview.mp4'
    try:
        if corrupt:
            with pytest.raises(click.exceptions.Exit):download(body,P,A,out,origin+'/api/v1/account/cloud')
            assert not out.exists()
        else:
            assert download(body,P,A,out,origin+'/api/v1/account/cloud')==str(out)
            assert out.read_bytes()==content
            with pytest.raises(click.exceptions.Exit):download(body,P,A,out,origin+'/api/v1/account/cloud')
            assert out.read_bytes()==content
        assert len(seen)==1 and not any(k.lower() in ('authorization','cookie','x-moviestar-client') for k in seen[0])
        assert not list(tmp_path.glob('*.part'))
    finally:
        server.shutdown();server.server_close();thread.join()


def test_render_help_explains_saved_dialogue_and_no_mix_override():
    text=' '.join(CliRunner().invoke(cli,['cloud','renders','submit','--help']).output.split())
    assert 'gain/mute' in text and 'saved' in text and 'override' in text


def test_submit_help_separates_accepted_receipt_from_terminal_replay_state():
    text=' '.join(CliRunner().invoke(cli,['cloud','renders','submit','--help']).output.split())
    assert 'job.state' in text and 'replay' in text and 'terminal' in text


@pytest.mark.parametrize('redirect_target', ['same-storage', 'foreign-origin', 'second-redirect', 'expired', 'overlong', 'clock-skew'])
def test_download_follows_only_one_first_party_handoff_and_checks_seven_day_file(tmp_path, redirect_target):
    import hashlib
    import threading
    from datetime import datetime, timedelta, timezone
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from moviestar.cloud_renders import download
    import click
    content=b'\x00\x00\x00\x18ftypisom'+b'verified-output'
    seen=[]
    token='signed_payload.'+'a'*43
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path,dict(self.headers)))
            if self.path.startswith('/api/downloads/render/'):
                self.send_response(307)
                self.send_header('Location',origin+'/storage' if redirect_target!='foreign-origin' else 'https://foreign.invalid/video.mp4')
                self.end_headers()
            elif redirect_target=='second-redirect':
                self.send_response(307);self.send_header('Location',origin+'/again');self.end_headers()
            else:
                self.send_response(200);self.send_header('Content-Type','video/mp4');self.send_header('Content-Length',str(len(content)));self.end_headers();self.wfile.write(content)
        def log_message(self,*args):pass
    server=HTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever);thread.start()
    origin=f'http://127.0.0.1:{server.server_port}'
    body=dict(id=A,project_id=P,revision_id=R,job_id=J,attempt_id=J,kind='preview',engine_version='b'*40,content_type='video/mp4',size_bytes=len(content),sha256=hashlib.sha256(content).hexdigest(),download=dict(method='GET',url=origin+'/api/downloads/render/'+token,required_headers={},expires_at=(datetime.now(timezone.utc)+timedelta(days=7,seconds=-1)).isoformat()))
    if redirect_target in ('expired','overlong','clock-skew'):
        seconds={'expired':-1,'overlong':604861,'clock-skew':604830}[redirect_target]
        body['download']['expires_at']=(datetime.now(timezone.utc)+timedelta(seconds=seconds)).isoformat()
    out=tmp_path/'output.mp4'
    try:
        if redirect_target in ('same-storage','clock-skew'):
            assert download(body,P,A,out,origin+'/api/v1/account/cloud')==str(out)
            assert out.read_bytes()==content and len(seen)==2
        else:
            with pytest.raises(click.exceptions.Exit):download(body,P,A,out,origin+'/api/v1/account/cloud')
            expected=0 if redirect_target in ('expired','overlong') else 1 if redirect_target=='foreign-origin' else 2
            assert not out.exists() and len(seen)==expected
        assert not any(k.lower() in ('authorization','cookie','x-moviestar-client') for _,headers in seen for k in headers)
    finally:server.shutdown();server.server_close();thread.join()


def test_allowance_rejection_retains_actionable_details_and_request_identity(remote,monkeypatch):
    calls=[]
    details={
        'reason':'processing_allowance','plan':'free',
        'required_reservation':{'processing_ms':480000,'output_bytes':67117056},
        'remaining':{'processing_ms':324552,'output_bytes':1000000000},
        'resets_at':'2026-12-01T00:00:00Z',
        'reservation_basis':'Maximum execution/output ceiling, not actual processing consumption or video duration.',
        'plus_capacity_sufficient':True,'job_created':False,
        'request':{'project_id':P,'revision_id':R,'kind':'final','idempotency_key':'retained'},
        'recovery':{'reuse_request':True,'automatic_retry':False,'usage_url':'https://service.invalid/activity?view=usage'},
        'upgrade':{'plan':'plus','action':'request_upgrade','label':'Ask about upgrading to Plus','url':'mailto:support@example.invalid','capacity_sufficient':True,'checkout_available':False},
    }
    error={'code':'cloud_job_limit','message':'Required reservation: 480000 ms; remaining: 324552 ms.','details':details,'retryable':False}
    def request(url,credential,**kwargs):
        calls.append(kwargs)
        return 429,{'error':error,'request_id':'synthetic-admission'}
    monkeypatch.setattr(cloud,'_request',request)
    command=['cloud','renders','submit',P,'--revision',R,'--kind','final','--idempotency-key','retained']
    for _ in range(2):
        result=CliRunner().invoke(cli,command)
        body=json.loads(result.stdout)
        assert result.exit_code==1
        assert body['error']==error
        assert body['request_id']=='synthetic-admission'
        assert body['idempotency_key']=='retained'
        assert '--idempotency-key retained' in body['recovery_command']
    assert calls==[{'payload':{'revision_id':R,'kind':'final'},'key':'retained','timeout':270}]*2
