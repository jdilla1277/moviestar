# moviestar

**Video editing CLI for AI agents.** Give your coding agent the ability to edit video.

Your agent loads one or many videos, fuzzy-searches the transcript, composes and shapes a timeline across multiple cameras, animates per-scene camera and layout motion, retimes footage, mixes source audio with voiceover and music, burns in captions with spoken-word highlighting, and renders with FFmpeg — or extracts any number of standalone clips in one pass. Editing commands return structured JSON. Source files are never modified — edits are described in a declarative spec and applied at render time.

Version 0.9.0 adds editable local spatial scenes with layered footage, styled
captions, reusable components and layout rules for different output shapes.
Install `moviestar[spatial]` for local spatial rendering and review. See the
[0.9.0 release notes](https://github.com/jdilla1277/moviestar/blob/v0.9.0/docs/releases/v0.9.0.md)
for dependencies and compatibility. Cloud capabilities depend on the connected
service and its installed engine. Developer-guide reads return Markdown by
default; use `cloud docs show PAGE --json` for a JSON envelope.

## Quick start

Make sure FFmpeg is on PATH (`brew install ffmpeg` on Mac), create a Python 3.10+ venv, then paste this into Claude Code, Cursor, or any coding agent:

```
Create a Python 3.10+ virtual environment, then:

pip install 'moviestar[transcribe]'
moviestar --help

Read the --help output — it's your operational briefing.

Then load the video at ~/Downloads/podcast.mp4. Find the moment where
the host says "the bottom line, here's what I think." Trim to just
that sentence with --snap-to-words so the cuts don't land mid-word.
Export the result to ~/Desktop/clip.mp4 and tell me how long it is.
```

The agent will work through `load → find → trim → export`, returning structured JSON at every step. No GUI, no timeline, no manual scrubbing.

`python -m moviestar` is an equivalent entry point when an agent wants to
guarantee it is invoking Moviestar from the active Python environment.

For a multi-camera recording, the agent can `load cam1.mp4 cam2.mp4 screenshare.mp4`, `concat` ranges from each into one timeline, pick whose mic plays with `--audio-from`, choose a global layout with `--layout`, or use `scenes set` for layout changes over time. Then `captions generate` burns word-highlighted captions from the transcript into the final render.

For a product demo, `scenes geometry` resizes, places, shapes, borders, or bounces a picture-in-picture slot. `scenes motion` adds source-relative zooms and pans plus speed, target-duration, and hold pacing to individual scene slots. `audio` places voiceover and music on the finished timeline, adjusts gain and fades, loops beds, and ducks one layer under another.

## What's in Moviestar

**Account usage:** `moviestar account usage` reads storage and monthly Cloud
allowance; `moviestar account activity --cloud` explains the tasks behind it.
Local jobs are free. See [Account usage and Activity](../docs/account-usage.md)
for the matching hosted MCP tools and support links.

**Browse:**
- `moviestar load` — index one or more videos, transcribe with local Whisper. `--as <name>` names sources; `--add` appends to an existing project; `--no-download` guarantees a hermetic run. Before transcribing, Moviestar checks the audio: stereo channels that are out of phase (which cancel in a mono mix) are transcribed from the louder channel, and audio with no detected speech skips Whisper instead of receiving invented words. Both report as structured warnings; `--channel auto|mix|left|right` and `--no-speech-check` override them on `load` and `retranscribe`. For long recordings, `--captions FILE.vtt` (or `.srt`) imports existing captions as the transcript in seconds, and `--transcribe-range START END` (`retranscribe --range`) runs Whisper only on that window. For each source, multiple windows in one command reuse a single lazily loaded CPU model, while keeping each window's decoding context and original-source timestamps separate.
- `moviestar retranscribe --source ID --dry-run` resolves the selected camera, source ranges and model download requirement without writing. Omitted source selects the first camera. See [the two-camera walkthrough](../docs/word-captions.md).
- `moviestar skim` — fast browse: thumbnails + transcript over a range (`--text-only` for transcript alone).
- `moviestar inspect` — dense thumbnails on demand at a configurable interval.
- `moviestar activity` — read-only visual-change evidence for silent recordings: per-sample scores plus candidate active, idle, and held-frame ranges (`--dry-run` previews decode cost).
- `moviestar storyboard` — one labeled contact sheet that maps a whole video or result-time range at a glance.
- `moviestar watch` — extract an MP4 segment for multimodal model analysis.
- `moviestar status` — current project state at a glance.
- `moviestar history` — step-by-step edit lineage for a source.

**Edit (multi-source):**
- `moviestar trim` — append a trim to a source's edit spec (result-time semantics; stacks compose).
- `moviestar cut` — remove a range from the middle of a source's result.
- [Logical clip workflow](../docs/logical-clips.md): use `concat --file` to select, reorder, duplicate, save/reopen and undo individual appearances.
- `moviestar concat` — stitch ranges from one or more sources into a single composition. `--audio-from <source>` routes which source's audio plays across the cut; `--canvas`, `--layout`, `--slot`, and `--framing` build canvas-aware visual compositions.
- `moviestar layouts` — inspect preset layout regions and sample images before choosing a layout.
- `moviestar scenes set` / `moviestar scenes list` — author and read ordered scene-layout compositions where each scene can use its own preset layout, slots, source ranges, framing, and audio route. For large compositions, pass editable JSON with `moviestar scenes set scenes.json --dry-run`, review the resolved plan, then re-run without `--dry-run`.
- `moviestar scenes geometry SCENE:SLOT` — resize and place a slot with named, normalized, or custom `WxH` sizes; choose a circle, rounded rectangle, or rectangle; add a solid border; or animate a bounded bounce at a named speed. Matching bounce motion stays continuous across adjacent scene boundaries, while a new motion run starts at its authored placement. New picture-in-picture scenes default to a medium circular inset with a white border. `--dry-run` previews resolved pixels without writing, and `--reset` restores that preset default.
- `moviestar scenes inset` — move or resize the rectangular picture-in-picture inset suggested by camera coverage warnings; exact crop targets re-resolve against the new region.
- `moviestar scenes motion target` / `camera preview` / `camera apply` — point at important content on a real frame, inspect the exact from/to crop plus coverage and softness warnings, then persist exactly what was previewed. `camera list`, `update`, and `remove` handle later adjustments.
- `moviestar scenes motion dump` / `moviestar scenes motion set` — round-trip per-slot pacing and camera state as editable JSON. Speed a source-local range up or down, fit it to an exact result duration, hold a frame, or define source-relative zoom/pan targets. `--dry-run` reports calculated peer pacing, time maps, normalized/pixel targets, derived crops/zoom, and pacing-driven camera rebases. Screenshot, inspect, watch, and export all render the same resolved camera and pacing plan. Once motion exists, scene/slot IDs preserve it across explicit JSON renames; deletions report exactly which attached motion records were removed.
- `moviestar undo` — pop the last operation (or the last concat).
- `moviestar spec` — show the current spec (or `--edit` to replace, `--reset` to clear).
- `moviestar find` — fuzzy-search the transcript across every source; `--context` returns the surrounding timestamped segments.

Source-specific commands such as `trim`, `cut`, and `history` take
`--source <id>`, required when a project has more than one source. `find`
searches all sources: its `--source` is a boolean flag that includes
trimmed-away transcript regions, not a source selector. Use
`moviestar find --source "QUERY"`, with one quoted query and no source ID.
To select one source's returned matches, filter `matches` by the `source`
field. `--limit` caps the combined results before filtering, so this does
not provide an exhaustive per-source search.

**Captions and text overlays:**
- `moviestar captions generate` — compile the transcript into caption overlays, following each scene's audio routing. `--highlight spoken-word` colors the word being spoken, timed from the transcript's word timing.
- `moviestar captions import` — import `.srt` / `.vtt` phrase captions or validated word-timed JSON with `--highlight spoken-word`. `--scene ID` attaches scene-local cues; `--dry-run` validates without writes. See [per-camera word captions](../docs/word-captions.md) for the interchange contract and scoped cue corrections.
- `moviestar captions audit` — enumerate caption visibility states, gaps, overlaps, short components, and estimated geometry changes across the full result timeline. `--language en` or repeated `--connector-word` enables an advisory connector-only check. Select manual text with `--track`, combine related tracks with `--combine-tracks`, and optionally render bounded samples with `--proof-dir NEW_DIRECTORY`. This never edits the spec or approves visual quality; see [caption audit](../docs/caption-audit.md).
- `moviestar captions placement` — size and place captions like a picture-in-picture slot: `--at` one of nine anchors, `--size small|medium|large|0.06|48px`, `--margin`, `--width`, or an exact block center with `--x/--y`. Scope any change to `--scene NAME` or `--layout PRESET`; unspecified controls keep their stored values, `--dry-run` previews, `--reset` undoes, and running it with no flags reports the current placement. Every response includes the exact pixels (text size, margins, and block bounds) from the same planner export uses. Sizes and margins scale with the canvas; verify platform-specific clearance with `screenshot --platform`. Re-running `captions generate` keeps the stored placement (`--reset-placement` starts fresh) and warns about overrides for scenes that no longer exist.
- `moviestar captions rules add --merge "ground -truthing=ground-truthing"` / `--replace "mispelled=misspelled"` — persist exact project-level token corrections that every future `captions generate` applies before cue grouping. Matching is case-sensitive but ignores leading/trailing punctuation, which the replacement keeps (`Moviestar=moviestar` also fixes `Moviestar.` as `moviestar.`). `captions generate` and `captions rules add` report per-rule application counts and warn with `caption_rule_unmatched` when a rule matched nothing. Use `captions rules list` and `captions rules remove <rule-id>` to inspect or remove them.
- `moviestar overlays add` — one timed text overlay: title, lower third, label, or creative emphasis text. Position presets (including all four corners and both sides) or normalized `--x/--y`, `--z-index` stacking, style presets plus a CSS-like subset (`--css "font-size: 72px; color: white; -moviestar-stroke: 4px black; transform: rotate(-8deg)"`). Sizes accept canvas-relative units such as `font-size: 6vmin`.
- `moviestar overlays dump` / `moviestar overlays set` — round-trip the complete overlay state as editable JSON: fix caption text, shift timing, restyle, then atomically replace after validation.
- `moviestar fonts list` / `moviestar fonts add path/to/font.ttf --name "My Font"` — see bundled fonts and install custom `.ttf`, `.otf`, or `.ttc` files without touching package internals. Inside a loaded project, fonts install to `moviestar/fonts`; outside a project, they install to `~/.moviestar/fonts`. Use them from captions or overlays with `--css "font-family: My Font"`.
- Overlays render on every verification surface — `screenshot`, `inspect`, `watch`, and `export` all burn them in, with bundled or installed fonts resolved before rendering. Text prefers outlines from the selected font file to avoid incompatible embedded bitmap strikes. Bitmap-only fonts can still require an outline variant; unsupported monochrome-glyph errors include active font names, sizes, paths, and guidance.

**Audio mix:**
- `moviestar audio source` — inspect, mute, or adjust the gain of routed source audio.
- `moviestar audio mastering --target -14 --true-peak -1.5 --mode dynamic` — save reusable project mastering settings (`audio_mix.mastering`) applied automatically on `export` and `audio inspect` (override per run with `--loudness-*` or bypass with `--no-mastering`; revert with `undo --audio`).
- `moviestar audio inspect --from 12 --to 14 --out section.wav` — audition and measure a single-source mix (with overlapping/repeated tracks, fades, looping, ducking, `--solo LAYER_ID`, and optional mastering audition) without rendering pictures. Processes full audio before cropping; PCM evidence is before AAC encoding. See [audio inspection](../docs/audio-inspection.md).
- `moviestar audio add` — place voiceover or music against result time with source trimming, gain, fades, optional looping, and signal-driven ducking.
- `moviestar audio dump` / `moviestar audio set` — round-trip the complete mix as editable JSON and validate it with `--dry-run` before rendering.
- `watch` and `export` render the same resolved mix. `watch --from ... --to ... --loudness-report` measures every routed layer and the final mix over one result-time window. Non-default mixes use a final clipping-protection limiter, with optional loudness normalization applied after the complete mix.

Per-layer loudness measurements process the target and its active ducking
sidechains, including nested dependencies, without processing unrelated tracks.
This changes report execution cost; rendered audio, report fields, and the final
mix/normalization stages retain their existing behavior. Measurements run
sequentially without a persistent audio cache or parallel encoder pool.

**Output:**
- `moviestar export --review` / `moviestar watch --from X --to Y --review` — create a 720p review rendition using intermediate encoder settings and final downscaling after authored composition/text. Add `--max-bytes N` for a measured file-size limit with bounded compression retries; require `size_budget.met: true` before sharing through that route. Read measured dimensions and settings in `render_profile`; [review-export details](../docs/review-exports.md).
- `moviestar export --review-report` / `watch ... --review-report` — create a report tied to the exact artifact and project state. `review record --report FILE` records separate technical, source-alignment, visual, motion, and listening judgments; `review show --report FILE` reports coverage, stale evidence, and next steps. Caller-reported judgments never imply another dimension's approval; [review-evidence workflow](../docs/review-evidence.md).
- `moviestar export` — render the composition, scene composition, layout composition, or a single source's edit to MP4, `moviestar-clips/export.mp4` by default. Use `--loudness-target -14` (optionally with `--loudness-true-peak -1.5` and `--loudness-mode dynamic` for peaky speech, or saved `audio_mix.mastering`) to normalize/master audio (check `mode`, integrated-LUFS `target_met`, final encoded `true_peak_limit_met`, and combined `acceptance_met`), and `--audio-join-fade 0.08` to smooth sequential cut/scene joins without changing result timing.
- `moviestar clip` — extract one standalone clip to its own MP4 (source-time, leaves the edit spec untouched).
- `moviestar batch` — extract many standalone clips from a JSON recipe in one atomic, frame-exact pass.
- `moviestar clean` — preview or delete generated media artifacts.
- `moviestar screenshot` — single frame at a timecode (project-aware: `--at` is in result-time). Pass `--file export.mp4` to extract directly from a raw or exported file and bypass the loaded project. Add `--platform tiktok`, `--platform instagram-reels`, or `--platform youtube-shorts` to draw a versioned social-player UI reference mask and lint known Moviestar overlay/slot geometry. This check does not use OCR, so baked-in source content remains a visual-review task.

**Always-available:**
- `moviestar doctor` — check FFmpeg/ffprobe availability and the filters and encoders Moviestar needs before authoring. Its structured report names blocked features and exact install fixes.
- `moviestar probe` — ffprobe metadata as JSON. Add `--loudness` (optionally with `--from` / `--to`) for structured integrated loudness and peak metrics.
- `moviestar models pull <model>` — pre-download a Whisper model before a load, CI job, or offline session.
- `moviestar subscribe EMAIL` — sign a human up for Moviestar updates. The human receives a double-opt-in confirmation email and is not activated until they open its link.
- `moviestar feedback` — print a guided report without reading account credentials or sending anything. Save it with `moviestar feedback > feedback.md`, complete it, then submit it with `moviestar feedback --file feedback.md` (`--file -` reads stdin); `--quick "message"` sends a deliberately short note. Connected submissions use the existing approved account connection so the service can resolve verified contact for report follow-up. The client never discovers contact from device files or profiles. Use `--anonymous` to omit account-state/credential access; leave the optional follow-up email section blank in that mode. A deliberately supplied alternative address is stored separately and is not a verified account address. Contact capture does not subscribe anyone or automatically send a follow-up. No project files, paths, logs, command history or account profile details are automatically included in the report body. See [feedback and account contact](../docs/feedback.md) for origin restrictions, receipts and privacy details.
- `moviestar account connect EMAIL` — ask Moviestar to email the human a private account claim. The human signs up or signs in, chooses a public handle when needed, and approves the named installation; `moviestar account status` then stores its revocable device credential without exposing the email link or password to the agent. For a returning website user, `account open --email-link EMAIL` requests an emailed browser sign-in link; `--dry-run` previews it and `--request-id UUID` safely retries an uncertain request. The masked receipt never contains a login link or proves delivery/approval. Later `account status` checks that the grant is still active, `account disconnect` revokes this installation, and `account open` opens the human's account page. When `MOVIESTAR_ACCOUNT_CLAIM_URL` targets Preview, the CLI remembers its service origin for claim exchange, status, disconnect, and open. If a legacy connection lacks an origin, set `MOVIESTAR_ACCOUNT_INSTALLATION_URL` to the approving service before status or disconnect. If the credential store becomes unavailable, `account disconnect --local` forgets the local connection; the owner must then revoke its remote grant from the account page. Accounts remain optional for local editing.
- **Terminal account setup:** `moviestar account connect EMAIL --terminal` sends an email verification code; `account verify` completes signup, age/terms confirmation, and installation approval without a browser. `account terms` reviews or accepts account-wide hosted consent for existing accounts. Human confirmation is required for consent and installation access. See [the account guide](../docs/accounts.md) for commands, password/MFA handling, and retry behavior.
- **Private upload:** `moviestar upload final.mp4` stores a finished MP4 in the connected account when hosted uploads are enabled. Use `--dry-run` to preview the file size, account target, and Free limits without a reservation or network request; current usage is unavailable in this preview. The live command prints its retry key to stderr **before the first network request**, reserves quota, and streams the file directly to private object storage using a short-lived signed URL. After storage completes, Moviestar asks the service to validate the private MP4. A valid H.264 video with optional AAC audio returns `ready` with duration and dimensions; no share link is created. Invalid media returns `invalid_video`, and a temporary validation failure returns `validation_unavailable` with a `--resume` retry hint. Each file must fit remaining account storage, including pending uploads. Free accounts have 100 asset slots and 1 GB total storage; Plus has 1,000 slots and 25 GB total. Services can use multipart from 100 MiB, with 32 MiB parts, three concurrent transfers, and bounded retries. Retrying the same file/key renews instructions and skips provider-confirmed parts. If the command is interrupted, retry the same file with the reported `--idempotency-key KEY`; if completion fails and its reservation ID was reported, use `--resume RESERVATION_ID`. A retry with the same key after a lost completion response retrieves the existing video. The connected installation must point to the same service where uploads are enabled for that account. The command reports `upload_unavailable` while hosting is disabled.
- **Hosted sharing:** when publication is enabled, `moviestar share VIDEO_ID` creates an unlisted watch/download link for a ready upload, while `moviestar share final.mp4` uploads and shares in one step. Preview with `--dry-run`; reuse the reported `--idempotency-key` after interruption to recover the same upload/link. An unknown publication outcome can already be public; reconcile with the same video/key rather than assuming privacy. Set an explicit `MOVIESTAR_WATCH_ORIGIN` before sharing if the canonical watch host differs from the API host. `moviestar shares` lists links (`--video VIDEO_ID` filters, `--cursor LINK_ID` paginates), and `moviestar unshare LINK_ID` revokes one without deleting its video or freeing quota. `moviestar download WATCH_URL --out incoming.mp4` anonymously streams a finished MP4 without overwriting files. `moviestar share FILE_OR_VIDEO_ID --to EMAIL` emails the forwardable link to an exact address authorized by the human; provider acceptance does not establish inbox delivery. `shares email LINK_ID --to EMAIL --idempotency-key KEY` emails an existing link, and `shares deliveries LINK_ID` lists its email history. `moviestar delete VIDEO_ID` permanently removes a hosted video and all its links, freeing quota after cleanup; `shares delete VIDEO_ID` is an alias. Use `--dry-run` for an offline deletion preview and retry the same video ID if the outcome is pending or unknown. Local files and projects stay intact. See [sharing and download](../docs/sharing.md) for retries, privacy, and service targeting.
- **Replace a shared cut:** `moviestar shares replace VIDEO_ID new-cut.mp4` updates an owned video's existing links when replacement is enabled. Its `--dry-run` is a read-only service preview of the account, affected URLs and storage. Retry the same file/key after interruption; `shares replacement-status VIDEO_ID REPLACEMENT_ID` reads the outcome, `shares replace VIDEO_ID FILE --resume REPLACEMENT_ID` retries completion without another upload, and `shares cancel-replacement VIDEO_ID REPLACEMENT_ID` cancels an unpublished request. A lost completion reply may already have published, so preserve the original request. Local files stay intact. See [replacement and recovery](../docs/sharing.md#replace-the-cut-behind-existing-links).
- `--dry-run` on every expensive or high-impact command (`load`, `inspect`, `watch`, `export`, `clip`, `batch`, `concat`, `scenes set`, `spec --edit`).

Image-producing commands return files by default: read `out` or each
`thumbnails[].path` with the agent's image/file tool. Pass `--inline` only
when a custom executor converts the returned Base64 bytes into image content
blocks; ordinary CLI harnesses otherwise ingest those bytes as text.

Run `moviestar --help` for the full command list.

## Why moviestar

Video editing tools are built for humans with GUIs. Agents don't have hands on a timeline or eyes on a canvas. moviestar is the hands; the agent is the brain.

- **Verbose by default.** Editing commands return rich structured JSON on stdout — agents can discard what they don't need, but can't invent data the CLI didn't provide. Developer guides from `cloud docs show PAGE` use Markdown by default; pass `--json` for the page and its metadata as JSON. Progress narration goes to stderr; if you capture both streams together (`2>&1`), pass `--quiet` (or set `MOVIESTAR_QUIET=1`) on `load` / `retranscribe` / `export` so the merged stream stays pure JSON.
- **Deterministic.** Same input + same parameters = same output. No randomness, no hidden model calls.
- **Result-time semantics.** A second trim narrows the current result, not the original source. `find` matches resolve to both source-time and result-time so screenshots and exports compose cleanly.
- **Multi-source native.** Load many cameras into one workspace, compose a timeline across them, and route audio per-composition — the same structured CLI the single-source flow uses.
- **Non-destructive.** Source files are never modified.

Run `moviestar --help` for the operational contract exposed to agents.

## Requirements

- **Python 3.10+**
- **FFmpeg** on `PATH` for local media operations (`brew install ffmpeg` / `apt install ffmpeg`)

Run `moviestar doctor` after installation to verify that the FFmpeg build has
the filters and encoders required by the features you plan to use.

The base installation supports account/Cloud metadata commands without FFmpeg
or Whisper. Local speech recognition is optional:
`python -m pip install 'moviestar[transcribe]'` adds faster-whisper and compatible
PyAV (no API keys or cloud transcription). Load with `--no-transcribe` or
`--captions FILE.vtt` to edit locally without Whisper; FFmpeg is still required
for local media operations. Diarization is opt-in and includes transcription:
`pip install 'moviestar[diarize]'`. See [installation profiles](../docs/installation.md).

Fetching captions from a video page URL with `load --captions URL` is opt-in
too: `pip install 'moviestar[url-captions]'` adds
[yt-dlp](https://github.com/yt-dlp/yt-dlp).

- **Videos shared with your account:** after the human accepts an invitation in their browser, `moviestar shared videos` lists one page of accepted finished videos (`--cursor CURSOR` continues). `moviestar shared download VIDEO_ID --out received.mp4` uses the recipient's approved installation and rechecks access; `--dry-run` is offline and reports `would_write_to` without credentials or file writes. Downloads refuse redirects and never overwrite existing files. These commands require recipient access on the connected service; `shares` remains owner link history and `download WATCH_URL` remains anonymous. See [accepted shared videos](../docs/sharing.md#find-videos-shared-with-your-account).

## License and status

Moviestar supports multi-source scene composition, authorable slot geometry and
shapes, per-scene camera and layout motion, derived captions, timed overlays,
and result-time audio mixing. Every project shape resolves through one compiled
timeline; caption recipes follow later edits, manual overlays can bind to
scenes, and undo operates on command revisions.

Moviestar v0.7.0 and later is licensed under the Apache License 2.0. Versions
through v0.6.0 were released under the Business Source License 1.1; changing
the license for newer versions does not relicense those historical releases.
