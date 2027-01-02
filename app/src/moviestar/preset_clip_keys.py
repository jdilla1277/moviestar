"""Opt-in reuse for frame-aligned multi-video presets rendered by FFmpeg."""

from pathlib import Path

from moviestar.frame_grid import is_frame_aligned
from moviestar.json_identity import canonical_digest
from moviestar.spatial_clip_keys import _track_file


def supported_layouts(plans: list[dict]) -> bool:
    return len(plans) >= 2 and all(
        plan["scene"]["layout"]["preset"] in {"two-up", "picture-in-picture"}
        for plan in plans
    )


def can_copy(plans: list[dict]) -> bool:
    """Only admit whole output frames. Never round a cut to enable reuse."""
    if not supported_layouts(plans):
        return False
    fps = plans[0]["output_fps"]
    canvas = plans[0]["canvas_tuple"]
    if not fps or any(n <= 0 or n % 2 for n in canvas):
        return False
    for plan in plans:
        if (plan.get("spatial_render") or plan.get("animated_camera_slots")
                or plan["canvas_tuple"] != canvas or plan["output_fps"] != fps
                or (plan.get("overlay_context") or {}).get("highlight_ass")
                or not all(is_frame_aligned(plan[t], fps) for t in ("result_start_s", "result_end_s"))
                or round(plan["video_duration"] * fps) < 1):
            return False
    return True


def clip_keys(artifacts, inputs):
    """Hash the actual per-clip filter graph, media, masks and drawtext faces.

    The last argument is a scratch destination. Audio is routed separately
    from the original sources on every assembly, including all-hit exports.
    """
    files = {}
    keys = []
    for plan, row in zip(artifacts["render_plans"], artifacts["scene_render_commands"], strict=True):
        command = row["command"][:-1]
        paths = [Path(command[i + 1]) for i, arg in enumerate(command) if arg == "-i"]
        paths.extend(Path(overlay["font"]["path"]) for overlay in plan["overlay_plans"] or ())
        hashes = [_track_file(path, files) for path in paths]
        keys.append(canonical_digest(["preset-video-v1", inputs.environment, command, hashes]))
    inputs.stamps = {path: stamp for path, (stamp, _) in files.items()}
    return keys if inputs.files_unchanged() else None
