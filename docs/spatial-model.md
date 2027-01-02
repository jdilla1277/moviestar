# Spatial component model and measured layout

For a persistent local video player that follows saved edits and undo, see
[Local preview viewer](local-preview.md). It is separate from the still-frame
`composition model preview` command described below.

MovieStar can now store reusable component definitions and scene-owned visual
arrangements in `moviestar/spec.json`. The existing `composition` still owns
scene order, duration, and audio. Each key in `spatial.scenes` must match a
named composition scene ID. Older specs without `spatial` continue to work.

The frame command also resolves the current scene and each video element's
source position on the existing result clock. `model layout` measures a
supported CSS layout subset in local Chrome and can draw a labeled layout PNG.

Model `frame`, `layout` and `preview` require `--at` in `H:MM:SS.mmm` form
(for example, `0:00:00.500`), matching saved spec timecodes; bare seconds are
not accepted by these commands.

`model preview` fills those positions with real video, images, text, and shapes.
Standard `screenshot` and thumbnail `inspect` use that same spatial frame for
scenes with a visual tree, including scenes without footage slots.
`watch` and `export` now render those same visual trees as MP4 video, including
motion, explicit caption elements, existing audio routing, and scene transitions.
Explicitly timed spatial scenes can contain text, images, and reusable components
without assigning any footage slot.
Mixed compositions retain the preset renderer for scenes without a spatial tree.
The existing `--source` option still selects an individual source's edit.

For a complete example using three source videos, one shared `ListenerPair`,
local and shared edits, portrait/landscape rules, captions and undo, follow the
[three-person interview walkthrough](spatial-interview.md).

## Released layout capabilities in spatial scenes

Single video, split screens, and picture-in-picture use ordinary spatial
elements. Set `gap: 0` for touching split-screen panels. A square video with
`border_radius: "50%"`, `overflow: "hidden"`, and a solid border makes a circular
inset; arbitrary rectangles and rounded frames use the same properties.

Named fonts use the existing `fonts add` registry, including project aliases,
user fonts, and bundled Inter. Spatial measurement, rendered output and native
preview load the resolved font bytes. Unknown named families fail instead of
silently substituting another face; CSS generic families such as `sans-serif`
and `monospace` intentionally use the browser's installed fonts. Registered font
files must be available when preparing the preview/export. Font payloads are
bounded to 12 MiB per frame, with at most 8 MiB per file.

Text/caption styles accept `text_shadow: "2px 2px black"` and
`text_transform: "uppercase"` (or `lowercase`). Case transforms change display,
retaining the original text and word timing. Shared definitions, local overrides
and format rules can supply these properties as usual.

For timed titles, create a track using `overlays add --track names --text James
--from 0:00:02.000 --to 0:00:05.000 --scene SCENE_ID`, then bind a spatial
`caption` element with `content: {"track": "names"}`. That element owns the
typography and placement; the manual record supplies content and timing. A track
containing only manual titles hides its entire element (including its background)
between cues. Ordinary caption tracks retain their reserved box between cues.
Scene-attached titles follow their scene when reordered; result-time titles
retain their authored project times. Old overlay styles/positions are not copied
into the spatial element.

### Generate a bounce or a targeted zoom

Use `moviestar composition model animate animation.json --dry-run` to inspect
generated ordinary tracks; omit `--dry-run` to save them as one undo step:

```json
{
  "kind": "bounce",
  "target": {"occurrence_path": ["interview", "inset"]},
  "speed": "medium"
}
```

Bounce covers the current scene duration. `speed` accepts `slow`, `medium`, or
`fast`. It calculates wall hits against the current canvas, keeping the element's
rectangle inside it. Choose the outer inset/component as the target; an ancestor
that clips a smaller area can still clip its motion. A scene needing more than
4096 wall hits on either axis is rejected.

```json
{
  "kind": "zoom",
  "target": {"occurrence_path": ["interview", "inset", "video"]},
  "box": [0.35, 0.25, 0.65, 0.65],
  "padding": 0.15,
  "place": [0.5, 0.5],
  "at_s": 2,
  "move_in_s": 1,
  "hold_s": 1,
  "move_out_s": 1,
  "easing": "ease-in-out"
}
```

Zoom targets a video **element**, leaving its border/frame stationary. `box`
contains normalized source **left, top, right, bottom edges**, not width/height.
The helper measures the current fitted source to calculate the crop; it renders
one temporary frame even during dry-run. `padding` adds context around the box;
`place` positions its center within the viewport (fractions strictly inside 0–1).
The move finishes zooming in at `at_s`, holds, then returns to the initial view.
All times are scene-result seconds and must fit inside the scene. Large boxes
or padding can produce a zoom-out and expose background. No source pixels are
invented or automatically clamped.

Both helpers accept `expected_state_id` from inspection. They reject existing
motion on the target or its ancestors; reset those tracks first, or edit them
directly. Generated tracks can be customized, saved with a layout, retimed and
undone using existing commands. They fit the **current canvas and scene length**;
regenerate after changing the canvas, and explicitly retime after duration edits.
Cloud admission and native playback profile expansion are separate work.

## Editable starting layouts

Discover built-in starting points without loading a project:

```sh
moviestar composition model layouts
moviestar composition model layouts show text-video
```

| ID | Arrangement | Required inputs |
| --- | --- | --- |
| `single` | One full-canvas `VideoFrame` | `video` |
| `two-up` | Equal video frames, stacked in portrait | `left`, `right` |
| `pip` | A reusable `PictureInPicture` containing two `VideoFrame` instances | `main`, `inset` |
| `text-video` | A non-video `TextPanel` beside footage, stacked in portrait | `title`, `body`, `video` |

Every layout has an optional `captions` input accepting `{"track": "captions"}`.
`text-video` also accepts an optional `image` binding to a registered
`spatial.assets` image. Both optional inputs start explicitly empty. Existing
project caption settings do not populate them implicitly. `show` returns the
ordinary editable layout, its component definitions, and typed input targets;
these prototype IDs become fresh occurrence IDs when applied.

Create an existing scene with `scenes set` first, then write `bindings.json`:

```json
{
  "video": {"asset_id": "camera", "source": {"start": 2, "end": 10}},
  "title": {"text": "A new chapter"},
  "body": {"text": "Editable text, images, and footage in one arrangement."}
}
```

```sh
moviestar composition model layouts apply text-video --scene scene_a --bindings bindings.json --dry-run
moviestar composition model layouts apply text-video --scene scene_a --bindings bindings.json
moviestar composition model inspect scene_a
moviestar composition model preview --at 0:00:01.000 --out frame.png --layout-out boxes.png
moviestar composition model preview --at 0:00:01.000 --canvas 720x1280 --out portrait.png
```

Use the stable timeline scene ID, not its display name. This copies the
arrangement into that scene and captures the necessary built-in definitions in
the project. Those definitions are ordinary shared components: use `model edit`
to bind, customize, reset, update a shared definition, or save a variation.
Later applications reuse the project's captured definitions **including its
edits**; package catalog changes never replace them. Definition IDs beginning
`builtin:` identify these captured definitions, and their `origin` records the
catalog ID. A collision with an unrelated definition is an error.

The layout copy is independent of other scenes, while component references
remain linked. Dry-run reports the proposed scene tree, captured/reused
definitions, diagnostics, and before/after `state_id` values. Fresh IDs are
allocated deterministically from the current document, so applying the same
request to the same state produces the previewed tree. Supply
`--expected-state-id` with `state_id_before` to reject a stale plan. Applying
records one revision; `undo` restores the tree and definition captures together.

Omit `--bindings` to save a draft with named missing-binding diagnostics, then
use `model layout` to inspect its placeholders and `model edit` to fill the
component inputs. The apply response's `input_targets` maps each layout input to
the actual occurrence path and component input name for `input.bind`. For example,
layout `video` targets the captured `VideoFrame` instance's `footage` input.
Unknown inputs or malformed typed bindings fail before saving;
missing assets remain addressable draft diagnostics. Applying over an existing
spatial layout requires `--replace`, including the blank tree created for a
slot-free scene. Replacement allocates fresh occurrence IDs and retains project
definitions and other scene layouts.

Applying preserves timeline order, duration, source slots, pacing, transitions,
and audio routing. It replaces the scene's visible design with a spatial tree;
legacy camera/framing/motion/overlays are not migrated into that tree. Bind media
and captions explicitly, then inspect the result. Reusing a video visually does
not add another audio route. A portrait preview changes layout rules without
changing timing. These are editable starting points, not pixel-identical
conversions of the legacy presets.

## Save a scene's arrangement

Save an editable spatial scene as a named project layout:

```sh
moviestar composition model layouts save interview --scene scene_a --name "Interview" --dry-run
moviestar composition model layouts save interview --scene scene_a --name "Interview"
moviestar composition model layouts list
moviestar composition model layouts show saved:interview
```

Saving preserves placement, styles, portrait/landscape rules, reserved regions,
scene-relative motion, component references, and local property/structural edits.
The source scene and project component definitions remain unchanged. Saving
records one undo revision; `undo` restores the previous catalog. Use
`--expected-state-id` with the dry-run response's `state_id_before` to reject a
stale plan. Replacing a saved record requires `--replace`.

Every video, image, caption, and text element becomes a typed named input. This
includes inherited content inside nested components and locally inserted children.
No footage asset, source range, logo assignment, or caption track becomes an
implicit content default. Missing or unavailable original content can be saved
because new content must be supplied later. Text is open by default too; pass
`--keep-text` to explicitly retain current text as defaults. Media and caption
defaults are always prohibited. Cycles, unresolved component references,
conflicting local edits, unsupported inherited content, and source-specific
metadata report paths and stop saving before any revision is written.

Empty optional image/caption regions remain optional inputs; they do not become
mandatory content just because the arrangement was saved.
An unfilled required component input remains required at every element that
consumes it, including through forwarded bindings in nested components. Child
order does not change the saved inputs' requirements.

The response shows open inputs, referenced component IDs, font-family design
dependencies, and the latest scene-relative motion keyframe. It does not copy
scene identity, duration, timeline position, audio routes, overlays/transcript
cues, or source-specific timing. The current motion model accepts scene-relative
keyframes only. Applying a saved arrangement reports a warning for keyframes beyond the
destination scene's paced duration; it never stretches motion or changes timing.

Project IDs are stored without a prefix (`interview`), and appear alongside
built-ins as `saved:interview`. Each input has a generated name and a `target`
path from the layout root to an expanded content element, omitting the source
scene ID. For example:

