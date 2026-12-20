# Account usage and Activity

Read the same storage and monthly Cloud allowance shown on Web Usage. These
commands use your existing approved installation; they need no local media,
FFmpeg or Cloud worker. Local jobs are free.

```sh
moviestar account status
moviestar account usage
moviestar account activity --cloud --limit 10
```

If not connected, follow [account setup](accounts.md). Use the same service and
account in the browser and CLI. These commands require compatible client and
service versions; an older service may return unavailable.

`account usage` returns JSON with `usage`, `links`, and `support`:

| Field inside `usage` | Meaning |
| --- | --- |
| `plan`, `observed_at` | Current Free/Plus plan and snapshot time |
| `entitlement.source` (optional) | Server-reported `subscription`, `complimentary_test`, or `free`; access provenance, not proof of payment |
| `entitlement.test_grant` (optional) | Active complimentary grant UUID, UTC `expires_at`, and `kind=complimentary_test`, or null |
| `period_start`, `resets_at` | Exact UTC boundaries of the current calendar month |
| `limits` | Monthly processing milliseconds, output bytes, and simultaneous jobs |
| `usage` | Settled processing/output, separately reserved amounts, and executing jobs |
| `remaining` | Remaining monthly capacity after reservations |
| `storage.limits` | Stored asset count and total account bytes; no independent file-size limit |
| `storage.usage` | Stored assets/bytes and combined occupied amounts including pending uploads |
| `storage.remaining` | Available asset slots and bytes after pending uploads |

Processing milliseconds are normalized service allowance units, with the
operation's configured weight. They are not video duration, worker queue time,
or a dollar estimate. Bytes are exact integer counts (1 GB = 1,000,000,000 bytes).
Storage remains occupied until released; it does not reset each month. A
snapshot does not reserve capacity or guarantee that another job will fit.

When the service supplies entitlement metadata, both `account status` and
`account usage` preserve it. Complimentary access may temporarily enable Plus
capacity without a checkout, invoice or charge. The server determines the
effective plan and grant expiry; the CLI does not calculate eligibility from
its local clock, reset actual usage, or change a grant. After expiry or
revocation, read again for the current plan and remaining allowance. Existing
outputs remain subject to the same access checks. Older services may omit the
metadata; absence does not establish a purchase or an active test grant.
Malformed supplied metadata is reported as unavailable rather than inferred.
Operator identity, grant reasons and private billing fields are not returned.

## Explain usage with Activity

`account activity` lists logical tasks, with attempts nested inside their job.
Use `--cloud` to focus on Cloud jobs. Without it, the list also includes other
account Activity, including unmetered or historical entries.

```sh
moviestar account activity --cloud --limit 10
# If next_cursor is non-null, copy its exact value:
moviestar account activity --cloud --limit 10 --cursor COPIED_NEXT_CURSOR
```

Pages contain at most 50 tasks, each with up to 20 recent attempts and a total
`attempt_count`. Results include status, timestamps, current owned file/project
names when available, and `cloud_usage` when an existing allowance record is
linked. Names may be null after deletion or when unavailable. Failed or
cancelled work can have real provider costs while its monthly reservation is
released. Historical entries without an allowance record are not evidence of
zero current usage. Use `account usage` for authoritative monthly totals.

`actual_cost_usd` is a decimal string when evidenced and null when unknown.
These provider operating costs are **not customer charges**. Do not add attempt
rows to parent usage, infer dollars from elapsed time, or replace null with zero.

Reading, paging, reopening or following a download link schedules no processing,
creates no saved edit, and adds no charge. There are no automatic overage charges.

## Web and support handoffs

Both commands return `links.usage_url`, `links.activity_url`, and
`links.manage_assets_url` on the connected service, and compatible services also
return `links.billing_url` (`/account#billing`) for human-approved plan upgrades.
The browser may require its own sign-in. `support.email` and `support.url` let
you ask for more flexibility; opening the mailto link opens a composer and does
not send email.

Compatible services also expose `support.request_endpoint`
(`POST /api/v1/account/support-requests`) so an approved installation or agent
can file an upgrade, higher-limits, or partner inquiry without touching payment
or billing state:

