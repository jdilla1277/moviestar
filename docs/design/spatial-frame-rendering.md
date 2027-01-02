# Spatial frame rendering

This slice connects the persisted visual tree and canonical media clock to a
real still-frame preview. It advances milestone 2; release-throughput gates
remain open. Scene-relative element and
component motion, watch, and export now use this same frame path.

## Measured layout reservations

Scene layouts may declare `reserved_regions`, each with a stable ID, a relative
occurrence target, and optional allowed occurrence subtrees. The temporal
compiler retains the declarations and diagnoses unresolved references without
preventing draft persistence. Shared edits cannot silently remove previously
referenced targets. Existing scene-root property edits and undo cover the list;
there is no separate region registry or timing model.

For scenes using reservations, Chrome's `IntersectionObserver` supplies clipped,
post-motion border rectangles. This follows actual containing-block and overflow
relationships, including absolute children that escape static overflow ancestors.
The pure `spatial_regions.py` checker compares unrelated boxes with each target,
exempting its descendants/ancestors and explicitly allowed subtrees. It returns
addressed blocking diagnostics and a region report. Occupancy is rectangular
and conservative; no pixel masks, OCR, stacking-occlusion analysis, or general
collision heuristic is introduced. Completely transparent intruders are ignored;
a reserved target remains reserved regardless of content/opacity.

Layout inspection includes diagnostics and dashed guides for repair. Rendering
runs the same checker before publishing assets. Single-frame views check the
requested sample; video checks every rendered output sample, including positions
between motion keyframes, and retains the command's atomic publication boundary.
Dry-runs do not claim measured collision readiness. Without declarations, the
browser performs no intersection-observer work and layering remains unchanged.
Overlapping-internal transition still inspection and real-content acceptance
remain separate gates; no rendered-clip reuse or cache invalidation is added.

## Explicit scene time without carrier footage

A named composition scene may now store `duration` seconds with `slots: []`.
It must reference a scene-owned spatial tree and use the `single` compatibility
layout envelope. `scenes set` JSON creates its blank tree and stable identity
atomically, preserving an existing tree when its scene ID survives a rename or
duration edit. Undo includes the duration and tree. File parsing, spec validation,
and the published schema reject duration on legacy scenes with footage slots;
explicit-duration precedence over slot pacing is outside this slice.

The pacing resolver uses the explicit duration to create an ordinary canonical
segment with no slots. No fake source, resolved video slot, or second clock is
inserted. The spatial compiler uses scene time directly as its source-local
clock, so non-video component motion and optional bound videos use the same
frame path as footage-backed scenes. Bound media can end early transparently
or be clipped at the scene end, without changing scene duration or adding audio.
The existing 30 fps fallback applies when the composition has no timed slots.

Transitions need no footage handles for a static tree. Existing timeline
transition-duration limits still apply; a bound video in a slot-free tree must
still supply its own media handles. Video export retains atomic staging and
the existing audio routing/mix. Static scenes have no implicit source audio;
per-scene audio_from is invalid without a slot. Tests cover static-to-preset
and preset-to-static dissolve/dip pixels and silence beside routed footage audio.

The model frame/layout/preview commands and standard screenshot/thumbnail inspect
render these scenes through the same compiler and renderer. Entirely source-free project
initialization is separate work; a loaded project's unused source need not be available to render a static
scene. No rendered-clip reuse or cache invalidation is introduced.