```json
{
  "name": "speaker_card_video",
  "type": "video",
  "required": true,
  "target": ["speaker", "card", "video"]
}
```

The record lives under `spatial.layouts`. Its `layout` preserves the ordinary
tree and component links, with local content/bindings masked as explicitly empty;
`inputs` describes the content to substitute at expanded leaves. `show` returns
this prototype plus an `expanded` structural view with input placeholders or
explicit text defaults, never the old inherited media. This is a structural
inspection, without a timeline clock or browser measurement.

These leaf inputs are the saved arrangement's content contract. Component
content defaults are not fallback content for an unfilled layout input, even
when the unchanged shared definition still contains an old asset assignment.

Shared style edits and additions of design-only shapes flow into that view.
`model edit` reports affected saved arrangements in `affected_layouts`, including
when their source scene no longer exists.
Shared edits that add, remove, or change a content target conflict before writing;
replace the saved layout after reviewing its inputs, or preserve the target.
Saved arrangements also prevent deletion of referenced components, even if the
source scene is gone. A bulk file edit can leave a readable stale layout;
`list`/`show` return diagnostics instead of exposing newly inherited footage.
For a deliberate shared content change, a replacement `model apply` document
can update the definition and saved input targets together in one revision.
Retain the rest of the spatial document and review the changed inputs first.
Fonts remain design dependencies in the project; this does not package fonts or
create a cross-project library.

### Apply and manage saved arrangements

Use the exact names from `layouts show saved:ID` in a typed JSON binding file:

```json
{
  "main": {"asset_id": "new_camera", "source": {"start": 12, "end": 20}},
  "speaker_card_label": {"text": "Another interview"},
  "speaker_card_logo": {"asset_id": "new_logo"},
  "speaker_card_captions": {"track": "new_dialogue"}
}
```

```sh
moviestar composition model layouts apply saved:interview --scene scene_b --bindings bindings.json --dry-run
moviestar composition model layouts apply saved:interview --scene scene_b --bindings bindings.json
moviestar composition model inspect scene_b
moviestar composition model preview --at 0:00:09.000 --out scene.png --layout-out boxes.png
moviestar composition model preview --at 0:00:09.000 --canvas 720x1280 --out portrait.png --layout-out portrait-boxes.png
```

Create the destination timeline scene first with `scenes set`. Application copies
only its visible arrangement, preserving that scene's order, timing, audio, and
source slots. Video bindings choose fresh source ranges; placing a video does
not add audio. `--replace` is required if the destination already has a spatial
tree. Review `--dry-run`, use its `state_id_before` with `--expected-state-id`,
and use `undo` to restore one whole application.

Authored elements, instances, and locally added children receive fresh IDs;
customization paths/anchors, reservations, and input targets follow those IDs.
Removing an inherited child and adding a replacement with the same authored ID preserves operation order: earlier removals
and anchors address the old child; later references address its replacement.
Property overrides and final input/reservation targets follow the final tree.
Copied children inside components retain prior child identities in
`reference_ids`. Inherited customizations resolve those references against the
children present at each structural step, and properties against the final tree.
This keeps an inherited style or motion edit linked when a local replacement
receives a fresh ID, including through nested replacements and later shared
edits. Shared definitions remain unchanged; values are not baked into a local
property override. Inspection and authoring still use the current occurrence
paths. Ambiguous sibling references report a customization conflict. Duplicating
an instance starts a new sibling identity while retaining descendant references.
Children inherited from a shared definition retain their definition IDs, with
unique occurrence paths under each copied instance. Component references remain
linked, and ordinary local/shared edits still apply. The copied scene owns its
`inputs` and `bindings`, independent of the saved catalog entry. These inputs
override content at their expanded leaf targets, including inherited literals
and defaults. Missing required content reports each leaf; optional empty regions
stay empty. Required component content inputs whose consumers were all removed
by structural customizations do not create unfillable requirements in a copied
scene. Surviving consumers and non-content settings still enforce their inputs,
including through forwarded bindings. There is no fallback to previous footage,
logos, or caption tracks.

Omit bindings to save a draft and use `model preview --layout-out` to inspect
placeholders. Supply actual content before rendered preview/export; the usual
asset, caption-track, source-range, and readiness checks still apply. Preview
samples the destination scene on the result timeline. Motion beyond its paced
duration reports `motion_exceeds_scene_duration` as a warning; explicitly fit or revise the motion
or explicitly change timeline timing if those later keyframes are needed.

`model inspect` lists the copied scene's input declarations and current bindings;
`input_targets` from apply supplies the new occurrence paths and scene input
names. To change just one assignment, pass this request to `model edit FILE`:

```json
{
  "op": "scene.bind",
  "target": {"scene_id": "scene_b"},
  "input": "speaker_card_label",
  "value": {"text": "A revised title"}
}
```

Each edit is undoable. Scene inputs remain available after reload, saved-layout
replacement, or catalog deletion. Duplicating an instance copies its scene input
assignments independently. Removing or changing the type of a bound leaf reports
`content_binding_conflict`; coordinate changes to the scene inputs and their
targets through `model apply`, or preserve the target. Assets used by scene
bindings count as references for deletion guards.

To update a saved design, customize a scene copy with normal `model edit`, then
`layouts save interview --scene scene_b --replace --dry-run` and save it.
Previously created scenes keep their independent arrangements and bindings.
`layouts delete saved:interview [--dry-run] [--expected-state-id STATE]` removes
only the catalog record; existing scenes and shared components stay intact.
Deletion records one undo step. Built-in catalog entries cannot be deleted.

Saved catalog entries report `can_apply: true` when their current linked design
is valid. Stale content targets or incompatible components report diagnostics
and `can_apply: false`; application fails without changing the project. Saved
layouts remain project-scoped; no cross-project packaging is performed.

## Authoring

Create a JSON file containing a `spatial` document, validate the replacement,
then apply it:

```sh
moviestar composition model apply spatial.json --dry-run
moviestar composition model apply spatial.json
moviestar composition model inspect scene_a
moviestar composition model frame --at 0:00:03.000
moviestar composition model layout --at 0:00:03.000 --canvas 1280x720 --out layout.png
moviestar composition model preview --at 0:00:03.000 --canvas 1280x720 --out frame.png --layout-out boxes.png
```

`apply` validates the document, writes it atomically to `spec.json`, and records
one undo revision. `--dry-run` performs the same author-time checks and reports
`status: "preview"`, `writes_spec: false`, the proposed state ID and prospective
revision, without writing files or history. Both paths check supported layout
and style properties in all scenes, unused definitions, local customizations
and every format rule, including inactive rules. For an element, `format_rules`
belongs alongside `layout` and `style`, not inside either property map.

These checks do not launch Chrome, decode media or require complete bindings.
They do not prove browser geometry, font/glyph fit or asset availability;
continue with measured layout and rendered review. A malformed update leaves
the previous spec and rendered outputs untouched. Use
`moviestar undo` to restore the previous document. An incomplete input binding
can be saved and appears as a path-addressed diagnostic in `inspect`.

```json
{
  "definitions": {
    "listener_pair": {
      "name": "ListenerPair",
      "inputs": [
        {"name": "left", "type": "video", "required": true},
        {"name": "right", "type": "video", "required": true},
        {"name": "title", "type": "text", "default": "Listeners"}
      ],
      "children": [
        {"id": "left_video", "type": "video", "content": {"input": "left"}, "layout": {"grid_column": "1", "grid_row": "1"}},
        {"id": "right_video", "type": "video", "content": {"input": "right"}, "layout": {"grid_column": "2", "grid_row": "1"}},
        {"id": "title_text", "type": "text", "content": {"input": "title"}, "layout": {"grid_column": "1 / -1", "grid_row": "2"}}
      ]
    }
  },
  "scenes": {
    "scene_a": {
      "layout": {
        "display": "grid",
        "columns": "1fr",
        "children": [
          {
            "instance_id": "listeners_a",
            "definition_id": "listener_pair",
            "layout": {"display": "grid", "columns": "1fr 1fr", "rows": "240px auto", "gap": "16px"},
            "bindings": {
              "left": {"asset_id": "alice", "source": {"start": 2, "end": 10}},
              "right": {"asset_id": "bob", "source": {"start": 4, "end": 12}},
              "title": {"text": "Alice and Bob"}
            }
          }
        ]
      }
    }
  }
}
```

Video asset IDs refer to spec `sources`. Images may be registered under
`spatial.assets` as `{ "logo": { "type": "image", "path": "assets/logo.png" } }`;
an image element or input binding then uses `{ "asset_id": "logo" }`. An
instance inside a component can pass an enclosing input with
`{ "forward": "input_name" }`. Scene layouts and child nodes can carry
CSS-like `layout` properties. Measurement and rendered preview share the
supported properties below. Elements and component instances can also carry
scene-relative visual motion, described below.

The same definition can be instantiated in `scene_b` with different bindings.
Editing the one definition updates both expansions; each occurrence keeps its
own ID and content. `inspect` reports nested `occurrence_path` values for
addressing individual uses. `frame` selects the active scene using the canonical
result timeline and reports scene-relative result and source time, source media
time, and visibility for each video element. A video range is half-open and
starts at scene source-local time zero. Authored scene speed and holds use the
same mapping as the canonical timeline. Shorter media becomes transparent after
its range ends and produces a warning.

## Scenes without footage slots

To add a title card or other independently timed composition in an existing
loaded project, use `scenes set` with an editable JSON file:

```json
{
  "canvas": "640x360",
  "scenes": [
    {"id": "title", "name": "Title", "layout": "single", "slots": [], "duration": 2.5}
  ]
}
```

```sh
moviestar scenes set scenes.json --dry-run
moviestar scenes set scenes.json
moviestar composition model apply spatial.json
moviestar composition model preview --at 0:00:01.000 --out title.png --layout-out boxes.png
moviestar export --out title.mp4
```

`scenes set` replaces the complete ordered composition, so include footage
scenes in that file too when keeping them. A slot-free scene receives a stable
ID (or keeps the supplied ID) and a blank spatial layout. It initially renders
black; replace that layout with elements or reusable component instances using
`model apply` or `model edit`. For example, `spatial.json` can contain:

