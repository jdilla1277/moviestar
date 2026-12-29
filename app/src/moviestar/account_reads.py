"""Read the hosted account meter and grouped Activity without local policy math."""
from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import click

from moviestar.account_plan import public_entitlement

_COUNT_MAX = 2**53 - 1
_UUID = re.compile(r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$", re.I)
_CURSOR = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_RETRY_KEY = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_EMAIL = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
_REQUEST_KINDS = ("design_partner", "custom_limits", "plus_upgrade", "other")
_ERRORS = {
    "credential_invalid": "Run 'moviestar account status' and reconnect this installation if needed.",
    "account_required": "Complete your account setup on the service website.",
    "account_setup_required": "Complete your account setup on the service website.",
    "account_consent_required": "Run 'moviestar account terms' and review the current terms, then retry.",
    "invalid_request": "Use the command help for supported pagination, filters, and request fields.",
    "idempotency_conflict": "This idempotency key already belongs to a different request. Retry the original request or pass a new --idempotency-key.",
    "rate_limited": "Daily support request limit reached (5 per 24 hours). Retry later or email support directly.",
    "unsupported_operation": "The connected service does not support agentic support requests yet. Email support or update the service.",
    "support_unavailable": "Support requests are temporarily unavailable. Preserve your --idempotency-key and retry later.",
    "account_unavailable": "Account data is unavailable. Retry later; missing usage is not zero. Your connection has not been removed.",
    "invalid_response": "The service returned unsupported or incomplete account data. Update compatible client/service versions and retry; no balance was inferred.",
}


def _fail(code: str, *, error_extra=None, **extra) -> None:
    err = {"code": code, "message": _ERRORS[code],
           "retryable": code in ("account_unavailable", "support_unavailable", "rate_limited")}
    if error_extra:
        err.update(error_extra)
    click.echo(json.dumps({"error": err, **extra}, indent=2))
    raise click.exceptions.Exit(1)


def _count(value):
    return type(value) is int and 0 <= value <= _COUNT_MAX


def _date(value):
    if not isinstance(value, str) or len(value) > 64 or not re.match(r"^\d{4}-\d\d-\d\dT", value):
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
    except ValueError:
        return False


def _optional(check):
    return lambda value: value is None or check(value)


def _text(value):
    return isinstance(value, str) and len(value) <= 240


def _id(value):
    return isinstance(value, str) and _UUID.fullmatch(value) is not None


def _fields(value, checks):
    if not isinstance(value, dict) or any(key not in value or not check(value[key]) for key, check in checks.items()):
        return None
    return {key: value[key] for key in checks}


def _usage(value):
    result = _fields(value, {"schema_version": lambda v: type(v) is int and v == 1,
                            "observed_at": _date, "plan": lambda v: v in ("free", "plus"),
                            "period_start": _date, "resets_at": _date})
    if result is None:
        return None
    if "entitlement" in value:
        entitlement = public_entitlement(value["entitlement"])
        if entitlement is None:
            return None
        result["entitlement"] = entitlement
    groups = {
        "limits": ("processing_ms", "output_bytes", "concurrent_jobs"),
        "usage": ("processing_ms", "output_bytes", "reserved_processing_ms", "reserved_output_bytes", "executing_jobs"),
        "remaining": ("processing_ms", "output_bytes"),
    }
    for name, keys in groups.items():
        group = _fields(value.get(name), dict.fromkeys(keys, _count))
        if group is None:
            return None
        result[name] = group
    storage = value.get("storage")
    if not isinstance(storage, dict):
        return None
    result["storage"] = {}
    for name, keys in {
        "limits": ("stored_assets", "total_bytes", "per_file_bytes"),
        "usage": ("stored_assets", "used_assets", "stored_bytes", "used_bytes"),
        "remaining": ("assets", "bytes"),
    }.items():
        group = _fields(storage.get(name), dict.fromkeys(keys, _count))
        if group is None:
            return None
        result["storage"][name] = group
    occupied = result["storage"]["usage"]
    if occupied["used_assets"] < occupied["stored_assets"] or occupied["used_bytes"] < occupied["stored_bytes"]:
        return None
    return result


def _compute_estimate(value):
    if value is None:
        return None
    money = lambda v: isinstance(v, str) and re.fullmatch(r"\d{1,20}(?:\.\d{1,12})?", v) is not None
    result = _fields(value, {
        "status": lambda v: v in ("estimated", "pending", "unavailable"),
        "amount_usd": _optional(money), "base_usd": _optional(money),
        "reason": lambda v: v in (None, "pricing_missing", "missing_timing", "running", "awaiting_attempt", "incomplete_pricing"),
        "scope": lambda v: v == "compute", "method": lambda v: v == "attempt_occupancy_v1",
        "policy_version": _optional(_id),
        "adjustment_multiplier": _optional(lambda v: isinstance(v, str) and re.fullmatch(r"\d+(?:\.\d+)?", v) is not None),
    })
    if result is None:
        return False
    valid = (result["amount_usd"] is not None and result["base_usd"] is not None and result["reason"] is None) if result["status"] == "estimated" else (result["amount_usd"] is None and result["base_usd"] is None and result["reason"] is not None)
    if not valid:
        return False
    if "attempt_count" in value:
        if not _count(value["attempt_count"]):
            return False
        result["attempt_count"] = value["attempt_count"]
    return result


def _entry(value, *, task=False):
    result = _fields(value, {
        "id": _id, "operation_id": _id, "kind": lambda v: _text(v) and 0 < len(v) <= 64,
        "state": lambda v: _text(v) and 0 < len(v) <= 64, "created_at": _date,
        "finished_at": _optional(_date), "project_id": _optional(_id), "asset_id": _optional(_id),
        "parent_operation_id": _optional(_id), "elapsed_ms": _optional(_count),
        "failure_code": _optional(lambda v: _text(v) and len(v) <= 64),
        "actual_cost_usd": _optional(lambda v: isinstance(v, str) and re.fullmatch(r"\d{1,20}(?:\.\d{1,6})?", v) is not None),
        "cost_receipts": _count, "historical": lambda v: type(v) is bool,
    })
    if result is None:
        return None
    if "estimated_compute" in value:
        estimate = _compute_estimate(value["estimated_compute"])
        if estimate is False:
            return None
        result["estimated_compute"] = estimate
    if "cost_status" in value:
        if value["cost_status"] not in ("unmapped", "pending", "missing", "partial", "compute_reconciled", "needs_reconciliation"):
            return None
        result["cost_status"] = value["cost_status"]
    if not task:
        return result
    for name, check in {"resource_name": _optional(_text), "project_name": _optional(_text), "attempt_count": _count}.items():
        if name in value:
            if not check(value[name]):
                return None
            result[name] = value[name]
    if "attempts" in value:
        attempts = value["attempts"]
        if not isinstance(attempts, list) or len(attempts) > 20:
            return None
        parsed = [_entry(a) for a in attempts]
        if any(a is None for a in parsed):
            return None
        result["attempts"] = parsed
    if "rendered_output" in value:
        output = value["rendered_output"]
        result["rendered_output"] = None
        if output is not None:
            parsed = _fields(output, {**dict.fromkeys(("project_id", "revision_id", "render_job_id", "artifact_id"), _id),
                                     "artifact_sha256": lambda v: isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) is not None})
            if parsed is None:
                return None
            result["rendered_output"] = parsed
    if "cloud_usage" in value:
        usage = value["cloud_usage"]
        result["cloud_usage"] = None
        if usage is not None:
            parsed = _fields(usage, {"period_start": _date,
                "state": lambda v: v in ("reserved", "running", "succeeded", "released"),
                **dict.fromkeys(("processing_ms", "output_bytes", "reserved_processing_ms", "reserved_output_bytes"), _count)})
            if parsed is None:
                return None
            result["cloud_usage"] = parsed
    return result


