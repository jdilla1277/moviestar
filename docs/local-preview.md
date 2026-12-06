# Local preview viewer

Keep one browser page open while a coding agent edits a scene project.
Choose rendered MP4 review or the opt-in native player. Both follow saved edits,
including `moviestar undo`, and need no account, upload or cloud render.

| Mode | How review works | Use it for |
| --- | --- | --- |
| `--mode native` | The browser plays source media directly with the canonical scene layout. No preview MP4 is encoded. | Fast review of the bounded subset described below, including a three-person scene. |
| `--mode rendered` (default) | The shared spatial renderer produces a completed short MP4 with audio. | Projects outside the native subset, or review through the export renderer. Generation remains slow. |

The viewer uses moviestar's gold star, serif wordmark and blue palette in a
dark interface by default, including when the operating system prefers light
mode. Docs, guided feedback and account links open the main site in another
tab without sending your local project or media. Local review requires no
account. Fonts are bundled, so branding does not require a network connection.

Use **Fullscreen** to review the complete composition in either native or
rendered mode. The revision selector and playback controls stay available with
the picture; portrait and landscape canvases fit without cropping. **Exit
fullscreen** or the browser's Escape action returns to the page. Entering or
leaving fullscreen preserves the current player, playback position and paused
state. Following a new edit or choosing a historical revision keeps the existing
revision rules while fullscreen remains active. This changes presentation only,
never the saved edit, undo history or export canvas. Browsers without the
Fullscreen API show the control as unavailable.

## Start the viewer

Install local rendering libraries with `python -m pip install 'moviestar[spatial]'`.
For local speech recognition too, use `moviestar[spatial,transcribe]`. See
[installation profiles](installation.md).

From a project containing saved scenes, in a persistent terminal:

```bash
moviestar preview --mode native --from 0 --to 5
```

The command prints a JSON response with a `url`, opens that page in your local
browser, and keeps running until Ctrl-C. Edit with your agent in another terminal.
Use `--no-open` to return the link without opening a browser. The default port is
8765; `--port 0` selects an available temporary port. `--workspace PROJECT_ROOT`
selects an existing workspace explicitly. Ranges use composition result time and
are limited to ten seconds; restart the viewer to change the range.

macOS and Linux are supported. Native descriptor preparation does not launch
headless Chrome or Node. The human's browser decodes videos and images directly;
FFmpeg prepares bounded audio/caption planes when needed. Loading
and indexing new sources still uses the normal project-loading tools. Rendered
mode requires Chrome/headless Chrome, Node.js 22+, FFmpeg and ffprobe, as for
spatial rendering. Native playback needs a browser with H.264/AAC, video-frame
callbacks, AudioWorklet and an audio output clock; Chrome is the tested browser.
Press Play to hear sound: updates remain paused rather than
unexpectedly restarting audio. The service runs in the foreground so agents
should use their environment's persistent terminal/background-process facility.

The URL uses `127.0.0.1` and works on that machine only. On a remote coding-agent
VM, it requires the host's explicit port-forwarding capability; merely returning
the URL does not make it accessible on a phone. Hosted sharing is a separate
workflow. The default project link survives session restarts while its token and
port remain unchanged. Two sessions for the same project are rejected; an
occupied port is an error, never a silent switch to another URL.

## Native profile and explicit fallback

Native mode supports a frame-aligned window of at most ten seconds covering
up to **three scene spans joined by hard cuts**. Each cut must land on
the output frame grid. The project can contain other spatial or preset
scenes before and after it; `--from`/`--to` stay on the full composition's result
clock. For example, `--from 1801 --to 1806` reviews that section without preparing
the preceding thirty minutes. Restart the viewer to select another range.

`scenes set` (including `--dry-run`) warns with
`native_scene_boundary_off_grid` when a scene ends between output frames.
The warning identifies the scene, its **result-time** boundary, output fps and
a precise suggested boundary. It does not change timing or prohibit rendered
review. Adjust scene durations explicitly if native review is required.

