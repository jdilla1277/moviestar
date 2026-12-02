# Share and download finished videos

For a walkthrough from your first upload to recipient playback, start with
[Sharing with Moviestar](sharing-guide.md). This page covers command behavior
and recovery in detail.

Local editing needs no account. Hosted upload and publication require a connected
installation and current account-wide terms/age consent; see [account setup](accounts.md).
These commands work when their service has enabled the corresponding feature.
A paused service returns a structured error; CLI availability alone does not
mean public publication is enabled.

## Find videos shared with your account

Check `moviestar shared --help` for support in the installed CLI build.
When the service enables recipient access, the human can accept an invitation
in their browser using the verified invited email. Connect the recipient's
installation through [account setup](accounts.md), then:

```sh
moviestar shared videos
moviestar shared videos --cursor CURSOR
moviestar shared download VIDEO_ID --out received.mp4 --dry-run
moviestar shared download VIDEO_ID --out received.mp4
```

`shared videos` reads one page of at most 50 accepted, currently accessible
finished videos. Its JSON contains `contract_version`, `videos`, `next_cursor`
and a next-action `hint`. Each video has its stable `id`, current `filename`,
sender handle `shared_by`, acceptance timestamp, byte size, duration/dimensions,
`permissions: ["watch", "download"]`, and validated service-relative paths.
Use `next_cursor` unchanged with the same account for the next page. There is no
automatic fetch-all. An empty successful page is different from a service or
authentication error. Pending invitations remain in the human's email/browser;
listing never accepts an invitation, creates a link, or sends an email.

`shared download` takes the UUID from that list and uses the installation's
existing credential. No email link or browser cookie is needed. The list is a
snapshot: the service checks access again for the metadata HEAD and media GET.
Revocation, held/deleted media and revoked installations stop future requests.
The human still accepts in the browser; the CLI does not accept access, agree
to terms, or approve an installation implicitly. The received file is the
published finished video, not its project, sources or edit history. Stable video
IDs follow the owner's current published cut.

Download `--dry-run` is offline and does not read credentials, contact the
service, create directories or write files. It reports `dry_run: true`,
`status: "would_download"`, `would_write_to`, `access_verified: false` and
`download_performed: false`; it does not claim an `out` file exists. The live
result reports `status: "downloaded"`, absolute `out`, `video_id`, `size_bytes`,
`account_required: true` and `download_performed: true`. The default filename is
`VIDEO_ID.mp4`; use `--out` for a chosen name. Server filenames never become
local paths. Transfers are bounded to the service-declared byte length and are
published atomically only after size/MP4 validation. Existing files, dangling
symlinks and destinations created during a transfer are preserved. Partial
temporary files are cleaned up on failure. A replacement between HEAD and GET
that changes size fails safely; retry the same video with a fresh read.

The service origin comes from the approved account connection or explicit
legacy-service configuration. A conflicting `MOVIESTAR_ACCOUNT_INSTALLATION_URL`
is rejected before credential lookup; reconnect explicitly to change services.
No request follows a redirect. Browser `watch_path` values require an independent
browser session; `download_path` values must match the fixed installation API.
The CLI validates these fields and derives its own authenticated destination
from the chosen UUID, never an arbitrary returned object/redirect URL. Credentials,
raw provider errors and unexpected response fields are not echoed.

The connected service must expose `recipient-videos-v1` through GET
`/api/v1/shared-videos` and GET/HEAD `/api/v1/shared-videos/:id/download`. It must
enable recipient access separately. An unknown version fails with
`unsupported_contract`; malformed pages fail with `invalid_response`; a paused
or unavailable service is never reported as an empty library. A revoked
installation reports `not_connected` on discovery: check `account status` and
let the human reconnect if needed. `account_action_required` asks the human to
finish account setup/current terms. `invalid_cursor` asks for a fresh first
page. An inaccessible download returns `not_found` without publishing a file.
Downloaded copies and transfers already admitted cannot be recalled.

These commands differ from owner `shares` (unlisted link history) and anonymous
`download WATCH_URL` below. Having an unlisted link still needs no recipient
account; accepting a restricted video does not create a forwardable link.

## Upload privately, then share

```sh
moviestar upload final.mp4 --dry-run
moviestar upload final.mp4 --idempotency-key upload-cut-1
moviestar share VIDEO_ID --dry-run
moviestar share VIDEO_ID --idempotency-key share-cut-1
```

`VIDEO_ID` is the UUID returned by upload. Upload stays private; sharing creates
an unlisted watch-and-download link for an existing, ready video without using
another storage slot. Free accounts have 100 asset slots and 1 GB total storage; Plus has 1,000
slots and 25 GB total storage. Sharing does not change storage usage.

