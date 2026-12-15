"""Stateless URL imports. Only retry identifiers may leave the request body."""
from __future__ import annotations

import json
import time
from uuid import uuid4

import click

from moviestar.cloud import _connection, _capabilities, _fail, _request
from moviestar.cloud_asset_upload import _KEY, _UUID, _FORMATS, _HINTS

_COMMAND = "cloud assets import"
_PENDING = ("queued", "running", "committing")
_ERRORS = {
    **_HINTS,
    "asset_import_unavailable": "Check cloud capabilities and retry with the same key.",
    "import_concurrency_limit": "Wait for an active import to finish.",
    "source_url_expired": "Generate a fresh signed URL and submit with a new --idempotency-key.",
    "source_url_ssrf_blocked": "Use a direct public HTTPS origin on port 443.",
    "source_url_redirect_blocked": "Sign the final URL directly. Redirects are unsupported.",
    "source_url_forbidden": "Check read permissions and the signature.",
    "source_url_not_found": "Check that the object exists.",
    "source_url_unreachable": "Check origin availability and response length.",
    "import_timeout": "Submit a fresh URL with a new key.",
    "duration_limit": "Use a shorter original.",
    "idempotency_conflict": "Reuse the original URL and filename or choose a new key.",
}


def _job(command, response, expected=None):
    status, body = response
    if status not in (200, 202):
        error = body.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if not isinstance(code, str) or code not in _ERRORS:
            code = "asset_import_unavailable"
        _fail(command, code, _ERRORS[code])
    raw = body.get("job")
    if not isinstance(raw, dict):
        raw = {}
    job_id, state = raw.get("id"), raw.get("state")
    if (not isinstance(job_id, str) or not _UUID.fullmatch(job_id)
            or (expected and job_id != expected)
            or state not in (*_PENDING, "succeeded", "failed", "expired")):
        _fail(command, "invalid_response", "Preserve the retry identifiers and check the service.")
    job = {"id": job_id, "state": state}
    size = raw.get("bytes_transferred")
    if type(size) is int and size >= 0:
        job["bytes_transferred"] = size
    if state == "succeeded":
        asset = raw.get("asset_id")
        if not isinstance(asset, str) or not _UUID.fullmatch(asset):
            _fail(command, "asset_unavailable", "Check whether this asset was deleted.", job=job)
        job["asset_id"] = asset
    if state in ("failed", "expired"):
        code = raw.get("failure_code")
        job["failure_code"] = code if isinstance(code, str) and code in _ERRORS else "import_failed"
    return job


def _emit(command, job):
    code = job.get("failure_code")
    if code:
        _fail(command, code, _ERRORS.get(code, "Inspect the original and retry with a new key."), job=job)
    click.echo(json.dumps({"command": command, "status": job["state"], "job": job}))


def _endpoint(base):
    return base.removesuffix("/account/cloud") + "/assets/imports"


@click.command("import")
@click.argument("source_url")
@click.option("--filename", required=True)
@click.option("--display-name")
@click.option("--idempotency-key")
@click.option("--wait/--no-wait", default=True, show_default=True)
@click.option("--timeout", type=click.IntRange(0, 86400), default=300, show_default=True)
def import_asset(source_url, filename, display_name, idempotency_key, wait, timeout):
    """Copy a direct signed HTTPS URL into the account library.

    Pass - to read the URL from stdin. After expiry use a fresh URL and a new key.
    """
    if source_url == "-":
        source_url = click.get_text_stream("stdin").readline(4098).rstrip("\r\n")
    key = str(uuid4()) if idempotency_key is None else idempotency_key
    if (not _KEY.fullmatch(key) or not source_url.lower().startswith("https://")
            or len(source_url) > 4096 or "." not in filename
            or filename.rsplit(".", 1)[1].lower() not in _FORMATS):
        _fail(_COMMAND, "invalid_request", "Check the HTTPS URL, filename and retry key.")
    base, token = _connection(_COMMAND)
    caps = _capabilities(_COMMAND, base, token).get("asset_import")
    if not isinstance(caps, dict) or caps.get("contract_version") != "asset-import-v1":
        _fail(_COMMAND, "unsupported_operation", "Check the connected service's import capabilities.")
    # Explicit retries must be able to recover a job while the pool is offline.
    if caps.get("submission_available") is not True and idempotency_key is None:
        _fail(_COMMAND, "asset_import_unavailable", _ERRORS["asset_import_unavailable"])
    payload = {"source_url": source_url, "filename": filename}
    if display_name is not None:
        payload["display_name"] = display_name
    click.echo(json.dumps({"idempotency_key": key}), err=True)
    url = _endpoint(base)
    job = _job(_COMMAND, _request(url, token, payload=payload, key=key))
    job_id = job["id"]
    click.echo(json.dumps({"job_id": job_id, "idempotency_key": key}), err=True)
    deadline = time.monotonic() + timeout
    while wait and job["state"] in _PENDING:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _fail(_COMMAND, "timeout", f"Import continues. Run moviestar cloud assets import-show {job_id}", job=job)
        time.sleep(min(2, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            continue
        job = _job(_COMMAND, _request(url + "/" + job_id, token, timeout=min(15, remaining)), job_id)
    _emit(_COMMAND, job)


@click.command("import-show")
@click.argument("job_id")
def import_show(job_id):
    """Read one import receipt without submitting another download."""
    command = "cloud assets import-show"
    if not _UUID.fullmatch(job_id):
        _fail(command, "invalid_request", "Use the job UUID returned by import.")
    base, token = _connection(command)
    _emit(command, _job(command, _request(_endpoint(base) + "/" + job_id, token), job_id.lower()))


def register_asset_import(cloud):
    assets = cloud.commands["assets"]
    assets.add_command(import_asset)
    assets.add_command(import_show)
