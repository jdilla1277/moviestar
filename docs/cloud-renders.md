# Preview and deliver an exact saved Cloud edit

To retain an existing verified output as reusable footage, see
[Save a render as a private asset](save-render-as-asset.md).

Local `export` and `export --preview` stay local. Remote renders explicitly use
one immutable saved version with the same engine and x264 encoder.
Saving or undoing instructions does not automatically render. A save verifies
instructions, so its proof can still say `execution_ready:false` and input bytes /
output `not_checked`. Explicit render admission separately checks the supported
saved state and pins authorized input bytes before queueing. A completed render
does not rewrite that earlier save proof.

For dialogue, layered tracks, and mastering, save the mix settings first, then
render that exact revision. The submit body remains `revision_id`/`kind`; it
accepts no competing mix or mastering override. Gain changes the already-routed
dialogue, not camera selection. Output includes an audio stream whenever source
audio or any placed track is audible; muting every audible layer removes the
output audio stream, matching local export. Revisions with saved
`audio_mix.mastering` require an audible output stream; all-muted mastered
revisions are rejected before any job or usage reservation is created.
Unreported source audio is not inferred. Undo creates a new saved revision:
render that revision to hear the restoration; earlier outputs retain their
original settings and URLs. Saving/undoing remains unmetered, while each
deliberately new render uses the existing allowance. Retried original render
keys recover the same job/output.

The self-serve Cloud profiles support one owned ready MP4 with trim instructions
and saved source-audio dialogue controls (`gain_db`, `muted`, `fade_in`,
`fade_out`) under account allowances. Private-preview rendering also applies
saved `audio_mix.mastering` (`linear` or `dynamic` loudness normalization with
`-c:v copy` video-packet parity) and up to 32 fixed-time layered audio tracks
(including repeated audio assets, source trims, fades, looping, and acyclic
speech ducking). When saved
`audio_mix.mastering` is applied, the independent verifier probes the delivered
AAC stream of the finished MP4 (`stage: "final_encoded_aac"`) and publishes
`loudness_normalization` (`measured`, `delta_lu`, `target_met`,
`true_peak_status`, `true_peak_limit_met`, `true_peak_overshoot_db`, and
combined `acceptance_met`) on the succeeded job and verified artifact across
CLI, API, and MCP; an unreachable target or peak overshoot publishes
`acceptance_met: false` honestly without failing the render. Layouts, captions,
and scene-attached audio tracks remain unsupported.

When the service advertises clip joins, both qualities render the same saved
revision under account allowances. Each active source is pinned and staged.
Read `moviestar cloud edits capabilities`: `environment` identifies the connected
service; `readiness` distinguishes current-account saving and rendering gates.
Registered runtimes do not establish worker liveness or reserve allowance.

Qualified version-3 workers use the account's existing allowance. A supported
ready owned asset has no additional editing-specific input-size limit, and
renders have no separate video-length or output-size allowance. This does not
raise the account's upload/storage limits or add unsupported editing features.
Preview is still 480px high; final uses full source dimensions padded to even
pixels, with verifiable square pixels (1:1).

Admission temporarily reserves the remaining account processing/output allowance;
the output ceiling is bounded by available account storage and includes room for
8192 metadata bytes. Actual use settles once and unused reservations are released.
Output storage is reserved for the actual candidate size before upload, so local
rendering does not block uploads by holding all remaining storage. If storage is
consumed meanwhile, publication can fail with `storage_limit`; no output upload
is authorized beyond the available account capacity. The account concurrency
limit still applies. Retain the same revision/kind/key after an uncertain reply.

API, CLI and MCP report the same `rendering.account_limits` and version-3 profiles.
`max_input_bytes` and `max_result_ms` are null because there is no additional
editor cap; account upload limits still apply. Readiness is not a reservation.
Input verification can take longer for larger originals; CLI submission allows
270 seconds and retains recovery identity if the reply is uncertain.

Historical profiles retain their accepted limits:

