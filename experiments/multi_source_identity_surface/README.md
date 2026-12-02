# Logical clips and dialogue anchors — runnable surface review

**Design only.** This isolated Click experiment reads fixed JSON fixtures and
prints proposed outcomes. It does not import the editing engine, connect to any
service, save files, run media tools or register production commands. Every
invocation is independent. `apply` is a canned illustration, not a working save.

## Five-minute walkthrough

From the repository root, use an environment with Click installed:

```sh
PY=app/.venv/bin/python
MOCK=experiments/multi_source_identity_surface

# Derive source-result selections from the retained original-source spans.
"$PY" "$MOCK/surface.py" show --fixture sources_only
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/assemble.json"

# A → B → C → A. The first A contains two retained source spans, one clip ID.
"$PY" "$MOCK/surface.py" show
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/reorder.json"
# Expect B → A → C → A; IDs/spans and saved dialogue anchor remain unchanged.

# Editing the anchor's start requires an explicit audio choice.
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/retarget-missing.json"
# Expected nonzero / dialogue_anchor_decision_required; zero effects.
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/retarget-keep.json"
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/retarget-reanchor.json"
# Same picture edit; source audio starts at 15000ms versus 16000ms.

"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/remove-missing.json"
# Expected nonzero / dialogue_anchor_removed; never choose the other A silently.
"$PY" "$MOCK/surface.py" validate --request "$MOCK/requests/remove-reanchor.json"
# Explicitly choose clip_a_close: source audio starts at 50000ms, RESULT time0.

"$PY" "$MOCK/surface.py" apply --request "$MOCK/requests/undo-remove.json"
# Canned complete restoration of original IDs, cut spans, order and audio.
"$PY" "$MOCK/surface.py" show --fixture removed_rerouted
# Explicit snapshot read; NOT evidence that the previous command persisted.
```

Other requests: `assemble` (three sources + repeated A), `extend-too-far` (coverage failure), `shorten` (end-only
change), `duplicate`, `remove-per-clip`, `noop`, `adopt-ids`, and the named undo
fixtures. `show --fixture legacy` deliberately has no clip IDs. Adoption gives
**each old stored segment** an ID; it never guesses that adjacent A spans were
historically one logical selection. Undo adoption restores the ID-less view.

## Decisions being reviewed

- One logical clip ID groups all retained spans of a new selection across cuts.
  Their indexes/times are derived descriptions, not durable editing targets.
  References such as `{"clip_id":"clip_a_open"}` preserve its saved spans when
  reordering. An explicit `selection` reselects from the source's edited result.
- New appearances have distinct IDs, including a duplicate of a multi-span clip.
  An ID is an identity, never an access credential. Illustrative human-readable
  IDs here are not a proposed allocation implementation.
- Continuous dialogue is a pinned snapshot of the selected source's surviving
  spans. Playback starts at result time0, **not** at the anchor clip's position.
  Moving that clip does not move the audio. Shortening its end shortens the video
  and audio coverage, without limiting dialogue to the shortened visual clip.
- Changing the anchor clip's start requires `keep`, `reanchor`, or `per_clip`.
  Removing it requires a remaining anchor or `per_clip`; `keep` cannot leave a
  dangling target. Re-anchor is explicit and changes the source start. Picture
  reorder can change alignment even with unchanged audio: warn and listen;
  metadata cannot establish lip sync.
- A longer result must fit the pinned surviving audio available at binding;
  never silently extend against a newer source edit. Cut holes stay excluded.
  Full before/after state is restored with one engine journal pop.

## Proposed transport, not live commands

`--surface local|api|mcp` prints the SAME normalized logical-state excerpt next
to a proposed transport. Example:

```sh
"$PY" "$MOCK/surface.py" --surface mcp validate --request "$MOCK/requests/reorder.json"
```

Local proposal: extend `concat` with `--file OPERATION_JSON`, existing dry-run and
undo, plus explicit `--adopt-clip-ids`. The local file is only `request.operation`;
Cloud contract/base/key fields are NOT local-file fields. Do not run these
proposed flags against the installed CLI: only `surface.py` is runnable today.

Remote proposal: extend the existing generic edit show/validate/apply boundary,
with `operation.type:join`, logical `clips`, and the explicit dialogue decision.
No new audio/render endpoint. Validation returns no committed candidate state ID. State IDs and candidate undo depths in this mock
are fixture context, not a new local revision store or full Cloud response schema.
Production must preserve the existing full spec, manifests, revision envelopes,
expected-base/key/auth rules and unmetered save Activity. Those are NOT exercised.

`fixtures.json` contains all expected states/requests; no general resolver or
validator is hidden here. Unknown input returns `mock_request_not_modelled`, not
an assertion about production validity. Keys are syntax-checked only; no durable
receipt, lost-response recovery, authorization, bytes, rendering, or listening
is demonstrated. Split/merge editing and final persisted schema are not frozen.

Run the design assertions:

```sh
"$PY" -m pytest "$MOCK/test_surface.py" -q
```
