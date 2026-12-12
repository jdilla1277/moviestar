# Editing workflows

Choose the smallest workflow that satisfies the request. Run the relevant
`--help` command before authoring details; the CLI help is the command contract.

## Find and cut a spoken moment

1. `load` the source with transcription enabled. Read its warnings:
   `audio_channels_out_of_phase` means one channel was transcribed instead
   of a cancelling mix; `no_speech_in_audio` means Whisper was skipped; and
   `words_outside_detected_speech` means the transcript may be invented.
2. Use `find QUERY --context 1` to locate candidate speech and inspect its
   score, contiguous match, surrounding segments, and result range.
3. Use `skim --text-only` or `watch` around the candidate when wording or
   delivery needs confirmation.
4. Apply `trim --from ... --to ... --snap-to-words` using result-time
   boundaries. For independent source-time clips that must not alter the edit,
   use `clip` or an atomic `batch` recipe instead.

## Work with long recordings

For model/resource choices, wrong words, transcript replacement and timing
checks, follow [transcription and repair](transcription.md).

Whisper on hours of footage takes hours. When the source has captions, such
as YouTube captions or a broadcaster's SRT, load them instead with
`load VIDEO --captions FILE.vtt`. This takes seconds, and the transcript
records `backend: "imported-captions"`. For a YouTube or other public video
page, pass the URL instead: `load VIDEO --captions URL` fetches the English
captions with yt-dlp (`pip install 'moviestar[url-captions]'`), saves them in
`moviestar/captions/`, and reuses that file offline when the URL is passed
again. Check the transcript summary: `captions_language` (such as `en-US`)
and `captions_track` (`manual` for uploaded captions, `automatic` for speech
recognition) say what was imported. Uploaded English captions on a video in
another language are a translation, so the words may not match the audio.
A video with no English captions fails with `available_captions` before the
workspace changes. To get Whisper quality only where it
matters, use `load VIDEO --transcribe-range START END` or
`retranscribe --range START END`. Whisper then runs on that window alone,
and a ranged run replaces only the words inside the window. Do not parse
caption files or write transcript JSON yourself.

## Browse visual or silent footage

Use `storyboard` for a whole-source map, `skim` for indexed frames plus
transcript, `inspect` for dense frames over a range, and `activity` for
machine-readable visual-change candidates. Use `watch` when motion, timing, or
audio cannot be judged from still frames.

## Compose multiple sources

- Use `concat` for an ordered list of source segments or one global layout.
- Set `--audio-from` on the composition when one source should provide
  continuous audio across camera cuts.
- Use `layouts` before choosing a preset and slot names.
- Use `scenes set` when layouts, slots, framing, source ranges, or audio routes
  change over time. Prefer the editable JSON form for large compositions;
  validate it with `--dry-run` before replacing state.
- Use `scenes transition`, `scenes geometry`, `scenes inset`, and
  `scenes motion` only after inspecting their nested help and the current scene
  IDs. Preview camera changes before applying them.

## Build an editable custom scene

- Discover `composition model layouts` (`single`, `two-up`, `pip`, `text-video`)
  and read the typed inputs and component trees with `layouts show ID`.
- Create the timeline scenes with `scenes set` first. Apply a starting point
  using `composition model layouts apply ID --scene SCENE_ID --bindings FILE
  --dry-run`, then save. This replaces the selected scene's visible design;
  source slots, duration, and audio routing remain on the timeline.
- Omit bindings to save a draft. The response's `input_targets` supplies actual
  occurrence paths and input names for `model edit` / `input.bind`. Bind images
  from `spatial.assets` and generated captions with an explicit track binding;
  optional inputs start empty.
- Use `model edit` to customize one occurrence or update the captured shared
  definition. Component definitions remain project-owned across package updates.
- Generate a canvas-bounded bounce or box-targeted camera zoom with
  `composition model animate animation.json --dry-run`, then omit `--dry-run`
  to save one undoable revision. Use `kind: "bounce"` or `"zoom"` and a stable
  `target.occurrence_path`; see `docs/spatial-model.md` for the JSON fields.
  These generate editable tracks for the current canvas, not responsive loops.
  Bind a spatial caption element to an `overlays add` track for timed titles;
  the element owns styling/placement, while the track owns text/timing.
  Named spatial fonts use `fonts add`; missing named fonts fail explicitly.
- Animate an element/component with `motion.KEY`, or its picture inside a fixed
  frame with `media_motion.KEY`. Tracks contain `{at, value}` keys on the scene
  clock; optional `easing` on the starting key controls its move to the next key:
  `linear` (default), `ease-in`, `ease-out`, or `ease-in-out`. Edit the whole
  track with `model edit`; preview at intermediate times before exporting.
  `rotate` uses numeric clockwise degrees (0 → 720 makes two turns).
  `rotate_origin_x` / `rotate_origin_y` use pixel/percentage tracks, defaulting
  to 50% of the untransformed box (media content viewport for `media_motion`).
  `scale_x` / `scale_y` independently stretch width/height, multiplying uniform
  `scale` (each omitted axis is 1). Use positive finite factors; these transform
  pixels without reflowing text or layout.
  Rotation uses that pivot; all scale factors retain their top-left origin. Inspect reported
  `quad` / `content_quad` / `camera_quad` alongside the axis-aligned bounds.
