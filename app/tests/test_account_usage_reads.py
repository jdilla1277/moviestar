"""Remote account usage and task history reuse the hosted read contracts."""
import json
from click.testing import CliRunner
import pytest
from moviestar.cli import cli
from moviestar import cloud

def usage_body():
 return {'usage':{'schema_version':1,'observed_at':'2030-01-12T12:00:00Z','plan':'free','period_start':'2030-01-01T00:00:00Z','resets_at':'2030-02-01T00:00:00Z',
  'limits':{'processing_ms':600000,'output_bytes':1000000000,'concurrent_jobs':1},
  'usage':{'processing_ms':0,'output_bytes':0,'reserved_processing_ms':0,'reserved_output_bytes':0,'executing_jobs':0},'remaining':{'processing_ms':600000,'output_bytes':1000000000},
  'storage':{'limits':{'stored_assets':100,'total_bytes':1000000000,'per_file_bytes':500000000},'usage':{'stored_assets':0,'used_assets':0,'stored_bytes':0,'used_bytes':0},'remaining':{'assets':100,'bytes':1000000000}}},**context()}
def context():
 return {'links':{'usage_url':'https://service.invalid/activity','activity_url':'https://service.invalid/activity?view=activity','manage_assets_url':'https://service.invalid/account/assets'},'support':{'email':'support@example.invalid','url':'mailto:support@example.invalid?subject=Limits'},'local_execution_free':True,'automatic_overage_charges':False}
@pytest.fixture
def remote(monkeypatch):
 calls=[]
 monkeypatch.setattr(cloud,'_connection',lambda command:('https://service.invalid/api/v1/account/cloud','mvs_'+'a'*43))
 body=usage_body()
 def request(url,credential,**kwargs):calls.append((url,kwargs));return 200,body
 monkeypatch.setattr(cloud,'_request',request)
 return calls,body

def invoke(*args):return CliRunner().invoke(cli,['account',*args])
def test_usage_and_activity_are_discoverable_and_read_only(remote):
 calls,body=remote
 group=invoke('--help');assert 'usage' in group.output and 'activity' in group.output
 help=invoke('usage','--help');assert help.exit_code==0 and 'local' in help.output.lower()
 result=invoke('usage');assert result.exit_code==0,result.output
 assert json.loads(result.output)==body
 assert calls==[('https://service.invalid/api/v1/account/usage',{})]
 body.clear();body.update(items=[],next_cursor=None,provider_costs_are_customer_charges=False,**context())
 activity=invoke('activity','--cloud','--limit','2')
 assert activity.exit_code==0,activity.output
 assert json.loads(activity.output)==body
 assert calls[-1]==('https://service.invalid/api/v1/account/activity/tasks?limit=2&type=cloud',{})

@pytest.mark.parametrize('change',[lambda b:b['usage'].pop('storage'),lambda b:b['usage']['usage'].update(processing_ms=True),lambda b:b['usage'].update(plan='enterprise'),lambda b:b['links'].update(usage_url='https://evil.invalid/')])
def test_malformed_response_is_unavailable_not_free_or_zero(remote,change):
 _,body=remote;change(body)
 result=invoke('usage');assert result.exit_code==1
 value=json.loads(result.output);assert value['error']['code']=='invalid_response';assert 'usage' not in value

def test_private_fields_are_not_echoed(remote):
 _,body=remote;body['credential']='private';body['usage']['owner_id']='private';body['usage']['storage']['storage_key']='private'
 result=invoke('usage');assert result.exit_code==0,result.output
 assert 'private' not in result.output

@pytest.mark.parametrize('status,code',[(401,'credential_invalid'),(403,'account_consent_required'),(503,'account_unavailable'),(0,'account_unavailable')])
def test_safe_error_recovery_uses_existing_connection_without_leaking_diagnostics(remote,monkeypatch,status,code):
 monkeypatch.setattr(cloud,'_request',lambda *a,**k:(status,{'error':{'code':code,'message':'private credential'}}))
 result=invoke('usage');assert result.exit_code==1
 payload=json.loads(result.output);assert payload['error']['code']==code;assert 'usage' not in payload;assert 'private credential' not in result.output

@pytest.mark.parametrize('args',[('activity','--cursor','bad cursor'),('activity','--limit','51')])
def test_invalid_pagination_never_reads_the_service(remote,args):
 calls,_=remote;assert invoke(*args).exit_code!=0;assert calls==[]


