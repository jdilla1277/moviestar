"""Internal dependency keys for full, hard-cut spatial exports.

Planning only. No cache storage or CLI side effects. Call after caption refresh
and validation, with the same resolved timeline used for frame selection.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from hashlib import sha256
from pathlib import Path

from moviestar.json_identity import canonical_digest
from moviestar.native_caption_reuse import file_stamp
from moviestar.resolved import ResolvedProject, resolve_overlays
from moviestar.spatial_clip_environment import renderer_fingerprint
from moviestar.spatial_layout import prepare_layout_frame
from moviestar.spatial_model import compile_spatial_scene_frame, expand_spatial_scene
from moviestar.spatial_video import _frame_window, _walk
from moviestar.spec import parse_timecode_string
from moviestar.timecodes import TIMING_EPSILON_S


def eligible_for_reuse(
    *, local_cache_requested: bool, budget_bytes: int, command: str,
    from_s: float, to_s: float | None, preview: bool, review: bool,
    render_size: tuple[int, int] | None, stream_copy_scenes: bool,
    needs_finish: bool, video_encoder: str,
) -> bool:
    """Stream-copy is also available for watch and previews. Exclude both."""
    return (
        local_cache_requested and budget_bytes > 0
        and command == "export" and from_s == 0 and to_s is None
        and not preview and not review and render_size is None
        and stream_copy_scenes and not needs_finish and video_encoder == "x264"
    )


@dataclass
class ExportInputs:
    """Recheck the observed inputs without hashing large recordings twice."""

    environment: str | None = None
    stamps: dict[Path, list] = field(default_factory=dict)

    def unchanged(self, project: Path) -> bool:
        try:
            return (self.environment is not None
                    and self.environment == renderer_fingerprint(project)
                    and all(file_stamp(path) == stamp for path, stamp in self.stamps.items()))
        except OSError:
            return False


def plan_export_keys(
    *, artifacts: dict, project_root: Path, timeline: ResolvedProject,
    local_cache_requested: bool, budget_bytes: int, command: str,
    from_s: float, to_s: float | None, preview: bool, review: bool,
    render_size: tuple[int, int] | None, needs_finish: bool, dry_run: bool,
    inputs: ExportInputs | None = None,
) -> tuple[str, ...] | None:
    """Build candidate identities only after the ordinary export preflight."""
    if dry_run or not eligible_for_reuse(
        local_cache_requested=local_cache_requested, budget_bytes=budget_bytes,
        command=command, from_s=from_s, to_s=to_s, preview=preview, review=review,
        render_size=render_size, needs_finish=needs_finish,
        stream_copy_scenes=artifacts["stream_copy_scenes"],
        video_encoder=artifacts["video_encoder"],
    ):
        return None
    environment = renderer_fingerprint(project_root / "moviestar")
    if not environment:
        return None
    return clip_keys(
        artifacts["spatial_spec"], artifacts["spatial_project"], timeline,
        artifacts["render_plans"], project_root=project_root, environment=environment, inputs=inputs,
    )


def _file_digest(path: Path) -> str:
    result = sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def _track_file(path: Path, files: dict) -> str:
    if path not in files:
        if not path.is_file():
            raise ValueError("Missing spatial input")
        files[path] = (file_stamp(path), _file_digest(path))
    return files[path][1]


def _caption_tracks(spec, timeline):
    """Index the same resolved records used by spatial_model._place_captions."""
    tracks = {}
    for record in resolve_overlays(timeline, spec.get("overlays", [])).records:
        if record.get("kind") not in {"manual", "caption"}:
            continue
        start = parse_timecode_string(record["from"], "caption.from")
        end = parse_timecode_string(record["to"], "caption.to")
        tracks.setdefault(record["track"], []).append((start, end, record))
    for cues in tracks.values():
        cues.sort(key=lambda cue: (cue[0], cue[2]["id"]))
    return tracks


def _caption_slice(cues, first_sample, last_sample):
    # A manual-only track hides even a styled empty box. Adding a caption
    # elsewhere can change this clip without changing any overlapping cues.
    return {
        "hide_when_empty": bool(cues) and all(r["kind"] == "manual" for _, _, r in cues),
        "records": [r for left, right, r in cues if left <= last_sample and right > first_sample],
    }


def _caption_time(span, frame, fps):
    # Match compile_spatial_scene_frame and its endpoint clamp. The encoded
    # clip can extend past a fractional cut, beyond the final sample.
    at = round(span.scene_start_s + (frame / fps - span.scene_start_s), 12)
    if abs(at - span.scene_start_s) <= TIMING_EPSILON_S:
        return span.scene_start_s
    return max(span.scene_start_s, min(at, span.scene_end_s - 0.000001))


def _scene_inputs(spec, span, timeline, sources, durations, project_root, files):
    expanded = expand_spatial_scene(spec, span.scene_id)
    assets = {}
    referenced = set()
    for node in _walk(expanded["children"]):
        kind = node.get("type")
        content = node.get("content") or {}
        if kind == "caption" and not content.get("empty"):
            referenced.add(content.get("track", "captions"))
        if kind not in {"video", "image"} or not content:
            continue
        name = content["asset_id"]
        value = sources[name] if kind == "video" else spec["spatial"]["assets"][name]["path"]
        # Keep the authored path so file_stamp can also detect retargeted
        # symlinks between planning and publication.
        path = project_root / Path(value).expanduser()
        assets[(kind, name)] = (_track_file(path, files), durations[name] if kind == "video" else None)

    # Named faces are resolved after style inheritance. Use the same data
    # URIs as the browser, without folding this frame's active cues into
    # every segment in the scene. System fallback belongs to the environment.
    frame = compile_spatial_scene_frame(
        spec, timeline, span.scene_index, 0.0, source_durations=durations,
    )
    # Track each resolved file before the URI cache is consulted. Keep
    # private paths out of the prepared browser document.
    font_hashes = []
    prepared = prepare_layout_frame(
        frame, timeline.canvas, project_root=project_root,
        on_font=lambda path: font_hashes.append(_track_file(path, files)),
    )
    faces = [(f["family"], f["weight"], f["url"].digest) for f in prepared["fonts"]]
    # A tick just before a pacing boundary can round into the next clip.
    # The frame compiler still looks up the preceding span at that tick.
    pacing = [(part.start_s, part.end_s, [asdict(slot) for slot in part.slots])
              for part in timeline.spans if part.scene_index == span.scene_index]
    return canonical_digest([expanded, sorted(assets.items()), faces, font_hashes, pacing]), referenced


def clip_keys(
    spec: dict, project: dict, timeline: ResolvedProject, plans: list[dict],
    *, project_root: Path, environment: str | None, inputs: ExportInputs | None = None,
) -> tuple[str, ...] | None:
    """Return keys in render order, or None if any identity is uncertain.

    The caller must supply a verified renderer fingerprint, never user input.
    A clip is a pacing segment, so several keys may belong to one scene.
    """
    if not environment or not plans or len(plans) != len(timeline.spans):
        return None
    sources = {source["id"]: source["path"] for source in spec["sources"]}
    durations = {source["id"]: source["duration"]["seconds"] for source in project["sources"]}
    tracks = _caption_tracks(spec, timeline)
    files = {}
    scenes = {}
    keys = []
    try:
        for plan, span in zip(plans, timeline.spans, strict=True):
            if (span.scene_id != plan["scene"]["id"]
                    or span.scene_index != plan["scene_window"]["index"]
                    or span.start_s != plan["result_start_s"] or span.end_s != plan["result_end_s"]):
                return None
            if span.scene_id not in scenes:
                scenes[span.scene_id] = _scene_inputs(
                    spec, span, timeline, sources, durations, project_root, files,
                )
            scene, referenced = scenes[span.scene_id]
            first, count = _frame_window(plan)
            fps = plan["output_fps"]
            first_sample = _caption_time(span, first, fps)
            last_sample = _caption_time(span, first + count - 1, fps)
            slots = plan["scene"]["slots"]
            keys.append(canonical_digest({
                "schema": "spatial-video-v1",
                "environment": environment,
                "scene": scene,
                "bounds": (span.scene_start_s, span.scene_end_s),
                "carrier": slots[0] if slots else None,
                "segment": (span.start_s, span.end_s),
                "grid": (first, count, fps, first / fps - span.start_s),
                "canvas": (timeline.canvas, plan["canvas_tuple"], plan.get("raster_canvas")),
                "captions": {
                    track: _caption_slice(tracks.get(track, []), first_sample, last_sample)
                    for track in referenced
                },
            }))
        if any(file_stamp(path) != stamp for path, (stamp, _) in files.items()):
            return None
    except (KeyError, OSError, ValueError):
        return None
    if inputs is not None:
        inputs.environment = environment
        inputs.stamps = {path: stamp for path, (stamp, _) in files.items()}
    return tuple(keys)
