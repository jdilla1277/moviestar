# Inspect and audition a section of the current mix

Use local `audio inspect` to create a WAV and measure the current authored mix
without rendering pictures. The first profile supports one source and at most
one independently placed track, including gain/mute and edge fades. It rejects
compositions, looping, ducking and pacing that this profile does not qualify;
it never removes effects to make a preview fit.

For example, after loading a 20-second video:

```sh
moviestar audio add narration.wav --as narration --kind voiceover \
  --at 10 --from 2 --to 8 --gain-db -6 --fade-in .25 --fade-out .25
moviestar audio inspect --from 12 --to 14 --out section.wav --dry-run
moviestar audio inspect --from 12 --to 14 --out section.wav > section.json
```

Here the audio file's source 2–8 seconds plays at finished-video 10–16 seconds.
Inspection of result 12–14 seconds therefore selects narration source 4–6
seconds, mixed with routed dialogue. `--from` and `--to` use the finished-video
clock after source trims/cuts; `--to` is exclusive. Read `source_ranges_ms` for
the original source intervals, including separate spans on either side of cuts.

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

The first implementation processes the **full authored audio before cropping**.
This retains limiter history/lookahead and fade/placement phase instead of
resetting processing at the requested start. `processing_context` discloses the
complete processed range; cost scales with that range and the measurement work,
even for a short excerpt. No video frames are rendered.

Dry-run resolves metadata and the requested window but does not process audio,
measure loudness, create files or save an edit. Input byte fingerprints and cost
remain unknown in the dry-run plan. A real report gives observed processing time;
that is not a Cloud processing charge or dollar estimate.

## Measurement stages

- `layers` lists routed source audio and the independent track, with gain/mute,
  fades, coverage and source intervals. Loudness is post-layer processing and
  before summation/limiting. Muted, missing-stream and out-of-window layers have
  explicit exclusions rather than invented measurements.
- `final_mix` measures the selected stereo 48 kHz float-PCM WAV. When the authored
  mix uses the existing limiter, its stage is `post_limiter_pcm_pre_mastering`.
  Default unchanged source audio does not acquire an extra limiter.
- LUFS, true peak and loudness range can be null for short, silent or otherwise
  unmeasurable sections. `unavailable_metrics` explains that state; null integrated
  loudness does not prove there is no audible signal.
- This is **before final mastering and AAC encoding**. Consequently
  `final_encoded_acceptance` stays null. Verify the actual delivered MP4 separately;
  this WAV cannot certify its encoded peaks or whole-program loudness target.

The report records the engine source hash, Python and FFmpeg/ffprobe binary/version
identity, requested and sample-resolved window, actual processing range, and
output size/hash/sample count. Keep these identities with comparisons.

## Cloud availability

This command runs locally and requires FFmpeg/ffprobe. The shared executor can
also process pinned staged worker inputs, but this does not activate hosted
audio-inspection jobs or new remote CLI commands. Current Cloud capabilities
remain the authority: [saved dialogue controls](cloud-saved-audio.md) and
[rendering](cloud-renders.md) have their existing admission limits. Cloud track
mutations, durable inspection jobs/downloads and full local/remote acceptance
remain separate runtime work. No account is required for local inspection.
