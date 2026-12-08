# Edit a reusable three-person interview

Build two scenes with three independently editable pictures: Alice leads first,
then Bob. Both scenes reuse one `ListenerPair` definition containing two
`SpeakerCard` instances. The large speaker uses the same card definition.
Changing a shared card updates both scenes; a local override belongs to just
one occurrence. This example uses the real CLI and saved spec, without flattened
listener footage or mock edit commands.

Use this branch's installed package, FFmpeg, Node 22+ and Chrome. From the
repository checkout, create a new example directory:

```sh
python -m pip install -e './app[spatial]'
python experiments/live_browser_preview/interview.py --out /tmp/spatial-interview
cd /tmp/spatial-interview
```

The helper loads three generated H.264/AAC clips, sets two three-second scenes,
applies `interview.json` and imports `captions.srt`. The colored clips carry source
frame numbers and beeps. Alice's beep is twice Bob's amplitude; Casey stays
inaudible. Caption text is a layout sample, not an automatic transcription.
Source offsets differ for all three pictures. `scenes-*.json` and `edit-*.json`
remain available to inspect and change.

To reference your own files in place instead, run the helper with
`--sources /absolute/alice.mp4 /absolute/bob.mp4 /absolute/casey.mp4` and optionally
`--offsets 1 2 3`. Files must cover the selected ranges: Alice through offset+5,
Bob through offset+3, Casey through offset+4. The helper indexes those files
without modifying them or running transcription. The native profile still
requires compatible MP4 media and matching frame rates.

Model `frame`, `layout` and `preview` commands use `H:MM:SS.mmm` for `--at`
(for example, `0:00:00.500`), matching saved spec timecodes. They do not accept
bare seconds. Top-level `preview --from/--to` and `watch --from/--to` also accept
seconds, as shown below.

## Make local and shared changes

Start fast native review of the first scene, then leave that terminal running:

```sh
moviestar preview --mode native --from 0 --to 3
```

In another terminal, enter `/tmp/spatial-interview` and run:

```sh
moviestar composition model edit edit-local.json --dry-run
moviestar composition model edit edit-local.json
moviestar composition model edit edit-shared.json
moviestar composition model edit edit-reset.json
```

The first edit makes only Bob's listener border cyan. The shared edit changes
all inherited card borders to purple, including the second scene, while Bob's
cyan override remains. Reset removes that override, so Bob inherits purple too.
The targets are real nested occurrence paths, such as
`intro/listeners/left/video`; the shared target is `speaker_card/video`.

Run `moviestar undo` three times to reverse reset, shared update and local edit.
After each undo, inspect the viewer: cyan returns, then the other cards return
to yellow, then all cards return to yellow. Undo restores the saved component
state; selecting a historical preview alone does not undo an edit.

## Reuse the arrangement in another format

```sh
moviestar scenes set scenes-640x360.json
moviestar composition model preview --at 0:00:00.500 --out landscape.png
moviestar undo
```

Portrait places the speaker above two listeners; landscape places the speaker
beside stacked listeners. Names, gaps and caption type scale with the canvas.
The component definitions and source bindings remain the same. The helper also
writes `scenes-1080x1920.json` and `scenes-1920x1080.json` for HD output.
Changing a canvas records one undo entry.

## Review the other scene and export

Stop the first preview with Ctrl-C, then review Bob's scene:

```sh
moviestar preview --mode native --from 3 --to 6
```

Bob is now large and audible, with Alice and Casey as listeners. Check the
second scene's inherited border, names, picture offsets and captions. Play,
Pause, Restart and seek apply to all three pictures.

For continuous review across the scene cut, stop the selected-scene preview:

```sh
moviestar preview --mode native --from 0 --to 6
```

All six picture players stay within the native resource bound. At three seconds,
Bob becomes large and audible without restarting the continuous mixed soundtrack.
Check the cut again after local/shared edits and undo, then seek across it and use
Restart. For a canonical rendered comparison, stop native preview and run:

```sh
moviestar preview --mode rendered --from 0 --to 6
```

Rendered preview encodes a review MP4 and can take substantially longer than
native edits. It uses the canonical composition renderer. To create the final
full-resolution deliverable:

```sh
moviestar export --out interview.mp4
```

Watch the full export: all three pictures must move, the selected speaker must
change at three seconds, and captions must change on the result clock. Compare
both portrait and landscape outputs. Generated bars/beeps verify clocks and
routing; real interview speech, face framing and lip sync still need a human
review with representative recordings.

## Capture review output for agents

`watch` writes one JSON response to stdout and render progress to stderr. Keep
them separate when collecting machine-readable results; do not use `2>&1`:

```sh
moviestar watch --from 0 --to 1 --out review.mp4 --dry-run > review-plan.json 2> review-plan.log
moviestar watch --from 0 --to 1 --out review.mp4 > review.json 2> review.log
```

