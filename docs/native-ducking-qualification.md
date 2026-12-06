# Native ducking qualification

Native review uses the existing authored mix and shared export layer graph for
speech-preset ducking. The visible window remains at most ten seconds. Its
bounded audio preparation includes five seconds of compressor history per
nested dependency stage and five milliseconds of limiter lookahead (clipped
at project end), then trims after the canonical limiter. Cuts share
one prepared PCM stream. Changes and undo build a fresh stream for saved intent.

The admitted profile requires 48 kHz routed source audio and 44.1 or 48 kHz
independent tracks. It retains two independent audible tracks across history,
window and lookahead, and rejects looping. Preparation is capped at 20.069
result seconds and 32 routed spans. Retimed source preparation requires one span of at most ten result
seconds. Independent resampling decodes at most 2.05 additional source seconds
per track, preserving resampler phase before selecting the canonical sample grid.
Uncovered cases retain the explicit `--mode rendered` fallback.

## Reproducible checks

```sh
bin/test tests/test_native_ducking.py tests/test_native_audio.py \
  tests/test_native_audio_fades.py tests/test_native_audio_tracks.py \
  tests/test_native_audio_lookahead.py -q
bin/test tests/test_native_cuts_browser.py -k offsets3 -q
bin/preflight
```

The PCM cases compare opening windows, seeks within attacks/releases, late
seeks, final fades, stereo signals, limiter-active window ends and nested
sidechains against slices of a full-duration export layer graph with the
canonical limiter. Both 44.1 and
48 kHz independent PCM and AAC inputs are exercised, including a positive
AAC container timestamp origin; routed reference audio is 48 kHz.
Maximum sample error remains below `1e-5`; no threshold is relaxed. Descriptor
tests cover immutable saved intent, changed gain, restoration and explicit
fallback. The browser case checks actual decoded frames, cut seeks, restart,
final output PCM, zero drops/stalls and the existing 50 ms timing gates. It also
checks a real source-gain CLI edit and undo against the existing 3,000 ms gate.

PiP picture acceptance checks prepared first pixels, held final pixels,
presentation-counter progress, complete per-picture presentation coverage and
pixel/source-clock agreement. It retains the 50 ms synchronization and
one-frame pixel limits; callback counts are not used as presentation counts.
Synchronization compares the two pictures at corresponding source positions;
a shared display-clock shift is checked separately by audio/cue acceptance.
Both callback streams must cover playback with no source-time observation gap
over 100 ms, including their first and last observations. This sampling bound
allows sparse and missing final callbacks without a fixed count minimum.
Unpaired edge observations are checked against the other picture's nearest
measured boundary; a difference over 50 ms reports insufficient evidence.
Pure controls reject frozen pixels, clock drift, missing presentations and
incorrect boundary pictures. Live controls pause or seek the actual inset to
create frozen, delayed and wrong-frame playback; correct playback with sparse
callbacks and suppressed final callbacks must still pass. These checks do not
replace the separate audio, cut-timing, raster or edit/undo assertions.

## Local measurement, December 4, 2026

The reference host used Apple M4, macOS 15.6, Python 3.12.12, FFmpeg 9.0.1,
PyAV 18.1.1, NumPy 2.5.5, Node 24.5.0 and Chrome 158.0.8127.108.

The first coordinated quiet three-scene browser run passed all gates. The
source-gain edit took 1,787.054 ms; undo took 1,696.316 ms and restored the original
state identity. The nine-second playback passed PCM, zero-drop and timing checks.
A prior loaded-host run failed the same edit gate at 4,122.685 ms while multiple
local suites were active. That failure is retained; the quiet run establishes
the measured idle-host result, not immunity to scheduling pressure.

A narrow historical comparison also passed the PCM gate for single and nested
late-seek synthetic cases using the immutable v0.8.6 layer graph at
`3f51b76607bd32e0fd3f5359b59b668b2820c0cf`. The limiter constants and final sum
were held identical. Two-second windows in an 18-second result took 124–153 ms
for audio-only preparation on this host. This compares the layer graph; it does
not establish historical end-to-end rendered watch/export timing or listening
acceptance.

These are local synthetic results. Owner-media listening, matched complete
v0.8.6/current rendered journeys, full-short export timing, broader platforms,
and owner-accepted release budgets remain open under #382/#389. Native review
is local; no deployed Cloud worker or hosted behavior is qualified by these
checks. Rendered-preview resolution, preview workers and spatial compositor
behavior are outside this change.
