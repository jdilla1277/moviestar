# Keep dialogue playing across picture cuts

Use one source's dialogue while showing other footage. This uses the existing
composition audio route and source-cut resolver; it does not add a music track
or duplicate camera sound. Local and Cloud use the same engine instructions.
Cloud availability depends on the connected service and qualified worker.

## Choose an exact source edit

Local: run `moviestar status`. Cloud: run `moviestar cloud edits show PROJECT`.
Read `available_source_edit_states` locally, or under `baseline.resolved` /
`revision.resolved` in Cloud. Each entry names a source ID and a retained
`source_edit_state_id`. Choose the entry with `is_current: true` for that
source's current edit. A retained dialogue pin can still refer to an earlier
edit marked `is_current: false`. Pass the returned ID in the mutation request.

Local `concat --file operation.json` accepts an operation like:

```json
{
  "type":"join",
  "clips":[
    {"clip_id":"opening","selection":{"source_id":"A","time_space":"source_result","from_ms":0,"to_ms":10000}},
    {"clip_id":"broll","selection":{"source_id":"B","time_space":"source_result","from_ms":0,"to_ms":4000}},
    {"clip_id":"detail","selection":{"source_id":"C","time_space":"source_result","from_ms":0,"to_ms":3000}}
  ],
  "dialogue":{
    "decision":"reanchor",
    "anchor_clip_id":"opening",
    "source_edit_state_id":"EXACT_PIN_FROM_STATUS"
  }
}
```

Replace source IDs/pin and choose intervals within the reported edited-source
ranges. For Cloud, put the same operation under the ordinary
`{contract_version:"cloud-editing-v1",expected_base_revision:CURRENT_OR_NULL,operation:...}`
request. Use existing `cloud edits validate` / `apply`, or MCP
`moviestar_validate_edit` / `moviestar_apply_edit`; no separate audio endpoint.

The dialogue starts at **composition result time zero** at the opening clip's
first original-source point, following the explicitly chosen source edit's
surviving spans. The route can continue beyond that clip's picture. Its source
edit and original-source anchor remain fixed when pictures move. A pin identifies
saved edit intent; structural verification does not prove speech quality or sync.

## Revise without guessing

| Picture change | Dialogue behavior |
| --- | --- |
| Reorder using clip-ID references | Keep the pin and audio start; review picture/dialogue alignment. |
| Shorten the composition | Keep the pin and use its shorter prefix. |
| Extend the composition | Require enough surviving pinned audio; never loop or pad. |
| Change the anchor clip's start, source or source edit | Explicit `keep`, `reanchor`, or `per_clip`. |
| Remove the anchor clip | Explicit `preserve`, `reanchor`, or `per_clip`; `keep` is rejected. |
| Change source edits separately | Existing picture/audio snapshots stay fixed. |
| Undo | Restore the entire previous picture/route/identity state atomically. |

`{"decision":"keep"}` retains the existing audio pin while acknowledging an
anchor-picture change. Future reference-only reorders compare to the picture
before that command; an earlier intentional keep does not force repeated choices.

`{"decision":"preserve"}` detaches the picture association and retains the
same source edit/anchor. You may remove **every** picture of A while A's dialogue
continues under B and C. A stays an active authorized media dependency.

`reanchor` always names both a candidate clip ID and an exact retained source
edit pin. The original-source point must exist in that edit; missing audio
fails rather than snapping to another point. A selection may also specify an
available `source_edit_state_id` to select picture ranges from a retained edit.
If an older snapshot is no longer retained, the request fails explicitly.

`{"decision":"per_clip"}` clears continuous dialogue and restores each clip's
own audio routing. Existing source gain/mute controls apply to the routed audio.
New tracks, timestamp automation, layout/motion authoring and transcript selection
are separate capabilities. This pinned version supports single-picture clip
compositions, not spatial/layout authoring.

## Verify before and after saving

Local `--dry-run` or Cloud validation returns before/after dialogue summaries,
clip ranges, unchanged fields and suggested result-time checks. It saves and
renders nothing. Saved state contains a versioned `composition_dialogue` pin
alongside the legacy source-ID route. Its source-edit snapshot remains exact;
no older saved version is rewritten. Undo also preserves a field's original
absence in an older spec, rather than inserting a null key.

Read back the exact saved state and inspect its pin/anchor/binding. Then explicitly
render or reuse that exact version's output and play the relevant sections.
Screenshots verify picture samples; they do not prove dialogue or synchronization.
Suggested checks and capability discovery do not create jobs or charges.
