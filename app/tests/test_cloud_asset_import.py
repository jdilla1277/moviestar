import json
import pytest
from click.testing import CliRunner
from moviestar.cli import cli
from moviestar import cloud_asset_import as imports

JOB = "123e4567-e89b-42d3-a456-426614174001"
ASSET = "123e4567-e89b-42d3-a456-426614174002"
URL = "https://example.org/clip?secret=keep_private"
BASE = ["cloud", "assets"]
ARGS = [*BASE, "import", URL, "--filename", "a.mov", "--idempotency-key", "retry"]


@pytest.fixture
def service(monkeypatch):
    calls = []
    monkeypatch.setattr(imports, "_connection", lambda _: ("https://example.org/api/v1/account/cloud", "token"))
    monkeypatch.setattr(imports, "_capabilities", lambda *_: {"asset_import": {
        "contract_version": "asset-import-v1", "submission_available": True}})
    def request(url, credential, **options):
        assert credential == "token"
        calls.append((url, options))
        if options.get("payload"):
            assert options["payload"] == {"source_url": URL, "filename": "a.mov"}
            assert options["key"] == "retry"
            return 202, {"job": {"id": JOB, "state": "queued", "debug": URL}}
        assert url.endswith("/api/v1/assets/imports/" + JOB)
        return 200, {"job": {"id": JOB, "state": "succeeded", "asset_id": ASSET, "asset": {"id": ASSET, "debug": URL}}}
    monkeypatch.setattr(imports, "_request", request)
    monkeypatch.setattr(imports.time, "sleep", lambda _: None)
    return calls


def test_poll_and_reopen(service):
    runner = CliRunner()
    result = runner.invoke(cli, ARGS)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["job"]["asset_id"] == ASSET
    assert JOB in result.stderr and "retry" in result.stderr
    assert "keep_private" not in result.output
    assert len(service) == 2
    assert runner.invoke(cli, [*BASE, "import-show", JOB]).exit_code == 0
    assert len(service) == 3


def test_no_wait_and_timeout(service):
    runner = CliRunner()
    assert json.loads(runner.invoke(cli, [*ARGS, "--no-wait"]).stdout)["job"]["state"] == "queued"
    result = runner.invoke(cli, [*ARGS, "--timeout", "0"])
    assert result.exit_code == 1 and "import-show " + JOB in result.stdout
    assert len(service) == 2


@pytest.mark.parametrize("code", ["source_url_expired", "asset_import_unavailable"])
def test_terminal_retry_and_redaction(service, monkeypatch, code):
    monkeypatch.setattr(imports, "_request", lambda *_a, **_k: (200, {"job": {
        "id": JOB, "state": "failed", "failure_code": code, "message": URL}}))
    result = CliRunner().invoke(cli, ARGS)
    assert result.exit_code == 1 and "new" in result.stdout
    assert "keep_private" not in result.output


def test_transient_poll_preserves_receipt_and_safe_metadata(service, monkeypatch):
    asset = dict(id=ASSET, owner_account_id=JOB, kind="video", format="mov",
                 content_type="video/quicktime", filename="a.mov", state="ready",
                 created_at="2026-12-15T00:00:00Z", ready_at=None, size_bytes=10,
                 metadata={"duration_ms": 5, "sha256": "a"*64, "debug": URL}, url=URL)
    responses = iter([(202, {"job": {"id": JOB, "state": "queued"}, "replayed": False}),
                      (0, {}), (429, {}), (503, {}),
                      (200, {"job": {"id": JOB, "state": "succeeded", "asset_id": ASSET,
                                     "filename": "a.mov", "source_host": "example.org", "asset": asset}})])
    monkeypatch.setattr(imports, "_request", lambda *_a, **_k: next(responses))
    result = CliRunner().invoke(cli, ARGS)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["idempotency_key"] == "retry" and data["replayed"] is False
    assert data["job"]["filename"] == "a.mov" and data["job"]["source_host"] == "example.org"
    assert data["job"]["asset"]["metadata"] == {"duration_ms": 5, "sha256": "a"*64}
    assert "keep_private" not in result.output


def test_timeout_preserves_retry_identity(service, monkeypatch):
    now = [0]
    monkeypatch.setattr(imports.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(imports.time, "sleep", lambda t: now.__setitem__(0, now[0]+t))
    monkeypatch.setattr(imports, "_request", lambda *_a, **kw: (
        (202, {"job": {"id": JOB, "state": "queued"}}) if "payload" in kw else (502, {})))
    result = CliRunner().invoke(cli, [*ARGS, "--timeout", "9"])
    data = json.loads(result.stdout)
    assert data["job"]["id"] == data["job_id"] == JOB
    assert data["idempotency_key"] == "retry" and "import-show " + JOB in data["hint"]
    assert now[0] == 9


def test_failed_submission_and_uppercase_reopen(service, monkeypatch):
    assert CliRunner().invoke(cli, [*BASE, "import-show", JOB.upper()]).exit_code == 0
    monkeypatch.setattr(imports, "_request", lambda *_a, **kw: (401, {}))
    data = json.loads(CliRunner().invoke(cli, ARGS).stdout)
    assert data["status"] == "credential_invalid" and data["idempotency_key"] == "retry"


@pytest.mark.parametrize("url,name,label", [
    (URL+"#fragment", "a.mov", "a"), (URL+" ", "a.mov", "a"), (URL, "../a.mov", "a"),
    (URL, " a.mov", "a"), (URL, "é"*120+".mov", "a"), (URL, "a.mov", "x\u202e"),
    (URL, "a.mov", " name"), (URL, "a.mov", "a"*241),
])
def test_preflight_rejects_before_submission(service, url, name, label):
    result = CliRunner().invoke(cli, [*BASE, "import", url, "--filename", name, "--display-name", label])
    assert not service
    assert json.loads(result.stdout)["status"] == "invalid_request"
