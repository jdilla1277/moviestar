# Local animation qualification: automated matrix passed

Issue: <https://github.com/jdilla1277/moviestar/issues/392>

Candidate runtime: `cdeb50931db14f30d27281820596968547caec8e`.
Runner SHA-256:
`b8f13a61a19443af6af507e47e4dc03027d28838fbde31154af1e93f3271a696`.
No production runtime changes or demonstrated animation defect are included.

**Release acceptance remains unverified pending human viewing/listening.**
Cloud worker, deployment and live Cloud acceptance were not exercised.

## Complete automated evidence

A fresh, uninterrupted run completed all seven states in both orientations:
original, shorten, remove, reorder, and all three individual undos. Each state
was reopened through fresh CLI processes. Authored state and revision history
returned exactly after each undo; derived captions were resolved and checked
against explicit source/result clocks.

| Orientation | States | Full export frames decoded | Rendered join frames compared |
| --- | ---: | ---: | ---: |
| 640×360 | 7 | 1,470 | 84 |
| 360×640 | 7 | 1,470 | 84 |
| Total | 14 | 2,940 | 168 |

All output frames passed count/PTS checks. Representative source colors,
marker positions, scene labels and caption states matched independent expected
states, including both sides of changed joins and retained final motion frames.
The strict audit additionally checked exact caption cue and word-window edges
in retained CLI outputs and verified that report metadata matches its separate
seven-state table. The least source-dialogue waveform correlation was
0.984954 (required >0.95). The largest speaking/silent music amplitude ratio was
0.363182 (required <0.8), with the bed retained in silence.

Every state exercised dialogue-only native browser playback and native motion
samples. The complete ducked mix was rejected by native with the expected
unsupported-ducking diagnostic; complete-mix evidence comes from rendered
`watch` and full `export`, not an approximate native substitute.

```sh
app/.venv/bin/python experiments/animation_joins/qualify.py --out ../.context/animation-joins-qualified-20261204
app/.venv/bin/python experiments/animation_joins/audit.py --landscape ../.context/animation-joins-qualified-20261204 --portrait ../.context/animation-joins-qualified-20261204 --out ../.context/issue-392-strict-audit-passed.json
```

The workspace's `.context/animation-joins-qualified-20261204` retains the runner
source, candidate SHA, each command/cwd/exit status and CLI text stdout/stderr, full MP4s,
boundary PNGs, native launch arguments/browser snapshots and before/undo specs.
`.context/issue-392-qualification-summary.json` aggregates the clean run;
`.context/issue-392-strict-audit-passed.json` records the strict audit.
Generated media is not committed.

## Human review remains separate

Human viewing: **unverified**. Human listening: **unverified**. Assistant
inspection of selected landscape and portrait boundary PNGs is not human
playback acceptance. The full exports total about 98 seconds across 14 files.

In each orientation directory, review `original.mp4`, `shorten.mp4`,
`remove.mp4`, `reorder.mp4`, and `undo-1.mp4` through `undo-3.mp4`. Files ending
`-join.mp4` are additional short rendered windows. Follow the expected-state
table and review instructions in [README.md](README.md), record reviewer/date,
exact candidate/files and viewing/listening outcomes, and link the final
release qualification evidence from #392. Do not close the issue from the
local automated pass alone.

## Retained failures and reporting fixes

All earlier attempts remain under `.context/animation-joins-*`.

- Early fixture/harness setup failures were retained rather than overwritten.
- A raw-spec undo assertion compared live caption cache bytes. The recipe is
  authoritative (`spec.upsert_caption_recipe`); cue overlays/fingerprints are
  derived cache. Authored intent/history is compared exactly, while refreshed
  cue timing and decoded output use independent expectations. Frozen/imported
  overlays remain in the exact authored-state comparison.
- `animation-joins-final` failed saving `spec.tmp` with `Errno 28`; the fresh
  `animation-joins-recovered` retry failed rendering with `ENOSPC`. Temporary
  files belonging to this session were cleared; later retries followed freed
  storage. Those infrastructure failures were not classified as animation bugs.