Linux CI installs Chrome for Testing headless shell 156.0.8078.73 from Google's
[official distribution](https://github.com/GoogleChromeLabs/chrome-for-testing),
reports its version, and sets `MOVIESTAR_CHROME_PATH` explicitly. This is an
external test prerequisite, not an asset or binary distributed with MovieStar.
Local runs still discover installed Chrome or headless shell as before. The
pin makes the CI renderer explicit rather than depending on the runner image's
desktop browser; it does not change startup, request, or fidelity budgets.
Intermittent cold desktop Chrome startup failures observed before frame
measurement are tracked separately in [#86](https://github.com/jdilla1277/moviestar/issues/86).

### Startup failure evidence

The shared browser driver records startup milestones, discovery attempt counts,
Chrome executable/flags/PID/exit status, startup error text, and a bounded
stderr tail. On failure, the Python one-shot and persistent-session callers
include the last startup phase and a `startup diagnostics:` path in the error.
In-flight JSON snapshots live in a private `moviestar-startup-*` directory in
the caller's `TMPDIR`, outside Chrome's profile directory, so profile cleanup
and the parent watchdog do not erase them. Each snapshot is at most 32 KiB and
replaced atomically; successful calls/sessions, interrupted calls/sessions, and
non-browser caller errors remove their snapshot directory. Local preview workers
inherit request-local `TMPDIR`, so superseded or cancelled previews clean up
without leaving snapshots in the user's home directory; when `PreviewSession`
publishes a `failed` preview, it promotes the bounded snapshot into a private
directory under `~/.moviestar/diagnostics/startup/` (falling back to the
supervisor's temporary directory if home resolution fails) and updates the
published error path before removing the request folder. Unwritable diagnostics
storage or an unresolvable home directory never prevents launching Chrome.
Failure artifacts remain for inspection and can be deleted at the reported
path's parent directory after investigation. They contain local paths and
browser stderr; review them before sharing. No scene request, authored HTML or
CDP payload is deliberately logged.

After `ready`, the driver tracks active request metadata in memory—request
index/ID, render substage (`emulation`, `render`, `raster_scale`, `repaint`,
`screenshot`, `video_view`, `label_view`), symbolic capture target, controlled
`error_kind` category (never raw render/validation text that could contain
authored scene values), and pending/last-completed CDP method and ID—without
extra disk writes on fast healthy frames (<250 ms). A 250 ms heartbeat snapshots
stalled requests and stalled shutdowns (`stop_browser`), and primary startup or
request failures freeze the snapshot before teardown so cleanup signals never
overwrite failure state. When a persistent session times out, the caller checks
the snapshot's request ID against the current envelope ID so an earlier
completed request's heartbeat is labeled as earlier rather than blamed as the
current stall, and closing after an acknowledged result similarly labels any
prior request snapshot as the last request observation without reporting its
pending CDP call. Both the one-shot `_run_browser` and persistent
`BrowserSession` request and shutdown watchdogs surface bounded UTF-8-tolerant
driver stderr on timeout alongside the request/shutdown summary, and
`_run_browser` uses binary pipes and bounds its post-abort cleanup wait so
undecodable stderr bytes or an inherited pipe cannot replace the timeout or hang
cleanup. The 30-second port,
5-second discovery, 60-second request and 4-second shutdown budgets, browser
selection, output staging and render behavior are unchanged. Signal exits and
spawn errors are reported promptly instead of becoming generic port timeouts.
This improves evidence for #86 and #410; it does not establish the cause of the
original intermittent desktop-Chrome failures. Local CLI and installed Cloud
workers use the same packaged driver/callers; live installed-worker acceptance
remains separate from local tests.

## Spatial transition stills

`spatial_transition.py` compiles a result-time description with owned scene layers,
weights, authored windows, sampled progress, and black/white contributions. It
uses existing transition resolvers for bounds/handles and the shared linear
weight sampler used by transition visual-sample reports. Each layer uses
`compile_spatial_scene_frame`; ordinary frame shapes stay unchanged outside
transitions. Caption refresh collects placed tracks across participating trees.

Measurement and rendering dispatch on `kind: transition`. Each tree follows the
ordinary CSS/media/caption/motion/reservation path, then FFmpeg combines the full
RGB scene images at 16-bit intermediate precision. Edge fades compose after the
internal transition, matching export order. Video dip filters receive each
scene clip's first-sample offset from its authored origin, including any dissolve
preroll. They sample the fade at that phase, then restore local timestamps before
concatenation. This prevents a fractional cut from restarting the incoming fade
at the next output frame. Scene clips and audio routing retain their existing
boundaries. Pixel tests compare stills, partial watch, and export at aligned and
fractional cuts (both black and white dips at 10 and 30 fps), chained dissolves
and dips, and edge fades, retaining the existing H.264 comparison tolerances.

Labeled views overlay both scenes' original measured rectangles rather than
fading away diagnostic labels at a dip's color peak. The browser receives only
internally generated guide styles and text labels; original scene measurements
remain the report's geometry. A single owned session serves the layers and guide
page. All layer assets and combined outputs are staged until successful browser
shutdown and composition; inspect retains its complete-batch publication boundary.

This path supports one active internal transition and intersecting project-edge
fades in spatial projects, including preset participants. Multiple overlapping
internal transitions remain an explicit guard. It does
not complete milestone 2, add a render cache, or change fidelity/performance
budgets. Real-content acceptance remains separate work.

### Native preset participants

`spatial_preset.py` adapts a named preset scene into a read-only `kind: preset`
frame with empty `children`, a sampled native plan, and active overlays. It
reuses the existing preset still planner, factored into
`_preset_scene_render_plan_at`, with explicit scene selection through handles.
The selected edge pacing owns source time; camera and layout motion remain
scene-owned. Source packet probes and shape-mask generation are deferred until rendering, so frame and
layout inspection can describe missing media. Canvas overrides replan regions
and camera crops; temporary two-up role aliases preserve the saved inspection
paths. No conversion or saved spatial definitions are introduced.

Preset slots report native layout rectangles and their framing/camera/shape
state. Native overlay boxes retain an explicit estimate marker, warning, and
guide label; they are never claimed as browser text measurements. A frame is
composited by the existing FFmpeg preset renderer, then blended with the spatial
participant through the existing transition still compositor. Preset reference
pixels are the native FFmpeg result; only the spatial side has an independent
browser paint reference.

Preset participants refresh eligible live caption recipes in memory before
selecting the sample's overlays. Eligibility comes from recipes, including
tracks whose old cue cache has nothing active at this time. Failed refresh
reports `stale_caption_track` at an active cue path or, with no active cue, at
`[scene_id, "captions", track]`. Rendering stays blocked while frame/layout
inspection retains the diagnostic. Frozen recipes keep their saved cues, and
spatial-only frames still refresh only explicitly placed tracks.
Spoken-word highlights freeze the selected word for a single frame on
ASS's 10ms event grid. Generated ASS files are staged beside other temporary
layer assets, with no new project files from still commands. The existing outer
publication and browser shutdown boundary covers every participant.

## Standard still-image surfaces

`spatial_inspection.py` adapts the shared spatial frame to screenshot and mixed
preset/spatial thumbnail batches. Model views and standard frames share one
in-memory live-caption refresh helper. The compiler and dispatcher share exact
end-of-project sample selection, while inspect schedules retain canonical
microsecond boundaries rather than reading rounded display timecodes.

The adapter measures at the authored canvas and converts/resizes only the final
raster. Geometry metadata therefore stays in canvas coordinates. Screenshot
supports PNG/JPEG and optional platform annotation; the latter lints actual
browser text/caption rectangles through the existing platform policy. Dry-run
only validates/plans and does not claim browser-measured geometry.

Spatial inspection deliberately disables thumbnail reuse and allocates a fresh
output directory, including when asset contents change at the same path. It
borrows one command-owned browser across frames and stages the complete mixed
batch before publishing its directory, including isolated preset windows in a
spatial project. Preset-only projects retain their existing
renderer/cache. This adds no asset fingerprinting or rendered-clip reuse.
Failures during conversion, annotation, later frames, or browser shutdown cannot
publish an incomplete batch or replace a prior screenshot.

Active transitions dispatch to complete layered frames even when the owner is
a preset in a mixed project. Overlapping internal windows remain explicit
errors. Camera preview and source-specific commands retain their existing behavior.

## Shared boundary

`compile_spatial_frame` selects the scene, expands linked components, and resolves
media clocks. `prepare_layout_frame` validates and translates the supported CSS
rules and samples scene-relative visual tracks. One browser page measures the result, paints graphics, and can also draw
the labeled layout view. Media background paint never participates in flow, so
adding asset pixels leaves measured element boxes and text lines unchanged.
Each asset is a content-box background layer on its own element; an empty final
layer keeps the authored background color over the padding and border box.
Static positioning needs no extra containing block or positioned wrapper, and
ancestor clips and stacking keep their normal CSS behavior.

FFmpeg decodes each distinct asset/time pair once, normalizing display aspect
ratio and orientation into a PNG. Local images become RGBA PNGs painted by the
browser. Stationary videos remain opaque RGB frames composed by FFmpeg; videos
in moving subtrees are decoded RGB stills painted by Chrome. This avoids browser
video codec and seek differences. The frame response records the source times
and pixel-aligned sampling rectangles used by the selected paint path.

For video, the existing PyAV dependency seeks to the preceding keyframe and
walks decoded presentation timestamps until the first frame after the requested
media position. The selected frame is therefore the one already displayed at
that time, including a VFR hold or the final frame interval. FFmpeg preserves
source timestamps and selects that integer PTS without accurate-seek discarding
the preceding frame. Integer ticks avoid rounding fractional-rate frame times
forward; source positions remain on the canonical timeline. The timestamp walk
has a 60-second deadline and stops after passing the requested position.
Some demuxers, notably H.264 MPEG-TS, can decode only frames after the target or
no frames after a backward seek. In that case the probe reopens the source and
walks from the beginning under the same deadline. If FFmpeg's own seek produces
no PNG for the chosen PTS, it also retries without seeking, preserving source
timestamps and the exact selected frame. This fallback can require more decoding
on poorly indexed sources; it never substitutes a later frame or extends a
frame past source end.

The alpha guard checks stream pixel format and metadata before decoding RGB.
VP9/WebM can carry alpha while the default decoder reports `yuv420p`;
`alpha_mode=1` rejects that source rather than silently flattening it to opaque.

## Browser paint and video visibility

A flattened graphics image cannot simply be overlaid on every video: it can put
a parent's background over its own child footage. DOM order also does not account
for stacking contexts, clipping, or group opacity.

The supported paint vocabulary uses normal source-over composition. For opaque
video, its contribution to each output channel is linear in its source pixels:

`result = base + sum(video_pixels[i] * visibility[i])`

Chrome first captures the graphics with all video surfaces black. It then captures
each video surface white, leaving other video surfaces black. Subtracting the base
from that capture measures the surface's visibility through every foreground and
ancestor opacity/clip. These are RGB contribution masks, including antialiased
text edges. FFmpeg scales each source frame into its measured sampling rectangle,
multiplies it by its mask, and adds it to the base. Sixteen-bit intermediate planes
retain fractional contributions until the final RGB PNG conversion.
The temporary full-canvas video layers use RGB backgrounds, preserving odd
canvas dimensions on older FFmpeg builds whose
[`color` source rounds subsampled dimensions down](https://github.com/FFmpeg/FFmpeg/blob/n6.1.1/libavfilter/vsrc_testsrc.c#L232-L246).

Calibration surfaces use opaque PNG textures with the source's intrinsic size,
matching the browser reference's image path. Every capture forces a complete
repaint: partial repaint can reuse rounded-clip edge pixels from a previous
calibration. CSS filters, blend modes, arbitrary transforms, and user HTML/scripts
are outside the accepted vocabulary. Authored visual motion uses only the
validated translation/uniform-scale/opacity tracks below. Video with alpha is rejected because its pixels
would change the visibility of underlying paint; images with alpha are browser
graphics and are supported.

This boundary can supply a future export compositor with static graphics and
masks while FFmpeg supplies changing video frames. The current preview regenerates
everything and removes its temporary directory. Reusing previously rendered scene
clips and cache invalidation remain a separate project.

## Verification

### Scene-relative visual motion

`spatial_motion.py` validates independent tracks for translation x/y, uniform
scale, and opacity. Each track has strictly increasing scene-relative result
seconds, linear interpolation, and endpoint holds. Pixel or own-box percentage
translation resolves after responsive base layout. Local track overrides use the
same stable paths, shared edit conflicts, reset, variation baking, and undo as
existing visual properties. They do not change source pacing, media ranges,
caption cue selection, or audio.

The browser records every `base_rect`, then applies top-left-origin transforms
and multiplicative opacity without changing flow or wrapping. `rect` and text
line bounds use the transformed coordinates; `effective_opacity` includes
ancestors. Rectangles describe geometric boxes, not unclipped pixel occupancy.
A translated/scaled static target or fixed descendant would acquire a different
containing block. Those cases fail with an addressed error; the normal relative
positioning default and absolute children are supported. Opacity-only motion
does not introduce a transform and can fade a static target. Computed display
must provide a transformable box for geometric motion: non-replaced inline,
contents, table-column, and table-column-group targets fail with a hint to use
block or inline-block. Opacity-only tracks remain valid on inline text.

Cumulative scale is calculated from the ancestor motion factors, independently
of measured width. A zero-width caption may still have glyph fragments; its
content-box bounds stay finite, overflow stays inspectable, and preview rejects
it before replacing artifacts. Regression cases cover an unanimated caption
and shrinking/growing ancestors.

Sharp scaled patterns exposed the existing FFmpeg/Chrome interpolation
difference under motion. Rather than change the 3/255 paint budget, videos with
motion on themselves or an ancestor use a decoded PNG as browser background
paint. This path is selected by authored tracks, consistently before, during,
and after the move. It retains exact FFmpeg frame selection while sharing the
browser's transformed sampling, clips, and group opacity. Other videos retain
the mask compositor: moving video paint is included in the base and calibration
captures, so it correctly occludes stationary footage. The renderer returns
all media rectangles independently of which paint path owns their pixels.

`test_spatial_motion.py` covers before/middle/after samples in portrait and
landscape, nested element/group motion, fractional scales and translation,
patterned footage, transparent images, and overlap between moving browser paint
and stationary mask-composited footage. All retain the existing maximum 3/255
paint comparison. Geometry checks independently calculate ancestor/child
transforms from the base boxes. Source frame/color checks and clock tests cover
speed changes, holds, scene offsets, and the final output-grid sample. Caption
checks retain cues, wrapping, and scaled content-box overflow measurement.
File-based CLI tests cover dry-run/save/read-only preview, equal rendered and
labeled boxes, and revision undo. Unsupported containing-block changes preserve
prior artifacts. Release-throughput verification, custom easing, and render
caching remain separate work; video checks declared reservations at every sample.

### Responsive canvas rules

The temporal compiler preserves `format_rules` on scene layouts, elements, and
component instances. Layout preparation matches those predicates against the
requested output canvas, then resolves base properties, highest-priority matching
rules, and local occurrence customizations. CSS aliases and overlapping gap/grid
shorthands are expanded to effective longhands before checking conflicts.
Equal-priority conflicting final values produce an addressed
diagnostic; inspection shows provisional base geometry, and preview rejects it
before publishing. Matching rules cannot change bindings, timing, or audio.

The shared browser request contains the resolved CSS and its property provenance.
Both preview and labeled measurement return `scene_layout` and per-box
`matched_format_rules`/`rule_sources`. Responsive text uses the same browser line
measurement and caption overflow checks. Scene-local edits remain local, reset
restores the cascade, and saving a separate component preserves unconditional
customizations while retaining responsive choices for other properties.
Variation baking uses that same expansion to remove only overridden longhand
assignments; an unmodified column gap or grid boundary stays responsive even
when another part of its original shorthand becomes an unconditional local value.

Tests cover portrait/landscape/square, inclusive numeric bounds, nested component
rules, explicit priorities, conflicting and identical ties, local overrides,
reset/variation, save/reload, and read-only canvas selection. Real video cases
retain source frames 5/7/9 while changing the arrangement, and pass the existing
3/255 browser paint comparison in both canvas orientations.
Review regressions compare actual geometry before/after variation save in both
formats, check conflicting/compatible/ranked gap rules in both array orders, and
compare expanded grid placements with Chrome's original shorthand parser.

### Timed caption elements

Caption elements select existing result-time cue records by track. They do not
derive speech or introduce an independent media clock. The CLI refreshes live
recipes through the existing caption pipeline in memory; a failed refresh blocks
only placed uses of that track. Imported/frozen tracks retain their stored cues.
No caption element means no generated caption layer in a structured scene.
Legacy preset scene rendering remains on its existing path.

Chrome lays out active cue text in the caption's authored box using the same
text path as regular text. A component can accept a typed caption-track binding
and forward it through nested instances. Line rectangles and active cue IDs,
text, and bounds are inspection data; the labeled view hides text after measuring
it. Glyph-line bounds outside the caption content box produce `caption_overflow`.
Inspection still returns that diagnostic; preview rejects it before publishing
an artifact. Empty intervals retain the reserved region and its authored paint.
The element owns typography and placement; legacy cue style/position and
spoken-word highlighting are not part of this whole-cue rendering slice.

The caption tests exercise exact cue boundaries, gaps, overlapping cues,
component bindings/defaults/forwarding, portrait and landscape, one/two-line
regions, overflow, unknown tracks, and read-only CLI behavior. A real generated
track follows a scene reorder on all three spatial views. Caption text over three
nested video uses also passes the existing 3/255 browser paint parity budget.

### Media and compositing

The compositor preserves the full bilinear resize before cropping media to its
intersection with the canvas. It creates a placement buffer only for that
intersection and applies the existing 16-bit mask arithmetic to the matching
base/mask/result slices. Outside it, the prior placement buffer was black and
contributed exactly zero. Fully off-screen media skips accumulation; paint-mask
dimension checks still run. This bounds placement and arithmetic work by the
visible media rectangle without changing sampling phase, clipping, saturation,
or the browser's masks. It does not eliminate full-frame paint-PNG decoding.

`app/tests/test_spatial_render.py` generates a lossless 10 fps clip whose source
frames have distinct RGB values. Three uses inside nested reusable components
sample source times 0.5, 0.7, and 0.9 seconds. Their actual pixels identify frames
5, 7, and 9. A separate two-color source checks orientation and contain/cover
placement, including transparent letterboxes.

The tests compare every output channel against a browser reference using the
same decoded source PNGs, with a maximum error budget of 3/255 declared in the
tests before implementation. This budget checks paint composition on flat-color
footage and patterned footage at native sampling size. They cover landscape and
portrait, long text,
transparent images, parent backgrounds, foreground badges, intersecting rounded
clips, group opacity, and overlapping video uses whose paint order differs from
DOM order. Layout and rendered views must report identical element rectangles.
Ended clips become transparent; missing bindings/assets and unsupported
alpha video fail explicitly. CLI coverage checks JSON errors, unchanged project
state, and preservation of the previous artifact when an asset disappears.
Regression cases also check between-frame requests at source times 0.65 and
1.95 seconds, fractional rates with real B-frames and nonzero timestamp origins,
VFR gaps, rejection past source end, transparent VP9/WebM, and static-positioned
video/images in padded flex layouts. Those media tests compare actual pixels
with the measured content box and preserve the authored padding/background.
The MPEG-TS regression compares the first, middle, and final displayed frames
against an independent full decode, including the reported 0.5/1.5-second
positions and rejection after source end.

This establishes still-frame geometry and paint parity on synthetic content.
It is not evidence for export throughput or every source decoder.
Real-content watch/export friction tests remain a separate delivery gate.

The browser reference is a paint check, not a promise that FFmpeg's video scaler
matches Chrome's image scaler. A larger manual `testsrc2` example measured mean
channel differences below 0.4/255, but individual sharp-edge pixels differed by
69/255 in landscape and 21/255 in portrait when resampled. Those cases do not
meet the 3/255 paint budget and are not counted as passing that gate. Stationary footage in the product
preview uses FFmpeg's bilinear video sampling; moving subtrees use the browser
still-image path described above. Future export must preserve the same path
selection and sampling. Native-size patterned coverage isolates paint fidelity from this
known resampling difference. Do not claim arbitrary scaled footage is pixel
identical to browser image rendering. This manual check used a 320×180, 10 fps
source sampled at 0.5/0.7/0.9 seconds on 960×540 and 540×960 canvases, macOS
arm64, Chrome 155.0.8059.85, FFmpeg 9.0.1, and Node 24.5.0.

The initial Ubuntu CI run passed every renderer case but hit the previous
15-second Chrome startup limit in two layout tests. Startup now allows 30 seconds,
with a 60-second overall browser-process timeout. These are bounded failure
deadlines, not changes to the renderer spike's performance acceptance budgets.

Page discovery now retries transient connection failures, non-success HTTP
responses, invalid/incomplete JSON, and missing targets for at most 5 seconds
after the port becomes available. Each request is bounded to 500 ms (or the
remaining deadline), and Chrome exit aborts discovery. Permanent failures retain
the last discovery error and Chrome stderr. This does not retry rendering or
change the 30-second port / 60-second process deadlines. A subprocess regression
injects connection refusal, HTTP 503, incomplete JSON, a stalled request, and an
empty target list before connecting to real Chrome and measuring geometry.
Another keeps returning HTTP 503 and verifies bounded failure with the prior
artifact preserved. These tests cover the transient discovery failure mode;
they do not establish the exact cause of the original CI `fetch failed` result.

## Spatial video integration

`spatial_video.py` selects the shared spatial frame renderer for structured
scene clips and the existing layout renderer for preset clips. Structured clips
stream RGB24 frames through an acknowledged one-frame write into the encoder;
FFmpeg's raw input queue is one packet. Ordinary source video reaches the
compositor as RGB frames, with the existing scale, placement and mask arithmetic.
Still/diagnostic callers retain PNG output. Motion, raster assets, compatibility
decoding, and transition/preset frame fallbacks retain only current-frame PNGs;
no output PNG sequence is created for video. Routed source audio
uses the existing slice/tempo filters once, independently of visual reuse.
The video filter limits each frame stream without an output-level duration cap
on audio. Concatenation decodes zero-origin scene clips without seeking past AAC
priming, preserving the full authored audio samples independently of quantized
video frame counts.
Both structured and preset clips in a spatial project use the global frame
count, including a watch containing only preset scenes. The preset FFmpeg path
phases source timestamps before CFR sampling, offsets camera/layout motion, and
anchors overlays to its first global sample. This prevents fractional cuts from
adding frames or shifting footage relative to audio in mixed compositions.
Preset sampling uses a nanosecond working clock with a one-tick rescaling guard
before retiming, so recurring timestamps such as 1/30 do not delay aligned
frames. Preset-only projects retain their existing path. Empty output-grid windows are
rejected.

The existing source-handle planner and FFmpeg transition compositor blend both
structured and mixed scene clips. `compile_spatial_scene_frame` is an explicit
owned-layer compiler for handles; `compile_spatial_frame` also describes supported
spatial transitions as weighted scene layers. Handle footage follows edge pacing; component motion
and caption cues hold scene endpoint state. Placed media handles are checked
against asset duration in addition to the legacy carrier-slot checks. Watches
expand to cover intersecting transition windows, align the render origin to the
global output frame grid, and crop by frame indices after compositing. Exact
internal sample origins are kept separate from rounded timecode reports; audio
is cropped to the requested times without video-grid quantization.
Project-edge fades apply to the complete video before crop. Audio mixing and
mastering apply to the requested result-time window after this visual stage.

The destination is replaced only after frame generation, encoding, mixing, and
mastering succeed. Intermediate files are temporary and removed on failure.
Dry-run plans do not launch Chrome or decode assets; runtime glyph/asset failures
remain possible and preserve previous output. This introduces no clip cache.
A watch/export owns one lazy browser session across all its structured scenes.
It also owns a bounded media session across scene frames and transition layers:
cached metadata, up to five independent source cursors, and at most 64 MiB of
job-local static PNGs. Source identity changes abort the job. Rotated,
anamorphic, and non-8-bit footage uses the established FFmpeg path.
PyAV before 18.1 uses reference video decoding without retained cursors; PyAV 18.1+
enables forward reuse. Both paths share job-local metadata/static-image preparation.
The frame handoff uses backpressure and bounded stderr capture. Encoder errors,
stalled writes, cancellation and partial startup close the frame generator and
reap owned processes and I/O threads before publication. Preview encoders remain
in the supervisor's process group so hard cancellation owns the entire job.
Codec reference frames and encoder lookahead add native RAM; the synthetic
Linux container resource harness measures four/five independent 4K sources at
both 1080p and 4K output over short/long exports. It does not establish a RAM
guarantee for every codec or composition.

`test_spatial_video.py` uses real encoded clips and decoded frames to verify
portrait/landscape motion placement, audio RMS without duplicated routing,
authored gain, global clocks, mixed transitions, watch windows, edge fades,
caption declaration policy, non-aligned scene cuts, fractional-cut audio duration
and tone alignment, fractional-transition watch/export frame-count and blend
parity at 10 and 30 fps, alternating preset/spatial fractional cuts in both
orders with exact sampled footage and audio windows, insufficient media handles,
and preservation of prior output after late caption/media failure. These are
MP4 correctness checks with lossy-encoding patch tolerances; the existing PNG
paint-parity budget is unchanged. No release-throughput claim is made.

The owned Chrome process is now awaited before deleting its temporary profile.
Shutdown allows two seconds for SIGTERM, then one second after SIGKILL; profile
removal has bounded retries. Completed shutdown timers are cancelled so they do
not delay normal frame completion. Cleanup returns errors to the driver and
never replaces an earlier startup/render error with a Node filesystem stack.
This fixes a reproduced `ENOTEMPTY` race that could otherwise report only the
Node version. Deterministic lifecycle tests cover delayed graceful shutdown,
forced shutdown, and removal failure. Port/discovery/process deadlines and
fidelity/performance acceptance budgets are unchanged.

The Python driver also owns the profile and, on POSIX, a separate process group.
If Node times out or crashes, the driver terminates that owned group and removes
the profile instead of leaving browser descendants behind. The existing
60-second rendering deadline is unchanged. A real subprocess-tree regression
verifies descendant termination and profile removal after a shortened test-only
deadline; no renderer deadline or performance budget is relaxed.


## Command-owned browser sessions

`spatial_session.py` keeps one Node/Chrome worker alive for a video render and
passes sequential, numbered JSON-line requests through the same page renderer
used by standalone frames. The Node input iterator is installed before browser
startup so the first request cannot be lost during the startup handshake.
Every worker request reapplies the viewport, rebuilds the DOM, resolves current text,
media and motion, and installs fresh paint/label callbacks. Rendered or labeled
views from an earlier request cannot persist into a later frame. Standalone
measurement and PNG commands retain the single-request protocol.

The Python session may skip a worker request when its last successful paint has
an identical resolved visual input. `spatial_paint.py` retains one base/mask set
and serialized report, at most 64 MiB in total. It preserves CSS declaration
order and all node data, including caption word state, intrinsic media size,
images, crop and styles. The key excludes output paths and unused root clocks.
For captions and media crops, it also excludes the sample clock when the
resolved motion contains only translation, uniform scale and opacity. Each
change to those values, cue text or word highlighting requires another paint.
Once a caption holds its position, the compositor can reuse the graphics over
fresh video frames. The returned report gets the current motion clocks on a
private copy. Other node motion, rotation, nonuniform scale, unknown request
fields, raster video and auxiliary views still force a miss.
Errors, a dead worker, close and cancellation discard reusable paint; new jobs
start empty. This adds no rendered-video, clip, or cross-job cache.

Composition may also retain decoded paint channels from that same successful
entry, under a separate **128 MiB** per-session limit. The base covers the canvas;
white masks retain only their visible video rectangles. Admitted uint16 channels
are copied into compact owned, read-only arrays: a small crop never retains a
full decoder frame or padded native plane. Accounting sums these owned buffers'
actual `nbytes`. Compressed capture/report storage keeps its separate 64 MiB cap;
current decoding, conversion and output buffers remain transient working memory.
Admission keeps the first fitting channels until the paint entry changes;
oversized misses use the original decode path without evicting useful channels.
The cache checks captured PNG bytes as well as canvas/crop identity, preventing
temporary-path reuse from serving stale pixels. Source video frames are always
fresh. Paint replacement, session cleanup and composition/decode failures clear
decoded retention. This memory budget does not qualify arbitrary scenes or
increase the existing 4 GiB/no-swap resource gate.

The Python context lazily starts the worker, owns its temporary profile and
POSIX process group, drains bounded stderr, and bounds response size. A request's
60-second deadline includes blocked pipe writes and waiting for a complete
response. Node independently bounds startup and render operations so a stalled
CDP wait can terminate even if the Python caller disappears. Its deadline timers
are cancelled on completion. Invalid JSON, wrong response IDs, driver exit, render errors, or a
request timeout close the session permanently. Frames are never retried or
replayed. Normal shutdown allows four seconds for EOF-driven browser/profile
cleanup, then terminates the owned group if needed; shutdown failures abort the
movie before publication. A primary rendering error survives cleanup.

Video export shares the session across scene clips and closes it before concat.
Preset rendering uses the existing FFmpeg path and a preset-only watch does not
start Chrome. Dry-run starts no worker. No reusable clip cache or new dependency
is introduced. Source decoding and PNG inputs remain per frame, so browser reuse
alone does not close the release performance gate.

`test_spatial_session.py` checks real browser geometry/PNG parity across viewport,
tree, media, motion and labeled-view changes. Controlled subprocess workers
exercise stderr backpressure, malformed/truncated replies, driver death,
request/blocked-write timeouts, descendant termination, profile cleanup, and
shutdown/primary-error behavior. Video tests count one worker across two scenes
and verify that late caption failures and failed shutdown preserve prior output.

### Browser exit and inherited stderr

Browser teardown waits for the Chrome parent process's `exit` event. Node's
`ChildProcess.close` also waits for inherited stdio descriptors, so a surviving
Chrome helper can hold it open after Chrome and its debugging socket have exited.
A desktop Chrome trace reproduced that case: Chrome exited about 70 ms after
SIGTERM, but an inherited stderr pipe kept the worker alive until Python's
four-second shutdown deadline. Teardown now releases the captured stderr stream
after confirmed process exit. Both one-shot and session Python owners reap their
remaining process group; normal completion still requires successful cleanup.

The existing two-second TERM grace, one-second KILL grace, four-second Python
worker-exit deadline, and sixty-second request deadlines remain unchanged. A
browser that never confirms exit produces a cleanup error without removing its
profile. Profile removal errors and genuine worker-shutdown failures still fail
publication, and an earlier rendering error keeps priority. No frames are retried
or replayed. A deterministic regression uses a fake Chrome parent with a helper
that inherits stderr; both one-shot measurement and a reused session must exit,
reap the helper, and remove the temporary profile.