The dry-run checks model, timing and audio without launching Chrome or decoding
media. Actual rendering additionally checks per-frame assets and glyph bounds.
`watch` has no `--quiet` switch; inspect the stderr log for progress or discard it
with `2>/dev/null` when desired. This walkthrough covers local spatial editing,
not Cloud admission or rendering parity.

## Change the cut after composing

Scene edits preserve the arrangement by **scene ID**. Start from the helper's
`scenes-640x360.json`, keep the IDs, and use `scenes set changed-scenes.json
--dry-run` before saving. The following are separate edits; undo each before
trying the next:

| Change | Edit the scene document | What follows the scene |
| --- | --- | --- |
| Shorten Alice's first scene from three seconds to two | Change its slot's `to` from `4` to `3` | The existing picture bindings play their first two seconds. Motion keeps its authored scene-relative keyframes; it is not compressed. |
| Put Bob's scene first | Reverse the two scene records, retaining `intro` and `reply` | Each scene keeps its component bindings and local customizations. Motion restarts at scene time zero in its new position. |
| Remove Alice's opening scene | Remove the record with ID `intro` | Bob's retained arrangement moves to the beginning. The removed scene's arrangement is pruned; undo restores it. |

Save a changed document and inspect the resulting scene before continuing:

```sh
moviestar scenes set changed-scenes.json --dry-run
moviestar scenes set changed-scenes.json
moviestar composition model preview --at 0:00:00.500 --out changed.png
moviestar undo
```

### Keep 30 fps scene cuts on the frame grid

Native preview requires every scene boundary to land on the output frame grid.
Rounding a cut to milliseconds can move it off-grid and trigger a
`native_scene_boundary_off_grid` warning from `scenes set` (including
`--dry-run`). For example, frame 1019 at 30 fps starts at
`1019 / 30 = 33.966666…` seconds: `0:00:33.967` is off-grid, whereas
`0:00:33.966666666667` stays frame-aligned because scene ranges retain up to
12 fractional digits.

Author precise boundaries from the start, or run `--dry-run` and use
`suggested` from the `native_scene_boundary_off_grid` warning (timing is never
snapped automatically). Because `suggested` is on the finished composition's
`result` clock rather than a source timestamp, copy `suggested.text` directly
into `slots[*].to` only for the first scene when `from` is `0:00:00`. Whenever
`from` is non-zero or a scene follows earlier scenes, set `slots[*].to` to
`slot_from + (suggested.seconds - scene_result_start)` so the scene end lands
on `suggested`.

In `/tmp/spatial-interview`, shortening `intro` by one 30 fps frame from
`scenes-640x360.json` with a rounded `"to": "0:00:03.967"` warns on both
scenes (`intro` suggests `"0:00:02.966666666667"` on the `result` clock for 89
frames, and `reply` shifts off-grid too). Adding `intro`'s `0:00:01.000`
source offset gives `"to": "0:00:03.966666666667"`, which aligns both scenes
and stays within `interview.json`'s spatial video bindings:

```json
{
  "canvas": "640x360",
  "scenes": [
    {
      "id": "intro",
      "name": "Alice leads",
      "layout": "single",
      "audio_from": "alice",
      "slots": [
        {
          "slot": "main",
          "source": "alice",
          "from": "0:00:01.000",
          "to": "0:00:03.966666666667"
        }
      ]
    },
    {
      "id": "reply",
      "name": "Bob leads",
      "layout": "single",
      "audio_from": "bob",
      "slots": [
        {
          "slot": "main",
          "source": "bob",
          "from": "0:00:02.000",
          "to": "0:00:05.000"
        }
      ]
    }
  ]
}
```

```sh
moviestar scenes set frame-aligned-scenes.json --dry-run
```

By default, imported SRT cues
keep their explicit finished-video timestamps. External microphone recordings,
voiceovers and music added with `audio add` do too. For example, shortening the
first scene by one second moves Bob's pictures from 3s to 2s, but an imported
caption or external voiceover placed at 3s still starts at 3s. A looping music
bed still runs to the new project end; that does not mean narration has followed
the pictures. Source audio routed by a scene's `audio_from` is a separate case. For opt-in
attachment that follows scenes, see the next section.

`scenes set` warns about stored captions remaining at their old positions.
When moving a spatial scene's start leaves a previously aligned video element
from the same footage on its old source range, `scenes set` (including
`--dry-run`) emits a `spatial_video_source_out_of_sync` warning naming the
scene, element, source times, and realignment command; independently timed
cutaways and end-only trims produce no mismatch warning.
Do not interpret the absence of an audio warning as confirmation of sync.
If shortening or removing a scene would leave an external track starting at
or after the new ending, the command rejects the whole edit, including in
`--dry-run`. It reports affected track IDs and field errors; the saved project
and undo history stay unchanged. Explicitly retime or remove those tracks with
`audio dump` → edit → `audio set`, then retry. Muted and looped tracks count too;
the command never silently deletes or moves them. The same check applies to
source trim/cut, concat, pacing replacement and spec replacement when they
shorten the result. Audio fades must also fit the proposed result.

