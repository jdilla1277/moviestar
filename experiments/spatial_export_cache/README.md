# Measure local revision exports

Use two synchronized recordings and an SRT transcript on their shared source clock.
This experiment creates a new Moviestar project with absolute source references.
It leaves the originals alone. Keep the output outside the repository. It includes
private paths, caption text and cached video.

Use a Python environment with the checkout installed (`pip install -e './app[spatial]'`),
FFmpeg with libx264, ffprobe, Node.js 22+ and Chrome or chrome-headless-shell.
Set `MOVIESTAR_CHROME_PATH` if necessary. Run from the repository root.

```sh
python experiments/spatial_export_cache/measure_revisions.py \
  --primary "$CAMERA_A" --guest "$CAMERA_B" --captions "$TRANSCRIPT" \
  --layout interview --start 0 --count 18 --seconds 5 \
  --out "$SCRATCH/interview-trial-1"
```

Use an unused output directory for each trial. Add `--prepare-only` to build and
dry-run without rendering. The start offset and scene length are in whole seconds.
Both cameras must cover the chosen interval and have audio. Use the same constant
frame rate for both. Captions are clipped to the selected interval and rebased to
the result clock, including cues that cross cuts.

| Layout | Example count × seconds | Canvas | Picture and sound |
| --- | --- | --- | --- |
| portrait | 5 × 6 | 1080 × 1920 | Primary camera and mic, caption entrance motion at each cut |
| interview | 18 × 5 | 1920 × 1080 | Split and alternating single views, both mics |
| speaker | 3 × 100 | 1920 × 1080 | Long shots of the primary camera, primary mic |
| recap | 50 × 18 | 1920 × 1080 | Single, split and inset views, chapter labels, both mics |

The two-camera layouts require `--guest`. The primary mic follows the continuous
source slots and the second mic spans all cuts. These are workload fixtures with
fixed cuts independent of speaker activity.

To isolate the cost of caption motion, repeat the portrait trial in a new
directory with `--static-captions`. This removes only the vertical animation
at the start of each scene. All captions still follow the SRT cue times.

## How to read a run

Each export starts a separate CLI process using the default encoder selection.
The dry run must resolve to a cache-eligible x264 plan. The experiment measures
wall time through completion of each CLI command. Setup, verification, editing
and cleanup are outside the timer.

1. Export without the cache flag for the first reference.
2. Enable caching with an empty project cache. Verify that all clips render.
3. Repeat unchanged. Require all clips to be reused.
4. Replace one word in an SRT cue wholly inside a single scene near the middle.
   Require exactly that scene to render.
5. Export the same edit without caching and restore the initial spec.

The harness checks encoded packets and decoded video and floating-point audio
using FFmpeg frame hashes, including time bases and timestamps. Each movie
must have the expected number of video frames, audio, and strictly increasing
timestamps in each stream. Steps 1–3 must match. Steps 4 and 5 must match
each other, with changed video and unchanged audio compared to step 1.

Only treat `results.json` as a complete trial if `verified` is true.
The file records seconds, output sizes, cache receipts and stream hashes per
export. Cold overhead compares step 2 with step 1. Revision speedup divides
step 5 by step 4. The cache size includes the new revision.
Temporary movies are removed after hashing. A failed run may leave an output
for diagnosis. The project and clip store remain in the trial directory.

A cold cache here means no Moviestar clip entries. It does not flush the OS
file cache. Repeat on an idle machine in fresh directories before drawing
conclusions about small differences. The number of scenes matters. One edit
to a long shot still requires rendering the entire shot. This benchmark
does not qualify preset, Cloud, preview or hardware-encoder exports.
