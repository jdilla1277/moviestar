# Per-camera speech and editable word captions (local CLI)

`retranscribe --source ID` selects exactly that source. Omitting `--source`
selects the first source, including in multi-source projects, for compatibility.
An unknown ID fails before transcription, fetching captions, or writing state.
Only that source's transcript and project transcript reference change; other
transcripts, footage, composition, bindings and undo history remain intact.

Use `--dry-run` to inspect the resolved ID/path, source-time ranges in seconds,
method, caption input and model cache requirement. This does not run recognition,
VAD, download models, fetch URL captions, or write files. A cold model is reported
as `requires_download` conditional on speech actually needing recognition. A warm
model or caption-only import reports null. URL availability is checked on apply;
local caption files are parsed on both dry-run and apply. `--no-download` forbids
model downloads on apply.

## Word caption interchange v1

`captions import words.json [--scene ID] --highlight spoken-word --dry-run`
validates the same complete replacement as apply. Omit `--dry-run` to save one
undoable revision. Import replaces only the selected `--track` (default
`captions`); other tracks survive. Imported text stays editable and frozen: it
is not regenerated from transcription. Scene attachment follows placement and
clips at the scene end; absolute result-clock cues retain their timestamps.
Changing scene pacing later does not realign imported words to speech.

```json
{
  "version": 1,
  "clock": "scene",
  "timing_provenance": "user-supplied",
  "cues": [{
    "text": "Hello there",
    "start": 0.125,
    "end": 1.75,
    "words": [
      {"text": "Hello", "start": 0.125, "end": 0.625},
      {"text": "there", "start": 0.75, "end": 1.75}
    ]
  }]
}
```

Times are finite, non-negative numeric **seconds at millisecond precision**.
Use `clock: scene` with `--scene`, or `clock: result` without it. Cue end must
exceed start. Each word must have one non-empty whitespace-delimited text value,
positive duration, and ordered, non-overlapping times within its cue. Gaps are
allowed. Cue text must match all words in order, except whitespace: punctuation
and case must agree. Literal cue whitespace and supplied word boundaries survive
import and `overlays dump`. Sub-millisecond inputs are rejected, never rounded.
Malformed or zero-duration words report cue/word indices and leave all state
unchanged. Correct their timings explicitly, preserving every word; no automatic
word removal, homophone guessing, or invented alignment occurs.

`timing_provenance` declares `recognized`, `aligned`, `user-supplied`, or
`sentence-estimated`. It describes the input, not an independent accuracy check.
The import response and frozen track recipe retain the import provenance;
later manual cue edits are authored corrections, not newly recognized speech.
Local transcription summaries distinguish Whisper `recognized` timings from imported caption timing:
`sentence-estimated`, `inline-supplied`, or `mixed-inline-and-estimated`.
Caption transcripts overlaid with recognized ranges report
`mixed-recognized-and-imported` conservatively; range metadata identifies the
recognition windows.
`captions generate` reports `timing_provenance_by_source` too. SRT/VTT overlay
imports remain phrase captions with `tokens: null` and `phrase-only` provenance;
they reject spoken-word highlighting. Sentence estimates are never observed word
alignment even when rendered with word highlighting.

### Import native transcription without conversion

`captions import moviestar/transcripts/camera_b.json --scene reply` also accepts
Moviestar's native transcript JSON. It uses every supplied word, grouping up to
eight words per cue, retaining each word's text/time and timing provenance.
Source-clock seconds become scene-local seconds by subtracting the matching
slot's source start. This requires exactly one matching slot, no source trim/cut
operations, and an identity source-to-scene mapping. The canonical pacing
resolver reads saved `spec.motion.scenes` records, respecting scene/slot IDs
and name fallbacks. Speed, duration or hold pacing that changes the mapping
is rejected, including pacing inherited from another slot. Explicit identity
pacing and pacing on other scenes remain usable. Ambiguous/retimed mappings
fail with diagnostics; use explicit scene-clock JSON instead. Words
before the scene start fail rather than disappearing. Use a fresh range-only
transcript covering the chosen scene, or supply explicit scene-clock v1 JSON.
Words past the scene end remain stored but the usual scene clipping applies;
review coverage and choose the appropriate source range.

## Fresh two-camera walkthrough

Install this checkout with the existing `spatial,transcribe` extras; FFmpeg,
Chrome and Node are needed for visual export. In an empty working directory,
use two recordings covering at least 2.5 seconds. No second indexing project or
transcript conversion is needed:

```sh
moviestar load /absolute/camera-a.mp4 /absolute/camera-b.mp4 \
  --as camera_a --as camera_b --no-transcribe
moviestar retranscribe --source camera_b --model tiny --range 0 2.5 --dry-run
moviestar retranscribe --source camera_b --model tiny --range 0 2.5
```

Save this editable input as `scenes.json`:

```json
{"canvas":"640x360","scenes":[
  {"id":"intro","name":"Intro","layout":"single","audio_from":"camera_a",
   "slots":[{"slot":"main","source":"camera_a","from":"0","to":"1"}]},
  {"id":"reply","name":"Reply","layout":"single","audio_from":"camera_b",
   "slots":[{"slot":"main","source":"camera_b","from":"0","to":"2.5"}]}
]}
```

```sh
moviestar scenes set scenes.json
moviestar captions import moviestar/transcripts/camera_b.json \
  --scene reply --highlight spoken-word --dry-run
moviestar captions import moviestar/transcripts/camera_b.json \
  --scene reply --highlight spoken-word
moviestar overlays dump --out captions-edit.json
```

If recognition supplied a zero-length word, import reports it; correct that
word's times explicitly in an authored v1 JSON document before importing. Do
not delete the word. This is an input diagnostic, not a reason to silently
normalize recognition output.

### Correct only one cue, including splits and merges

In `captions-edit.json`, find the stable overlay ID from the import response.
Change only its `text` and `tokens` together. Other occurrences of the same word
are untouched. For example, split `cannot` (0.125–0.625) into `can not` using
explicit token times:

```json
[
  {"text":"can","from":"0:00:00.125","to":"0:00:00.375"},
  {"text":"not","from":"0:00:00.375","to":"0:00:00.625"}
]
```

To merge them back, replace those two tokens with one `cannot` token spanning
0.125–0.625 and update the cue text. These times are an author decision, not a
claim of recognized sub-word alignment. Keep all other tokens and overlays.

```sh
moviestar overlays set captions-edit.json --dry-run
moviestar overlays set captions-edit.json
moviestar screenshot --at 1.5
moviestar export --out sample.mp4
```

The saved footage references, scene bindings, caption track, cue text and tokens
remain editable. Listen to the chosen sample and inspect decoded frames before,
at, and after each highlight boundary. Record the specific sample and time range
reviewed; a short sample does not establish whole-edit transcription accuracy.
Cloud and automatic speaker attribution are outside this local workflow.
