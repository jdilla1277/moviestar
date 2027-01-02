# Inspect and audition a section of the current mix

Use local `audio inspect` to create a WAV and measure the current authored mix
without rendering pictures. It supports single-source timelines (including
single-source scene compositions) with multiple overlapping or repeated audio
tracks, gain/mute, edge fades, looping, speech ducking, scene-attached tracks,
and isolated post-effects `--solo LAYER_ID` audition. It rejects multi-source
routing and paced/held audio that this profile does not qualify; it never
removes effects to make a preview fit.

For example, after loading a 20-second video:

```sh
moviestar audio add narration.wav --as narration --kind voiceover \
  --at 10 --from 2 --to 8 --gain-db -6 --fade-in .25 --fade-out .25
moviestar audio inspect --from 12 --to 14 --out section.wav --dry-run
moviestar audio inspect --from 12 --to 14 --out section.wav > section.json
moviestar audio inspect --from 12 --to 14 --solo narration --out solo.wav > solo.json
moviestar audio mastering --target -14 --true-peak -1.5 --mode dynamic
moviestar audio inspect --from 12 --to 14 --out mastered.wav > mastered.json
moviestar audio inspect --from 12 --to 14 --no-mastering --out raw.wav > raw.json
```

Here the audio file's source 2–8 seconds plays at finished-video 10–16 seconds.
Inspection of result 12–14 seconds therefore selects narration source 4–6
seconds, mixed with routed dialogue. `--from` and `--to` use the finished-video
clock after source trims/cuts; `--to` is exclusive. Read `source_ranges_ms` for
the original source intervals, including separate spans on either side of cuts
and wrapped spans across loop boundaries. Pass `--solo LAYER_ID` (`source` or
an existing track ID) to audition that layer's isolated post-effects signal
(including gain, fades, looping, and ducking driven by other layers) while the
JSON report still measures all layers and the combined mix.

Play the WAV to judge balance and quality. The JSON report measures the actual
audio; it does not establish intelligibility, subjective quality or approval.

## State, files and processing

Inspection leaves the spec/journal/originals unchanged. The WAV must be a new
`.wav` path in an existing directory. An existing output is never overwritten,
including one created by another writer while inspection runs. Inputs are hashed
before and after execution; runtime fingerprints are rechecked too. A changed
input/runtime or failed measurement prevents WAV
publication. Successful output includes its size/hash and verified sample count.
Save stdout as above to retain the report alongside the audio.

Local inspection is synchronous. Each invocation processes the current spec
again; there is no durable Cloud job, immutable revision or retained-key replay.
`state.spec_sha256` identifies canonical spec content, and
`state.input_manifest_sha256` identifies the measured input bytes/identities.
After an edit or undo, an older report remains evidence for its fingerprint,
not automatically for the current mix.

The implementation processes the **full authored audio before cropping**. This
retains compressor/ducking attack-release history, loop phase, global fade
phase, and limiter lookahead instead of resetting processing at the requested
start. `processing_context` discloses the complete processed range; cost scales
with that range and the measurement work, even for a short excerpt. No video
frames are rendered.

Dry-run resolves metadata and the requested window but does not process audio,
measure loudness, create files or save an edit. Input byte fingerprints and cost
remain unknown in the dry-run plan. A real report gives observed processing time;
that is not a Cloud processing charge or dollar estimate.

## Measurement stages

- `layers` lists routed source audio and every authored track, with gain/mute,
  fades, `loop`, `ducking`, optional `scene`, coverage, and `source_ranges_ms`
  (including wrapped spans for looping tracks). Loudness is post-layer
  processing (including ducking from other layers) and before summation and
  limiting. Muted, missing-stream, out-of-window, `outside_scene`, and
  `scene_removed` layers have explicit `excluded_reason` entries rather than
  invented measurements.
- `solo_layer` is `null` for a combined mix (`artifact.selection = "combined_mix"`).
  With `--solo LAYER_ID`, the published WAV contains that layer's isolated
  post-effects signal (`artifact.selection = "solo_layer"`,
  `solo_stage = "post_layer_processing_pre_sum"`). If the soloed layer is
  excluded in the window, the WAV is exact-sample silent stereo PCM and
  `solo_excluded_reason` records why.
- `final_mix` always measures the combined stereo 48 kHz float-PCM window before
  final mastering (even when `--solo` or mastering is active). When the authored
  mix uses the existing limiter, its stage is `post_limiter_pcm_pre_mastering`.
  Default unchanged source audio does not acquire an extra limiter.
- When saved `audio_mix.mastering` is present (or `--loudness-target` /
  `--loudness-true-peak` / `--loudness-mode` are passed on `audio inspect`
  without `--no-mastering`), the shared mastering engine runs on the complete
  authored PCM mix before cropping to `--from`/`--to`. Without `--solo`, the
  published WAV is the mastered excerpt (`artifact.selection = "mastered_mix"`),
  and `report.mastering` records whole-program pre-mastering, whole-program PCM
  post-mastering, and section PCM post-mastering metrics. Pass `--no-mastering`
  or `--loudness-mode linear|dynamic` to compare before/after or linear vs.
  dynamic mastering without mutating `spec.json`.
- LUFS, true peak and loudness range can be null for short, silent or otherwise
  unmeasurable sections. `unavailable_metrics` explains that state; null integrated
  loudness does not prove there is no audible signal.
- Audio inspection runs **before AAC encoding**. Consequently
  `final_encoded_acceptance` stays null on both `final_mix` and `mastering`.
  Verify the actual delivered MP4 separately via `moviestar export` and
  `moviestar probe FINAL.mp4 --loudness`; a PCM WAV cannot certify delivered AAC
  encoded peaks or final `acceptance_met`.

The report records the engine source hash, Python and FFmpeg/ffprobe binary/version
identity, requested and sample-resolved window, actual processing range, and
output size/hash/sample count. Keep these identities with comparisons.

## Cloud availability

Local `audio inspect` runs locally and requires FFmpeg/ffprobe with no account.
For saved Cloud revisions, `moviestar cloud audio inspect PROJECT --revision REV
--from X --to Y` submits a durable Cloud audio-only inspection job using the
same audio engine (including layered tracks, `--solo LAYER_ID`, saved
`audio_mix.mastering` authored via `cloud edits` `audio_mastering`, optional
`--loudness-target` / `--loudness-true-peak` / `--loudness-mode linear|dynamic`
mastering audition — where `--loudness-true-peak` / `--loudness-mode` require
`--loudness-target` unless the revision has saved `audio_mix.mastering` — and
`--no-mastering` bypass), and `moviestar cloud audio
inspect-show PROJECT JOB --out-dir DIR` downloads the verified WAV and report.
For final delivered AAC loudness and true-peak acceptance
(`stage: "final_encoded_aac"` and `acceptance_met`), render the saved revision
through [Cloud rendering](cloud-renders.md) (matching local
`moviestar probe FINAL.mp4 --loudness`).
Cloud audio-only inspection jobs are self-serve on eligible accounts under plan
allowances when an active compatible worker runtime is available; current Cloud
capabilities remain the authority:
[saved dialogue controls](cloud-saved-audio.md) and [rendering](cloud-renders.md).