Existing version-1 enrollments retain their 30-second/64-MiB limits until an
operator qualifies and enrolls upgraded workers. Version-2 profiles remove that
separate result-duration cutoff and accept inputs up to 512 MiB. They reserve
processing/output ceilings based on the saved result duration, and settle actual
usage through the existing ledger. A long job may still exceed its resource
ceiling. Version 3 uses the account allowance instead of these extra ceilings.

| Kind | Local equivalent | Version-2 ceilings |
| --- | --- | --- |
| `preview` | `export --preview --video-encoder x264` | 480px high; up to 1 GiB output and 30 minutes processing |
| `final` | `export --video-encoder x264` | Square pixels (1:1), full source dimensions padded to even pixels, maximum 1920px edge; up to 2 GiB output and 60 minutes processing |

For result duration `d` milliseconds and `s = ceil(d/1000)`, preview reserves
`min(1800000, max(240000, 60000 + 4*d))` processing milliseconds and
`min(1073741824, max(16777216, 8388608 + 262144*s))` output bytes. Final reserves
`min(3600000, max(480000, 120000 + 8*d))` processing milliseconds and
`min(2147483648, max(67108864, 8388608 + 1048576*s))` output bytes.
Output allowance additionally reserves 8192 metadata bytes. Each accepted job
retains its exact profile/budgets across policy changes and retries. Old jobs and
outputs remain readable/downloadable. Inspection tools retain their separately
advertised bounds; a longer render does not expand their admission.

Final keeps the engine's full-quality x264 profile (fast, CRF 18), not the
preview's reduced resolution/quality. Bounds are admission/execution limits,
not promises that every input will fit. Oversized or failed outputs publish no
artifact; no lower-quality fallback is substituted. Single-source `preview` and
`final` renders are self-serve on eligible accounts under plan allowances
(check `moviestar cloud edits capabilities` for current service and worker
readiness); support does not imply unconditional availability.
Non-square-pixel (anamorphic) input is explicitly unsupported for Cloud final
in this slice and is rejected before a job or usage reservation is created.
Preview remains supported for otherwise admitted inputs. Local full export
continues to support its native pixel-aspect-ratio behavior; Cloud does not
silently stretch or resample the source to bypass this limit.
Use
`moviestar cloud capabilities` for the connected service's availability/bounds.
Its summary edit/render flags describe configured availability; current account
eligibility, exact input support and plan allowances are checked at submission. The detailed
`editing` and `rendering` sections describe the admitted operations/profiles.

```sh
moviestar cloud edits show "$PROJECT"
moviestar cloud renders submit "$PROJECT" --revision "$REVISION" \
  --kind preview --idempotency-key "$RETAINED_KEY"
moviestar cloud renders show "$PROJECT" "$JOB"
moviestar cloud artifacts list "$PROJECT" --revision "$REVISION"
moviestar cloud artifacts show "$PROJECT" "$ARTIFACT"
moviestar cloud artifacts download "$PROJECT" "$ARTIFACT" --out preview.mp4

# After reviewing the preview, request the SAME revision at full quality.
# FINAL_KEY is a different retained key; each new render reserves allowance.
moviestar cloud renders submit "$PROJECT" --revision "$REVISION" \
  --kind final --idempotency-key "$FINAL_KEY"
# Poll the returned final JOB, then download its returned ARTIFACT.
moviestar cloud artifacts download "$PROJECT" "$FINAL_ARTIFACT" --out final.mp4
```

The revision is required: the CLI never silently selects the latest edit.
Generate a unique retry key before the first submission. If omitted, the CLI
saves one before sending. Retain the key, exact request and returned job ID.
Repeating that submission recovers the same job, even after later edits. A new
key deliberately requests another render. Switching preview to final requires
a different key; both outputs can belong to the same revision. Changed intent with the same key
fails. After `submission_unconfirmed`, use the returned recovery command;
do not infer rollback or generate a replacement key.

