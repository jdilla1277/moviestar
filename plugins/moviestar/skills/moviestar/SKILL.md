---
name: moviestar
description: Edit and verify videos with the Moviestar CLI. Use for trimming, transcript search, multicamera composition, scene layout and motion, captions, overlays, audio mixing, rendering, sharing or downloading finished videos, or inspecting Moviestar projects and exports. Do not use for image-only editing or unrelated FFmpeg administration.
metadata:
  openclaw:
    requires:
      bins:
        - moviestar
        - ffmpeg
        - ffprobe
    homepage: https://trymoviestar.com
---

# Moviestar

Use Moviestar as the deterministic editing layer. Make editorial decisions from
the user's request and inspected media; let the CLI own project state,
time-mapping, rendering, and structured verification data.

## Start safely

1. Work in a dedicated task directory. Moviestar creates a `moviestar/`
   project there and stores absolute pointers to source media; it never copies
   or modifies the source files.
2. Run `moviestar doctor`. If the command is missing or the environment is not
   ready, follow the bundled [installation guidance](references/installation.md).
   For a requested local Scene Composer, spatial render, or preview workflow,
   check the spatial installation profile even when `doctor` reports ready.
   If the libraries are missing, enable them in the task environment and retry
   the requested operation. Ask about setup only when permission is needed.
3. Run `moviestar probe VIDEO` when source dimensions, codecs, duration, or
   audio presence matter.
4. Use `moviestar --help` and `moviestar COMMAND --help` before unfamiliar
   operations. Do not invent flags from memory.

## Edit in an inspect-plan-apply-verify loop

- Load media once with `moviestar load`. Name sources with `--as` when stable
  IDs will help a multicamera or multi-file edit.
- Inspect before cutting: use `status`, `find`, `skim`, `storyboard`,
  `inspect`, `screenshot`, or `watch` according to the evidence needed.
  `screenshot` accepts up to 24 `--at` timestamps (repeated or comma-separated);
  both `screenshot` and `inspect` support opt-in `--ocr` (clean image + grouped
  text/boxes; `inspect` reads at up to `1920px` before downscaling) and
  `--ocr-boxed` (replaces clean image with boxed overlay, 1 image per frame).
- Treat stdout as structured JSON. Read paths and ranges from response fields;
  progress narration is on stderr. Retain progress for long transcription jobs.
  Use `--quiet` when silence is intentional or a harness combines both streams
  and requires pure JSON.
- Developer guides from `cloud docs show PAGE` use Markdown by default; read
  them directly. Use `--json` for page metadata and Markdown in a JSON object.
  `cloud docs list` and service errors remain JSON. Version 0.8.3 instead needs
  `--markdown` for raw pages; use command help to check installed options.
- Preview expensive or replacing operations with `--dry-run`. Review resolved
  ranges, durations, warnings, output paths, and FFmpeg plans before applying.
- Full local x264 spatial exports with hard cuts reuse unchanged video clips
  automatically. Eligible frame-aligned two-up and picture-in-picture presets
  also reuse clips by default. Keep the same workspace between revisions.
  Check `export --dry-run` for `scene_cache.status` and report `reused` and `rendered`
  counts or the bypass reason. For an independent reference, use
  `--no-scene-cache`. Check installed help first on older versions that
  require `--experimental-scene-cache` to opt in. Source exports cannot
  reuse clips. Full local exports expire clips after 14 days of inactivity
  across indexed projects. Keep private `moviestar/.cache/` files local (2 GiB
  default per workspace). Inspect with `clean --scene-cache --dry-run`.
- Remember the clocks: `trim` is result-time, `find` reports both source and
  result ranges, and composition ranges are documented per command. Never
  substitute one time space for another.