def _public_response(body, origin, *, activity):
    if not isinstance(body, dict) or body.get("local_execution_free") is not True or body.get("automatic_overage_charges") is not False:
        return None
    links = body.get("links")
    expected = {"usage_url": origin + "/activity", "activity_url": origin + "/activity?view=activity",
                "manage_assets_url": origin + "/account/assets"}
    if not isinstance(links, dict) or any(links.get(k) != v for k, v in expected.items()):
        return None
    public_links = dict(expected)
    if "billing_url" in links:
        if links["billing_url"] not in (origin + "/account#billing", origin + "/account"):
            return None
        public_links["billing_url"] = links["billing_url"]
    raw_support = body.get("support")
    support = _fields(raw_support, {"email": lambda v: isinstance(v, str) and _EMAIL.fullmatch(v) is not None,
                                    "url": lambda v: isinstance(v, str) and len(v) <= 4096})
    if support is None or not support["url"].startswith("mailto:" + support["email"] + "?"):
        return None
    if "request_endpoint" in raw_support:
        if raw_support["request_endpoint"] != origin + "/api/v1/account/support-requests":
            return None
        support["request_endpoint"] = raw_support["request_endpoint"]
    result = {"links": public_links, "support": support, "local_execution_free": True, "automatic_overage_charges": False}
    if not activity:
        usage = _usage(body.get("usage"))
        return None if usage is None else {"usage": usage, **result}
    items, cursor = body.get("items"), body.get("next_cursor")
    if "next_cursor" not in body or not isinstance(items, list) or len(items) > 50 or (cursor is not None and not (isinstance(cursor, str) and _CURSOR.fullmatch(cursor))):
        return None
    parsed = [_entry(item, task=True) for item in items]
    if any(item is None for item in parsed) or body.get("provider_costs_are_customer_charges") is not False:
        return None
    return {"items": parsed, "next_cursor": cursor, **result, "provider_costs_are_customer_charges": False}


