# Assemble and revise logical clips locally

`concat --file` uses the existing local engine to select footage, identify each
appearance, reorder/duplicate it, save, reopen and undo. A selection crossing
cuts is one logical clip with several retained source spans. Repeating the same
source makes another appearance; referring to a clip ID keeps its saved footage
rather than selecting again from that source's latest edits.

These examples run locally. For [Cloud joins](cloud-edits.md#assemble-clips-from-multiple-sources),
check whether the service advertises `join` before applying an edit.

## One review journey

Load three videos with source IDs `a`, `b`, `c` using the existing `load` command.
The example assumes A has at least 53 seconds, B four seconds and C three seconds;
these are demo inputs, not product duration limits.

```sh
moviestar load A.mp4 B.mp4 C.mp4 --as a --as b --as c --no-transcribe --no-frames
moviestar trim --source a --from 15 --to 53
moviestar cut --source a --from 5 --to 10
```

Save this as `join.json` (the local operation only, no Cloud base/key wrapper):

```json
{
  "type": "join",
  "clips": [
    {"clip_id":"opening","selection":{"source_id":"a","time_space":"source_result","from_ms":0,"to_ms":10000}},
    {"clip_id":"broll","selection":{"source_id":"b","time_space":"source_result","from_ms":0,"to_ms":4000}},
    {"clip_id":"detail","selection":{"source_id":"c","time_space":"source_result","from_ms":0,"to_ms":3000}},
    {"clip_id":"closing","selection":{"source_id":"a","time_space":"source_result","from_ms":30000,"to_ms":33000}}
  ]
}
```

```sh
moviestar concat --file join.json --dry-run
moviestar concat --file join.json
moviestar status
moviestar export --preview --out baseline.mp4
```

Expect four logical clips and 20 seconds. `opening` contains original-source
15–20s and 25–30s; the removed interval stays absent. The two A appearances have
different IDs. Dry-run changes no files or undo entries. Status reopens the saved
IDs, source-edit fingerprints, source spans and composition-result ranges.
Automatically generated IDs in a dry run are provisional/unreserved and may
change on save; use the save response or status for durable targets. Dry-run
next steps recommend saving first; status/export still describe the existing
saved edit, not the candidate.
A save returns its document fingerprint and an independent spec read-back check.
`rendered_media:not_checked` is honest: a save does not inspect picture or sound.

Save `reorder.json`:

```json
{"type":"join","clips":[{"clip_id":"broll"},{"clip_id":"opening"},{"clip_id":"detail"},{"clip_id":"closing"}]}
```

```sh
moviestar concat --file reorder.json --dry-run
moviestar concat --file reorder.json
moviestar status
moviestar export --preview --out reordered.mp4
moviestar screenshot --file reordered.mp4 --at 4 --out join.jpg
moviestar undo
moviestar status
```

Expect B → A → C → A; `opening` moves to result 4–14s with both original spans
and the same ID. Check the picture/audio at joins 4s, 14s and 17s, plus the cut seam 9s.
Undo restores the previous complete command state, including any coupled fields.
After a verified save, suggested checks name affected joins/internal cut seams
and bind them to the saved document fingerprint. Reuse a matching output via
`moviestar review show --report REVIEW_JSON` before requesting another export.
These are metadata suggestions, not an automatic render or smart-watch system.
Open `baseline.mp4` and `reordered.mp4` to judge picture/sound; structural checks
alone do not establish quality or lip sync. Export creates separate files and
never replaces a prior output unless you explicitly choose its path.

## Duplicate, revise and adopt

- A reference is exactly `{"clip_id":"opening"}`.
- Duplicate with `{"duplicate_of":"opening"}`; it gets a fresh clip ID and fresh
  scene/slot identities. Optionally supply a fresh `clip_id` to name the copy.
- Revise by supplying an existing `clip_id` plus an explicit `selection`.
  Omitted fields are not silently reset; existing framing is retained.
- New selections may omit `clip_id` for an automatically generated ID.
- Older projects remain readable without assigning/writing clip IDs. Run
  `moviestar concat --adopt-clip-ids --dry-run`, then without `--dry-run`, to
  identify their existing segments. Each old segment gets a separate ID; no
  historical grouping is guessed. Adoption is one undoable command.

Scene/slot ownership is not recycled when clips disappear. New appearances get
fresh identities, including when the same command removes a different clip.
Scene-attached audio/captions stay bound to their owner; removing that owner
makes them inactive/detached, and undo restores it. One-to-one reselection keeps
its appearance owner. For multi-span reselection, owners follow unambiguous
source-span overlap; new or ambiguous spans get fresh identities instead of
inheriting attachments by position.

Before either dry-run success or save, the same complete audio timeline guard
as legacy concat checks the candidate. An edit that leaves source fades or fixed
tracks outside the new result fails without changing the spec or undo history.
Adjust the mix explicitly using `audio dump` / `audio set` before retrying; saved
read-back verifies persistence and does not replace this intent validation.

Reads and unchanged requests do not write. Save success and read-back verification
are separate: if the latter is pending/failed, inspect the same saved document,
not another save or an automatic rollback. The response supplies a document
fingerprint; confirm it still matches before exporting/inspecting that state.
`--file` cannot be mixed with legacy authoring flags. Existing flags remain
supported and preserve their prior semantics.

## Current boundary

Use `concat --file` for single-picture clips. Edit layouts and motion through
scene commands. For those projects, use scene and motion timing in `status`
instead of simple clip ranges.

Joins preserve the mix controls and support per-clip audio or
[continuous dialogue](continuous-dialogue.md) from an exact saved source edit.
Use `keep` when changing the anchor picture, `preserve` when removing it,
`reanchor` to select a new anchor and source edit, or `per_clip` to return to
each clip's own audio. Clear a pinned route with a `per_clip` join before using
`concat --segment`. A legacy continuous route requires an explicit `reanchor`
or `per_clip` decision if the join would change its timing or coverage.

`source_edit_state_id` is a local fingerprint of the selected source edit (or
stored legacy snapshot), not a media checksum, Cloud authority or asset grant.
Real asset/dependency authorization and worker qualification remain Cloud gates.