Rebuild or re-import captions against the new cut and explicitly retime external
tracks through `audio dump` → edit → `audio set`. Review a rendered export with
speech before declaring the edited project ready. Every saved correction is a
separate undo entry; undo them before undoing the scene change.

`cut --source alice --from … --to …` edits Alice's source timeline. It does not
remove an interval from an already composed interview: saved scene ranges and
spatial picture bindings refer to source media, and independent result-time
tracks retain their timestamps. Use the scene document for scene shortening,
removal or reordering. Removing a passage from the middle of a finished scene
requires splitting its scene and explicitly adjusting picture bindings and
related tracks; there is no single composition-wide ripple-cut command.

The repeatable acceptance cases in `app/tests/test_spatial_composed_editing.py`
cover scene shortening, removal, reordering, source-cut scope and exact undo on
generated three-picture footage. They also render the actual export audio mix
and measure separate voice/music tones. These checks establish current clock
semantics. Opt-in attachment is qualified separately in
`app/tests/test_scene_attached_dialogue.py`.

The #330 invalid-edit cases require atomic rejection for fixed-time tracks.
Attached items use the scene-boundary behavior below.

## Attach dialogue and captions to a scene

Use the stable scene ID when an item should travel with that scene:

```sh
moviestar audio add reply-mic.wav --as reply-mic --kind voiceover \
  --scene reply --at 0.25 --from 0 --to 3
moviestar captions import reply.srt --track dialogue --scene reply
```

With `--scene`, `--at` and imported cue timestamps are **scene-local result
time**. Without it they keep their existing finished-video timestamps. A music
bed can stay fixed at `--at 0` while dialogue follows its scene.

Each caption import still replaces its whole track. Use separate tracks or the
bulk overlay document to retain cues from several scenes on one shared track.

For an existing mix, run `audio dump --out audio.json`, add `"scene": "reply"`
to the desired track and change `at` to its offset within that scene, then
`audio set audio.json --dry-run` and `audio set audio.json`. Do the equivalent
for frozen captions through `overlays dump` → edit → `overlays set`: add `scene`
and express `from`, `to` and word-token times relative to that scene. Split cues
crossing scene boundaries explicitly. Active derived captions still belong to
their recipe; materialize them before hand-editing.

Reordering or shortening earlier scenes moves attached items together.
Shortening the owning scene clips their visible/audible range at its new end;
original text, tokens, audio source range and local timing stay stored. Removing
a scene retains its items as inactive. They become active again if that stable
ID returns, and undo restores the prior project. Muted and looped attached audio
follow the same ownership rules; an attached loop stops at its scene's end.
Attached fades keep their authored lengths and are truncated with the scene,
not rescaled. Clipped captions retain their literal text; attachment does not
rewrite words.

Scene-bound labels and captions are compared against the canonical scene-local
result duration, including any speed changes or holds. A range of 0–1.9 seconds
fits a 1.9-second scene exactly, regardless of preceding scenes. Its end remains
exclusive: starting at 1.9 seconds is outside that scene. A range extending even
1 ms past the end still reports clipping; authored timing is never snapped.

Use `captions dump` to inspect current global `result_range` values alongside
attached cue `scene_id` and authored `local_range`. Inactive cues have a null
result range and an `inactive_reason`. Mixed tracks distinguish fixed and
attached cues; `status` uses the same following/timing-space metadata. The
editable `overlays dump` keeps attached cue and token timestamps local.

Scene edits report `audio_scene_attachments` with placement, clipping and
inactivity. Caption clipping/detachment uses the existing overlay reports.
Fixed audio receives `result_clock_changed_audio_review_required` when the
scene clock changes, including projects with no caption overlays. Unknown IDs
are rejected by `audio add --scene` and `captions import --scene`; bulk JSON can
retain detached IDs so a dump/set round trip does not delete inactive intent.

Attachment controls placement and scene boundaries. It does not time-stretch
speech for speed ramps or infer a new source offset when you change a picture
binding. Those edits still require explicit audio/caption authoring. Whole-scene
reorder and end-shortening are the qualified flow; splitting a passage in the
middle remains a separate operation. This local spatial-branch format is not a
Cloud authoring capability; Cloud admission/render parity must be enabled before
these records are imported or advertised there (tracked in
[#338](https://github.com/jdilla1277/moviestar/issues/338)).