Each finished MP4 can use any remaining portion of account storage. The service
checks stored originals and pending reservations before issuing transfer grants.
A 700 MB file fits a Free account with enough remaining storage. Large files use
multipart transfers from 100 MiB when supported by the service, with bounded part retries and recovery of provider-confirmed parts.

Read current plan, stored usage, pending reservations, and capacity eligibility:

```sh
moviestar account status
```

Upload and share `--dry-run` remain offline: no plan lookup, reservation,
transfer, publication, or email occurs. Their quota preview uses `plan:
"unknown"`, `limits_verified: false`, and unavailable current/projected usage.
The retained `free_limits` field is a compatibility reference to the Free
offering, not a verified allowance for the connected owner. A status read is
also only a snapshot; live upload admission checks and reserves capacity
atomically on the service.

Quota refusals identify the applicable rule, such as `file_too_large`,
`video_limit`, `storage_limit`, or `existing_video_over_limit`. Payment-grace
and account-deletion refusals retain their specific status and recovery hint.
Rejected uploads do not attempt publication or email. Keep the reported
idempotency key, or reservation ID when resuming, while following the recovery
instructions before retrying.

You can combine the two operations:

```sh
moviestar share final.mp4 --dry-run
moviestar share final.mp4 --idempotency-key handoff-cut-1
```

Live stdout is one JSON result with `video_id`, `link_id`, `url`, quota,
`upload_performed`, and `email_sent` (false when `--to` is omitted). `quota_scope: "link_publication"`
means its before/after snapshot covers link creation, after any upload has
already consumed storage; `quota.after` is the account's final usage. Uploading
a local file can use a slot even though link publication itself changes no
quota. Anyone with the unlisted link can
watch, download, and forward it without signing in. Ask before uploading or
publishing a user's private video when that action has not been authorized.

## Replace the cut behind existing links

When replacement is enabled on the service, use the existing video UUID to
publish a new finished MP4 behind **all** its active watch/download links:

```sh
moviestar shares replace VIDEO_ID new-cut.mp4 --dry-run
moviestar shares replace VIDEO_ID new-cut.mp4 --idempotency-key cut-v2
moviestar shares replacement-status VIDEO_ID REPLACEMENT_ID
moviestar shares replace VIDEO_ID new-cut.mp4 --resume REPLACEMENT_ID
moviestar shares cancel-replacement VIDEO_ID REPLACEMENT_ID
```

Review the owning account, current version, every active URL and projected
storage before replacing. Replacement `--dry-run` contacts the service for a
**read-only live preview**; it sends the filename and size, reserves nothing,
transfers no video bytes and writes no recovery record. The preview is a
snapshot. A live request checks access, version and capacity again.

Replacement uses no additional video slot. Storage is charged for the new cut
after publication, and temporary processing capacity is reserved separately.
The original cut stays available until a valid replacement commits, subject
to independent holds, pauses or deletion. Existing permissions remain in force;
revoked links stay revoked. Replacement sends no email and never edits the
local MP4 or project. It cannot target just one of a video's active links.

The CLI saves the original version, request key and file digest in private
account configuration before network work. It prints the key to stderr and
returns one JSON result on stdout. Retry the **same file and key**, or repeat
the same command to recover its saved request. Changing bytes or the filename
cannot silently reuse an interrupted request. A confirmed result reports
`status: "replaced"`, `video_replaced: true` and the new version.

Recovery stays bound to the service and the video's immutable UUID when you
reconnect the same account, even if the installation, credential or public
handle changes. Every retry authorizes the current connection with the service;
connecting a different account cannot take over the original request.

Older CLI recovery records used an installation grant as part of their location.
If one is found, `replacement_reconciliation_required` preserves its original
key and replacement ID and prevents a fresh request. Select the original
service, then explicitly retry with that key or `--resume`, or use
`replacement-status`/`cancel-replacement` for its ID. Reconciliation retains the
original expected version and file digest; it never substitutes a newer cut.

A lost completion reply can mean the new cut is already published:
`video_replaced: null` and `replacement_outcome: "unknown"` preserve that
uncertainty. Read `replacement-status` or retry the original request; do not
choose a fresh key. `--resume` retries completion without uploading again and
requires the original local record and matching file. Status and cancellation
need no local file and remain available when new replacements are paused.