def test_tasks_keep_nested_attempts_pagination_and_exact_unknown_costs(remote):
    calls, body = remote
    entry = {
        "id": "10000000-0000-0000-0000-000000000001",
        "operation_id": "10000000-0000-0000-0000-000000000002",
        "kind": "asset_screenshot", "state": "succeeded",
        "created_at": "2030-01-12T12:00:00Z", "finished_at": "2030-01-12T12:00:01Z",
        "project_id": None, "asset_id": "10000000-0000-0000-0000-000000000003",
        "parent_operation_id": None, "elapsed_ms": 1000, "failure_code": None,
        "actual_cost_usd": None, "cost_receipts": 0, "historical": False,
        "cost_status": "pending",
    }
    attempt = {**entry, "id": "10000000-0000-0000-0000-000000000004",
        "kind": "asset_screenshot_attempt", "parent_operation_id": entry["operation_id"],
        "actual_cost_usd": "0.000123", "cost_receipts": 1,
        "provider_receipt": "private"}
    task = {**entry, "resource_name": "Example.mp4", "project_name": None,
        "attempt_count": 1, "attempts": [attempt], "cloud_usage": {
            "period_start": "2030-01-01T00:00:00Z", "state": "succeeded",
            "processing_ms": 1000, "output_bytes": 100,
            "reserved_processing_ms": 0, "reserved_output_bytes": 0},
        "responsible_account_id": "private"}
    estimate = {"status":"estimated","amount_usd":"0.002000000000","base_usd":"0.001000000000","reason":None,"scope":"compute","method":"attempt_occupancy_v1","policy_version":None,"adjustment_multiplier":None,"attempt_count":1}
    task["estimated_compute"] = {**estimate,"provider_resource":"private"}
    body.clear()
    body.update(items=[task], next_cursor="opaque_cursor", **context(),
                provider_costs_are_customer_charges=False)
    result = invoke("activity", "--cursor", "opaque_cursor", "--limit", "1")
    assert result.exit_code == 0, result.output
    value = json.loads(result.output)
    assert "private" not in result.output
    assert value["items"][0]["actual_cost_usd"] is None
    assert value["items"][0]["attempts"][0]["actual_cost_usd"] == "0.000123"
    assert value["next_cursor"] == "opaque_cursor"
    assert value["items"][0]["estimated_compute"] == estimate
    assert calls[-1][0].endswith("?limit=1&cursor=opaque_cursor")
    body.pop("next_cursor")
    assert json.loads(invoke("activity").output)["error"]["code"] == "invalid_response"

@pytest.mark.parametrize('amount', ['NaN', None, '-1', '0.0000000000001'])
def test_invalid_estimates_are_unavailable_not_zero(amount):
    from moviestar.account_reads import _compute_estimate
    value = {'status':'estimated', 'amount_usd':amount, 'base_usd':'0.001',
             'reason':None, 'scope':'compute', 'method':'attempt_occupancy_v1',
             'policy_version':None, 'adjustment_multiplier':None}
    assert _compute_estimate(value) is False

@pytest.mark.parametrize('kind', ['render_preview', 'render_final', 'asset_screenshot', 'asset_storyboard'])
def test_rendered_activity_keeps_exact_output_identity_and_rejects_bad_context(kind):
    from moviestar.account_reads import _entry
    item={'id':'10000000-0000-0000-0000-000000000001','operation_id':'10000000-0000-0000-0000-000000000002',
          'kind':kind,'state':'succeeded','created_at':'2030-01-12T12:00:00Z','finished_at':'2030-01-12T12:00:01Z',
          'project_id':'10000000-0000-0000-0000-000000000003','asset_id':None,'parent_operation_id':None,'elapsed_ms':1000,
          'failure_code':None,'actual_cost_usd':None,'cost_receipts':0,'historical':False}
    output={'project_id':item['project_id'],'revision_id':item['id'],'render_job_id':item['id'],'artifact_id':item['operation_id'],'artifact_sha256':'a'*64}
    item['rendered_output']=output
    assert _entry(item,task=True)['rendered_output']==output
    item['rendered_output']={**output,'artifact_sha256':'not-a-hash'}
    assert _entry(item,task=True) is None


def test_activity_help_explains_rendered_frames_and_output_byte_scope():
    result = CliRunner().invoke(cli, ['account', 'activity', '--help'])
    text = ' '.join(result.output.split())
    assert 'rendered_output' in text
    assert 'JPEG plus job metadata' in text
    assert 'image.size_bytes' in text


def test_activity_help_names_both_rendered_inspection_kinds():
    result = CliRunner().invoke(cli, ['account', 'activity', '--help'])
    assert 'asset_screenshot or asset_storyboard' in ' '.join(result.output.split())


def test_activity_help_distinguishes_render_tasks_from_inspections():
    result = CliRunner().invoke(cli, ['account', 'activity', '--help'])
    text = ' '.join(result.output.split())
    assert 'render_preview or render_final' in text
    assert 'exact revision, job, artifact and SHA-256' in text

