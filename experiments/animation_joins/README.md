# Animation across structural scene edits (#392)

This is a local release qualification runner, not a change to animation clocks.
Release acceptance remains **unverified until human viewing and listening are
recorded**. Automated browser playback does not count as human review, and this
runner does not establish installed Cloud worker or deployment parity.

From the repository root, with `ffmpeg`, `ffprobe`, Node, Chrome, macOS `say`
(Samantha), and `app/.venv` containing the editable package's `spatial` extra:

```sh
app/.venv/bin/python experiments/animation_joins/qualify.py --out ../.context/animation-joins
```

For an interrupted orientation, use a new output directory and select it with
`--canvas 360x640` or `--canvas 640x360`. This runs the same seven states and
unchanged assertions for that orientation. Retain the interrupted attempt and
identify both evidence directories when combining results for one runtime SHA.

After both orientations complete, audit the retained CLI frame outputs against
an independent seven-state table, including exact caption cue/word boundaries
and the report's expected-state metadata:

```sh
app/.venv/bin/python experiments/animation_joins/audit.py \
  --landscape ../.context/animation-joins \
  --portrait ../.context/animation-joins \
  --out ../.context/animation-joins-audit.json
```

Use a fresh output directory for every attempt. The runner requires a clean
source repository: staged edits, unstaged edits and untracked files are rejected
before creating output. Git-ignored environments and scratch are allowed. The
candidate SHA is read from the runner's repository, regardless of the launch
directory. Keep that source tree unchanged for the duration of qualification.
The runner retains the candidate SHA, its own source, every subprocess
command/cwd/exit status and stdout/stderr, plus the first exception. Commands are
recorded before launch; timeouts preserve partial stdout/stderr and record a
timeout outcome before propagating the exception. Media, editable projects, boundary PNGs,
native browser snapshots and MP4s stay outside version control. The fixture uses
OS-generated speech and an explicitly synthetic source transcript; caption cues
are derived through `captions generate`, not imported result-time subtitles.
No speech model is downloaded and no bundled third-party media is added.

## Independent expected states

Each original scene lasts three seconds. Source passages are Opening (0–3),
Middle (3–6) and Closing (6–9). Each has a scene-owned label, source picture,
derived caption, and a green marker moving linearly from x=20 to x=80 over three
seconds. Speech begins about 0.3 seconds into each passage. Authored caption
intervals are 0.3–1.6 seconds, deliberately broad enough to contain each word;
these are not measured word-level ASR alignments. A nine-second 180 Hz music bed
at −12 dB ducks under the scene's source dialogue.

| Stage | Result scenes and durations | Joins | Total |
| --- | --- | --- | --- |
| Original | Opening 3, Middle 3, Closing 3 | 3, 6 | 9 s |
| Shorten | Opening 2, Middle 3, Closing 3 | 2, 5 | 8 s |
| Remove | Opening 2, Closing 3 | 2 | 5 s |
| Reorder | Closing 3, Opening 2 | 3 | 5 s |
| Undo reorder | Opening 2, Closing 3 | 2 | 5 s |
| Undo remove | Opening 2, Middle 3, Closing 3 | 2, 5 | 8 s |
| Undo shorten | Opening 3, Middle 3, Closing 3 | 3, 6 | 9 s |

The marker center follows `x=30+20*scene_time`, so the last retained frame of a
shortened scene is centered at x≈69.33, rather than being squeezed to x≈89.33.
The first frame of each following scene returns to x=30. The last original
scene frame is centered at x≈89.33. Explicit source starts stay 0, 3 and 6 even
after removal/reordering. Captions follow those source passages and disappear
outside the authored cue interval. Labels follow scene identity.

Both 640×360 and 360×640 exercise all seven states. Each state is reopened by
fresh CLI processes, its entire export is decoded with frame count/PTS checks,
and boundary/early/middle/end pixels are sampled. Scene/source/caption/label
semantics are compared with the table rather than another resolver's output.
Decoded dialogue is correlated with the original source at its expected result
placement, including after each undo (correlation must exceed 0.95). The known
180 Hz bed is separated from dialogue with a least-squares source/sinusoid fit:
its recovered amplitude during speech must be below 80% of the silent interval,
and the silent interval must retain audible-level bed energy. A 12-frame rendered
`watch` window across the first join must agree with the corresponding full
export frames (RGB RMS difference below 5). This synthetic signal check does
not replace listening to speech quality or the ducking envelope.
Each undo must restore saved authored motion, source selection, audio, caption
recipe intent and history exactly. Live caption cue overlays and recipe
fingerprints are caches (see `spec.upsert_caption_recipe`), so raw cache-byte
equality is not an undo requirement. Their resolved timing is independently
checked against the explicit source/result expectations after every undo.
Frozen/imported overlays remain part of the exact authored-state comparison.

## Native and complete-mix review

The complete ducked mix must be rejected by native preview with a ducking
diagnostic. For a separately identified eligible native run, `audio dump/set`
temporarily removes the music bed; the runner checks all selected native motion
samples and plays the complete window in headless Chrome, then undoes that audio
edit and verifies exact spec restoration. Full exports retain the ducked bed.
Native success here means **dialogue-only**, never full-mix native acceptance.

## Human review still required

Open each state's MP4 in both orientation directories and view/listen across
the joins in the table. Check the marker's reset and retained ending, spoken
word/source/color, caption onset/clear, scene label and music duck/recovery.
Compare `original.mp4` with `undo-3.mp4`, then reopen the editable project and
repeat the native dialogue-only and rendered full-mix review. Record reviewer,
date, candidate SHA, exact files and outcomes separately from `results.json`'s
automated checks. Keep failed attempts; file any demonstrated product defect
separately and link the fix and final rerun evidence from #392. Do not close the
release acceptance gap based solely on the automated report.