`accepted` acknowledges the retained submission, not its current execution
state. Inspect `job.state`: a new job starts `queued`, while a replay may already
be `succeeded`, `failed` or `cancelled`. Poll nonterminal jobs through `queued`,
`running` and `verifying`. Only `succeeded` identifies an independently downloaded/decoded,
hash/size/media-verified artifact. Failure or cancellation publishes none.
Use `cloud renders cancel PROJECT JOB` to fence unfinished work. A completed
output is unchanged by cancellation, editing or undo.

Downloads create a new file without overwrite. They verify the advertised size
and SHA-256 before reporting `file_saved: true`, and send no account credential
to storage. An expired transfer can be retried for the same artifact without
rendering again. User download links last up to seven days and are bearer
capabilities: anyone holding one can download until expiry, even after account
access is withdrawn. New/refresh requests recheck current authorization. Keep
links private; deleting bytes or revoking storage credentials can stop them sooner.

First-party links tolerate ChatGPT’s `utm_source=chatgpt.com` decoration and
redirect to an unchanged storage signature. The CLI follows only one same-origin
first-party handoff to HTTPS private storage, never forwarding account credentials.
Older direct storage grants remain supported. Install this CLI update before a
service returning seven-day grants; older clients reject that lifetime. Worker
grants remain short and lease-bound.

The downloader permits HTTPS storage grants, plus same-origin loopback HTTP
only when connected to a loopback development service.

API paths below `/api/v1/account/cloud` are project-scoped:

| Action | Route |
| --- | --- |
| Submit | `POST /projects/P/render-jobs`, body `{revision_id,kind:"preview"}` or `{revision_id,kind:"final"}`, `Idempotency-Key` required |
| Read / cancel | `GET /projects/P/render-jobs/J`, `POST /projects/P/render-jobs/J/cancel` |
| List / inspect outputs | `GET /projects/P/artifacts?revision_id=R`, `GET /projects/P/artifacts/A` |
| Authorize download | `POST /projects/P/artifacts/A/download` returns a JSON GET grant, not bytes |

MCP exposes `moviestar_render_project`, `moviestar_get_project_render`,
`moviestar_cancel_project_render`, `moviestar_list_render_artifacts`,
`moviestar_get_render_artifact` and `moviestar_download_render_artifact` when
enabled. API, CLI and MCP use the same canonical job/artifact identities.
MCP returning a grant does not establish saving, playback or perception.

The project page supports viewing/downloading outputs under their generating
version. It has no editing or render controls. Outputs are not imported into the
source asset library. Version-3 accounts have no separate project render-count allowance; historical
profiles retain their earlier 20-job admission cap.
output bytes and in-flight storage holds count against storage capacity. No
automatic cleanup or unlimited retention is promised. Existing Activity and
Cloud allowance track one execution; reads, replay, download and saved edits
do not create another render debit. Provider costs remain separate.
Successful output allowance includes the MP4 plus 8 KiB of job/receipt metadata.
Artifact `size_bytes` is the downloadable MP4 size, without that metadata overhead.

Independent decoding proves file/media integrity, not that a person watched,
heard or approved the result. Inspect the actual preview before final delivery.


## See a frame from the rendered video

When `rendering.frame_inspection.submission_available` is true, request one JPEG
from an **exact verified artifact**. This does not render again or change the
edit. Times are integer milliseconds on that rendered file, excluding its end.
Source `screenshot`/`inspect` commands still inspect original footage.

```sh
moviestar cloud artifacts screenshot "$PROJECT" "$ARTIFACT" --at-ms 10000
# Retain the returned frame JOB and retry key; poll the SAME job.
moviestar cloud artifacts screenshot-show "$PROJECT" "$ARTIFACT" "$FRAME_JOB"
moviestar cloud artifacts screenshot-show "$PROJECT" "$ARTIFACT" "$FRAME_JOB" \
  --out rendered-frame.jpg
```

