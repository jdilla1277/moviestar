import copy
import json

import pytest
from click.testing import CliRunner
from moviestar.cli import cli
from moviestar import cloud

P='00000000-0000-4000-8000-000000000001'
A='00000000-0000-4000-8000-000000000002'
S='00000000-0000-4000-8000-000000000003'


@pytest.fixture
def remote(monkeypatch,tmp_path):
    monkeypatch.setenv('MOVIESTAR_ACCOUNT_STATE',str(tmp_path/'account.json'))
    monkeypatch.setattr(cloud,'_connection',lambda _:('https://service.invalid/api/v1/account/cloud','synthetic'))
    provenance=dict(type='render',project_id=P,artifact_id=A,revision_id=P,job_id=P,attempt_id=A,kind='preview',
                    profile='local-preview-x264-1',sha256='b'*64,size_bytes=100,flattened=True,storage='independent_copy',
                    media=dict(container='mp4',video_codec='h264',width=270,height=480,duration_ms=1000,has_audio=True))
    asset=dict(id=S,owner_account_id=P,filename='preview.mp4',kind='video',format='mp4',content_type='video/mp4',size_bytes=100,
               state='ready',metadata=dict(sha256='b'*64,width=270,height=480,duration_ms=1000,video_codec='h264'),
               provenance=provenance,created_at='2026-01-01T00:00:00Z',ready_at='2026-01-01T00:00:00Z')
    body=dict(status='saved',asset=asset,idempotency_key='retained',replayed=False)
    calls=[]
    def request(url,credential,**kwargs):
        calls.append((url,kwargs));return 200,body
    monkeypatch.setattr(cloud,'_request',request)
    return calls,body,tmp_path


def invoke(*args):
    return CliRunner().invoke(cli,['cloud','artifacts','save-as-asset',P,A,*args])


def test_server_side_save_retains_exact_output_and_private_provenance(remote):
    calls,body,_=remote
    result=invoke('--idempotency-key','retained')
    assert result.exit_code==0,result.output
    assert json.loads(result.stdout)['asset']==body['asset']
    assert calls==[(f'https://service.invalid/api/v1/account/cloud/projects/{P}/artifacts/{A}/save-as-asset',{'payload':{},'key':'retained'})]


def test_unknown_response_recovers_generated_key_without_download_or_new_render(remote,monkeypatch):
    calls,body,tmp_path=remote
    def request(url,credential,**kwargs):
        calls.append((url,kwargs))
        # Recovery record must exist before the HTTP mutation can happen.
        records=list(tmp_path.rglob('*.json'))
        assert records and kwargs['key'] in records[0].read_text()
        if len(calls)==1:
            return 0,{}
        return 200,{**body,'idempotency_key':kwargs['key'],'replayed':True}
    monkeypatch.setattr(cloud,'_request',request)
    first=invoke();data=json.loads(first.stdout)
    assert first.exit_code!=0 and data['error']['code']=='save_unconfirmed'
    assert data['idempotency_key'] in data['recovery_command']
    second=invoke()
    assert second.exit_code==0,second.output
    assert calls[0]==calls[1]
    third=invoke()
    assert third.exit_code==0
    # Even a confirmed save keeps recovering this asset by default. A new key
    # must be deliberate; re-running the command is never another storage copy.
    assert calls[2]==calls[0]


@pytest.mark.parametrize('change',[{'artifact_id':S},{'project_id':S},{'sha256':'c'*64},{'size_bytes':101},
                                 {'flattened':False},{'storage':'shared'},{'media':{}},{'kind':'full'}])
def test_mismatched_receipts_never_confirm_save(remote,change):
    _,body,_=remote
    body['asset']['provenance'].update(change)
    result=invoke('--idempotency-key','retained')
    assert result.exit_code!=0
    data=json.loads(result.stdout)
    assert data['error']['code']=='save_unconfirmed' and data['idempotency_key']=='retained'


@pytest.mark.parametrize('status,code',[(403,'render_authority_withdrawn'),(409,'storage_limit'),(410,'asset_deleted'),(422,'asset_invalid')])
def test_actionable_server_errors_preserve_key_without_claiming_success(remote,monkeypatch,status,code):
    error=dict(code=code,message='Specific action required.',details={},retryable=False)
    monkeypatch.setattr(cloud,'_request',lambda *a,**k:(status,{'error':error}))
    result=invoke('--idempotency-key','retained');body=json.loads(result.stdout)
    assert result.exit_code!=0 and body['error']==error and body['idempotency_key']=='retained'


def test_asset_reads_preserve_only_valid_provenance(remote):
    from moviestar.cloud_assets import _asset
    _,body,_=remote
    raw=copy.deepcopy(body['asset'])
    raw['provenance']['object_key']='private/internal/location'
    parsed=_asset(raw)
    assert parsed['provenance']==body['asset']['provenance']
    raw['provenance']['sha256']='wrong'
    assert _asset(raw) is None


def test_rejects_invalid_identifiers_and_keys_before_io(remote):
    calls,_,_=remote
    assert invoke('--idempotency-key','../bad').exit_code!=0
    result=CliRunner().invoke(cli,['cloud','artifacts','save-as-asset','latest',A])
    assert result.exit_code!=0 and calls==[]