Cancellation closes an unpublished request; it cannot undo a committed cut.
Wait for pending cleanup before starting a different replacement. Upload
capabilities expire, and retries never extend them. If bytes were never fully
uploaded, cancel the original request before deliberately starting another.
If the local recovery record is missing, inspect or cancel the original ID
rather than guessing a version or file binding. A fresh key for the same file
requests another version; use it only for an intentional new replacement.
Service replacement enablement is separate from ordinary upload and sharing.

## Email an unlisted link

```sh
moviestar share final.mp4 --to editor@example.com --dry-run
moviestar share final.mp4 --to editor@example.com --idempotency-key handoff-email-1
moviestar share VIDEO_ID --to editor@example.com --idempotency-key handoff-email-2
moviestar shares email LINK_ID --to editor@example.com --idempotency-key email-existing-1
moviestar shares deliveries LINK_ID
moviestar shares deliveries LINK_ID --cursor DELIVERY_ID
```

Use one exact address supplied or authorized by the human. If only a person's
name is known, ask for the address. `--dry-run` previews the address without
connecting, uploading, publishing, or emailing. Live addresses use a single
ASCII mailbox and are normalized to lowercase; display names, multiple
recipients, and custom subjects/messages/attachments are not accepted.

`share --to` uploads if necessary, creates an unlisted link, then requests its
email delivery. `shares email` emails an existing link without uploading or
creating another link. Each message names the owner's public handle, includes
the watch/download link, and explains that it can be forwarded. The recipient
needs no account. Sending email does not restrict who can use the link and does
not subscribe the recipient to updates.

A successful `share --to` preserves the publication status and includes
`email_sent: true`, `email_outcome`, and a delivery receipt. The receipt's
`status: "accepted"` means the email provider accepted the request; it does
**not** confirm inbox delivery. Delivery history lists recipients, request IDs,
statuses and times, one page at a time. It stays available if sending is paused
or the link is revoked.

If publication succeeds and email fails, stdout still includes `url`, `link_id`,
`video_id`, and the confirmed `publication_outcome`. A definite provider
rejection reports `email_failed` and `email_sent: false`. A lost or unverifiable
acknowledgement reports `delivery_pending` and `email_sent: null`: it may have
been sent. These incomplete handoffs exit with a nonzero status. Keep the
original link, recipient, and key; recover only the email step with the
`shares email` command printed in the hint. Do not re-upload or create a new
link to recover email.

Unchanged retries recover one durable request and do not deliberately send a
second message. Requests still in progress should be retried after at least a
minute. An uncertain request becomes `delivery_unknown` after the service's
23-hour safe retry window and is not sent again automatically. Check with the
recipient before deliberately resending with a **new** key. Reusing a key with
a different recipient or link is a conflict. A new key requests another email
and is subject to recipient/account/service limits; use it only when the human
wants another message. Revoked links and held/unready/deleted videos cannot be
emailed, including between reservation and provider submission.

Email sending must be enabled on the service separately from link creation.
If it is paused, preserve any returned link and delivery uncertainty; do not
claim the email was sent or that publication failed.

## Recover an interrupted handoff

The CLI prints a retry key to stderr before any network request. Preserve it
and retry the **same file or video** with `--idempotency-key KEY`. A file/key
retry recovers the existing upload and link rather than consuming another
video slot. Never reuse the key for different content.

When the service supplies a create-only upload condition, retries preserve
bytes already accepted for that reservation. The CLI checks completion and
validation before reporting the recovered video as ready. Recovery can return
`upload_performed: false` because no new bytes were stored. If completion or
validation cannot be confirmed, keep the reservation ID and follow the
`--resume` hint to continue without another transfer.

If the connection closes before the transfer reply arrives, the CLI reconciles
the same conditional-upload reservation before deciding how to retry. The
upload and composed share results retain `upload_performed: null` when it is
unknown whether this attempt stored bytes; readiness still requires successful
completion and validation. If the service confirms the object is missing, use
the reported same-key transfer retry instead of starting a new upload.

If upload succeeds but publication is rejected or cannot be confirmed, the
error includes `video_id`. An explicit service rejection is reported as
`publication_outcome: "rejected"` and `link_created: false` for this request;
previously published links are unaffected.

A lost response, generic server failure, or invalid success response has
`publication_outcome: "unknown"` and `link_created: null`. The service may
already have committed a public link. Do not assume the video remains private,
and do not switch to a new key. Reconcile by retrying just publication with
the **same video and original key**:

```sh
moviestar share VIDEO_ID --idempotency-key ORIGINAL_KEY
```

Success returns `publication_outcome: "shared"` or `"already_shared"` with the
active link. `link_created: false` on `already_shared` means the original link
was recovered, not that the video is private. A failure before attempting
publication reports `publication_outcome: "not_attempted"`.

