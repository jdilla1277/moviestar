# Logical clips, dialogue snapshots and lightweight verification

**Design only.** This isolated Click mock reads fixed JSON fixtures. It never
imports the editing engine, connects to services, saves state, registers product
commands or processes media. Each invocation is independent. A small metadata
comparator demonstrates verification against a separately selected canned read;
it does not implement real saved-result verification.

## 1. Dry run: lightweight plan, not images

From the repository root, with Click installed:

```sh
PY=app/.venv/bin/python
MOCK=experiments/multi_source_identity_surface
"$PY" "$MOCK/surface.py" show --fixture sources_only
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/assemble.json"
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/reorder.json"
```

Expect A → B → C → A, then proposed B → A → C → A. The first A is one logical
clip across original15–20s and25–30s, not two appearances. Moving it retains its
ID, cut spans and dialogue. Default JSON shows only the plan, changed fields,
expected changes/invariants and next actions. `--details` adds the full candidate;
`show --fixture NAME` explicitly reads a full fixed snapshot.

Source selections use `source_result` ms; saved spans are original-source ms;
`result_range_ms` is composition result time. A clip-ID-only reference keeps its
saved snapshot; `selection` explicitly reselects footage. Duplicating a group
gets a new ID. Legacy reads have null IDs; explicit adoption gives each old
stored segment an ID without guessing historical grouping. Undo restores them.
Adoption/undo plans pair all five unchanged segments by position and show only
ID changes. `legacy_segment_index` with before/after scope is a temporary review
reference, never a durable ID or accepted edit target. Source order, ranges,
edit versions, dialogue content and duration remain explicit invariants.

## 2. Remove picture while keeping dialogue

```sh
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/remove-missing.json"
# Expected nonzero: explicitly preserve, re-anchor, or use per-clip audio.
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/picture-only-preserve.json"
"$PY" "$MOCK/surface.py" apply --request "$MOCK/requests/picture-only-preserve.json"
"$PY" "$MOCK/surface.py" apply --request "$MOCK/requests/undo-preserve.json" --details
```

The preserve case explicitly extends B/C picture selections to keep20s overall.
No A picture remains, but A dialogue stays on media pin `fixture-a-media-1`,
edit `fixture-a-cut-1`, source15s start, and15–20s +25–40s spans. Its visual
association is detached: `anchor_binding:source_snapshot`, `anchor_clip_id:null`.
The former clip is provenance under `anchor_origin_clip_id`, not a required live
picture. A remains an **active dialogue dependency** and must still be authorized.
This is one composition dialogue route, not another music/layer system.

Shorter `remove-preserve` preserves the old audio prefix for a10s result.
`remove-reanchor` deliberately moves audio to source50s; it must not be used as a
substitute for picture-only removal. `remove-per-clip` explicitly switches modes.
Moving the anchor does not move audio: continuous dialogue starts at result0.
Shortening its end only adjusts coverage. Start/snapshot changes require an
explicit keep/re-anchor/per-clip decision. Metadata does not establish lip sync.

## 3. Re-anchor after source edits: choose the snapshot

```sh
"$PY" "$MOCK/surface.py" show --fixture source_changed
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/reanchor-missing-snapshot.json"
# Expected nonzero: choose an exact source_edit_state_id, never latest.
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/reanchor-old-snapshot.json"
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/reanchor-new-snapshot.json"
"$PY" "$MOCK/surface.py" apply --request "$MOCK/requests/undo-rebind.json" --details
```

A's current edit is2 while the saved clip/audio still pin edit1. Both use the
same immutable media; these are edit-timeline snapshots, not new video bytes.
At source16s, old edit1 uses16–20s +25–40s for19s of audio. Explicit edit2 uses
16–19s +30–46s. `plan.dialogue.before/after` shows those pins/ranges. Choosing
old edit1 is a no-op. Undo restores old audio pins while source edit2 stays current.
Re-anchor requires `anchor_clip_id` plus `source_edit_state_id`; no latest lookup.

