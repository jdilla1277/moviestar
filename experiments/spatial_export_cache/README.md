# Measure local revision exports

## Recorded run · December 25, 2026

On a 15-minute, 50-scene recap, changing one caption took **32.27 seconds**
with reuse versus **592.29 seconds** for a clean render of the same edit.
The five-minute talk benefited less because each scene lasted 100 seconds.
In each case, only the scene containing the edit rendered again.

All times are wall seconds. The first two columns compare the original
movie with caching disabled and with an empty cache. The edit columns
compare the corrected movie. Reuse counts refer to the edit.

| Project | First off | First on | First change | Unchanged on | Edit off | Edit on | Speedup | Reused |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 30 s portrait | 132.84 | 126.96 | −4.4% | 1.77 | 125.97 | 26.60 | 4.73× | 4/5 |
| 90 s interview | 59.84 | 63.23 | +5.7% | 4.96 | 61.01 | 9.10 | 6.71× | 17/18 |
| 5 min speaker | 155.74 | 162.39 | +4.3% | 3.57 | 166.69 | 54.68 | 3.05× | 2/3 |
| 15 min recap | 592.86 | 578.01 | −2.5% | 20.71 | 592.29 | 32.27 | 18.36× | 49/50 |
| 30 s portrait, static control | 21.05 | 21.91 | +4.1% | 1.69 | 21.62 | 5.85 | 3.70× | 4/5 |

The five trials passed all stream and timing comparisons below. The recap
cache occupied 613.5 MB after the edit. Removing just the caption entrance
motion reduced the uncached portrait render from 132.84 to 21.05 seconds.
That comparison measures the cost of this animation in this layout.

We ran each condition once on an Apple M4 with macOS 15.6, Python 3.14.7,
FFmpeg 9.0.1, Node 22.17.1 and Chrome headless shell 159.0.8154.6.
The local inputs were two synchronized 1280 × 720 H.264 recordings at
24 fps with mono AAC audio and a shared SRT. All outputs used x264 at
24 fps. Engine `3df66c4` used `--experimental-scene-cache` to enable reuse.
The current harness exercises the default and explicitly disables reuse
for both references. Small positive and negative first-export differences
can reflect system load. These observations cover neither 4K input nor Linux.

## Animated caption follow-up · December 26, 2026

We repeated the 30-second portrait with the same footage and 350 ms caption
entrance at each cut. Both full exports used `--no-scene-cache` to isolate
paint reuse within a render. We counted browser paint requests on misses
in `PaintCache.restore` and timed each export once on the same Mac.

| Renderer | Moving frames painted | Held frames painted | Export |
| --- | ---: | ---: | ---: |
| Before (`439751f`) | 45 | 675 | 153.89 s |
| Reuse unchanged caption poses | 45 | 18 | 32.39 s |

The two MP4 files were byte-identical. All 720 video frames still reached
the encoder. The renderer skipped 657 browser paints while the captions
held still. This benefit depends on how often captions and other layers
change. Continuous motion still needs a new paint for every distinct pose.

In a separate five-export portrait trial, the first export with an empty scene
cache took 34.47 s. An unchanged repeat took 2.16 s. The one-word edit reused
four of five clips and took 10.66 s versus 45.82 s for a clean render of the
edit. All five outputs matched the corresponding December 25 packet, decoded
video, audio and timing hashes. These are single runs, so expect variation
with system load.

## Run with local media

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

### Repeat the five workloads

Set `CAMERA_A`, `CAMERA_B` and `TRANSCRIPT` to local paths and `SCRATCH` to a
directory outside the repository. The original windows require recordings
at least 19 minutes 50 seconds long. Adjust the start offsets for other
footage. Each interval needs a nonblank caption of at least 250 ms within one scene.
Leave `MOVIESTAR_SCENE_CACHE_BYTES` unset to use the default budget.

```bash
set -e
trial_dir=$(mktemp -d "${SCRATCH:?}/revisions.XXXXXXXX")
run_revision_trial() {
  python experiments/spatial_export_cache/measure_revisions.py \
    --primary "${CAMERA_A:?}" --guest "${CAMERA_B:?}" --captions "${TRANSCRIPT:?}" \
    --out "$trial_dir/$1" --layout "$2" --start "$3" --count "$4" --seconds "$5" "${@:6}"
}
run_revision_trial portrait portrait 690 5 6
run_revision_trial interview interview 425 18 5
run_revision_trial speaker speaker 890 3 100
run_revision_trial recap recap 10 50 18
run_revision_trial control portrait 690 5 6 --static-captions
```

## How to read a run

Each export starts a separate CLI process using the default encoder selection.
The dry run must resolve to a cache-eligible x264 plan. The experiment measures
wall time through completion of each CLI command. Setup, verification, editing
and cleanup are outside the timer.

1. Export with `--no-scene-cache` for the first reference.
2. Run ordinary `export` with an empty project cache. Verify that all clips render.
3. Repeat unchanged. Require all clips to be reused.
4. Replace one word in an SRT cue wholly inside a single scene near the middle.
   Require exactly that scene to render.
5. Export the same edit with `--no-scene-cache` and restore the initial spec.

The harness checks encoded packets and decoded video and floating-point audio
using FFmpeg frame hashes, including time bases and timestamps. Each movie
must have the expected number of video frames, audio, and strictly increasing
timestamps in each stream. The frame count follows the exporter's global
frame grid, so 90 seconds at 30000/1001 fps includes 2,698 frames.
Steps 1–3 must match. Steps 4 and 5 must match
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