Scene ranges retain up to twelve fractional digits. At 30 fps, one frame can
be authored as numeric seconds `0.03333333333333333` in a scene JSON file, or
`--to 0:00:00.033333333333` with repeated flags. You do not need to restrict
cuts to multiples of 0.1 seconds. Scene reports return precise source and result
ranges that can be copied back into authoring; ordinary timecode displays
elsewhere still default to milliseconds. Frame alignment alone does not imply
that a project meets all the other native-profile limits below.

Each selected span can have **zero to three visible MP4s**, with at most
**six video players across the selected window**. Two three-picture scenes can
play continuously through a hard cut, for a speaker and two listeners in each.
Three three-picture scenes exceed the six-player bound and require rendered mode. See the [editable interview walkthrough](spatial-interview.md).
In scenes with video, one visible video carries the resolved speaker audio. Each video keeps its
own source offset. Play, Pause, seek and revision replacement operate on all
pictures. All first frames must be prepared before the version becomes current.
Two-video elements feed the same Web Audio clock. The selected speaker's gain
is one and the listener's gain is zero; both transport starts are submitted
together. Pause, seek and replacement cancel pending startup too.
Three-picture scenes use the canonical prepared PCM mix. Chrome's WebCodecs
decoder reads indexed H.264 packets directly from the original MP4 assets, both
within one scene and across scene cuts. This route supports ordinary
8-bit square-pixel sources without container display transforms; other source
formats retain the canonical FFmpeg path through rendered mode. The canonical PCM output clock
selects each picture from a bounded decoded-frame queue, avoiding independent
video-element startup clocks at the cut. Source bytes and timestamps remain
unchanged. There is no encoded preview movie, full-video frame cache or backend
video decode. First and final images are prepared before publication.

Each queue reserves at most eight frames, reduced for large pictures to fit a
128 MiB decoded-picture budget; source packet reads are bounded too. These
limits cover queue-owned pictures and outstanding decode reservations, not the
browser codec's internal reference buffers or canvas storage. The six-player
window limit still applies. Seek, replacement and disposal close owned frames
and cancel pending work. Unsupported codecs or budgets, a missing source frame,
or a missed presentation deadline fail visibly; use rendered mode for that
project or device. The existing source/audio validation remains in effect.
A one-frame three-picture window holds its prepared images and plays only that
frame’s audio window, including at a source’s final frame.
A cut switches the composition and its selected speaker audio together. A → B → A can return to
the same recording at a different source position, with a different layout,
caption state or component arrangement in each scene.
A scene containing only text, images, shapes and components uses the scene's
resolved duration and output cadence, without a dummy video or encoded still
clip. Image backgrounds are ordinary image elements placed behind other children;
fit/fill, crop position, stacking, transparent logos and text stay editable.
Play, Pause, Restart, seek, sampled motion, saved edits and undo all work on that
scene clock. Images and fonts load before the version becomes current.

Still scenes can be silent, use the existing independent audio mix, or sit
between footage scenes. A selected window mixing stills with routed source audio
prepares one canonical audio window, including the silent portions, so picture
cuts do not restart its soundtrack. Still-only scenes do not infer source audio
from an image; existing explicit audio routing and mix rules apply. Structured
scenes without footage slots still need a declared duration in a loaded project;
this does not add a new source-free project creation command. The ten-second,
three-span limit and frame-aligned boundaries remain unchanged.

Source rates must match the indexed output rate (24–60 fps). Source clocks
are normally unit speed; the bounded uniform speed-up profile below also works. Reusable components, text, shapes, images, placed caption tracks and
canonical sampled translation/scale/opacity are supported. Media wrappers must
be relative/absolute and have no authored children. Video/image elements support
`object_fit`, `object_position`, padding, borders, rounded corners and background
colors. Live media uses the same content box as inspection/export; transparent
letterboxing exposes the authored background. A box with no positive content
width/height fails the new revision and preserves the prior playable preview.

Audio can be explicitly selected for the scene, inferred from its single
audio-capable slot, or selected by `composition_audio_from`. These routes are
accepted when the canonical resolved audio follows one visible video's source
and clock. A scene's `audio_from: null` allows inference; it does not mute audio.
An inset without embedded audio is allowed when another visible video provides
the selected audio. Multiple audio-capable sources need an unambiguous route.

