# Placed audio and section inspection surface

Runnable **design mock**, outside the installed package. It creates no files,
edits, jobs, measurements, playback or network requests. Every response says
`mock: true`; the numbers are illustrative. Commands are independent canned
snapshots, not a stateful simulated service. `effects` describes hypothetical
work in the proposed product, never work performed by the mock.

The first journey adds one six-second voiceover to an existing 20-second video:
audio-file **2–8s** plays at finished-video **10–16s**, at -6 dB with .25-second
edge fades. Inspect finished-video **12–14s**: narration must come from audio-file
**4–6s**, mixed with the existing dialogue. Picture/timing/routing stay fixed.

## Run the review

From the public repository root:

```sh
app/.venv/bin/python experiments/audio_inspection_surface/surface.py --help
app/.venv/bin/python experiments/audio_inspection_surface/surface.py show --snapshot baseline
app/.venv/bin/python experiments/audio_inspection_surface/surface.py validate
app/.venv/bin/python experiments/audio_inspection_surface/surface.py apply
app/.venv/bin/python experiments/audio_inspection_surface/surface.py show --snapshot added
app/.venv/bin/python experiments/audio_inspection_surface/surface.py inspect --from 12 --to 14 --dry-run
app/.venv/bin/python experiments/audio_inspection_surface/surface.py inspect --from 12 --to 14
app/.venv/bin/python experiments/audio_inspection_surface/surface.py inspect-show
app/.venv/bin/python experiments/audio_inspection_surface/surface.py --surface local inspect --from 12 --to 14
app/.venv/bin/python experiments/audio_inspection_surface/surface.py undo
```

`--snapshot`, `--current-snapshot`, `--scenario` and `inspect-show --state` select mock fixtures;
they are not proposed installed flags. In remote mode, `--scenario retry|stale|revoked|unsupported`
exposes canned recovery/failure cases. Revoked rejects writes, reads and job
reopening. Unsupported rejects track validation/save and audio execution while
retaining saved-intent reads. Stale exercises apply; retry exercises apply and
inspection submission. Other combinations keep their ordinary fixture behavior.
The fixture window is deliberately fixed:
other requests return `mock_fixture_only`, not a product validation result.
`apply` and `undo` select canned requests; no arbitrary input parsing or durable
idempotency implementation is claimed. `show` is a mix excerpt, not a substitute
for the complete existing Cloud edit response.

## Proposed installed surface

| Task | Local | Remote CLI and shared API |
| --- | --- | --- |
| Read mix | Existing `audio source`, `audio dump`, `status` | Existing `cloud edits show PROJECT`, current or exact revision |
| Validate/save track | Existing `audio set mix.json --dry-run`, `audio add FILE ...`, `audio set mix.json` | Existing `cloud edits validate/apply PROJECT --request add.json`, with proposed `audio_track_add` operation |
| Undo | Existing `undo --audio` | Existing edit apply flow with `operation:{type:undo}` and exact current base |
| Inspect/audition section | Proposed `audio inspect --from 12 --to 14 --out section.wav` | Proposed `cloud audio inspect PROJECT --revision REV --from 12 --to 14`; create one durable job |
| Reopen/download inspection | Local synchronous output and JSON report | Proposed `cloud audio inspect-show PROJECT JOB --out-dir ./inspection`; poll/read/download the same job |

Local reads the current project and pins a spec/input fingerprint for each
execution. It does not gain Cloud immutable-history semantics. Cloud requires an
explicit immutable revision, never silently resolving a latest pointer.
Local files and authorized Cloud asset/reference IDs identify equivalent inputs
through different transports. No new audio upload lifecycle is proposed.

The proposed remote creation body is
`{revision_id, from_ms, to_ms, profile:"audio-inspection-pcm-v1"}` at
`POST /projects/P/audio-inspections`, with read at
`GET /projects/P/audio-inspections/J`. Times are integer composition-result
milliseconds, with an exclusive end. Remote `--dry-run` uses
`POST /projects/P/audio-inspections/validate` for non-processing planning; the
shown CLI retains `--dry-run`. Reuse shared job/attempt, authorization,
storage, usage and retained-retry infrastructure; endpoint names do not authorize
a second queue or job ledger. Preserve existing MP4 render profile meaning.
The implementation review must choose the storage adapter against those shared
components before adding migrations.

`requests/add.json` and `requests/undo.json` are complete proposed remote edit
requests with synthetic identities. Installed command forms, once the operation
is implemented and advertised, are:

```sh
moviestar cloud edits validate PROJECT --request add.json
moviestar cloud edits apply PROJECT --request add.json
moviestar cloud edits apply PROJECT --recover
moviestar cloud edits apply PROJECT --request undo.json
```