@pytest.mark.parametrize('source,grant',[
    ('complimentary_test',{'id':'10000000-0000-0000-0000-000000000001','expires_at':'2030-01-20T12:00:00Z','kind':'complimentary_test'}),
    # The service owns the clock; a delayed snapshot is transported, not
    # reclassified as Free from this client's current time.
    ('complimentary_test',{'id':'10000000-0000-0000-0000-000000000001','expires_at':'2000-01-20T12:00:00Z','kind':'complimentary_test'}),
    ('subscription',None),('free',None),
])
def test_usage_preserves_server_entitlement_source_and_expiry_without_private_audit(remote,source,grant):
    _,body=remote
    expected={'source':source,'test_grant':grant}
    body['usage']['entitlement']={**expected,'operator':'private operator','reason':'private reason'}
    if grant is not None:
        body['usage']['entitlement']['test_grant']={**grant,'owner_email':'private email'}
    body['usage']['plan']='free' if source=='free' else 'plus'
    result=invoke('usage')
    assert result.exit_code==0,result.output
    assert json.loads(result.output)['usage']['entitlement']==expected
    assert 'private' not in result.output

@pytest.mark.parametrize('entitlement',[
    None,{}, {'source':'enterprise','test_grant':None},
    {'source':'complimentary_test','test_grant':{'id':'invalid','expires_at':'2030-01-20T12:00:00Z','kind':'complimentary_test'}},
    {'source':'complimentary_test','test_grant':{'id':'10000000-0000-0000-0000-000000000001','expires_at':'2030-01-20T12:00:00','kind':'complimentary_test'}},
    {'source':'complimentary_test','test_grant':{'id':'10000000-0000-0000-0000-000000000001','expires_at':'2030-01-20T12:00:00Z','kind':'payment'}},
])
def test_malformed_entitlement_is_unknown_instead_of_claiming_paid_access(remote,entitlement):
    _,body=remote;body['usage']['entitlement']=entitlement
    result=invoke('usage')
    assert result.exit_code==1
    assert json.loads(result.output)['error']['code']=='invalid_response'


def test_usage_preserves_optional_billing_url_and_request_endpoint_and_rejects_foreign_origins(remote):
    _, body = remote
    body['links']['billing_url'] = 'https://service.invalid/account#billing'
    body['support']['request_endpoint'] = 'https://service.invalid/api/v1/account/support-requests'
    result = invoke('usage')
    assert result.exit_code == 0, result.output
    parsed = json.loads(result.output)
    assert parsed['links']['billing_url'] == 'https://service.invalid/account#billing'
    assert parsed['support']['request_endpoint'] == 'https://service.invalid/api/v1/account/support-requests'

    body['links']['billing_url'] = 'https://evil.invalid/account#billing'
    assert json.loads(invoke('usage').output)['error']['code'] == 'invalid_response'

    body['links']['billing_url'] = 'https://service.invalid/account#billing'
    body['support']['request_endpoint'] = 'https://evil.invalid/api/v1/account/support-requests'
    assert json.loads(invoke('usage').output)['error']['code'] == 'invalid_response'


def test_account_request_upgrade_submits_replays_and_strips_private_fields(monkeypatch):
    calls = []
    monkeypatch.setattr(cloud, '_connection', lambda command: ('https://service.invalid/api/v1/account/cloud', 'mvs_' + 'a' * 43))
    key = '10000000-0000-4000-8000-000000000099'
    response_body = {
        'status': 'received',
        'replayed': False,
        'request': {
            'id': '20000000-0000-4000-8000-000000000001',
            'kind': 'design_partner',
            'created_at': '2030-01-12T12:00:00Z',
            'plan': 'free',
            'contact_available': True,
            'internal_note': 'private',
        },
        'idempotency_key': key,
        'billing_url': 'https://service.invalid/account#billing',
        'support_email': 'support@example.invalid',
        'webhook_url': 'private',
    }

    def fake_request(url, credential, **kwargs):
        calls.append((url, kwargs))
        return (200 if response_body['replayed'] else 201), response_body

    monkeypatch.setattr(cloud, '_request', fake_request)

    result = invoke(
        'request-upgrade',
        '--kind', 'design_partner',
        '--message', 'Need higher quota for company brain.',
        '--requested-limits', '500 GB storage',
        '--follow-up-email', 'Founder@Example.com',
        '--idempotency-key', key,
    )
    assert result.exit_code == 0, result.output
    parsed = json.loads(result.output)
    assert parsed['status'] == 'received'
    assert parsed['replayed'] is False
    assert parsed['request']['id'] == '20000000-0000-4000-8000-000000000001'
    assert parsed['billing_url'] == 'https://service.invalid/account#billing'
    assert 'private' not in result.output
    assert calls[-1][0] == 'https://service.invalid/api/v1/account/support-requests'
    assert calls[-1][1]['method'] == 'POST'
    assert calls[-1][1]['key'] == key
    assert calls[-1][1]['payload'] == {
        'kind': 'design_partner',
        'message': 'Need higher quota for company brain.',
        'requested_limits': '500 GB storage',
        'follow_up_email': 'founder@example.com',
    }

    response_body['replayed'] = True
    replay = invoke('request-upgrade', '--kind', 'design_partner', '--message', 'Need higher quota for company brain.', '--idempotency-key', key)
    assert replay.exit_code == 0, replay.output
    assert json.loads(replay.output)['replayed'] is True