Ordinary static `single`, `two-up` and `picture-in-picture` preset scenes also
work, including fill/fit framing, crop anchors, rounded/circular inset masks and
outside borders. The native adapter consumes the export planner's regions and
does not rewrite the saved scene into a spatial document. Changes made with
`scenes set`, `scenes geometry` and `undo` appear in the viewer. Preset scenes
also support authored caption/text overlays, including
`captions generate --highlight spoken-word`, caption placement, suppression,
regeneration and undo. Preset camera/pacing motion still requires rendered mode.
Spatial caption elements retain their canonical DOM placement, text and motion;
live recipes now refresh through the same derivation used by export. Spoken-word
highlighting also works inside nested spatial caption components, with their own
layout, backgrounds, strokes, inherited highlight colors and parent motion.
These elements use the shared export DOM directly, without caption PNG planes
or a preview-video render. Before a revision becomes current, every distinct
caption text is checked for overflow, including later cues. Invalid word timing
or overflow fails the new revision and leaves the previous playable version
available. See [timed caption elements](spatial-model.md#timed-caption-elements)
for mode/color overrides and inspection fields.

Native video still plays from the original sources. For preset overlays, a worker
uses export's wrapping, font resolution, drawtext and ASS highlight events to
paint **only distinct caption states** over synthetic black/white mattes. It
recovers transparent, cropped PNGs and preloads them before publishing a playable
version. The video-frame clock selects the matching caption image during play,
seek and scene cuts. It does not decode source footage or encode a preview MP4.
Matte pairs stream through one bounded buffer; no full-canvas raster sequence is
written to disk. These request-owned images expire with the retained version/session; they are
not a persistent export cache. Static preset text, strokes, ordinary background
boxes, opacity and supported word-highlight colors use this same path.

Caption-only revisions preload fresh planes and atomically update the existing
video players. Reuse requires identical source-input fingerprints, media assets,
audio route, source clocks, canvas, frame rate, range, geometry and sampled layout.
Changes to any playback input rebuild the player. Superseded caption preparations
are canceled before publication; all cut scenes update together. The viewer
preserves the current paused position, or restarts at zero after a finished
preview. New revisions clear prior playback measurements. This is bounded live
player reuse, not encoded-clip caching or reuse during final export.

Native preset captions explicitly reject rotated text and combinations the
canonical renderer cannot reproduce (for example highlighted background boxes,
ignored transforms/letter spacing and mismatched word tokens). They never
silently remove these properties. A live recipe that cannot refresh fails with
`stale_caption_track`; frozen cues remain frozen. Planning does not save a new
spec, create undo entries or freeze recipes. The stage inspection snapshot
includes the current caption text, lines, font size, active word and estimated
bounds; preset glyphs themselves come from the export renderer, not browser fonts.

Windows containing more than three spans, crossing pacing boundaries inside
one scene, overlapping any transition, needing more than three visible videos
per span or more than six players across the window are rejected. Transitions elsewhere in the
project do not block an otherwise supported window. The chosen sources must have
no source edit operations. Edits on unrelated sources and unplaced live caption tracks do not block
this window. Up to two independent audio tracks and source/track gain, mute and edge fades are
supported as described below, including speech-preset ducking. Looping, more than two audible
independent tracks, held media and speed changes outside the bounded profile below
remain unsupported. Ordinary unit-speed spans after
a hold elsewhere in the scene can be reviewed with their original scene clock.
Other codecs, VFR, HDR/color parity and general large-project behavior have not
passed acceptance for this initial profile. The benchmark fixture uses H.264/AAC at 30 fps.

An unsupported saved state fails before a session opens, with structured JSON
`code: "unsupported_native_preview"` and `fallback_mode: "rendered"`. There is
no silent change to a slow render. Stop the native session and explicitly use:

```bash
moviestar preview --mode rendered --from 0 --to 5
```

If an edit becomes unsupported while the viewer is open, its error names this
alternative and the old displayed version stays labeled older. Fixing that edit
requests a fresh native version. Browser decode/capability failures also remain
visible with rendered-mode guidance. Native mode offers Play, Pause, Restart
and a position slider. Audio starts only after Play; Pause/Restart/replacement
cancel audio startup as well as active playback.
Play waits for an in-progress seek before starting the selected scene. Pause
cancels queued playback while retaining the seek destination; a newer seek or
disposal prevents an older destination from becoming active.

The native range end is approximate, with a 50 ms reference budget, and is not
sample-accurate export trimming. It pauses at the last expected source frame;
export still owns final frame/audio encoding. The player uses the same canonical
scene DOM as inspection/export. Its native video pixels and color handling are
separately subject to fidelity testing, rather than assumed identical to an
encoded export.

### Uniform spatial speed-ups

Existing `scenes motion set` pacing can be reviewed natively when the selected
range stays within one resolved spatial span, has one reference footage slot
and one visible video, and uses a uniform speed between **1× and 1.5×**.
The source rate multiplied by playback speed must not exceed 60 frames per second.
The routed source sound must follow that visible video and the same clock.
The resolved source-audio span must be at most ten seconds, even when the review
window selects only part of it. Review boundaries remain frame aligned.
Existing duration-based pacing that resolves to this same profile follows the
same time map; no new saved fields or authoring commands are introduced.

The browser seeks and plays the original video at its authored rate. Before
publication, it briefly prepares the muted picture, measures presentation startup
and returns to the exact first frame. Playback reserves that measured lead against
the audio output clock; sound still starts only after Play. This preparation
counts toward edit-to-ready time. A bounded
48 kHz PCM window uses export's pitch-preserving source-audio graph: retime from
the resolved span origin, then select the requested result window. At most fifteen
source seconds are decoded for this profile. Independent audio tracks, captions,
whole-element motion and media camera motion retain their result-time clocks.
Changing pacing rebuilds playback; saved intent, undo and source files are preserved.
Pause, restart and seek retain the authored rate, and the final picture holds the
canonical last output frame. Speed seeks wait for destination presentation.

Slow motion, speeds above 1.5×, speed changes across cuts or pacing boundaries,
multiple visible videos and preset pacing still return explicit rendered-mode
guidance. They are unqualified extensions, rather than silently approximated
operations. Generated checks do not establish private large-project latency or
physical listening/lip-sync acceptance for this new profile.

### Cuts and playback resources

The viewer prepares every selected scene’s actual first video frame, images,
fonts and canonical DOM before the version becomes current. At most three scene
players with at most three videos per scene and six across the window are
prepared per version, independent of the full project’s
length. One shared 48 kHz audio context plays a continuous canonical audio
window across cuts, including source-only edits with no extra tracks. Audio is
measured at that shared output. Stereo speaker downmix preserves center-channel
dialogue in a surround source.
A disposable snapshot of each outgoing last valid video frame covers the brief
picture-decoder handoff; audio does not stop or restart at that edge. Cut players seek to prepare those pixels, then return to
their initial frames before the version becomes current. Cut scheduling follows
the continuous audio output clock even when the browser omits a final-frame callback. The
boundary frames live only in memory for those prepared players and are released
on disposal; they are not encoded or reusable rendered clips.

Cut and audio/display timing use a 50 ms reference tolerance. Within each span,
secondary pictures follow the primary picture's clock with bounded rate correction; a drift beyond
100 ms stops playback with rendered-mode guidance. The program clock
is also checked across the complete sequence, not reset for each source. These
are preview tolerances; export owns delivery-quality sample/frame encoding.
The shared clock starts only on Play, and Pause, seek, revision replacement and
disposal cancel pending handoffs and scheduled gain changes. A source failure
stops the sequence and displays the existing rendered-mode guidance.

### Bounded source-byte reuse

On supported loopback browsers, native mode uses a project-scoped service worker
to keep recently read source ranges in **memory only** across saved edits and
history selections. It stores at most 64 MiB / 256 blocks, with at most four
256 KiB source reads in flight. Old blocks are evicted as new ones arrive. A
fresh browser profile starts empty; the browser may discard the worker and its
buffer at any time. This is source-byte reuse, not rendered-scene caching.

Every media request first asks the live server to validate the registered asset
and its file identity, including when the entire requested range is in memory.
A changed or expired source cannot be replayed from the buffer. Source responses
must explicitly permit private, revalidated reuse; the worker's network fetches
bypass the HTTP cache, and it writes no media to Cache Storage or IndexedDB.
Ordinary source responses remain `no-store`. Leave source files unchanged during
review, as before: this is not an immutable archive of an asset being edited.

If registration is unavailable or does not take control within 1.5 seconds, the
native player uses direct source requests. Playback remains available; byte
reuse and its performance benefit are then absent. Metadata preloading is a
hint, not readiness: a fresh version still requires the actual first decoded
frame, fonts, images and canonical layout before it becomes current.

### Independent dialogue audio and existing mix controls

Native review can play up to two independently placed audio tracks alongside routed
source audio, including overlapping dialogue and music. Use the existing `audio add`, `audio source`, `audio dump` /
`audio set` and `undo` commands. Source/track gain, mute and edge fades, selected source
ranges and result-time placement retain their export meaning. Speech-preset
signal-driven ducking uses the canonical export compressor, including nested
sidechains. Ducked routed source audio currently requires 48 kHz; independent
tracks qualify at 44.1 or 48 kHz. Looping remains unsupported and fails explicitly.

Ducked windows prepare five seconds of audio history per dependency stage,
aligned to export audio blocks and placement delays. The history is discarded
after compression and limiting, so seeking preserves attack/release behavior
within the PCM fidelity gate instead of briefly playing an unducked bed.
Edited mixes also prepare five milliseconds of limiter lookahead, clipped at
project end and discarded after limiting, to preserve the final window samples.
Preparation is capped at 20.069 result seconds and 32 routed audio spans;
the visible window remains at most ten seconds. Non-48 kHz independent tracks
decode at most another 2.05 source seconds for resampler lead-in/tail, then
trim on the canonical sample grid. At most two audible independent
tracks may overlap the window plus history and lookahead. Retimed preparation must stay within one
resolved source-audio span of at most ten seconds. Uncovered cases fail with the
same explicit rendered fallback. Edits and undo prepare the saved mix anew;
no compressor state is carried from a superseded edit.

An edited mix, or any multi-scene cut preview, prepares the selected
window (plus bounded history for ducking) as lossless stereo 48 kHz PCM,
using the canonical export source ranges. An edited mix uses the export layer
graph and limiter; a default source-only edit stays passthrough-equivalent,
without adding a limiter or changing peaks. Pictures still play from
their original files; no preview movie is encoded. One audio buffer continues
through picture cuts. Play/Pause, seeking, restart and replacement stop or
replace that buffer; superseded preparations cannot become current. Gain/mute/fade
edits can replace the prepared mix over unchanged video players. Adding/removing
an audio-file dependency rebuilds the player because its input fingerprint
changes. Source-file changes still invalidate reuse.

The browser snapshot includes the prepared mix's source/track gain, mute and fade intent,
resolved source/result ranges, original track placement and full result duration,
and current audio asset. Fades use sample-time envelopes shared with export and
loudness reports; seeking into a fade retains its project/track position. Rendering
no longer steps fade gain at decoder packet boundaries. The original linear
curves and authoring fields are unchanged. Generated audio assets
are request-owned and expire with session history. The ten-second/three-span
profile and existing approximate clip-end limits still apply. Reference playback
checks use the authored raster and seek-before-Play workload; fresh playback
without those seeks has a separately tracked startup-drop limitation in
[#199](https://github.com/jdilla1277/moviestar/issues/199). This does not establish
general long-project, codec or cloud acceptance.

## What follows an edit

Each requested preview pins a parsed spec and project metadata, receives a fresh
request ID, and reports the spec's `state_id`, time range, authored canvas, and
review profile. Both modes read sources in place. Basic source/asset size,
modification time and inode changes cause a new request, but inputs are not copied
or frozen: leave media unchanged while reviewing. This is not a content-addressed
asset snapshot or a rendered-scene cache.

Idle polls check file metadata before reparsing a project. Saved edits, undo,
project metadata changes and changes to current asset paths still invalidate
the check. Preview-worker snapshots contain the current document without its
undo payloads; the saved revision journal remains intact. Large journals still
cost time to validate when an actual edit is loaded.

A lossless numeric JSON round trip (such as `1.0` returning as `1`) keeps the
[state ID](spatial-model.md) and does not queue another preview. Project metadata
and source/asset changes still trigger fresh requests. Editing from A to B and
then undoing restores A's content ID but always creates a new request, so a late
result from an earlier request cannot become current.

Only one generation runs per project, with at most one pending request. Rapid
edits replace the pending request with the newest one. Obsolete work receives an
interrupt; after six seconds its owned process group is killed. New generation
waits for cleanup. The same cancellation applies to preview work after undo;
independent exports are not affected. A late completion cannot select an obsolete
clip in the service or player.

Until the new preview is ready, any previous preview stays explicitly labeled older.
A failed latest request shows an error and never presents the previous clip as
current. The player loads the candidate before replacing the displayed video,
preserves a compatible playhead position, and leaves playback paused.

Use the Review menu to play an older **ready preview** without changing the
project. This is separate from `moviestar undo`, which changes the saved project
and requests a new preview. There is no redo command or Undo/Redo viewer button
in this slice. At most eight requests are retained, including the active/current
ones; historical media may expire. Rendered media and native descriptors are
session-local and removed on shutdown. Native history references the original assets and does not archive
old asset bytes; leave source files unchanged during review. The viewer is not
a permanent archive of every project revision.

## Review quality and measurements

In native mode, CSS uses the authored logical canvas, and the browser decodes
the source at its available resolution. Scaling the viewer does not rewrite the
saved layout. The ready response reports `mode: "native"`, `transport:
"native-browser"` and the native profile with its clip-end tolerance. This is a
playback descriptor, not a downloadable rendered artifact.

In rendered mode, the authored logical canvas, layout rules, timing and frame rate are preserved.
The review fits within a 1280-pixel long edge and 720-pixel short edge without
upscaling. Projects made entirely of structured spatial scenes lay out text and
media at the authored dimensions, then paint, composite and encode at the review
size. This reduces pixel work without changing caption wrapping or crop geometry.
Projects containing preset scenes retain the authored-resolution render followed
by a review downscale. Output is H.264, yuv420p, x264 `fast`/CRF 23, optional AAC
audio at 48 kHz, with MP4 fast-start metadata. Video composition uses PyAV scaling
and bounded NumPy mask arithmetic instead of per-plane FFmpeg subprocesses.
Chrome still supplies the layout, clips and visibility masks. NumPy is a direct
local-render dependency, with its redistribution terms recorded in the
dependency license policy. There is no segmented/progressive delivery:
the completed short MP4 must be ready before this transport can play it.

The status page identifies the displayed request, version, range and quality.
For diagnostics, open the browser console and read:

```javascript
window.movieStarPreview.state
window.movieStarPreview.measurements
```

Rendered-mode measurements include generation time, request-to-playable readiness, player
loading, time waiting for Play, Play-to-first-presented-frame, and playback stall
count. First-frame timestamps use `requestVideoFrameCallback` when available,
with a `playing` event fallback. Absolute request-to-first-frame time includes
the user's Play delay and is explicitly labeled that way. These events cannot
prove perceptual audio/video synchronization: use matched flash/beep cues and
actual listening for that acceptance check. Diagnostics stay in the local page;
there is no telemetry upload.

Native mode also exposes `window.movieStarPreview.mode`, `.displayed`,
`.events`, `.is_current` and `.stage`. Events identify the request/version and
visible readiness time; the stage exposes relative time, paused state, errors
and local playback metrics. A multi-scene packet lists `segments` with their
result ranges and individual source clocks; there is no single source clock for
the sequence. `stage.snapshot()` identifies the active segment and its canonical
node paths. Cut metrics include handoff times and `end_result_time`; per-source
review retains its existing source-time end measurement. Its optional `?audit=1` records source barcode/flash
samples for the synthetic benchmark. Normal viewing avoids per-frame source
canvas readback. The audio worklet passes through the sound sent to the output;
clock estimates still require a physical flash/beep check for acceptance.

At a camera cut, the outgoing pictures hold their canonical final images
while the continuous audio window keeps running. Two-picture media-element
scenes retain their existing hidden preroll. A decoded three-picture scene and
a single picture already have their first image prepared and become visible at
the cut boundary. Decoded pictures follow the master clock rather than advancing
an independently started transport behind the current scene.
The source-only route retains its existing visible-carrier and unit-speed
validation. This changes playback transport, not the saved edit or its sound.

Native preview reuses completed caption images when only audio intent changes.
Every new request still validates and compiles its current saved state and prepares
its current audio. Matching captions are copied byte-for-byte into the new
request's folder, so deleting an older review cannot remove the current images.

The reuse key includes the canonical caption job, visual/range state, renderer
source identities, FFmpeg executable/version, Python/NumPy/PyAV versions, and
discovered font/configuration identities (including macOS CoreText fonts).
Same-path replacements with preserved size/mtime still invalidate via inode,
ctime and resolved destination. Changed captions, word timing, styling, canvas,
layout or source identity cause a miss. An input change during copy, missing or
corrupt candidate, unknown font inventory, or expired lookup budget falls back
to normal painting. Host `fc-list` and `fc-conflist` discovery is optional; without
it native preview still works and paints normally.

The foreground session holds at most eight candidate jobs referencing at most
32 MiB of existing images. Eviction drops references; it never deletes another
request's files. Candidates come only from successfully published requests and
expire with their existing request owners. There is no persistent/shared render
cache. The read-only request state reports numeric `caption_reuse` counters
(`hits`, `misses`, `copied_bytes`, `eligible_jobs` and `candidates`), plus an
optional closed-enum `miss_reason` on misses without exposing local paths.

To measure native preparation, start the foreground session with
`MOVIESTAR_PREVIEW_TIMING=1`. Each completed request in the read-only `state`
endpoint then includes `preparation_timing`: snapshot/validation, queue/dispatch,
worker startup, initial module imports, descriptor compilation, audio preparation,
caption reuse checks/copies, each fresh caption paint, descriptor publication,
and worker exit/supervisor publication. Lazy imports belong to the phase that
triggers them.
Intervals use one host monotonic clock; `started_at` anchors them to epoch
milliseconds for comparison with command and browser traces. `elapsed_ms` equals
the sum of phase durations plus explicitly reported `unattributed_ms`.
`generation_started_ms` identifies the portion corresponding to the existing
`generation_ms`; it excludes earlier snapshot preparation.

The timings are off by default, contain only numeric intervals and fixed phase
names, and follow the existing eight-request retention limit. Failed workers
retain incomplete timings; unavailable diagnostics are labeled explicitly and
do not reject an otherwise valid preview. No timing creates a new version or
changes validation, quality, playback clocks or readiness deadlines. Worker
publication is not browser visibility: use the command trace and viewer's
request/version readiness event to measure the complete feedback loop. A new
worker is launched for every request; a repeat edit is not a warm Python process.

For browser-side diagnosis, open the native viewer with `?audit=1`. Its stage
`metrics.frames` retains `callback_started_at` (actual JavaScript entry),
`source_readback_ms` (entry through the source-pixel readback), and
`callback_elapsed_ms` (entry through metrics assembly). These use the same
browser performance clock as `display_time`; elapsed values are wall time,
not CPU time. When the browser supplies them, `presentation_time` preserves
rVFC's compositor-submission timestamp and `decode_processing_ms` converts its
`processingDuration` from seconds to milliseconds. Missing browser metadata is
omitted rather than replaced with zero. Ordinary playback adds none of these
audit fields or pixel readbacks.

The speed benchmark retains these observations in each playback report. Compare
callback entry with expected display time, readback cost and decode duration
alongside raw preparation/review counters when diagnosing a dropped frame.
These are diagnostics, not revised clocks or acceptance tolerances: a late
callback does not alone prove a dropped picture, and a clean diagnostic run does
not explain an earlier failure. Retain the first failed report and use a new
output directory for every subsequent run.

In native mode, the local `state` endpoint also reports `native_video_delivery`:
successful validated HEAD requests, video GET requests, active GETs and completed
body bytes written to sockets. The byte count excludes headers and any partial
write that raises on disconnect; it is not an exact wire/client-consumed count.
It includes source transfers that browser DevTools can omit for canceled or
service-worker responses. These counters contain no asset paths or content.

The production command benchmark runs 20 real model edits per orientation,
including CLI startup, worker startup, source readiness and a fresh visible
revision. See the reproducible runner in
[`experiments/live_browser_preview`](../experiments/live_browser_preview/README.md).
Small synthetic results do not establish three-second performance for large
projects, real camera footage or arbitrary supported browser/codec combinations.
The runner's `--profile long-source` additionally checks beginning/middle/end
windows in 121-scene hour-long projects against a 90-minute synthetic recording;
its source is intentionally low bitrate and does not represent gigabyte camera
files. See its report for the exact source size, scene counts and measurement scope.
The additional `cut_benchmark.py` runner checks A → B → A source switching,
canonical layouts/captions around both boundaries, every expected source frame,
audio cues after the final switch, and a continuous synthetic pilot for gaps.
Its long-source profile uses 123-scene hour-long projects. Private recordings
can be supplied explicitly; those reports/screenshots remain private.
Final delivery-quality export remains a separate `moviestar export` operation.

## Bundled viewer typeface

DM Serif Display Regular is bundled unmodified from
[Google Fonts, revision 7efaaeb](https://github.com/google/fonts/tree/7efaaeb60f72588557a6605b48311611937304ba/ofl/dmserifdisplay).
Its [SIL Open Font License 1.1](../app/src/moviestar/fonts/DMSerifDisplay-OFL.txt)
and copyright notice ship alongside the font and in the wheel's license files.
The font SHA-256 is `8cc3643535edf039aa5d95440a8542735e9197e4f4b8d9303e980fefbf5ab616`.
The viewer also uses the existing bundled Inter family under its existing OFL.

Structured video/image elements can use `media_motion` to pan or zoom pixels
inside a stationary content viewport while preserving padding, border and rounded
clipping. These tracks share scene-result time with ordinary element motion;
see [camera pan/zoom](spatial-model.md#camera-pan-and-zoom-inside-a-fixed-frame).
Native inspection reports the actual inner camera box and opacity as well as
the fixed outer frame. Legacy preset camera/pacing records retain their existing
rendered-mode requirement.

### Decoded-picture diagnostics

Unchanged three-picture source windows can reuse original-packet indexes from
completed requests in the same preview session. These are byte offsets,
timestamps and codec metadata; source media payloads and decoded video frames are never
cached by this mechanism. Each request owns at most six indexes and 12 MiB of
this metadata, within the existing eight-request history. Expiring a request
removes its index metadata too.

The current snapshot, speaker mix and final authored images are still compiled
normally. File identity (including inode/ctime and resolved path), source window,
frame rate, indexer and ffprobe identity must match before reuse. Missing,
corrupt, expired or over-budget metadata uses fresh indexing. Numeric
`packet_reuse.indexed` and `packet_reuse.reused` counters and the opt-in
`packet_index` preparation phase explain readiness without exposing candidate
paths. The browser's decoded-frame queue limits remain unchanged.

Participant border-color edits, shared updates, resets and their undos preserve
the current source decoders when every other playback and geometry input is
identical. Colors are validated before an atomic commit; no pending edit changes
the displayed scene. Border width, format, source, range and other layout changes
still prepare a new stage. Audio is freshly prepared and source identities are
still validated for every revision.

Three-picture diagnostics identify `webcodecs` transport. Their frame totals
count submitted source images, and dropped-frame counts record explicit missed
presentation deadlines; these are not HTML video-element playback-quality
counters. Source barcode checks and deliberate-stall regressions verify that
missing images cannot pass as repeated old pictures.

Canvas timing records animation-frame submission rather than a hardware display
timestamp. Before decoded three-picture Play or resume, the PCM start is aligned
to four display-cadence observations, keeping the next selected source boundary
just before a refresh, including source trims between frame boundaries.
Audio starts and seek offsets remain on the exact 48 kHz sample
grid; no future source image is presented early. Pause, seek and replacement
cancel the wait, and missing display callbacks use the existing two-second
startup deadline. One- and two-picture media-element starts are unchanged.
The generated-fixture cue check adds one observed animation-frame
interval as presentation uncertainty to the measured phase before applying the
same 50 ms limit. Physical flash/beep and interview lip-sync review remain
separate human acceptance checks.