- `animation-joins-retry-20261204` passed all landscape states, then its parent
  subprocess deadline elapsed during the coordinated #382 quiet hold. That
  interruption was retained. A fresh focused portrait retry passed all seven
  states without changing assertions or timing gates.
- An independent audit then exposed mutable expected-state lists in report
  metadata. The runner now snapshots each list. The strict audit rejects the
  old report (`.context/issue-392-strict-audit-first.log`) and passes the clean
  full run; original evidence remains intact.

## Broader regression status

The earlier focused spatial/native suite passed **95 tests**. Installing the
repository's development `transcribe` extra resolved all **five** separately
reproduced vocabulary-test failures; the unchanged tests passed on rerun.

The historical uninterrupted broad rerun did **not finish green**. It recorded caption/interview
browser edit-latency failures against the unchanged 3,000 ms gate while the
qualification exports were running concurrently. Archived first caption,
reply-scene and portrait interview reports are retained under
`.context/issue-392-*-first*.json`; the broad log retains all four failure
markers. The original landscape/history-50 raw pytest tree disappeared before
it could be archived, so its first marker is not a substitute for a full raw
report. The broad log is
`.context/issue-392-tests-retry.log`. It subsequently hit disk exhaustion again
at roughly 72% and terminated with exit 120 (`OSError(28)` / lost stderr).
After disk release, the four previously
failing caption/interview cases passed in a coordinated quiet window: **4 passed
in 148.62 seconds**, with every assertion and 3,000 ms/PCM/zero-drop/timing gate
unchanged. Evidence is retained in the private
`.context/issue-392-quiet-four-20261204` directory and sibling `.log`. This
resolves those cases under quiet conditions; it does not turn the disk-aborted
broad run into a green full-suite result. A separate pure/JSON run passed
**255 tests**, and the strict 14-state audit passed again after cleanup.

The resource-controlled remaining-case run completed **1,894 passed / 26 default
skipped** in 1,372.61 seconds, without failures. Its passing scratch was cleaned
automatically and its private basetemp stayed only a few MiB. The exact selected
collection was verified against the original 6,653 test IDs.

A final coverage audit withdrew positional credits after the first disk error:
pytest can emit both call and teardown markers for one test. A progress marker
after that point cannot safely identify a test. The initial claim that every
case was accounted for was therefore retracted and the coordinators notified.
An additional **108 pure/JSON cases passed** in 2.91 seconds with per-case JUnit
evidence. After Budapest/#404 released its full-suite slot, all remaining
**36 media/HTTP cases passed in 8.35 seconds**, also with per-case JUnit. No
media-heavy #392 job overlapped another owner's reserved slot; the host was otherwise shared, so that
last functional run is not described as quiet-host evidence.

The final conservative ledger verifies **6,559 passes / 94 default skips**,
covering all **6,653 unique original default test IDs**, with **zero pending
cases**. Only the unambiguous prefix ending one case before the first disk error
is credited from the aborted run; all uncertain credits were rechecked.
`.context/issue-392-coverage-verified.json` records each test's evidence source
and hashes. The last 36 IDs are in `.context/issue-392-gap-held-cases.txt`, with
results in `.context/issue-392-gap-held.xml` and sibling `.log`. This is resumed
coverage, **not a fresh uninterrupted full-preflight or CI pass**. Slow tests
retain the repository's normal default skip policy; no regression was skipped,
xfail-marked or given a weaker assertion to obtain these results.

All local heavy work is finished. The requested diagnostic slot was handed
back to #404, which subsequently reported DONE. Manual cleanup targeted owned
successful media only; no other session's process was stopped.
Cleanup removed only 19.71 MiB of
successful intermediate PCM/source-generation media from the clean passing run;
final source media, exports, PNGs and report/command metadata remain. The manifest
is `.context/issue-392-successful-media-cleanup.json`. No failed artifact was
deleted by that cleanup. The shared `pytest-71` directory was already absent
when checked, before cleanup; retained `.context` failure evidence was untouched.
The quiet passes support contention as the cause of the earlier latency
failures, without weakening their gates or replacing their retained evidence.
Human viewing/listening and final release-head/preflight/CI signoff remain
separate from this local candidate's automated qualification.