An omitted key is generated and saved before submission. After
`submission_unconfirmed`, retry the returned recovery command with the same key,
artifact and timestamp. A new key requests another processing job. Reopening and
image transfer do not reserve processing again. A failed job does not restart
when read. New filenames only; `file_saved:true` follows actual JPEG size/SHA
verification and atomic file creation.

The job binds `project_id`, `revision_id`, `render_job_id`, `artifact_id` and
`artifact_sha256`. Its `clock` is `rendered_result`; `result.requested_at_ms` is
your request, while `result.at_ms` is the observed decoded timestamp of the frame
at or before it (`selection:frame_at_or_before`). Engine/runtime and actual JPEG
dimensions/size/hash are returned. A newer edit or undo does not retarget an old
frame. Preview pixels do not certify a separately rendered final artifact.

API below the same account Cloud prefix:
`POST /projects/P/artifacts/A/screenshots` with `{at_ms:10000}` and retained
`Idempotency-Key`; `GET /projects/P/artifacts/A/screenshots/J` to reopen;
`GET /projects/P/artifacts/A/screenshots/J/image` for private JPEG bytes.
MCP tools are `moviestar_screenshot_render_artifact` and
`moviestar_get_render_artifact_screenshot`; successful reads include a native
JPEG image block as well as canonical job metadata. Delivery of a block is not
proof that a client displayed or perceived it.

Rendered-output inspection accepts verified personal render MP4s without a separate
input-size or duration cutoff. It allocates the account’s remaining Cloud processing
allowance, then settles actual usage and releases unused reservations. There is no
separate four-job queue limit. The inline image format remains one aspect-preserving
JPEG up to 640 pixels wide (no upscale) and 1 MiB; these image transport bounds do
not limit the video’s size or duration. Result timestamps use safe integer milliseconds. Pending image storage holds and actual saved
image bytes count toward capacity. Existing Cloud allowance and screenshot
Activity track this work, including its exact rendered-output links. The compatible
Activity kind is `asset_screenshot`; `resource_name` labels the rendered frame and
`rendered_output` identifies its exact target. Metered `output_bytes` includes
the JPEG plus existing job/receipt metadata; image `size_bytes` describes only
the downloadable JPEG. Access is
rechecked for requests, worker input/publication and image reads. Rendered-output
frame inspection is self-serve for verified renders on eligible accounts under
plan allowances when live inspection workers are available.
Unrendered compositions, storyboards and time windows are outside this action.

Local `inspect` uses the same observed decoded-time helper. Local `screenshot`
uses seek-based requested-time reporting; it is not an observed-PTS parity claim.

### When allowance cannot cover a reservation

A positive monthly balance does not guarantee admission. Before queueing,
preview reserves up to 240,000 ms processing and 16,785,408 output bytes;
full quality reserves up to 480,000 ms and 67,117,056 output bytes (including
8 KiB metadata). These are reservation ceilings, not actual processing
consumption or video duration. Actual usage settles after execution.

For example, 324,552 ms remaining cannot cover a 480,000 ms final reservation.
The API, remote CLI and MCP error give `details.reason`,
`required_reservation`, `remaining`, `resets_at` (UTC), the retained `request`
and `recovery`. Processing/output allowance, concurrency and the retained
project job cap have distinct reasons. An allowance rejection is not an
instruction to automatically retry: preserve the exact project, revision, kind
and idempotency key, resolve the blocker, then retry that request. Rejection
creates no render job or new usage reservation. Existing outputs can still be
listed and downloaded.

Eligible Free requests may include `details.upgrade` only when the observed
Plus capacity fits and the other admission gates permit the request. Offer
that returned action rather than guessing a checkout URL or promising a plan
change fixes unrelated limits. Currently this is an upgrade inquiry through
the existing support/account flow. An inquiry is not a checkout link or
confirmation that checkout is available for the account. Opening the handoff does not send email, purchase a plan, charge money or retry a render.
Wait for the UTC reset or for reservations to settle as appropriate; admission
is always checked again. Paid users and requests that Plus cannot accommodate
receive no upgrade offer. Local export still executes locally and does not
use Cloud allowance.