```json
{
  "scenes": {
    "title": {
      "layout": {
        "background_color": "#102030",
        "padding": 32,
        "children": [
          {"id": "headline", "type": "text", "content": {"text": "Our next chapter"},
           "style": {"font_size": 48, "color": "#ffffff"}}
        ]
      }
    }
  }
}
```

`model apply` replaces the entire spatial document; retain other scene trees,
definitions, image assets, and saved layouts when applying a replacement. Renaming a scene
with the same ID preserves its tree, and undo restores duration, identity, and
layout together. Deleting a slot-free scene's required tree is rejected before
writing the spec.

The persisted composition entry carries numeric `duration` seconds, `slots: []`,
and `layout: {"preset": "single"}`. The spatial tree owns the visible design;
`single` is the timeline's compatibility envelope and creates no footage slot.
Duration must be finite and at least 0.001 seconds. Explicit duration with
non-empty legacy slots is rejected; those scenes keep their existing timing
and pacing. Slot-free scenes have no legacy slot speed/hold controls; element
and component motion uses ordinary scene-relative time.

A slot-free tree may also contain video bindings: they play at 1× from their
declared source starts, with shorter ranges becoming transparent and longer
ranges clipped by scene duration. Their audio is not implicitly routed. By
default the scene has no source audio; existing composition-wide audio and the
saved audio mix still follow their normal rules. Per-scene `audio_from` requires
a footage slot and is rejected here. With no timed footage slots anywhere in
the composition, the existing output cadence defaults to 30 fps; mixed edits
use the cadence chosen from their timed footage slots.

Native local preview, watch, export, `model frame`, `model layout`, and
`model preview` support these scenes, including scene-relative motion and existing visual transitions in video.
Standard `screenshot` and thumbnail `inspect` also render these scenes. This
adds independently timed scenes to a loaded
project; creating an entirely source-free project is outside this slice.

## Standard screenshots and thumbnails

```sh
moviestar screenshot --at 0:00:01.000 --out frame.png
moviestar screenshot --at 0:00:01.000 --out frame.jpg --inline
moviestar inspect --from 0:00:00.000 --to 0:00:03.000 --interval 0.5
```

For a spatial scene, `screenshot` expands the same components, refreshes only
declared live caption tracks in memory, samples the same motion/media clock,
and renders through the model-preview path. It returns `spatial_frame` and
`spatial_preview` alongside the usual output path and dimensions. The preview
contains measured boxes, draw order, text wrapping, rule provenance, and media
bindings. PNG pixels match `model preview`; JPEG is the default when no output
path is supplied. Explicit PNG/JPEG paths are supported, and project assets
cannot be overwritten. `--source` continues to select an individual source edit.

`--platform` annotates the completed spatial frame. Platform collision checks use
browser-measured text/caption bounds and the existing policy for small footage
regions. In dry-run, no browser measurement is performed and platform geometry
is marked `pending_render`.

Thumbnail `inspect` restarts its sampling schedule at every scene or pacing
window, retaining exact internal boundary times independently of the rounded
display timecodes. A range can contain both preset and spatial scenes. Spatial
thumbnails expose `spatial_preview`; preset thumbnails retain slot records.
Layout is measured at the authored canvas, then the image is resized to the
existing 640-pixel inspection width. `spatial_preview.canvas` and box coordinates
remain in the authored canvas; `image_dimensions` reports the thumbnail size.
Use `--inline` to include image bytes in the JSON response.

An inspection of a project containing spatial scenes always renders fresh thumbnails into a
new directory under `moviestar/inspect-frames`. This avoids stale assets, captions,
or shared definitions without introducing an asset or rendered-clip cache.
Preset-only projects keep their existing inspection cache. Isolated preset
windows in a spatial project also plan without creating assets and stage shape
masks/ASS files only for rendering. One browser session serves a
spatial inspection batch; its complete directory is published after every frame
and normal browser shutdown succeed. Failures remove partial batches and preserve
previous artifacts. Screenshot conversion and platform annotation are staged
before replacing an existing destination. These commands write no spec revision.

Both commands support dry-run plans without launching Chrome, decoding assets,
or creating output directories. Runtime asset, CSS, and measured overflow errors
can still reject rendering. At the exact project end, frame selection uses the
last global output sample, even if that sample belongs to the previous scene.
Transitions and project-edge fades in spatial projects use the same layered
still-frame path, including preset participants. Overlapping internal transition
windows still return an explicit JSON error; use `watch` or `export` for those
cases. `model layout` remains the labeled-box and draft-placeholder view.

## Inspecting a spatial transition at one moment

The existing frame, layout, preview, screenshot, and inspect commands support
`dissolve`, `dip-black`, and `dip-white` between spatial and/or preset scenes,
plus opening and closing fades, in projects containing spatial layouts.
There is no new command or saved object. Preset-only projects retain their
existing screenshot/inspect renderer and cache behavior.
The existing timeline still determines the cut, transition window, pacing,
source handles, and result time. At exact project end, transition selection uses
the last global output sample, which can fall before the final scene begins.

During a supported transition, `frame.kind` is `"transition"`. Unlike an ordinary
single-scene frame, this frame contains `layers` instead of a root `children`
array. Each layer has its scene ID/index, role, weight, and the ordinary owned
scene `frame`, including stable child paths, resolved media positions, captions,
and motion. `transitions` describes the authored windows and sampled progress;
`color_weights` records any black/white contribution. Ordinary frame responses
retain their existing shape outside transition windows.

A preset participant has `frame.kind: "preset"`, empty `children`, a native
`preset_plan`, and its sampled `preset_overlays`. It remains a preset, with no
editable spatial elements or new saved definitions. Its video, framing, camera,
mask/border, motion, and caption pixels use the existing FFmpeg preset renderer.
Layer reports identify `renderer: "preset_ffmpeg"`; slot paths are read-only
`[scene_id, "slots", slot_role]` and overlay paths use the overlay ID. A preset
without a saved scene ID uses the explicit positional identity `preset:index`.
Spatial scene and child identities retain their existing behavior.

Preset slot rectangles come from the native layout plan. Preset text rectangles
carry `geometry_source: "preset_overlay_estimate"`, `geometry_is: "estimated"`,
and a warning diagnostic. Their labels say `estimated`; they do not claim
browser-measured glyphs or wrapping. Spatial text retains exact browser metrics.
`--canvas` replans preset geometry and camera crops without saving; two-up roles
adapt to portrait/landscape while inspection paths retain the saved slot roles.

For a preset participant, all eligible live caption recipes refresh before
selecting active cues. A timeline edit can move a cue into a sample where the
old cache was empty. If refresh fails, `stale_caption_track` addresses the active
cue or `[scene_id, "captions", track]` when no cached cue is active. Frame and
layout inspection return this diagnostic; preview, screenshot, and inspect
reject rendering and preserve previous artifacts. Frozen recipes keep their
saved cues. A spatial-only frame still refreshes only explicitly placed tracks.

Dissolves extend each scene's footage through the existing handle mapping.
For spatial participants, component motion and captions hold their owning
scene's edge during handles. Preset camera, layout motion, and captions retain
the native renderer's handle behavior, described in `preset_plan` and `preset_overlays`.
Dips need no footage handles. An invisible dip layer is described at its owning
edge without inventing media outside its authored range. Missing content,
insufficient handles, and scene-local reservation/overflow errors still block
rendering. A zero-weight layer remains inspectable and must be renderable,
matching the video renderer's scene-level validation. Placed live caption tracks
from both trees refresh in memory, without saving a project revision or adding
implicit captions or audio.

Rendered views blend the full scene composites, including text, images, captions,
and video. Opening and closing fades apply after the internal blend, in the same
order as video export. PNG screenshots and model previews share pixels and
measured geometry; H.264 exports have normal codec/color rounding differences.
`spatial_preview` and `layout` flatten measured boxes with `scene_id`,
`scene_role`, `transition_weight`, and `layer_index`; their stable `path` and
per-scene DOM order remain unchanged. The reports also retain layer layout rules,
scene clocks, media, and reservations. No cross-scene collision warning is added:
layering the two scene trees is the purpose of a transition.

The labeled PNG draws both trees' measured guides at full visibility on a neutral
background. Cyan/magenta outlines, stable paths, role/weight labels, and a
transition heading keep the layout inspectable even at a full dip to black.
Reserved targets retain dashed guides. These guides describe layout; they are
not faded source pixels. The JSON still carries exact text wrapping and geometry
from each original tree. Labeled outputs from `model layout` and preview's
`--layout-out` use the same measured data. Layout inspection needs no available
media files and can still show draft diagnostics.

A command-owned browser serves all participating layers. Inspection borrows its
batch's existing session. Outputs are staged until layer rendering, guide
creation, blending, and normal owned-browser shutdown succeed; failures retain
prior artifacts. Dry-runs validate frame plans without starting Chrome, decoding
media, or creating output directories. An inspect dry-run includes contributing
scene IDs, roles, weights, and color/window state for each transition sample.
Inspection images are resized after measuring at the authored canvas.

Still rendering deliberately rejects multiple overlapping internal transition windows.
`watch` and `export` continue to support their existing video transition path.
These limits do not change scene duration or silently substitute one scene for a
complete blended frame. A single internal transition may overlap opening/closing
fades; those edge effects are included in the still description and pixels.

## Reserved regions and intentional overlap

A scene can reserve the box of an element or component occurrence for captions,
a title, or another protected part of the design. Add `reserved_regions` to its
scene-owned `layout`:

```json
{
  "reserved_regions": [
    {"id": "captions", "target": ["caption_band"], "allow": [["background_video"]]}
  ],
  "children": []
}
```

This is a layout fragment: supply the named `caption_band` and `background_video`
children in the actual scene. Paths contain stable element/instance IDs from the
scene root, omitting the scene ID. Nested targets work too, such as
`["speaker_card", "caption_band"]`. Region IDs are unique within one scene.
The target owns its subtree; its ancestors provide layout context and do not
intrude. Each `allow` path explicitly permits that occurrence and its descendants
to overlap this region. For example, full-frame footage may intentionally sit
behind a caption band while a separate logo must stay out. Other regions keep
their own allowances. Layouts without reservations retain unrestricted layering.