Validation failure does not attempt new publication. A temporarily unavailable
validation step can be resumed with `moviestar upload FILE --resume RESERVATION_ID`
using the returned reservation ID. Once ready, share that video ID. No terms
are accepted or installation grants approved implicitly by these commands.

## List and revoke links

```sh
moviestar shares
moviestar shares --video VIDEO_ID
moviestar shares --video VIDEO_ID --cursor LINK_ID
moviestar unshare LINK_ID --dry-run
moviestar unshare LINK_ID
```

Listings return up to 50 links, including revoked history with `url: null`.
Continue with the returned `next_cursor`, retaining the same `--video` scope
(or omitting it for account-wide listing). Use `link_id` from share or `id`
from a listed link for revocation, not the video ID or URL slug.

Revocation is retryable and keeps the video, other links, and storage usage.
A revoked request key cannot reopen its link; deliberately choose a new key
if the owner wants a new link. A previously issued media URL can remain usable
for up to 60 seconds; transfers already started can finish, and downloaded
copies cannot be recalled.

## Delete an uploaded video

```sh
moviestar delete VIDEO_ID --dry-run
moviestar delete VIDEO_ID
```

Use the `video_id` from upload or share. `shares delete VIDEO_ID` is an alias.
Deletion permanently removes the hosted video and disables **all** its links;
local files and projects stay intact. A dry-run is an offline preview and does
not check ownership or contact the service.

`deleted` and `already_deleted` confirm that hosted cleanup completed and its
quota is available. Retrying the same video ID is safe and never affects a new
upload. `deletion_pending` means links are disabled but cleanup has not finished;
the slot and bytes remain charged. Retry the same ID to finish cleanup. If the
request or acknowledgement is lost, `deletion_outcome: "unknown"` and null
result flags mean the command cannot confirm what happened. Retry the same ID;
do not assume the video is still available or quota is unchanged.

Deletion remains available when new uploads or publication are paused, when the
account is full, or when it needs to renew hosted terms. Already downloaded
copies and transfers that started earlier cannot be recalled.

## Download for the next edit

```sh
moviestar download https://trymoviestar.com/v/SLUG --dry-run
moviestar download https://trymoviestar.com/v/SLUG --out incoming/cut.mp4
moviestar probe incoming/cut.mp4
```

Use the complete watch URL returned by sharing, including its opaque token.
Downloads need no recipient account and do not read a device credential.
Without `--out`, the default is `SLUG.mp4` in the current directory; the remote
filename never chooses a local path. Existing files and symlinks are never
overwritten, including if a destination appears during transfer. Failed or
interrupted transfers remove the temporary file and do not publish a partial
MP4. Transfers stream and require the exact declared byte length and MP4 signature. The download is a finished video, not source files,
project state, or edit history.

The download first checks the link with Moviestar, then follows only a validated
private-storage redirect. It sends no account bearer, cookies, or referrer.
If a link is revoked or a short-lived transfer URL expires, retry the original
watch URL rather than reusing a signed storage URL. Never put signed URLs,
account credentials, or full capability links in unrelated logs or analytics.

## Preview and local service targets

Owner commands use the same service origin as the connected installation.
`MOVIESTAR_ACCOUNT_INSTALLATION_URL` can explicitly select a Preview or local
service's `/api/v1/account/installation` endpoint. Outside loopback it must use
HTTPS. Connect/approve that installation on the intended service first.
The canonical watch site can differ from the API hostname, for example when a
deployment-specific API URL returns watch links on a stable branch alias.
Configure the exact watch origin **before** sharing in that setup:

```sh
export MOVIESTAR_ACCOUNT_INSTALLATION_URL=https://deployment.example/api/v1/account/installation
export MOVIESTAR_WATCH_ORIGIN=https://branch.example
```

`MOVIESTAR_WATCH_ORIGIN` must contain only an origin: no credentials, path
(except a trailing `/`), query, or fragment. It must use HTTPS outside loopback.
Invalid configuration stops live sharing/listing and downloads before network
work; sharing/listing check it before credential lookup or upload as well.
Owner revocation remains available even if the watch origin is misconfigured. The explicit watch origin is trusted consistently for
share responses, link listings, and anonymous downloads. Owner credentials
still go only to the configured API origin, never to the watch site.

Without that setting, owner responses must use their API origin. Downloads
accept production watch links, the configured API origin, and any explicit
watch origin. They do not broadly trust `vercel.app` or other preview domains.
Local HTTP storage redirects remain restricted to the watch link's same
loopback origin for development rehearsal.