```sh
moviestar account request-upgrade \
  --kind custom_limits \
  --message "Need higher monthly Cloud allowance for batch caption renders." \
  --requested-limits "100 GB storage, 10 concurrent Cloud jobs"
```

Pass `--kind design_partner|custom_limits|plus_upgrade|other`, optional
`--follow-up-email`, and optional `--idempotency-key` for safe retries. The
service derives account identity from your approved installation and rate-limits
requests to 5 per 24 hours per account.

Read commands do not purchase a plan, change payment information, cancel a plan,
or send support mail. `account request-upgrade` only files a human-reviewed
inquiry; it never charges a card or mutates your plan.

## Hosted MCP and HTTP

On a compatible hosted MCP server, use:

- `moviestar_get_usage` with `{}`.
- `moviestar_list_activity` with `{ "type": "cloud", "limit": 10 }`.
  Pass the returned `next_cursor` as `cursor` for another page.
- `moviestar_request_upgrade` with
  `{ "kind": "custom_limits", "message": "...", "idempotency_key": "YOUR_UUID" }`
  to file an upgrade, higher-limits, or partner inquiry on behalf of the signed-in
  account.

Sign in through the server's OAuth flow, or authenticate a developer-controlled
MCP client with a [personal API key](api-keys.md). Tool metadata is public;
account results require current authorization. Refresh your MCP connection's
tool metadata after a server update.

Personal API-key HTTP clients can use:

```http
GET /api/v1/account/usage
Authorization: Bearer YOUR_PERSONAL_API_KEY
```

```http
GET /api/v1/account/activity/tasks?type=cloud&limit=10
Authorization: Bearer YOUR_PERSONAL_API_KEY
```

```http
POST /api/v1/account/support-requests
Authorization: Bearer YOUR_PERSONAL_API_KEY
Content-Type: application/json
Idempotency-Key: YOUR_UUID

{"kind":"custom_limits","message":"Need higher monthly allowance for batch renders."}
```

CLI installation requests use the existing installation transport and credential
store. Never put credentials in command arguments or URLs. Clients cannot select
an account or override the clock; the server derives identity and monthly period.

## Recovery

A failed read exits unsuccessfully with a structured error. Missing or malformed
usage is unavailable, never a Free plan or a zero balance.

- `credential_invalid`: check `account status`; reconnect or replace a revoked
  key with the human's approval.
- `account_setup_required` / `account_required`: finish setup on the website.
- `account_consent_required`: read `account terms` and ask the human to review
  the current terms. Do not accept for them.
- `invalid_request`: use limits 1–50 and the exact returned cursor; omit account,
  date and unsupported filter arguments.
- `account_unavailable`: retry later. Keep the existing connection.
- `invalid_response`: use compatible client/service versions; no balance was
  inferred from the incomplete response.

## Estimated compute cost

On compatible services, screenshot Activity has `estimated_compute` on the job
and its attempts. `status: estimated` includes `amount_usd` (with the configured
adjustment) and `base_usd` (before adjustment), as exact USD strings. Attempts
include their pinned `policy_version` and `adjustment_multiplier`; the job sums
all its attempts, including failures and retries, once. Do not add that total
and the attempt amounts together.

Pending or unavailable estimates have null amounts and an explicit `reason`.
Missing worker pricing does not mean zero. Other job families are not covered
by this first integration. Local reads and metadata edits remain unmetered.

The method is single-slot worker occupancy, measured from attempt claim to its
terminal timestamp, not video duration or weighted allowance milliseconds.
This is an estimate of compute only: storage, transfer, database/API, idle host
cost and billing minimums/credits/discounts outside the configured rate are not
included. It is not an AWS invoice or a customer charge. Actual provider costs
remain in their separate receipt fields and may arrive later.

Estimates persist at completion; polling does not calculate new work or change
money. A newly configured price applies to new attempts; existing estimates
retain their original rate and adjustment. Future reconciliation can compare
these original estimates with provider evidence without issuing a new charge.