Reservations follow the target's measured box after responsive rules and
scene-relative motion. They add no invisible spacer, move no elements, and do
not change scene time. To leave room even between caption cues, use a caption
or wrapper with an explicit size. An unrelated box that enters a reserved region
returns `reserved_region_overlap`, its full occurrence path, the region ID and
path, intersection rectangle, and sampled result time. A fully transparent box,
off-screen area, or area clipped by an ancestor does not intrude. Touching edges
are allowed. Checks describe rectangular layout occupancy, not visible glyph
silhouettes, rounded corners, z-order occlusion, or burned-in graphics in footage.
An empty or transparent reserved target still reserves its box; an empty box or
one fully outside the canvas reports `unresolved_reserved_region_geometry`.

`model layout` returns `reserved_regions` with resolved rectangles, allowances,
and overlaps. It still produces a labeled PNG when collisions exist, marking
reservations with dashed guides so an agent can inspect and repair the draft.
For scenes with reservations, measured boxes also include `visible_rect` from
Chrome's intersection measurement and `occupies_layout` for effective opacity.
Rendered previews, screenshot, inspect, watch, and export use the same check;
a collision is a blocking render error. Video checks each output frame, so a
collision halfway through movement prevents publication of an incomplete movie.
An inspection or preview checks only the requested samples, not every possible
moment. Dry-runs validate references and authored rules without measuring Chrome
geometry; they do not certify that a layout is collision-free.

Reservations save and reload with the scene layout. Use `model apply`, or edit
just the region list with a request file for `model edit`:

```json
{
  "op": "instance.customize",
  "target": {"occurrence_path": ["scene_id"]},
  "property": "layout.reserved_regions",
  "value": [{"id": "captions", "target": ["caption_band"], "allow": [["background_video"]]}]
}
```

The normal `--dry-run`, project revision, and undo behavior applies. Set the
list to `[]` to remove reservations. Reordering siblings or renaming a component
display name does not change paths. Missing target/allow paths remain saveable
and produce `unknown_reserved_region_target` draft diagnostics. A shared edit
that removes a previously referenced occurrence fails atomically; update the
affected reservations first. Reservations belong to the scene and can address
reusable component internals without changing the component definition.

## Measured layout view

`model layout` uses the same expanded scene and result time as `model frame`.
It returns browser-measured `x`, `y`, `width`, and `height` for every stable
occurrence path, text line rectangles, the resolved CSS values, and DOM order.
`--canvas` changes only the measurement size; the existing timeline still
determines which scene and source times are active. `--out` writes a PNG with
labeled boxes and placeholders for video and images. Text is measured before
being hidden in that labeled view, so labels cannot change its line breaks.
Without `--out`, the command returns JSON only.

The current subset covers CSS Grid, flex, positioned children, gaps, padding,
explicit and constrained sizes, alignment, overflow, aspect ratio, background
color, borders, opacity, and basic text styling. Properties use snake_case or
CSS hyphen spelling; `columns`/`rows` are aliases for
`grid-template-columns`/`grid-template-rows`. Numeric lengths are pixels;
aspect ratios, grid line numbers, and other unitless CSS values retain their
numbers (for example, `"width": 100, "aspect_ratio": 2` gives a 100×50 box).
The requested canvas fixes the outer scene size; root width and height rules
are rejected.
Unsupported or unsafe values return an addressable error rather than a guessed
box. Nodes default to relative positioning as containing blocks for their
positioned children; explicit `position: static` uses normal CSS ancestry. Zero-size
boxes appear as `unresolved_geometry` diagnostics. Image and video intrinsic
sizes are not used in this placeholder view; give them a size, aspect ratio,
or a parent layout rule that determines their box.

Local measurement needs Node.js 22 or newer and Chrome or
`chrome-headless-shell`. MovieStar searches common executable names and the
macOS Chrome application; set `MOVIESTAR_CHROME_PATH` to a specific executable
when needed. The command does not download a browser or write a project
revision. In a container where Chrome cannot use its sandbox, set
`MOVIESTAR_CHROME_NO_SANDBOX=1`; the CI job uses that explicit setting.
Browser startup allows 30 seconds for the debugging port, then up to 5 seconds
for page discovery. Transient connection, HTTP, and incomplete-response failures
are retried during discovery with bounded requests; rendering itself is not
retried. Persistent startup failures return an error with the last failure and
available Chrome stderr. The overall browser process retains its 60-second bound. The owned browser is
stopped before its temporary profile is removed; cleanup preserves the primary
startup or rendering error if one occurred.
Video rendering uses the same local Chrome, Node, and FFmpeg prerequisites.

## Responsive canvas rules

One saved arrangement can adapt to portrait, landscape, square, or numeric canvas
constraints. Add `format_rules` to a scene's `layout`, an element, or a component
instance. The rules below change a two-column scene into a stack in portrait:

```json
{
  "display": "grid",
  "columns": "1fr 2fr",
  "gap": 24,
  "format_rules": [
    {
      "id": "portrait-stack",
      "when": {"orientation": "portrait"},
      "layout": {"columns": "1fr", "rows": "auto 1fr auto"}
    },
    {
      "id": "compact-spacing",
      "when": {"max_width": 600},
      "layout": {"gap": 12}
    }
  ],
  "children": []
}
```

Rules on nodes inside a component definition are shared with every linked use.
For example, put a portrait rule on a component's grid child to stack its internal
contents. A rule on the instance controls its outer box. A component definition
itself has no rendered box; rules there return an error identifying the child or
instance target to use instead. Rule IDs are stable, non-empty, and unique within
their owning node or scene layout.

`when` combines all supplied conditions with **and**. It accepts:

- `orientation`: `portrait` means height > width, `landscape` means width > height,
  and `square` means equal dimensions.
- `min_width`, `max_width`, `min_height`, `max_height`: inclusive canvas pixel bounds.
- `min_aspect_ratio`, `max_aspect_ratio`: inclusive positive width/height ratios.

Rules always match the requested **output canvas**, including rules deep inside
components. They are not container queries. Bounds are numbers, not CSS strings;
unknown predicates and inverted bounds are rejected. Rules can change only
`layout` and `style`, using the same supported CSS properties as base rules.
They cannot change content bindings, source ranges, scene timing, or audio.
To switch arrangements cleanly, override the affected grid rows/columns or sizing
properties explicitly; properties not mentioned in a rule retain their base value.

Precedence is resolved per CSS property:

1. Base layout and style.
2. Matching format rules. The highest integer `priority` wins; its default is 0.
3. An occurrence customization of an inherited node, authored with
   `instance.customize`. That local value wins in every format until reset.

Different matching rules can set different properties. Equal-priority rules
setting the same normalized value are compatible. Conflicting values at the
highest matching priority produce `ambiguous_format_rule`, listing the occurrence,
property, and rule IDs. Rule order does not break ties. Increase a rule's priority,
make its predicate disjoint, or supply a local customization. A higher-priority
rule or local customization resolves lower-priority conflicts for that property.
CSS aliases such as `columns` and `grid_template_columns` identify the same
property for precedence and conflict checks. Overlapping shorthands are expanded
before selecting winners: `gap` assigns `row-gap` and `column-gap`; `grid_area`,
`grid_row`, and `grid_column` assign the corresponding grid start/end longhands.
For example, equally ranked `gap: 24` and `row_gap: 8` conflict on `row-gap` in
either rule order. Raising the row rule's priority selects an 8px row gap while
retaining the shorthand's 24px column gap. Identical values remain compatible.

Inspection reports these effective longhand names in the resolved style and
`rule_sources`. Grid start/end properties can also be authored directly as
`grid_row_start`, `grid_row_end`, `grid_column_start`, and `grid_column_end`.
Fixed values and math functions such as `calc()` retain their CSS meaning.
Substitution functions (`var()`, `env()`, or `attr()`) inside these shorthands
require explicit longhand declarations, so unresolved multi-value substitutions
cannot be guessed during expansion.

Editing a scene-owned base property or using `component.update` edits the base
layer; matching rules still apply. Resetting an inherited occurrence customization
restores the base/format cascade. Saving a customized occurrence as a separate
component bakes its unconditional choices into the new definition, removing
conflicting assignments for those properties from its copied format rules.
When only part of a shorthand overlaps, its unaffected assignments are retained
as longhands. A local `row_gap: 4` therefore remains 4px after saving a component
whose portrait rule sets `gap: 24`, while the column gap still responds to that rule.
Other properties keep responding to the canvas, and the original definition is
unchanged.

Author rules through the existing `model dump` → edit → `model apply` file loop.
They survive save/reload and participate in the normal revision and undo path.
`model layout --canvas WIDTHxHEIGHT` and `model preview --canvas WIDTHxHEIGHT`
select rules without modifying the saved document. Local `export --canvas` and
composition `watch --canvas` select the same output canvas without saving a
revision. Use separate output paths and `--review-report` to retain independent
portrait/landscape evidence; see [review evidence](review-evidence.md).
Both inspection views expose
`scene_layout` for the scene, and each measured box includes `matched_format_rules`
and a per-property `rule_sources` map identifying `base`, `format_rule`, or
`local_customization`. `model frame` remains the temporal tree before canvas
selection; it retains the rules for the layout stage.

On an ambiguous property, layout inspection reports the conflict and shows
provisional base geometry marked `ambiguous` in its provenance. Rendered preview
rejects the ambiguity before touching an existing output. Caption wrapping and
overflow are measured after applying the selected format. Scene duration, media
source times, active caption cues, and audio routing are unchanged by the canvas.

## Rendered frame preview

`model preview` renders a single PNG at a global result time. FFmpeg decodes the
video positions selected by `model frame`; Chrome paints text, shapes, and local
images and measures each video's visibility through foreground graphics and
clipping. FFmpeg combines those graphics with the source frames. Nested component
backgrounds, stacking order, rounded clips, and group opacity follow the browser's
paint. This does not use DOM order as a substitute for paint order.

`--layout-out` saves a labeled view from that exact measured scene. Both views
keep the same element rectangles and text wrapping. The JSON response reports
the frame's bindings and clocks, measured boxes, source positions, and the media
rectangles sampled by FFmpeg. Video sampling rectangles are snapped to output
pixels; browser masks retain the clipping at fractional parent edges.
FFmpeg uses bilinear video sampling. Sharp resampled video edges can differ from
Chrome's image sampling; the browser reference verifies paint composition, not
pixel-identical video resampling.

