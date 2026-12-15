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


def test_expiry_and_redaction(service, monkeypatch):
    monkeypatch.setattr(imports, "_request", lambda *_a, **_k: (200, {"job": {
        "id": JOB, "state": "failed", "failure_code": "source_url_expired", "message": URL}}))
    result = CliRunner().invoke(cli, ARGS)
    assert result.exit_code == 1 and "new" in result.stdout
    assert "keep_private" not in result.output