Reference-only reorder and keep preserve old pins. `reselect-keep` selects picture
from edit2 while retaining edit1 dialogue; `reselect-reanchor` explicitly changes
both. `reanchor-absent-point` rejects source15s in edit2 rather than snapping16s.
`extend-too-far` rejects inadequate pinned coverage rather than repeating/padding
speech. Retained snapshots must remain accessible; a request ID is not authority.

## 4. After save: compare a read-back, not the requested operation

```sh
"$PY" "$MOCK/surface.py" apply --request "$MOCK/requests/reorder.json"
"$PY" "$MOCK/surface.py" verify --case reorder --observed-fixture reordered
"$PY" "$MOCK/surface.py" verify --case picture-only-preserve --observed-fixture picture_only_preserved

# Deliberately wrong observed audio, with the SAME saved-state ID:
"$PY" "$MOCK/surface.py" verify --case reorder --observed-fixture reordered_wrong_dialogue
# Expected nonzero: failed verification includes /dialogue/source_anchor_ms.

"$PY" "$MOCK/surface.py" apply --request "$MOCK/requests/reorder.json" --verification pending
# Save committed; verification pending. Re-read that state, don't save again.
```

Default save JSON is a receipt plus `verification.saved_instructions` and
`verification.rendered_media:not_checked`. The comparator checks every modelled
saved field and receipt state ID against a separately selected read-back fixture.
The wrong fixture is structurally coherent but violates the expected dialogue;
it cannot pass by echoing the operation. `--verification wrong-dialogue` shows
the same failed-read outcome inside a canned save response (use the reorder case).

Save and verification are separate outcomes. A committed save still exits
successfully when its read-back is pending/failed; the nested verification is
explicit. Read-only `verify` exits nonzero on a mismatch and changes nothing.
No automatic rollback, new mutation, render, usage or Activity is performed.
Future runtime must independently reopen the actual exact saved revision/local
snapshot; these fixed observations do NOT establish persistence or authority.

## On-demand confirmation, not an automatic render

After structural verification, suggestions name changed result-time joins/audio
boundaries, explain why to inspect them and give platform-appropriate invocation
templates. They first offer exact-state output reuse, then rendering only if
needed. Screenshots require a verified artifact of this state. Local export must
still match the saved state. Playback suggestions deliver the full exact output
and identify where to seek; they do not invent a direct artifact-watch tool or
substitute original-source watch for an edited composition. No suggestion runs.
Real IDs/retained keys and qualified multi-source runtime are prerequisites;
this experiment does not establish those features are currently available.

Before-save frames need a separate candidate-render path. Smart-watch window
selection/orchestration is a follow-on. Structural facts and sample recommendations do not prove sound,
picture quality, lip sync or complete perceptual coverage.

## Transport and test boundary

`--surface local|api|mcp` prints a proposed transport. Normalized intent/checks
agree; suggested commands adapt to the platform. Local proposal uses `concat
--file OPERATION_JSON` plus existing dry-run/undo and explicit ID adoption.
The local file is only `request.operation`, not Cloud's base/contract/key wrapper.
Do not run proposed flags against the installed CLI. Remote examples extend
existing generic edit show/validate/apply, not another audio/verification service.
`verify`, `--details` and `--verification` here are mock controls, not live tools.

Fixtures are fixed data; there is no general resolver/validator. Unknown requests
return `mock_request_not_modelled`, not a production-validity claim. Keys are
syntax-checked only; no durable receipt or lost-response recovery is exercised.
Old full spec/revision/API contracts cannot silently be replaced by these small
excerpts. Snapshot provenance/bytes, auth, actual writes, rendering and listening
remain implementation/acceptance gates.

```sh
"$PY" -m pytest app/tests/test_multi_source_identity_surface.py -q
```