- For local human review of supported single-video spatial scenes, keep
  `moviestar preview --mode native --from 0 --to 5 --no-open` running in a
  persistent terminal and return its URL. It follows saved edits and undo;
  the human presses Play for sound. Ranges use full composition result time and
  can select up to ten seconds inside a multi-scene project, crossing at most
  three eligible spatial spans joined by frame-aligned hard cuts. Each span
  carries its visible video's own audio. In-scene pacing boundaries, overlapping
  transitions and independent continuous soundtracks are unsupported. Unsupported native projects fail explicitly:
  use `--mode rendered` for the completed-MP4 alternative. The link is local to
  the machine and needs explicit host port forwarding for remote access. See
  [local preview](https://github.com/jdilla1277/moviestar/blob/main/docs/local-preview.md).
- After each material edit, inspect `status` or the relevant read command.
  Verify visuals with returned image/video files rather than Base64 text.

Read [editing workflows](references/editing-workflows.md) when choosing between
single-source, transcript, multicamera, scene, caption, overlay, or audio
commands. Before delivery, follow [render verification](references/verification.md).

For wrong names, missing speech, slow transcription, supplied captions or timing
drift, read [transcription and repair](references/transcription.md). Choose a
local repair or timed import before abandoning the edit; caption corrections
and source-transcript replacement affect different consumers.

## Preserve user control

- Keep source media untouched and write generated media to the task directory
  or a user-approved output path.
- Do not use `--force`, replace a composition/state file, overwrite an explicit
  output path, or delete generated artifacts without previewing the effect and
  confirming it matches the request.
- Report important warnings instead of hiding them: weak transcript matches,
  framing coverage, softness, clipping, loudness limits, duration drift, and
  missing dependencies can change the deliverable.
- Do not submit feedback, create accounts, subscribe an email address, download
  large models, or install optional dependencies unless the user requested or
  approved that action.
- User-approved feedback can use the CLI's existing Moviestar account connection
  for report follow-up; `feedback --anonymous` omits that connection. Contact is
  resolved by the service, never by searching device files or browser profiles.

## Finish with evidence

Return the final output path, probed duration and streams, the editing choices
made, and any remaining warning. A successful command is not by itself proof
that the edit looks or sounds right; inspect representative frames and motion,
and check audio when the deliverable contains it.

## Preview a saved Cloud edit

Inspect `cloud capabilities` before using remote rendering. When advertised,
`cloud renders submit PROJECT --revision REVISION --kind preview` requests that
exact saved version; it never selects the latest edit or changes undo history.
Retain its retry key and identical request after an uncertain reply. Reopen
with `cloud renders show PROJECT JOB`; accepted/queued is not a verified output.
Only a succeeded job identifies a verified artifact. Use `cloud artifacts list`
and `cloud artifacts download PROJECT ARTIFACT --out NEW.mp4` to verify/save the
actual file, then inspect its content. Undo preserves earlier videos. Current
Cloud preview bounds are narrower than local export; do not silently remove
unsupported layout/audio/text or substitute source-asset watch for edited output.
Private grants are not publication, saving or perception. See
`cloud renders --help` and the public Cloud preview guide for current limits.

For an explicit request to reuse a verified output as footage, use
`cloud artifacts save-as-asset PROJECT ARTIFACT --idempotency-key KEY` (hosted
MCP: `moviestar_save_render_as_asset`). Retain the same IDs/key across uncertain
replies; a new key deliberately creates another storage copy. This saves a
private independent asset server-side without another render or local transfer.
Preview stays preview quality. Captions, layouts and the audio mix are baked in;
editable layers remain in the source revision. Read its returned asset with
`cloud assets get ASSET`, then explicitly attach with
`cloud projects add-asset DESTINATION_PROJECT ASSET` when requested. No public sharing
or human audiovisual approval is implied. See the public save-render-as-asset guide.

## Hosted account setup

When the human requests hosted services, `moviestar account connect EMAIL --terminal`
can start email-code signup or sign-in without a browser. Use `account verify --help`
for verification and installation approval. The human must explicitly confirm
age, accept the displayed terms, and authorize installation access; never infer
these decisions. Keep verification codes and passwords out of arguments, project
files, and logs. Connected accounts can review account-wide consent with
`moviestar account terms`. Uploads remain private and need no per-video approval.

## Return the human to their website account

When the human asks for an emailed website sign-in link, use
`moviestar account open --email-link EMAIL`; `--dry-run` previews the destination
and pending-claim continuation. The command returns a neutral receipt with a
masked email and request UUID. The human opens the email privately; never ask
them to paste its link into the agent. A receipt does not prove delivery,
browser sign-in, terms acceptance or installation approval.

After an uncertain request, preserve its email/claim and retry with the returned
`--request-id` UUID to avoid duplicate emails. Honor `retry_after_seconds` when
rate limited. To request a fresh message after an expired/used link, use a new
request UUID after the cooldown. A live pending claim for the same email and
service is resumed automatically; approval is still the human's explicit choice.
Plain `account open` opens the account page without requesting email.

## Receive an accepted shared video

Use `moviestar shared videos` when the human asks for videos already shared
with their account. It reads one page of up to 50 accepted accessible videos;
follow `next_cursor` explicitly with `--cursor CURSOR`. The human must accept
the original invitation privately in their browser; never accept on their
behalf or infer acceptance from login, account terms or installation approval.

Use `moviestar shared download VIDEO_ID --out FILE --dry-run` to preview a
chosen stable ID offline. It returns `dry_run: true`, `would_write_to` and
`access_verified: false`; no credential lookup, network or file write occurs.
The live command uses this approved recipient installation and returns the
completed absolute path as `out`. It refuses redirects, bounds transfers to
1 GB and never overwrites a destination. Do not forward the bearer to a
returned watch/object URL or reconnect automatically after a refusal. A saved
list does not authorize a later download; follow revoked/unavailable account
or resource hints. A received file is the finished MP4 without project/source
history, and the sender cannot recall downloaded copies.

These commands require `recipient-videos-v1` and recipient access on the
connected service. An unavailable service is not an empty library. Owner
`shares` lists unlisted-link history; `download WATCH_URL` remains anonymous.

## Hand off a finished video

When the user authorizes hosting, `moviestar upload FILE` stores an MP4 privately;
`moviestar share VIDEO_ID` publishes an unlisted link for that ready upload.
`moviestar share FILE` combines upload and sharing. Preview with `--dry-run` and
preserve the retry key printed to stderr before network work. Retry the same
file/key after interruption; if an upload succeeded but sharing failed, retry
its returned video ID with that same key. An unknown publication outcome may
already be public; do not infer privacy from an error. Reconcile with the same
video/key. Read the one JSON stdout result. When a service's canonical watch
host differs from its API host, set the exact `MOVIESTAR_WATCH_ORIGIN` before
sharing; never trust arbitrary Preview domains.

`moviestar shares` lists links with optional `--video` and `--cursor` pagination.
`moviestar unshare LINK_ID` revokes one link, preserving the video and quota.
When the human requests deletion, `moviestar delete VIDEO_ID` permanently deletes
that hosted video and all its links, freeing quota after cleanup. Preview with
`--dry-run`; local files stay intact. Retry the same video ID if deletion is
pending or unknown. Do not claim quota was released unless the service confirms
`deleted` or `already_deleted`.
`moviestar download WATCH_URL --out FILE` saves a finished MP4 anonymously and
never overwrites a file. The recipient gets no project or source history.
Anyone holding an unlisted link can watch, download, and forward it. When the
human authorizes a recipient address, `share FILE_OR_VIDEO_ID --to EMAIL`
publishes and emails that link. Ask for the exact address if only a name is
known; do not invent a recipient. Preview with `--dry-run`. This does not
restrict access to the address or create an account for the recipient.

Use `shares email LINK_ID --to EMAIL --idempotency-key KEY` to email an existing
link or recover an interrupted delivery; `shares deliveries LINK_ID` lists the
owner's recipient/status history with `--cursor` pagination. Keep the same link,
recipient, and key on retry. If email fails after publication, preserve the
returned URL and confirmed publication outcome. `email_sent: true` means
provider acceptance, not inbox delivery; `email_sent: null` means uncertain.
Do not re-upload or create another link to recover email. After
`delivery_unknown`, check with the recipient before deliberately sending again
with a new key. A new key sends another message subject to service limits.
Deletion and revocation remain available when new uploads or publication are
paused. If hosting or email is paused, report the returned status; never claim
a link was created or an email was sent.

When the human authorizes changing the cut behind all existing links, use
`moviestar shares replace VIDEO_ID FILE`. First review its `--dry-run`: this
preview contacts the service read-only and lists the owner, every active URL
and projected storage. Replacement uses no new video slot, preserves existing
access and revoked links, sends no email and leaves local files unchanged.
Retry the original file/key after interruption. An unknown completion may
already have published; never silently select another key. Read
`shares replacement-status VIDEO_ID REPLACEMENT_ID` without a local file, or
use `shares replace VIDEO_ID FILE --resume REPLACEMENT_ID` for completion only
with the original saved record. `shares cancel-replacement VIDEO_ID REPLACEMENT_ID`
closes an unpublished request and cannot undo a committed cut. Wait for cleanup
before starting another replacement. Human consent is never accepted implicitly.
Replacement requires separate service enablement; report pauses honestly.
Reconnecting the same account preserves replacement recovery. If an older
record reports `replacement_reconciliation_required`, select its original
service and reconcile the returned key/ID explicitly before any fresh request.