Video and image elements use the content box inside their border and padding.
`style.object_fit` accepts CSS `fill` (the default), `contain`, `cover`, `none`,
and `scale-down`, centered in that box. Letterboxes remain transparent to the
element's background. Images retain their alpha; this slice requires opaque video.
A shorter video is transparent after its bound range ends and never loops.
At a position between source timestamps, preview selects the frame already on
screen, including the final frame's display interval. Variable frame rates use
presentation timestamps. Static-positioned video and images paint in their own
measured content boxes, keeping the authored background visible through padding
and image transparency. Alpha video is detected using both pixel format and
stream metadata, including WebM's `alpha_mode` tag.
Local image paths are relative to the project root, including when the command
runs from a subdirectory. Media must have layout rules determining its box;
preview does not infer layout size from intrinsic media dimensions.

Missing required inputs or assets in the selected scene block preview with a
path-addressed error. Optional empty media remain transparent. Alpha video
returns an explicit unsupported error in this slice. Unplaced draft
definitions do not block a complete scene. The command needs the same Chrome and
Node setup as layout inspection, plus FFmpeg/ffprobe. Output paths must be distinct
PNG files in existing directories and cannot overwrite a project asset. Asset or
paint failures preserve an existing preview, and no project revision is written.

`model preview` supports transitions and project-edge fades in spatial projects,
including preset participants. Multiple overlapping internal transitions require
`watch` or `export`. See [transition-frame inspection](#inspecting-a-spatial-transition-at-one-moment)
for the layered response and inspection behavior.

## Video watch and export

```sh
moviestar export --dry-run --out movie.mp4
moviestar export --out movie.mp4
moviestar watch --from 0:00:01.000 --to 0:00:03.000 --out watch.mp4
```

With no `--source`, a project containing spatial scenes uses the spatial video
path. Every structured frame uses the temporal compiler and the same measured
browser/FFmpeg frame renderer as `model preview`. Responsive layout and element
or component motion resolve at each frame. Sampling follows the global output
frame grid, including scene boundaries between frames. Preset clips in a mixed
project share that grid and keep footage, motion, and overlays aligned with their
first global sample; fractional cuts add no extra frames. A scene window with
no representable output frame returns an addressed error rather than adding an
extra frame. `--preview` uses the existing 480p encoder profile after layout at
the authored canvas; `--fast` reports that composition requires re-encoding.
`--video-encoder`, loudness reporting/mastering, source join fades, and the saved
audio mix use the existing encoding/audio helpers.

The composition's slots own footage-scene duration, pacing, and routed source
audio; slot-free spatial scenes use their explicit duration instead. Audio slices retain their full authored duration even when a fractional
scene cut yields a shorter video frame sequence. Placing a video twice in a
visual tree does not route its audio twice.
Visual bindings do not inherit legacy slot camera/framing effects; the spatial
node owns its fitting and visual motion. Scenes without a spatial tree retain
the preset renderer and its overlays/captions. A structured scene renders
captions only through an explicit caption element, including nested components.
Placed live tracks are checked for stale cues before rendering.

Dissolve and dip-to-black/white transitions reuse the existing transition
resolver, source-handle planner, and FFmpeg compositor. Structured scene layers
render their own footage handles at the owning scene's edge source speed.
Motion and caption state hold the owning scene's endpoint during those handles.
Every placed video binding also needs sufficient asset handles; insufficient
footage returns `insufficient_spatial_transition_handle` with its occurrence
path. The existing timeline-slot handle checks remain in force. Optional video
that ended before the scene boundary stays transparent. Opening and closing
black/white fades apply to the complete composition. Visual transitions do not
crossfade or duplicate source audio.

A partial watch includes any transition context needed around its range, renders
that context from an origin on the global output frame grid through the same
compositor, then selects the requested frames. Audio retains its exact requested
result-time window, independently of video sampling. This keeps a watch
inside a dissolve or dip consistent with the corresponding export frames.
When a dip cut falls between output frames, its fade still uses the authored
cut time: the first incoming frame includes the elapsed fraction of the fade,
matching the screenshot rather than restarting at full black or white.

Dry-run reports `spatial_render_plan` with scene IDs, frame counts, result ranges,
and temporary PNG-sequence inputs, plus scene encoding/concat/finish commands
and audio routes. It validates the model, layout rules, timeline, and audio plan
without starting Chrome, decoding assets, encoding, or writing temporary files.
Per-frame glyph overflow and media availability are runtime checks and may still
reject a real render. The real MP4 is staged until all scene frames, encoding,
audio mixing, and mastering succeed. Failures preserve an existing destination;
outputs cannot overwrite a project media asset. Rendering writes no spec revision.

Watch and export lazily start one command-owned browser worker for all selected
structured scenes, including transition handles. Each frame resolves layout,
captions, motion, and media selection from its current input. The worker retains
one successful base image, visibility-mask set, and measured report, limited to
64 MiB including the report. An identical resolved visual request reuses this
paint while source video frames are still decoded and composed at the current
time. Only the two unused root clocks and output locations are excluded from
identity; CSS declaration order, captions/active words, images, crop, dimensions,
reservations, and scene paths remain part of it. Motion, raster video, reference
and debug views, and unknown request fields bypass reuse. A miss rebuilds the
page and resets the viewport. Reports are copied per frame; errors are never
cached. Reuse is discarded on failure or shutdown, and a dead worker cannot
serve a hit. The worker closes before clip concatenation and final publication.
A failed request closes the session and aborts the movie without replaying the
frame. Dry-run and preset-only windows launch no browser worker.

Video generation calls the shared frame renderer for each spatial frame and
streams RGB pixels directly into FFmpeg. The producer waits for each frame write;
FFmpeg's raw input queue holds one packet. Ordinary video pixels go directly
from the decoder to the compositor without a source or output PNG sequence.
Dry-run plans describe this input as `frame_input` with `transport: pipe`,
`format: rgb24`, and `queue_frames: 1`.
One command-owned media session reuses source metadata and up to five forward
video decoders, with independent clocks
for separate occurrences. Backward requests and large forward jumps seek again;
least-recently-used decoders close before replacements open. Static decoded
images use a job-local temporary cache limited to 64 MiB. All handles and cached
images are discarded on completion, failure, or cancellation. Rotated,
anamorphic, and non-8-bit sources retain the established FFmpeg decode path for pixel parity.
PyAV before 18.1 also retains reference video decoding, preserving Python 3.10 support;
forward decoder reuse requires PyAV 18.1 or newer. Source metadata and static
images remain job-owned on both paths. Compatibility decoding, motion/raster
assets, preset frames, and transition layers can still use temporary PNGs for
the current frame; these do not accumulate into a movie-length sequence.
Browser paint planes remain PNGs. Decoder references, Chrome, and encoder
lookahead add native memory beyond the bounded Python frame handoff. Resource
checks for four/five 4K H.264 sources at 1080p/4K output live under
`experiments/spatial_stream_performance`; the queue size is not a total RAM budget.
Export throughput has not been validated against release performance budgets.
Overlapping internal transition inspection and real-content/performance
acceptance remain separate work before release.

### Incremental export

Full-length local x264 exports automatically reuse verified video clips for
spatial scenes with hard cuts and eligible two-up and picture-in-picture
presets. Keep the workspace
between edits. The first export can store up to 2 GiB of private video in
`moviestar/.cache/`. Use `--no-scene-cache` to skip cache reads and writes
for one export, or set `MOVIESTAR_SCENE_CACHE_BYTES=0` to disable reuse
across commands. Neither option deletes existing clips.

```sh
moviestar export --dry-run
moviestar export --out first.mp4
# Change one on-screen name, then export again in the same workspace.
moviestar export --out revised.mp4
# Optional independent render of that same revision.
moviestar export --no-scene-cache --out reference.mp4
```

The first run stores verified video clips. Later exports can skip drawing and
encoding unchanged clips. Each run assembles a new movie and processes the
audio again. A change in a shared style or cue can affect multiple scenes.
The [revision benchmark](../experiments/spatial_export_cache/README.md)
measures first exports, unchanged repeats and one-word edits separately.

Full local spatial and supported preset exports and their dry runs include `scene_cache` in JSON
unless you specify `--no-scene-cache`.
Dry runs report `would_enable` or `would_bypass` without reading the cache or
checking runtime fingerprints. Real runs report `enabled` or `bypassed`, a
`reason` for bypass, clip counts `reused` and `rendered`, and a list of
`rendered_scene_ids`. A scene with speed changes may span several clips.
Transitions, mixed layouts, plans needing a finishing pass and encoders other
than x264 bypass reuse. A zero budget takes precedence and reports `disabled`.
Automatic reuse does not apply to preview, review, watch, source or Cloud
exports.

### Two-up and picture-in-picture presets

Check eligibility with a dry run, then export twice in the same workspace.

```sh
moviestar export --dry-run --out first.mp4
moviestar export --out first.mp4
# Edit a title, then export again.
moviestar export --out revised.mp4
```

Automatic preset reuse requires at least two clips, all using two-up or
picture-in-picture layouts, with hard cuts on output frames. Use a full-size
x264 export without animated cameras, spoken-word highlighting, audio mix
edits, mastering or `--fast`. The local clip verifier needs PyAV (included
in the spatial extra). Preset rendering does not launch a browser.

The first export encodes silent clips and joins their video directly.
The next export can reuse unchanged clips, including after a title edit.
A title spanning a cut affects both clips. Audio is assembled from the
original sources every time. The encoding and audio paths differ from an
ordinary export, so the files can differ in size, pixels and audio samples.
For better compression, preset exports allow B-frames when every clip has
at least three frames. A one- or two-frame clip changes the decoder's timing,
so its presence disables B-frames across the whole export. Crossing that
threshold can invalidate all previously cached clips. Moviestar checks
decode order and presentation timestamps at every join before replacing
the output.

Use `--no-scene-cache` to keep the ordinary preset path. If the final video
fails the join timing check, Moviestar retries once with the ordinary encoder
and reports `verification_failed`. It checks the inputs before and after the
retry. If they changed, the previous output stays intact.

Use `--experimental-scene-cache` for explicit bypass warnings. Other layouts and single
clips report `non_spatial_composition`. For supported layouts, check for
`unsupported_mode`, `unsupported_encoder` or `unsupported_plan` to see
why the requested export bypassed reuse.

With that flag, a source export reports `source_export` and zero intermediate
clips. Explicit requests warn on stderr for bypasses unless you use `--quiet`
or set `MOVIESTAR_QUIET=1`. Automatic decisions appear only in JSON.

Moviestar checks referenced files again before replacing the output, even
when every clip was reused. It rechecks the renderer only when saving new
clips. If that check times out after a mix of hits and misses, the export
keeps the reuse counts and reports `write_skipped_reason` as
`unverified_environment`. The new clips are left out of the cache.

### Automatic expiration

A full local export checks for clips unused for 14 days, including clips
from other projects. Each successful reuse restarts that clip's clock.
Returning to an expired scene rebuilds it from the sources. A busy clip is
skipped until a later export. There is no background process. If you stop
exporting, no cleanup runs.

Moviestar keeps a private index of cache paths and directory identities in
`~/.cache/moviestar/scene-stores-v1/` (or under `MOVIESTAR_CACHE_HOME`).
The index contains no footage. An older project joins on its next full
local export. No drive scan is needed. Dry runs, preview, review, fast,
Cloud and `--no-scene-cache` exports skip cleanup, as does a zero cache budget.
Expiration applies only to the private clips and their manifests. Source
media, project edits and exported movies are untouched.

### Cleaning private scene video

Moviestar reserves `moviestar/.cache/scene-video/v1/` for disposable video-only
intermediates. Keep finished videos outside
`moviestar/.cache/`. Local media and JSON output commands reject paths there,
including symbolic links into the cache. Use original media or a finished
export as input to `moviestar load`. Cached clips can disappear during eviction
or cleanup.

To check the cache size and remove only these intermediates, run

```sh
moviestar clean --scene-cache --dry-run
moviestar clean --scene-cache --force
```

The preview reports `files_count` and `bytes_count` including manifests and
abandoned partial writes. It skips partial writes still in progress.
Cleanup refuses active or unsafe entries. Try again after any active export
finishes. `--clips` is a separate target that deletes generated outputs in
`moviestar-clips/`. Neither command changes the edit.

Cached video can contain private footage. Exclude the directory from backups
and transfers. The local store writes its own Git ignore rule. Share and upload
commands reject its files. The default budget for committed video and manifests
is 2 GiB per workspace. `MOVIESTAR_SCENE_CACHE_BYTES` specifies an integer
byte limit. Zero disables cache reads and writes without deleting existing files.

## Element and component motion

Add a `motion` object to an element or a component **instance**, including one
inside a reusable definition. Definitions themselves and the scene layout have
no motion target; place a group instance if you want to move a whole scene tree.
The stable occurrence path identifies the target. A component's entire subtree
moves together, and a child's own motion composes with its ancestors:

```json
{
  "instance_id": "speaker",
  "definition_id": "SpeakerCard",
  "motion": {
    "translate_x": [{ "at": 0, "value": "-100%" }, { "at": 1, "value": "0%" }],
    "translate_y": [{ "at": 0, "value": 0 }, { "at": 1, "value": 24 }],
    "scale": [{ "at": 0, "value": 0.8 }, { "at": 1, "value": 1 }],
    "opacity": [{ "at": 0, "value": 0 }, { "at": 0.5, "value": 1 }]
  }
}
```

Each property has an independent, non-empty track of `{ "at", "value" }`
keyframes, each with an optional `easing` field. `at` is a non-negative numeric
**scene-relative result time in seconds**. Times must strictly increase. Values interpolate between keys using
the starting key's optional `easing`, hold the first value before the first key,
and hold the last value after the last key. A one-key track is constant.
Omitted properties use translation
zero, scale one, opacity one, and rotation zero. Rotation defaults to a centered
pivot when a `rotate` track is present. An empty `motion` object has no effect.
Keyframes past the scene end are allowed; a shortened scene samples the portion
that still exists. There is no automatic retiming of these visual tracks.

### Easing a move, zoom, or fade

Each keyframe may specify `easing`: `linear` (the default), `ease-in` (start
slowly), `ease-out` (finish slowly), or `ease-in-out` (start and finish slowly).
It controls the interval **from that key to the next one**, independently for
each property. For example, this name tag slides in gently, then leaves at a
constant speed:

```json
{
  "motion": {
    "translate_x": [
      {"at": 0, "value": "-100%", "easing": "ease-out"},
      {"at": 1, "value": "0%"},
      {"at": 3, "value": "-100%"}
    ]
  }
}
```

The names use the standard [CSS easing curves](https://www.w3.org/TR/css-easing-1/#cubic-bezier-easing-functions):
`ease-in` is cubic-bezier(0.42, 0, 1, 1), `ease-out` is
cubic-bezier(0, 0, 0.58, 1), and `ease-in-out` is
cubic-bezier(0.42, 0, 0.58, 1). The engine evaluates them on the canonical
scene-result clock for inspection, rendered output and native preview. This
also works on `media_motion` pan/zoom/fade/rotation tracks. There is no independent
browser animation clock.

Omitted easing remains linear, including in existing projects. Easing on the
last key (or a one-key track) is valid but has no following interval to affect.
Unknown names, nulls and custom curves reject at the addressed key before a
revision is saved, including in `--dry-run`. Edit the whole track with the
existing `motion.KEY` or `media_motion.KEY` operations; saved layouts,
component variations, local overrides, resets and undo retain its easing.
Shortening/reordering scenes and source speed changes keep the existing scene
clock rules: easing does not automatically retime animations or move sound.

### Stretch width and height independently

Add positive `scale_x` and `scale_y` factor tracks to `motion` or `media_motion`.
For example, this name tag grows wider while keeping the same height:

```json
{"motion":{"scale_x":[{"at":0,"value":0.6,"easing":"ease-out"},{"at":1,"value":1.3}]}}
```

Each omitted axis factor is one. The factors **multiply** the existing uniform
`scale`: `scale: 2`, `scale_x: 1.5`, `scale_y: 0.5` means three times the base
width and unchanged base height. Uniform-only projects keep their previous
sampled JSON and rendering behavior. Values and their combined factors must be
finite and strictly positive; zero, negative factors and unit strings reject.

Scaling stays anchored at the top-left. Rotation happens around its own pivot
first, then horizontal/vertical scaling, then parent-axis translation. Nested
rotations and stretches compose as affine transforms. Layout and text wrapping
stay unchanged: the whole element, including text, padding, borders and media,
is stretched. To stretch just a background, target its shape child. On
`media_motion`, only the picture stretches within its fixed clipped viewport.

The new tracks use the same scene clock, easing, local/shared edits, resets,
saved layouts, explicit `scene.retime_motion`, dry-run and undo. Inspection and
native preview report transformed corner quads and axis-aligned bounds, as for
rotation. Verify the intermediate poses in each output format.

### Rotate a card or the picture inside its frame

Use `rotate` for finite numeric **degrees**, positive clockwise. For example,
this card settles from a slight tilt around its center:

```json
{
  "motion": {
    "rotate": [{"at": 0, "value": -12, "easing": "ease-out"}, {"at": 1, "value": 0}],
    "rotate_origin_x": [{"at": 0, "value": "50%"}],
    "rotate_origin_y": [{"at": 0, "value": "50%"}]
  }
}
```

Each origin is an independent pixel/percentage keyframe track using the same
clock and easing rules. Omitted origins are `"50%"`; use `0` / `0` for the top-left
corner. Percentages resolve against the untransformed border box after responsive
layout. On `media_motion`, they resolve against the fixed media content viewport:
`{"media_motion":{"rotate":[{"at":0,"value":-5},{"at":1,"value":5}]}}`
turns the picture inside that viewport while its frame stays in place. Ancestor
clips, rounded corners, opacity, and media fitting still apply.

Angles interpolate literally: `0` to `720` makes two clockwise turns, while
`350` to `10` turns backwards through 340 degrees. Use `350` to `370` for a short
clockwise crossing. Strings such as `"12deg"` and 3D rotation axes reject.
Rotation happens around its own pivot, then uniform scaling happens around the
existing top-left origin, then translation happens in the parent's axes.
Ancestors compose outside that transform. Adding rotation zero leaves existing
scale/translation geometry unchanged; authoring only origins in `motion`
introduces no element transform. All three tracks support shared components, local overrides,
variations, resets, saved layouts, undo, and explicit `scene.retime_motion`.

### Motion coordinates and sampling

Translation values are finite CSS pixel numbers, `"24px"`, or `"-100%"`.
Every value in a given translation track must use the same unit (numbers and
`px` strings can mix). Percentages refer to the target's own **base border
box**, after responsive layout. Positive x moves right; positive y moves down.
Scale is a finite positive uniform factor around the box's top-left corner.
Opacity is a finite factor from zero to one, multiplied by the resolved
`style.opacity`; nested opacities multiply. Use opacity zero to hide a target.
These transforms use normal CSS stacking contexts and ancestor overflow clips.
They do not move siblings, change text wrapping, or change the base layout.
Translated, scaled, or rotated targets use the normal spatial
`position: relative` default or an explicit non-static position; `position: static` is rejected for animated
targets because transforming it would change its descendants' containing block.
Fixed-position descendants of translated/scaled/rotated targets are also
rejected; use absolute positioning inside the component. Opacity-only tracks can fade a static
target without introducing a transform. Geometric motion also requires a
transformable box: non-replaced `display: inline`, `contents`, `table-column`,
and `table-column-group` targets return an addressed error. Use `block` or
`inline-block` when moving, scaling, or rotating that target. Inline text can
still fade, and a flex/grid item that CSS blockifies can move normally.

Visual motion uses `scene_time_s`, so it keeps advancing while source footage
is held and is unaffected by source playback speed. It restarts at each scene's
zero, even when the scene is later reordered. Source decoding, caption cue
selection, and audio continue using their existing clocks. The exact project
end still samples the last output frame, including for motion.

`model layout --at ...` and `model preview --at ...` sample these tracks at the
same time. Every measured box reports `base_rect` before any motion, and `rect`
after its own and its ancestors' motion. These are geometric border boxes;
`rect` can extend outside an ancestor clip or the canvas and does not claim to
be a segmentation of visible pixels. Text line rectangles use transformed
coordinates. Rotated or independently scaled targets and their descendants additionally report a
`quad`: the four transformed border corners in original top-left, top-right,
bottom-right, bottom-left order. Media boxes include `content_quad` and, for
`media_motion`, `camera_quad`. Existing `rect` / `content_rect` / `camera_rect`
fields remain axis-aligned bounds, including when those bounds exceed a clip.
Animated boxes also report their sampled `motion`; all boxes
report `effective_opacity`, including ancestors. Labeled PNGs show the same
transformed boxes, while rendered PNGs include the assets. Compare snapshots
before, during, and after a move to inspect intermediate positions. Automated
interval-wide collision checking is not part of this slice.

Use the existing `instance.customize`, `component.update`, and `instance.reset`
operations with `property: "motion.translate_x"` (or another track
name, such as `motion.rotate` or `motion.rotate_origin_x`) and the keyframe
array as `value`. This replaces that whole track. Local occurrence tracks take precedence over shared tracks and survive saving a
component variation. To remove a track from a direct scene node, reset that
property; an empty motion object is a no-op. Persistence, dry-run conflict
checks, revisions, and undo use the existing model editing path.

For moving video subtrees, FFmpeg decodes the exact selected source frame and
Chrome paints that still with the subtree's transforms. This keeps resampling,
text, images, opacity, and clips in the same coordinate system. Stationary video
continues through the existing browser-mask/FFmpeg composition path, including
when moving graphics overlap it. Both paths report the sampled media rectangle.
Authored rotation keeps local media fitting at zero degrees too, avoiding
rounding changes as a turn crosses zero. Rotation uses the existing export and
scene transition renderers.
3D rotation, user-defined easing curves, and transcript-triggered
motion are not supported by these tracks.

## Fit animations after changing scene length

Shortening a scene normally clips its animation; it does not change the saved
keyframes. After changing the scene length, explicitly fit its visual motion
with one `model edit` request:

```json
{
  "op": "scene.retime_motion",
  "target": {"scene_id": "interview"},
  "from_duration_s": 6,
  "expected_state_id": "COPY_CURRENT_MODEL_STATE_ID"
}
```

```bash
moviestar composition model inspect interview
moviestar composition model edit retime.json --dry-run
moviestar composition model edit retime.json
moviestar undo
```

`from_duration_s` is the original scene's **result** duration in finite positive
seconds. The destination is the selected scene's current resolved result
duration, including source speed changes and holds. If it is now three seconds,
every effective `motion` and `media_motion` key time is multiplied by 3/6.
A key at 2 seconds moves to 1; a key at 6 moves to 3. Values, units and outgoing
easing stay the same. Each interval takes the same fraction of the new scene
length, including entrances, pauses and exits.

This applies once to every effective track in the scene's element/component tree,
including nested/shared components and locally added elements. Inherited
tracks become scene-local whole-track overrides; shared definitions, saved
layouts and other scenes do not change. Later shared edits to those overridden
tracks remain hidden until their override is reset. A ratio of one, a scene
without motion, or an unchanged zero-time constant track adds no override.
The edit does not alter the current scene length, source selections/pacing,
caption clocks, audio placement or music mixing.

The `retiming` report includes `from_duration_s`, `to_duration_s`, `time_scale`
and each changed track's `occurrence_path`, `property`, `from_times_s` and
`to_times_s`. Dry-run returns the same planned impact without writing; one saved
change creates one undo revision. No-op fits create no revision. Include `expected_state_id` from inspect
so retrying an already-applied request is rejected instead of scaling twice.
Without that guard, repeating the operation applies its ratio again.

Keyframes beyond the original scene end stay proportionally beyond the new
end; this operation preserves their authored intent rather than clamping them.
It does not shift motion to match a source trim's in-point, bind movement to
spoken words, or retime legacy `scenes motion` camera/pacing instructions.
Invalid original durations, unknown scene targets, blocking customization
conflicts, and scaling that collapses/overflows key times reject atomically.
Preview the beginning, middle and last output frame in both target formats.

## Timed caption elements

Active caption glyphs must fit even when the authored box has zero width.
Inspection still reports `caption_overflow` for such text, including under a
scaled or rotated ancestor; preview rejects it before replacing either output
artifact.
Overflow is checked in untransformed layout coordinates with a one-layout-pixel
tolerance, so shrinking or growing a component cannot hide overflowing text.
The rendered pose and inspection glyph rectangles retain the authored motion.

Generate a caption track with `moviestar captions generate`, or import cues with
`moviestar captions import`. Place it in a structured scene with an element:

```json
{
  "id": "subtitles",
  "type": "caption",
  "content": {"track": "captions"},
  "layout": {
    "position": "absolute", "left": "8%", "right": "8%", "bottom": 24,
    "height": 96, "padding": 12
  },
  "style": {
    "font_size": 28, "line_height": 1.3, "color": "#ffffff",
    "text_align": "center", "background_color": "#13263a"
  }
}
```

The element uses cues from that track on the existing **result clock**. Cue
intervals include their start and exclude their end; at the exact project end,
the usual last-output-frame sampling applies. Gaps have no text. Overlapping
cues appear on separate lines, ordered by start time then cue ID. Authored line
breaks remain; Chrome also wraps to the element's available width.

Omitting `content` selects the default `captions` track. An explicit
`{"empty": true}` binding leaves the element empty. A reusable component can
declare an input such as `{"name": "subtitles", "type": "caption"}` and use
`{"input": "subtitles"}` on its caption element. Bind that input with
`{"track": "captions"}` or forward it through another component as usual.
Different instances can select different tracks.

Placement and typography come from the **element's layout and style**. The
legacy cue's position and style preset are not applied by this caption path.
Spoken-word highlighting uses the track's word timing with the element's own
layout and typography. Existing preset scenes keep their existing caption renderer.
Transcript data, project settings, and caption tracks do not inject a caption
layer into a structured scene without an element. Each authored occurrence
renders once. An empty caption keeps its authored box and background, allowing
a reserved region to stay in place as speech changes.

`model frame`, `model layout`, `model preview`, spatial `screenshot`, and thumbnail
`inspect` refresh live caption recipes
in memory using the existing derivation pipeline after timeline edits. They do
not write cue caches or revisions. Frozen/imported tracks keep their stored
result-time cues. Direct Python callers of `compile_spatial_frame` supply a spec
with current cue records, as with other compiler inputs.

For word highlighting, generate with `captions generate --highlight spoken-word`
or bind a word-timed imported/frozen track. The optional style properties below
work on the caption element or inherit through its containing components:

```json
{
  "highlight_mode": "auto", "highlight_color": "#65ffb2",
  "stroke_color": "#101010", "stroke_width": 2
}
```

`highlight_mode` accepts `auto` (default, follow the cue), `spoken-word` (require
word timing), or `none` (whole-cue text). A local style or matching format rule
can override an inherited mode/color. Without an element/component color, a
highlighted cue uses its stored color, falling back to `#ffe94a`. Numeric stroke
widths are pixels. Backgrounds, padding, wrapping, opacity and motion use the
normal layout/style rules; changing the active word changes color without
reflowing the line. Parent motion carries the entire caption, including strokes
and highlights. Labeled layout views hide glyph fills and strokes.

Word intervals are half-open on the result clock. Gaps and zero-duration words
do not light up; overlapping intervals are trimmed to the preceding word's end
and clipped to the cue. Literal whitespace and Unicode text are preserved.
Highlighting requires matching text and word tokens; otherwise inspection
reports `invalid_caption_tokens` for that occurrence and preview/export fail
with a request to regenerate or correct both text and tokens. Explicit `none`
allows whole-cue display without valid word timing. Structured scenes use this
same DOM timing in inspection, native preview and export; preset ASS captions
retain their existing timing and renderer.

Before encoding, export and rendered watch/preview validate **every placed
highlighted cue in the requested range**, including cues late in a long edit.
This enumerates cue ranges and expanded occurrences rather than sampling a few
frames. The check honors scene attachment/clipping, repeated components, and
the effective highlight mode from the current canvas's format/style rules.
Transition context needed to render the requested window is checked too.
Unused tracks and cues outside the rendered range do not block that render.

Use `moviestar export --dry-run --out final.mp4` to check without encoding.
`overlays set FILE --dry-run`, `spec --edit FILE --dry-run`, and
`composition model apply FILE --dry-run` also check highlighted-caption intent
before saving. Explicit highlighted records must have valid word tokens even
when currently unplaced; incomplete component bindings and unused plain-text
tracks remain valid drafts. A later canvas change can activate different rules
and is checked again at render time. Spec-only drafts without source metadata
defer placement checks until their timeline resolves; explicitly highlighted
records still require valid tokens.

Failures return `invalid_caption_tokens` diagnostics identifying each affected
cue/track, occurrence path, field or token index, and resolved result-time range
where available. Fix cue text and tokens together: each token contains one word
(with its punctuation), matching the displayed text, and finite non-negative
start/end times. Reversed intervals are invalid. Supported zero-duration gaps,
chronological scheduling, overlap trimming and cue clipping remain unchanged;
no words are silently removed and no speech timing is invented. Plain text with
effective `highlight_mode: none` does not require word tokens.

This is a caption-content check, not a guarantee of geometry, glyph fit, media
availability, editorial quality, or every possible runtime failure. Rejected
writes leave the saved project and undo history intact, and rejected renders
preserve the previous output.

Inspection reports `caption.track`, `caption.text`, `caption.visible`, and active
`caption.cues` with IDs and result-time bounds. Measured caption boxes also expose
`text_lines`, `overflow`, and `caption_words` (cue/word identity, active state,
computed color and measured glyph bounds). Resolved cues expose `highlight_mode`,
`active_word`, `word_spans` and clipped `word_windows` when word timing exists. The rendered and labeled views measure the same
active text before labels hide it. Give the region sufficient height for its
font, line height, and padding; one- and two-line cues can then share a stable box.

Unknown tracks produce `unknown_caption_track`; a known recipe with no cues is
an empty region. A live recipe that cannot refresh produces `stale_caption_track`
only where that track is placed. Text outside its content box produces an
addressed `caption_overflow`, even with `overflow: hidden`. Layout inspection
returns that diagnostic and its measured lines; rendered preview fails and
preserves any prior artifact. Enlarge the region or reduce the font size before
rendering again. Unplaced tracks do not add layers or block a scene.

`composition model layout` exposes the measured `diagnostics` at the response
top level as well as under `layout`; `frame.diagnostics` describes the earlier,
unmeasured frame. Caption boxes expose `overflow_details`: content, DOM glyph
range and stroke-expanded bounds in untransformed canvas pixels; per-edge
overflow amounts; the unchanged 1 px tolerance; and the stroke's contribution.
The computed CSS line height is retained; `line_height_px` is `null` for
`normal`, whose numeric pixel value the browser does not expose there.
These are DOM range measurements with CSS stroke expansion, not a scan of ink
pixels. The diagnostic includes suggestions and the same explanation appears
in native preview and rendered errors. Rendered preview/export errors also
retain the measured diagnostic in their JSON `diagnostics` array.

An ample outer box alone does not ensure that a font fits its line box. If
glyphs extend above the content area, increase `line_height`; a stroke expands
each glyph edge by half `stroke_width`. For example a 3 px stroke can turn a
fitting edge into 1.5 px overflow. Adjust the authored style or region explicitly;
measurement never shrinks the font or changes timing automatically.

## Editing a linked use

Put one edit request in a JSON file and preview its impact before saving:

```sh
moviestar composition model edit change.json --dry-run
moviestar composition model edit change.json
moviestar composition model inspect scene_a
moviestar undo
```

For example, this changes one nested element in one scene while its component
definition remains shared:

```json
{"op":"instance.customize",
 "target":{"occurrence_path":["scene_a","listeners_a","left_video"]},
 "property":"style.border_color","value":"#1E90FF"}
```

Occurrence paths come from `model inspect`; IDs remain stable when siblings are
reordered or the component is renamed. Local changes are stored on the nearest
scene-owned instance as ID-addressed `customizations`, then replayed over the
current shared definition. A shared style or layout change reaches uses without
a local choice for that property. Use `instance.reset` with the same target and
property to inherit again.

Structural requests use `instance.child_insert` with a parent occurrence path,
`child` node, and optional `after_id`; `instance.child_remove` and
`instance.child_move` target a child path. Omitting `after_id` places a child
first. `instance.reset` without a property resets the targeted child subtree,
including its nested local edits. Shared `component.update`,
`component.child_insert`, `component.child_remove`, and `component.child_move`
target a definition ID plus an optional child ID or ID path. Removing a shared
child that has local edits, or an anchor used by a local move, returns every
affected occurrence as `customization_conflict` and writes nothing. Reset that
local choice or save a separate component variation first.

`component.save_variation` copies the effective component structure to a new
definition ID; `relink_source: true` moves only the source scene instance to
that new definition. `instance.duplicate` creates a new scene occurrence ID;
`input.bind` changes one scene-owned instance's input; `component.rename`
changes the display name without changing its ID. `component.delete` and
`asset.delete` reject referenced definitions or image assets, including uses in
unplaced drafts. Each content-changing edit saves one project revision, and a request
may include `expected_state_id` from `model inspect` to reject a stale edit.
The state ID fingerprints the current editable spec and changes even when the
undo journal is full. Identity treats numerically equal integral floats and
integers alike (`1.0` and `1`, including `-0.0` and `0`). Nested values follow
the same rule. Booleans remain distinct from numbers, integers keep their full
precision, and fractional values retain the JSON precision of the parsed Python
float. Values changed by a lossy JavaScript conversion, including large integers
outside its safe range, remain content changes. Nonfinite values are rejected.

This normalization is used only for identity. It does not rewrite authored
source times, layouts, saved specs, or undo entries. Applying an equivalent
numeric document retains its state ID and adds no undo entry; the apply still
saves the incoming document's authored numeric representation. The dry run
reports before and after state IDs, affected scenes, changed occurrence paths,
and created definition IDs without writing the spec.

State IDs computed with the previous numeric spelling rules can change once
when upgrading, including projects with default `0.0` values. IDs whose numbers
already had the canonical spelling stay unchanged. Reinspect the project before
reusing `expected_state_id`, and restart an existing preview session after
upgrading. Historical preview labels keep their original IDs; neither saved
history nor project/media identities are migrated. Undo restoring prior content
returns that content's current state ID, while preview requests retain their
own fresh request IDs.

An omitted range uses the source's full recorded duration. Missing or invalid
media appears in diagnostics without making the document unreadable. The frame
result is structural and temporal; `model layout` adds measured boxes and an
optional labeled PNG without changing the frame's media mapping.
At the exact project end, `frame` samples the last output-grid frame and reports
that timestamp as `sample_time_s` alongside the requested `result_time_s`.
At a time inside a supported transition, `frame` returns named scene layers and
transition state. Multiple overlapping internal windows remain an explicit error.
Scenes may use explicit duration with empty slots as described above.
Local editing of an inherited nested instance's input
bindings still requires editing its enclosing definition or applying a complete
spatial document; `input.bind` currently targets scene-owned instances. Input
declaration changes remain separate contract work.

Replacing the timeline with `moviestar scenes set` retains visual trees for
scene IDs that remain and removes trees owned by deleted scenes in the same
undoable revision. If moving a scene's start leaves a previously aligned spatial
video element from the same footage on its earlier source range, `scenes set`
(including `--dry-run`) emits a structured `spatial_video_source_out_of_sync`
warning with realignment guidance while leaving independently timed cutaways
and end-only trims unflagged.


## Media framing inside components

Put framing on the video/image element, including elements inside reusable
components. `style.object_fit` supports `fill`, `contain`, `cover`, `none`, and
`scale-down`. `style.object_position` uses CSS positions: percentages, lengths,
physical keywords (`left top`), edge offsets (`right 10px bottom 5px`), and CSS
math (`calc(100% - 10px) 50%`). Its default is `50% 50%`. Percentages distribute
the free space after fitting; with `cover`, that space is negative and positions
the crop. An explicit `inherit` follows the containing component's CSS value.
Matching format rules and local overrides use the ordinary style cascade.

```json
{
  "id": "speaker", "type": "video", "content": {"input": "clip"},
  "layout": {"width": "100%", "height": "100%", "padding": "6px 10px"},
  "style": {
    "object_fit": "cover", "object_position": "25% 50%",
    "border_width": 4, "border_style": "solid", "border_color": "#ffe000",
    "border_radius": 24, "background_color": "#183848"
  }
}
```

The media paints inside the content box, after padding and borders. Rounded
clipping follows that box; border/background paint remains visible outside it.
Image alpha and `contain` letterboxing reveal the authored background. Background
images remain ordinary image elements placed behind their siblings. Media framing
uses the same result/source clocks as before; changing a crop does not change
which frame or audio is selected.

Measured media boxes expose `media_box.object_fit`, `media_box.object_position`
(the computed CSS value), and `media_box.content_rect` on the output canvas.
Rendered inspection also reports the fitted video plane rectangle in `media`.
Native stage snapshots report the actual live media content rectangle and crop,
so an agent can verify that framing reached the new playable revision. A media
box needs positive content width/height; enlarge it or reduce padding/borders
if they consume the entire box.

This static framing path does not add camera pan/zoom tracks or translate legacy
slot camera settings into structured elements. Existing preset framing keeps its
read-only compatibility adapter.

## Camera pan and zoom inside a fixed frame

A video or image element can have `media_motion` tracks alongside its ordinary
`motion`. `motion` moves/scales/rotates the whole element, including its padding
and border. `media_motion` moves/scales/rotates its pixels inside the fixed content
viewport; the element's layout, border, rounded clipping and siblings stay put.
The two motions compose, so an entire framed component can move while its
picture zooms or rotates independently.

```json
{
  "id": "speaker", "type": "video", "content": {"input": "clip"},
  "layout": {"width": "100%", "height": "100%", "padding": 8},
  "style": {
    "object_fit": "cover", "object_position": "50% 50%",
    "border_width": 4, "border_style": "solid", "border_color": "#65ffb2",
    "border_radius": 24, "background_color": "#183848"
  },
  "media_motion": {
    "scale": [{"at": 0, "value": 1}, {"at": 5, "value": 1.4}],
    "translate_x": [{"at": 0, "value": "0%"}, {"at": 5, "value": "-20%"}],
    "translate_y": [{"at": 0, "value": "0%"}, {"at": 5, "value": "-20%"}]
  }
}
```

This is a centered 1× → 1.4× zoom over five scene-result seconds. Uniform scale
uses the content viewport's top-left origin. To keep its center fixed, translate
each axis by `-(scale - 1) / 2 * 100%` at each scale key. A pan moves media left
for negative x and up for negative y. For example, keep scale 1.5 and y at -25%,
and move x from -10% to -40% to pan across the picture. Panning or zooming out
may deliberately expose the element's background; there is no automatic crop
clamping or subject tracking.

The source is fitted and positioned using `object_fit` and `object_position`
first. Motion then transforms the complete fitted source, including portions
outside the viewport; it does not transform an already-cropped screenshot.
Pixels remain clipped to the authored content edge and rounded corners.
`contain`, `cover`, `fill`, `none` and `scale-down` retain their ordinary fitting
semantics. Image alpha reveals the authored background. `media_motion.opacity`
can fade the picture while leaving its border/background visible.

Tracks use the same validation, optional named easing and endpoint holds as
`motion`. Translation accepts finite pixels or viewport percentages; scale is
finite and positive, and opacity is 0–1. Rotation uses numeric clockwise degrees
and `rotate_origin_x` / `rotate_origin_y` pivot tracks in viewport pixels or
percentages. Defaults are zero translation/rotation, scale one, opacity one,
and a centered rotation pivot. The clock is scene-relative **result time**, not source
seconds or project time. Reusing a component in another scene starts its motion
on that scene's clock. Keyframes beyond the scene end stay authored and do not
stretch the scene. Media motion does not change footage selection, pacing,
source audio or caption timing.

Put `media_motion` on video/image children in reusable definitions. Existing
`component.update`, `instance.customize` and `instance.reset` operations accept
properties such as `media_motion.scale` and `media_motion.translate_x`. Local
tracks override the shared track; other occurrences keep shared edits. Saving
an arrangement preserves these tracks and opens its content inputs in the usual
way. To remove media motion entirely, remove the `media_motion` object through
`spec --edit`; undo restores the previous complete edit. Component instances,
text/shapes, definition roots and scene roots do not accept `media_motion`.
A media viewport needs a positioned containing block; the default relative
position works, while `position: static` returns an addressed error.

Inspection without assets reports sampled `media_motion`, the stationary
`media_box.content_rect` and the transformed **content coordinate box** in
`media_box.camera_rect`. The latter is not the fitted source's visible bounds;
cover/contain may extend beyond or inside that coordinate box. Rendered
inspection's `media` array reports fitted video-plane rectangles. Labeled layout
views show the sampled media zoom and a cyan dashed camera coordinate box.
Rotation additionally reports ordered `content_quad` / `camera_quad` corners;
the rectangle fields remain axis-aligned bounds. Native snapshots expose the
same camera box and inner opacity, so a correct outer rectangle alone cannot
pass the preview readiness checks.

Native preview retains its existing source-clock/window/profile restrictions.
This path does not apply legacy slot camera records to a structured tree; the
structured element owns its source fitting and media motion.
