"""Hosted plan reads and offline preparations never assume a paid allowance."""

from copy import deepcopy
import importlib
import json

import pytest
from click.testing import CliRunner

from moviestar.cli import cli


INSTALLATION = "123e4567-e89b-42d3-a456-426614174000"
CREDENTIAL = "mvs_" + "a" * 43


def service_plan():
    """Independent synthetic response for the public hosted-plan v1 contract."""
    return {
        "schema_version": 1, "observed_at": "2030-04-01T12:00:00Z",
        "revision": 7, "state_updated_at": "2030-04-01T11:00:00Z", "plan": "free",
        "billing": {"status": "none", "cadence": None, "paid_through": None,
                    "renewal_at": None, "cancel_at_period_end": False, "scheduled_change": None},
        "limits": {"stored_videos": 3, "total_bytes": 1_000_000_000, "per_video_bytes": 500_000_000},
        "usage": {"stored_videos": 2, "stored_bytes": 120_000_000,
                  "pending_uploads": 0, "pending_bytes": 0, "used_videos": 2, "used_bytes": 120_000_000},
        "remaining": {"videos": 1, "bytes": 880_000_000}, "over_quota": [],
        "upload": {"allowed": True, "reason": "capacity_available", "max_file_bytes": 500_000_000},
        "lifecycle": {"phase": "free", "plus_ends_at": None, "grace_ends_at": None,
                      "links_pause_at": None, "files_delete_at": None},
    }


def test_account_asset_capacity_aliases_remain_numeric_and_private_fields_are_removed():
    from moviestar.account_plan import public_plan
    plan=service_plan()
    plan['limits'].update(stored_assets=100,per_file_bytes=1_000_000_000,object_key='private')
    plan['usage'].update(stored_assets=2,used_assets=2,transcript_bytes=100)
    plan['remaining']['assets']=98
    result=public_plan(plan)
    assert result['limits']['stored_assets']==100
    assert result['limits']['per_file_bytes']==1_000_000_000
    assert result['usage']['transcript_bytes']==100 and result['remaining']['assets']==98
    assert 'private' not in json.dumps(result)
    plan['usage']['transcript_bytes']=True
    assert public_plan(plan) is None


@pytest.fixture
def connected(monkeypatch, tmp_path):
    state = tmp_path / "account.json"
    state.write_text(json.dumps({
        "version": 1, "installation_id": INSTALLATION,
        "installation_url": "https://preview.example/api/v1/account/installation",
        "connection": {"email": "c***@example.com", "handle": "@capacity",
                       "installation_name": "Allowance checks", "credential_storage": "private_file",
                       "credential_fallback": CREDENTIAL},
    }))
    monkeypatch.setenv("MOVIESTAR_ACCOUNT_STATE", str(state))
    monkeypatch.delenv("MOVIESTAR_ACCOUNT_INSTALLATION_URL", raising=False)
    return state


def status_response(extra):
    return {"status": "connected", "handle": "@capacity",
            "installation": {"id": INSTALLATION, "name": "Allowance checks"}, **extra}