@pytest.mark.parametrize('status,code,expected', [
    (409, 'idempotency_conflict', 'idempotency_conflict'),
    (429, 'rate_limited', 'rate_limited'),
    (404, None, 'unsupported_operation'),
    (401, 'credential_invalid', 'credential_invalid'),
])
def test_account_request_upgrade_error_mapping_preserves_retry_key(monkeypatch, status, code, expected):
    monkeypatch.setattr(cloud, '_connection', lambda command: ('https://service.invalid/api/v1/account/cloud', 'mvs_' + 'a' * 43))
    err_body = {'error': {'code': code, **({'retry_after_seconds': 3600} if code == 'rate_limited' else {})}} if code else {}
    monkeypatch.setattr(cloud, '_request', lambda *a, **k: (status, err_body))
    result = invoke('request-upgrade', '--message', 'Need more quota', '--idempotency-key', 'retry-1')
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload['error']['code'] == expected
    assert payload['idempotency_key'] == 'retry-1'
    if expected == 'rate_limited':
        assert payload['error']['retry_after_seconds'] == 3600
    else:
        assert 'retry_after_seconds' not in payload['error']


@pytest.mark.parametrize('args', [
    ('request-upgrade', '--message', '   '),
    ('request-upgrade', '--message', 'ok', '--follow-up-email', 'not-an-email'),
    ('request-upgrade', '--message', 'ok', '--idempotency-key', 'bad key!'),
])
def test_account_request_upgrade_rejects_invalid_inputs_locally(monkeypatch, args):
    called = []
    monkeypatch.setattr(cloud, '_request', lambda *a, **k: called.append((a, k)))
    result = invoke(*args)
    assert result.exit_code == 1
    assert json.loads(result.output)['error']['code'] == 'invalid_request'
    assert called == []


def test_cloud_inspection_and_upload_errors_pass_through_safe_billing_url(capsys):
    import click
    from moviestar.cloud_inspection_errors import account_error
    from moviestar import cloud_asset_upload

    with pytest.raises(click.exceptions.Exit):
        account_error('cloud watch', {
            'error': {
                'code': 'cloud_processing_limit',
                'message': 'Out of processing allowance.',
                'retryable': False,
                'billing_url': 'https://trymoviestar.com/account#billing',
                'manage_url': 'https://trymoviestar.com/activity',
            },
            'usage': {'plan': 'free'},
        })
    out = json.loads(capsys.readouterr().out)
    assert out['billing_url'] == 'https://trymoviestar.com/account#billing'
    assert out['manage_url'] == 'https://trymoviestar.com/activity'

    # Unsafe URLs (schemes, credentials, whitespace/control chars) are stripped
    for bad_billing, bad_manage in [
        ('javascript:alert(1)', 'https://user:pass@evil.invalid/'),
        ('https://trymoviestar.com/account\r\nX-Injected: 1', 'https://trymoviestar.com/activity\tfoo'),
        ('https://trymoviestar.com/account#billing extra', 'https://trymoviestar.com/activity\x7f'),
    ]:
        with pytest.raises(click.exceptions.Exit):
            account_error('cloud watch', {
                'error': {
                    'code': 'cloud_processing_limit',
                    'message': 'Out of processing allowance.',
                    'billing_url': bad_billing,
                    'manage_url': bad_manage,
                },
            })
        out = json.loads(capsys.readouterr().out)
        assert 'billing_url' not in out
        assert 'manage_url' not in out

    # Upload storage_limit also forwards safe billing_url
    with pytest.raises(click.exceptions.Exit):
        cloud_asset_upload._failure(409, {
            'error': {
                'code': 'storage_limit',
                'details': {'required_bytes': 2000, 'remaining_bytes': 1000},
                'billing_url': 'https://trymoviestar.com/account#billing',
            },
        })
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'storage_limit'
    assert out['billing_url'] == 'https://trymoviestar.com/account#billing'