- After changing scene length, explicitly fit animations with a model-edit
  request `{"op":"scene.retime_motion","target":{"scene_id":"SCENE_ID"},
  "from_duration_s":6,"expected_state_id":"COPY_CURRENT_MODEL_STATE_ID"}`.
  The destination is the current scene-result duration. Inspect the dry-run's
  per-track old/new times before saving; shared designs and other scenes remain
  unchanged. Retain the state guard for safe retries, and use one undo to restore.
- Inspect `model preview --at TIMECODE --out frame.png --layout-out layout.png`
  and repeat with `--canvas 720x1280` when targeting portrait. Stills and export
  use the same tree. Check text wrapping and clipping with actual content.
- Applying over an existing spatial tree needs `--replace`. Review dry-run;
  `--expected-state-id` rejects a stale plan and `undo` restores one application.
  To save a custom arrangement, run `layouts save ID --scene SCENE_ID --dry-run`,
  then save and inspect `layouts show saved:ID`. Review the open footage, image,
  text, and caption inputs, including inherited content in nested components.
  Only `--keep-text` retains text defaults; old media/ranges/caption tracks are
  not content defaults. This keeps the source scene intact and records one undo
  step. Apply a saved design with `layouts apply saved:ID --scene SCENE_ID
  --bindings FILE --dry-run`, then save and inspect both rendered and labeled
  views at a result time. Missing inputs remain drafts with placeholders; old
  nested media is never fallback content. Apply returns `input_targets`; for a
  saved design use `model edit` with `op: "scene.bind"`, `target.scene_id`,
  `input`, and typed `value` to change an assignment after reload.
- Each copied scene owns its arrangement and content contract while shared
  components stay linked. Local and shared edits use the usual commands. To
  update the catalog, customize a scene and `layouts save ID --scene SCENE_ID
  --replace --dry-run` before saving. `layouts delete saved:ID --dry-run` reviews
  catalog deletion; existing scenes stay intact. Both save and delete are
  undoable. Stale linked designs report diagnostics and `can_apply: false`.
  Check warnings about motion extending past the destination duration.

## Add captions or text

- Use `captions generate` for transcript-derived captions and
  `captions import` for SRT/VTT sources.
- Use caption rules for repeatable token corrections; use dump/edit/set or the
  caption edit commands for cue-level changes. Rules ignore leading/trailing
  punctuation and keep it, so one rule covers `Moviestar` and `Moviestar.`.
  Check `caption_rule_unmatched` warnings after `captions generate` or
  `captions rules add` for rules that matched nothing.
- Use `captions placement` for caption size and position: `--at`, `--size`,
  `--margin`, `--width`, or `--x/--y`, scoped with `--scene` or `--layout`.
  Run it with no flags to read the current placement and exact pixels, and
  add `--dry-run` before changing it. Defaults already scale with the canvas
  and clear vertical-platform controls. Re-running `captions generate` keeps
  placement unless you pass `--reset-placement`.
- Use `overlays add` for titles, lower thirds, labels, or emphasis text. Use
  dump/edit/set for bulk changes and validate the replacement first.
- Verify text at multiple timecodes with project-aware `screenshot` or a short
  `watch` render. Check legibility, timing, safe placement, and overlap.

## Mix audio

- Inspect routed source audio with `audio source`.
- Place voiceover or music with `audio add`; use explicit gain, fades, looping,
  and ducking only when the request calls for them.
- For complex mixes, use `audio dump`, edit the JSON, then run `audio set
  audio.json --dry-run` before applying.
- Save reusable mastering settings on the project with `audio mastering --target -14 --true-peak -1.5 --mode dynamic` (or keep default `linear` when preserving dynamics); revert with `undo --audio`, or clear with `audio mastering --clear`.
- For single-source mixes (including single-source scene compositions with
  overlapping or repeated tracks, fades, looping, ducking, and scene-attached
  tracks), use local `audio inspect --from 12 --to 14 --out section.wav` to
  audition and measure without rendering pictures; save stdout to retain the
  report. Pass `--solo LAYER_ID` (`source` or a track ID) to audition one
  layer's isolated post-effects signal (including ducking driven by other
  layers) while the report still covers all layers and `final_mix`. Saved
  `audio_mix.mastering` applies automatically during `audio inspect` (pass
  `--no-mastering` to compare raw vs. mastered, or `--loudness-mode linear|dynamic`
  to compare modes without mutating `spec.json`). Full audio is processed before
  cropping so compressor/ducking history, loop phase, limiter lookahead, and
  whole-program mastering match the complete mix, so observed cost covers more
  than the selected window. Multi-source routing and paced/held audio are
  rejected explicitly. Every local invocation executes anew against current
  spec/input fingerprints, and PCM measurements do not certify final AAC
  loudness or peak compliance.
- Use `watch --loudness-report` on a representative result-time window or
  `export --loudness-report` for the complete deliverable. Loudness metrics do
  not replace listening when subjective balance matters.

## Recover or revise

Use `history` and `status` to understand existing state. Use `undo` for the
last supported revision. Dump structured state before bulk replacement so the
previous version can be restored without reconstructing it from prose.