@pytest.mark.parametrize("payment_grace", [False, True])
def test_status_reports_live_allowance_and_dates_without_persisting_them(connected, monkeypatch, payment_grace):
    plan = service_plan()
    if payment_grace:
        plan["plan"] = "plus"
        plan["billing"].update(status="payment_grace", cadence="annual", paid_through="2030-03-31T12:00:00Z")
        plan["limits"].update(stored_videos=50, total_bytes=25_000_000_000, per_video_bytes=1_000_000_000)
        plan["remaining"].update(videos=48, bytes=24_880_000_000)
        plan["upload"].update(allowed=False, reason="payment_grace", max_file_bytes=0)
        plan["lifecycle"].update(phase="payment_grace", grace_ends_at="2030-04-05T12:00:00Z")
    read = lambda *_args: (200, status_response({"plan_status": "ok", "plan": plan}), None)
    monkeypatch.setattr("moviestar.account._installation_request", read)
    before = connected.read_text()
    result = CliRunner().invoke(cli, ["account", "status"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "connected"
    assert payload["plan_status"] == "ok"
    assert payload["plan"] == plan
    assert connected.read_text() == before
    assert CREDENTIAL not in result.output


@pytest.mark.parametrize("case", ["older_service", "unavailable", "bad_plan_status", "new_schema", "boolean_bytes", "naive_date", "bad_reason"])
def test_unverified_plan_does_not_break_a_valid_connection_or_invent_free(connected, monkeypatch, case):
    plan = service_plan()
    extra = {"plan_status": "ok", "plan": plan}
    if case == "older_service": extra = {}
    elif case == "unavailable": extra["plan_status"] = "unavailable"
    elif case == "bad_plan_status": extra["plan_status"] = {"secret": "do-not-print"}
    elif case == "new_schema": plan["schema_version"] = 2
    elif case == "boolean_bytes": plan["usage"]["used_bytes"] = True
    elif case == "naive_date": plan["observed_at"] = "2030-04-01T12:00:00"
    elif case == "bad_reason": plan["upload"]["reason"] = {"credential": "do-not-print"}
    monkeypatch.setattr("moviestar.account._installation_request", lambda *_args: (200, status_response(extra), None))
    before = connected.read_text()
    result = CliRunner().invoke(cli, ["account", "status"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "connected"
    assert payload["plan_status"] == "unavailable"
    assert payload["plan"] is None
    assert connected.read_text() == before
    assert "do-not-print" not in result.output


def test_plan_output_only_contains_allowlisted_service_fields(connected, monkeypatch):
    expected = service_plan()
    plan = deepcopy(expected)
    plan["provider_token"] = "secret-extra-field"
    plan["limits"]["object_key"] = "private/object"
    plan["billing"]["customer_id"] = "private-customer"
    monkeypatch.setattr("moviestar.account._installation_request", lambda *_args: (
        200, status_response({"plan_status": "ok", "plan": plan}), None))
    result = CliRunner().invoke(cli, ["account", "status"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["plan"] == expected
    assert "secret-extra-field" not in result.output
    assert "private/" not in result.output
    assert "private-customer" not in result.output


def test_status_preserves_valid_replacement_reservations_without_another_video_slot(connected, monkeypatch):
    plan = service_plan()
    plan["usage"].update(replacement_reserved_bytes=20_000_000, replacement_temporary_bytes=100_000_000,
                         used_bytes=140_000_000)
    plan["remaining"]["bytes"] = 860_000_000
    monkeypatch.setattr("moviestar.account._installation_request", lambda *_args: (
        200, status_response({"plan_status": "ok", "plan": plan}), None))
    result = CliRunner().invoke(cli, ["account", "status"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["plan"] == plan


@pytest.mark.parametrize("command", ["upload", "share"])
def test_700_mb_offline_preflight_leaves_actual_allowance_unverified(connected, monkeypatch, tmp_path, command):
    file = tmp_path / "large.mp4"
    with file.open("wb") as stream:
        stream.write(b"\x00\x00\x00\x18ftypisom")
        stream.truncate(700_000_000)
    def unexpected(*_args, **_kwargs):
        pytest.fail("offline preparation attempted a service call or transfer")
    monkeypatch.setattr("moviestar.upload._json_request", unexpected)
    monkeypatch.setattr("moviestar.upload._put_file", unexpected)
    monkeypatch.setattr("moviestar.sharing._json_request", unexpected)
    monkeypatch.setattr("moviestar.account._installation_request", unexpected)
    result = CliRunner().invoke(cli, [command, str(file), "--dry-run"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["file"]["size_bytes"] == 700_000_000
    assert payload["quota"]["plan"] == "unknown"
    assert payload["quota"]["limits_verified"] is False
    assert payload["quota"]["current_usage"] == "unavailable"
    assert payload["upload_performed"] is False
    assert "account status" in payload["hint"]


@pytest.mark.parametrize("command", ["upload", "share"])
@pytest.mark.parametrize("size", [1_000_000_000, 1_000_000_001,25_000_000_000])
def test_cli_prepares_large_files_without_claiming_account_capacity(connected, tmp_path, command, size):
    file = tmp_path / "boundary.mp4"
    with file.open("wb") as stream:
        stream.truncate(size)
    result = CliRunner().invoke(cli, [command, str(file), "--dry-run"])
    assert result.exit_code == 0, result.output
    body=json.loads(result.stdout)
    assert body["quota"]["limits_verified"] is False
    assert body["file"]["size_bytes"]==size


@pytest.mark.parametrize("command", ["upload", "share"])
@pytest.mark.parametrize("error", ["file_too_large", "video_limit", "storage_limit", "existing_video_over_limit", "payment_grace", "account_deleting"])
def test_large_upload_reaches_service_and_returns_specific_quota_recovery(connected, monkeypatch, tmp_path, command, error):
    file = tmp_path / "large.mp4"
    with file.open("wb") as stream:
        stream.truncate(700_000_000)
    calls = []
    def request(url, credential, payload=None):
        calls.append((url, payload))
        return 409, {"status": error, "quota": {"used_videos": 3, "used_bytes": 900_000_000, "credential": "secret"}}
    monkeypatch.setattr("moviestar.upload._json_request", request)
    monkeypatch.setattr("moviestar.upload._put_file", lambda *_args: pytest.fail("a refused upload transferred bytes"))
    result = CliRunner().invoke(cli, [command, str(file), "--idempotency-key", "allowance-check"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == error
    assert payload["quota"] == {"used_videos": 3, "used_bytes": 900_000_000}
    assert payload["idempotency_key"] == "allowance-check"
    assert len(calls) == 1
    assert calls[0][1]["size_bytes"] == 700_000_000
    assert "secret" not in result.output
    assert "account status" in payload["hint"] or "account open" in payload["hint"]
    if command == "share":
        assert payload["publication_outcome"] == "not_attempted"
        assert payload["link_created"] is False


@pytest.mark.parametrize("command", ["upload", "share"])
def test_legacy_size_refusal_explains_500_mb_limit_without_transfer(connected, monkeypatch, tmp_path, command):
    file = tmp_path / "large.mp4"
    with file.open("wb") as stream:
        stream.truncate(700_000_000)
    calls = []
    def request(url, credential, payload=None):
        calls.append(payload)
        return 400, {
            "status": "invalid_request",
            "error": "Use an MP4 filename, 1–500 MB size, and a valid idempotency key.",
            "provider_token": "do-not-print",
        }
    monkeypatch.setattr("moviestar.upload._json_request", request)
    monkeypatch.setattr("moviestar.upload._put_file", lambda *_args: pytest.fail("a refused upload transferred bytes"))
    monkeypatch.setattr("moviestar.sharing._json_request", lambda *_args: pytest.fail("a refused upload published or emailed"))
    result = CliRunner().invoke(cli, [command, str(file), "--idempotency-key", "legacy-size-check"])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "invalid_request"
    assert "500 MB" in payload["hint"]
    assert "smaller MP4" in payload["hint"]
    assert "retry with the same idempotency key" not in payload["hint"]
    assert payload["idempotency_key"] == "legacy-size-check"
    assert len(calls) == 1
    assert calls[0]["size_bytes"] == 700_000_000
    assert "do-not-print" not in result.output
    if command == "share":
        assert payload["publication_outcome"] == "not_attempted"
        assert payload["link_created"] is False


@pytest.mark.parametrize("error", ["Invalid filename.", {"secret": "do-not-print"},
                                  "Use an MP4 filename, 1–500 MB size, and a valid idempotency key. do-not-print"])
def test_unrecognized_invalid_request_does_not_invent_a_size_limit(connected, monkeypatch, tmp_path, error):
    file = tmp_path / "small.mp4"
    file.write_bytes(b"movie")
    monkeypatch.setattr("moviestar.upload._json_request", lambda *_args: (400, {"status": "invalid_request", "error": error}))
    result = CliRunner().invoke(cli, ["upload", str(file)])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "invalid_request"
    assert "500 MB" not in payload["hint"]
    assert "do-not-print" not in result.output


def test_existing_consent_recovery_is_preserved(connected, tmp_path, monkeypatch):
    uploads = importlib.import_module("moviestar.upload")
    file = tmp_path / "small.mp4"
    file.write_bytes(b"movie")
    monkeypatch.setattr(uploads, "_json_request", lambda *_args: (409, {"status": "consent_required"}))
    result = CliRunner().invoke(cli, ["upload", str(file)])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["status"] == "consent_required"
    assert "account terms" in result.stdout


def test_completion_refusal_keeps_the_reservation_for_recovery(connected, tmp_path, monkeypatch):
    file = tmp_path / "small.mp4"
    file.write_bytes(b"movie")
    monkeypatch.setattr("moviestar.upload._json_request", lambda *_args: (409, {"status": "payment_grace"}))
    result = CliRunner().invoke(cli, ["upload", str(file), "--resume", INSTALLATION])
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "payment_grace"
    assert payload["reservation_id"] == INSTALLATION
    assert "account open" in payload["hint"]


def test_status_preserves_complimentary_grant_without_claiming_payment(connected,monkeypatch):
    plan=service_plan()
    plan['plan']='plus'
    entitlement={'source':'complimentary_test','test_grant':{'id':'10000000-0000-0000-0000-000000000001','expires_at':'2030-04-20T12:00:00Z','kind':'complimentary_test'}}
    plan['entitlement']={**entitlement,'operator':'private operator'}
    monkeypatch.setattr('moviestar.account._installation_request',lambda *_args:(200,status_response({'plan_status':'ok','plan':plan}),None))
    before=connected.read_text()
    result=CliRunner().invoke(cli,['account','status'])
    assert result.exit_code==0,result.output
    payload=json.loads(result.stdout)
    assert payload['plan']['entitlement']==entitlement
    assert payload['plan']['billing']['status']=='none'
    assert 'private operator' not in result.output
    assert connected.read_text()==before


def test_status_malformed_entitlement_keeps_connection_but_not_a_plan(connected,monkeypatch):
    plan=service_plan();plan['entitlement']={'source':'complimentary_test','test_grant':{'id':'invalid'}}
    monkeypatch.setattr('moviestar.account._installation_request',lambda *_args:(200,status_response({'plan_status':'ok','plan':plan}),None))
    result=CliRunner().invoke(cli,['account','status'])
    payload=json.loads(result.stdout)
    assert payload['status']=='connected'
    assert payload['plan_status']=='unavailable'
    assert payload['plan'] is None