Use real IDs/current bases in production, never the canned identities. Existing
edit `--recover` recovers the saved exact pending body/base/key. For the proposed
inspection CLI, retain the exact request/key locally before submission, following
the existing Cloud probe pattern: repeating an identical unresolved command
recovers its job; if a job ID is known, use inspect-show instead. A completed
inspection deliberately requested again is new work; reuse its existing job to
avoid that work. Recovery must never silently rebase or adopt the latest revision.

These recovery semantics apply to Cloud only. Existing local `audio add` has no
retained-key replay: repeating it with the same track ID fails as a duplicate.
After an uncertain local write, inspect the current spec before choosing another
write. Local `audio inspect` executes synchronously each time; no output reuse
or durable job lookup is promised. Read a previously saved report/file by its
fingerprint without treating it as evidence for a later edited spec.

The local mock uses `response.state` with current spec/input fingerprints for
show/apply/undo/inspect, and `effects.local_spec_writes` for a journaled spec write.
It omits Cloud revision/current-pointer, retained-replay and job fields. Local
`--snapshot baseline|added|undone` selects a canned **current-state** example,
never a historical read. Local `--current-snapshot`, `--idempotency-key`,
`inspect-show` and retry/stale/revoked scenarios fail explicitly with zero effects.
Audio report parity does not imply lifecycle parity; only Cloud offers the
immutable revision/job/recovery flow in this design.

For a local-only fixture walkthrough, use `--surface local` before each command:
`show --snapshot baseline`, `validate`, `apply`, `show --snapshot added`,
`inspect --from 12 --to 14`, then `undo` and `show --snapshot undone`. These
select independent current-state examples; they do not simulate stored history.
Skip inspect-show locally and read the synchronous report/output instead.

Track mutation fields are in the fixture `normalized_request`: stable track ID,
kind, authorized asset/reference IDs, result placement, audio source trim,
gain/mute and fades. The engine remains the authority for normalized spec and
resolution. Keep the existing `cloud-editing-v1` envelope, but require an explicit
compatible operation/capability and engine admission; merely accepting an extra
operation name is not a durable schema/worker qualification. Older revision
semantics and unsupported inputs must remain intact.

MCP should map these shared operations and exact job reads without a second
audio model. Actual new registration names and native hosted-tool acceptance
are reviewed with all surfaces at the final checkpoint; the opening mock does
not advertise unregistered MCP tools.

## Inspection meaning

- Produce a playable stereo 48 kHz float-PCM WAV and a structured report without
  rendering pictures. Decode/retime/route the source audio as required.
- Per-layer metrics are **post layer processing, before sum/limiter**. Mix
  metrics are **post limiter PCM, before mastering and AAC encoding**. They
  cannot establish delivered encoded loudness/peak compliance.
- Include the requested result window, source mappings/coverage, gains/mutes,
  spec/input hashes, profile and actual runtime/engine identity. Source audio
  availability, silence, excluded layers and unavailable short-window metrics
  must be explicit; never infer audible speech from a codec or null LUFS.
- Report actual processing bounds separately from the requested window. Effect
  history, limiter lookahead, loop phase and source-clock alignment must be
  qualified against the same full-mix slice. Correct full-audio processing then
  cropping is a possible initial fallback, with its cost disclosed; unqualified
  bounded processing must not pretend equivalence.
- Cloud reports queued/running before any media evidence. Poll/read/download
  never resubmit. Only succeeded exposes an authorized hash/size-verified audio
  artifact; failures cannot publish partial audio. The mock supplies no URL.
- Dry run reports no measurements and creates no revision, job or reservation.
  Actual cost stays unknown until observed; do not call it free. Preserve
  existing output/refund/usage semantics, with no duplicate work on replay.
- Saving and undoing affect instructions, not old audio/video artifacts. An
  inspection from revision 102 remains evidence for 102 after undo creates 103.

Checkpoint 1 supports the existing dialogue plus one independent fixed-time
track, gain/mute/fades, whole-command undo, audio inspection and actual preview/
final MP4 verification. Scene attachment, multiple independently added tracks,
looping, ducking authoring and post-effects solo belong to checkpoint 2.
Unsupported preexisting mixes fail clearly instead of dropping effects.
Final mastering and encoded acceptance belong to checkpoint 3.

Tests: `app/.venv/bin/python -m pytest experiments/audio_inspection_surface/test_surface.py -q`.
They check the contract mock; they do not qualify the engine, durable service,
deployed workers or perceptual quality.