def _read(command, *, activity=False, limit=20, cursor=None, cloud_only=False):
    # Share the established installation/origin and no-redirect HTTP helpers.
    # No capability preflight or media operation is necessary for these reads.
    from moviestar.cloud import _connection, _request
    endpoint, credential = _connection(command)
    parsed = urlsplit(endpoint)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = "/api/v1/account/usage"
    if activity:
        query = {"limit": limit}
        if cursor:
            query["cursor"] = cursor
        if cloud_only:
            query["type"] = "cloud"
        path = "/api/v1/account/activity/tasks?" + urlencode(query)
    status, body = _request(origin + path, credential)
    if status != 200:
        code = body.get("error", {}).get("code") if isinstance(body.get("error"), dict) else None
        _fail("credential_invalid" if status == 401 else code if isinstance(code,str) and code in _ERRORS else "account_unavailable")
    result = _public_response(body, origin, activity=activity)
    if result is None:
        _fail("invalid_response")
    click.echo(json.dumps(result, indent=2))


def register_account_reads(account):
    @account.command("usage")
    def usage():
        """Read storage and this month's Cloud allowance for my connected account.

        Shows the same used, reserved, remaining and UTC reset values as Web
        Usage. When supplied by the service, entitlement.source and
        entitlement.test_grant distinguish subscription from complimentary
        access and expose its expiry. This is not proof of payment.
        Local jobs are free. No job, reservation or automatic overage
        charge is created by this read. Missing data is an error, not zero.

        Next: 'moviestar account activity --cloud' explains the tasks behind
        usage. Returned links open Web Usage, assets and a support email
        composer; opening the composer does not send email.
        """
        _read("account usage")

    @account.command("activity")
    @click.option("--limit", type=click.IntRange(1, 50), default=20, show_default=True, help="Tasks per page, not attempt rows.")
    @click.option("--cursor", help="Opaque next_cursor from the previous page; retain it unchanged.")
    @click.option("--cloud", "cloud_only", is_flag=True, help="Show Cloud jobs only.")
    def activity(limit, cursor, cloud_only):
        """Read task history, allowance and nested attempts without executing work.

        rendered_output identifies the exact revision, job, artifact and SHA-256
        for successful render_preview or render_final tasks and inspections.
        Inspections use the existing asset_screenshot or asset_storyboard kinds.
        Their output_bytes counts the encoded JPEG plus job metadata;
        image.size_bytes is the downloadable JPEG alone.

        Screenshot estimated_compute is a compute-only estimate, separate from
        actual provider receipts. Read its status/reason and never add the job
        total to its nested attempt amounts.

        Provider costs are diagnostic operating costs, never customer charges;
        null means unknown, not zero. Attempts do not duplicate task usage.
        Historical records are not a current-month usage total. Use 'account
        usage' for current remaining capacity and the exact reset date.
        """
        if cursor is not None and not _CURSOR.fullmatch(cursor):
            _fail("invalid_request")
        _read("account activity", activity=True, limit=limit, cursor=cursor, cloud_only=cloud_only)

    @account.command("request-upgrade")
    @click.option("--kind", type=click.Choice(_REQUEST_KINDS), default="custom_limits", show_default=True,
                  help="Request category for the Moviestar team.")
    @click.option("--message", required=True, help="Use case and context (1-4000 chars; never include payment details or secrets).")
    @click.option("--requested-limits", default=None, help="Optional target monthly processing, output, storage, or concurrency limits (1-500 chars).")
    @click.option("--follow-up-email", default=None, help="Optional reply email if different from your account email.")
    @click.option("--idempotency-key", default=None, help="Stable retry key (UUID generated automatically if omitted).")
    def request_upgrade(kind, message, requested_limits, follow_up_email, idempotency_key):
        """Submit an authenticated design-partner, custom-limit, or Plus upgrade request.

        Returns a durable request ID and the account billing URL without
        collecting payment details in the terminal. Retain the returned
        idempotency_key when retrying after uncertain network replies so the
        same request ID is recovered without duplicating notifications.
        """
        cleaned_message = message.strip()
        if not cleaned_message or len(cleaned_message) > 4000:
            _fail("invalid_request")
        payload = {"kind": kind, "message": cleaned_message}
        if requested_limits is not None:
            cleaned_limits = requested_limits.strip()
            if not cleaned_limits or len(cleaned_limits) > 500:
                _fail("invalid_request")
            payload["requested_limits"] = cleaned_limits
        if follow_up_email is not None:
            cleaned_email = follow_up_email.strip().lower()
            if not cleaned_email or len(cleaned_email) > 254 or not _EMAIL.fullmatch(cleaned_email):
                _fail("invalid_request")
            payload["follow_up_email"] = cleaned_email
        retry_key = str(uuid4()) if idempotency_key is None else idempotency_key.strip()
        if not _RETRY_KEY.fullmatch(retry_key):
            _fail("invalid_request")

        from moviestar.cloud import _connection, _request
        endpoint, credential = _connection("account request-upgrade")
        parsed = urlsplit(endpoint)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        status, body = _request(
            origin + "/api/v1/account/support-requests",
            credential,
            payload=payload,
            key=retry_key,
            method="POST",
        )
        if status not in (200, 201):
            raw_error = body.get("error") if isinstance(body.get("error"), dict) else {}
            code = raw_error.get("code")
            if status == 401:
                resolved = "credential_invalid"
            elif status in (404, 405):
                resolved = "unsupported_operation"
            elif isinstance(code, str) and code in _ERRORS:
                resolved = code
            else:
                resolved = "support_unavailable"
            error_extra = {}
            if resolved == "rate_limited":
                retry_after = raw_error.get("retry_after_seconds")
                if type(retry_after) is int and 1 <= retry_after <= _COUNT_MAX:
                    error_extra["retry_after_seconds"] = retry_after
            _fail(resolved, error_extra=error_extra, idempotency_key=retry_key)

        result = _public_support_response(body, origin, retry_key)
        if result is None:
            _fail("invalid_response", idempotency_key=retry_key)
        click.echo(json.dumps(result, indent=2))


def _public_support_response(body, origin, expected_key):
    if (
        not isinstance(body, dict)
        or body.get("status") != "received"
        or type(body.get("replayed")) is not bool
        or body.get("idempotency_key") != expected_key
        or body.get("billing_url") not in (origin + "/account#billing", origin + "/account")
        or not isinstance(body.get("support_email"), str)
        or not _EMAIL.fullmatch(body["support_email"])
    ):
        return None
    req = _fields(
        body.get("request"),
        {
            "id": _id,
            "kind": lambda v: v in _REQUEST_KINDS,
            "created_at": _date,
            "plan": lambda v: v in ("free", "plus"),
            "contact_available": lambda v: type(v) is bool,
        },
    )
    if req is None:
        return None
    return {
        "status": "received",
        "replayed": body["replayed"],
        "request": req,
        "idempotency_key": expected_key,
        "billing_url": body["billing_url"],
        "support_email": body["support_email"],
    }
