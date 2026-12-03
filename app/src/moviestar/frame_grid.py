"""Native frame admission and non-mutating scene-authoring advice."""
from math import ceil, floor

from moviestar.timecodes import format_timecode


def is_frame_aligned(seconds: float, fps: float) -> bool:
    # This is the existing native admission tolerance, in frames, not seconds.
    return abs(seconds * fps - round(seconds * fps)) <= 1e-6


def frame_ceiling(seconds: float, fps: float) -> int:
    """Address an output sample with the same roundoff rule as admission.

    This only selects a discrete output-frame index. Authored clocks remain
    unchanged, and genuinely off-grid boundaries retain ceiling semantics.
    """
    return round(seconds * fps) if is_frame_aligned(seconds, fps) else ceil(seconds * fps)


def frame_floor(seconds: float, fps: float) -> int:
    return round(seconds * fps) if is_frame_aligned(seconds, fps) else floor(seconds * fps)


def scene_boundary_warnings(timeline) -> list[dict]:
    warnings = []
    for span in timeline.spans:
        # Pacing segments are not additional authored scene boundaries.
        if span.end_s != span.scene_end_s or is_frame_aligned(span.end_s, timeline.output_fps):
            continue
        # Rounding a short first scene to zero would suggest an empty scene.
        frame = max(round(span.end_s * timeline.output_fps),
                    frame_floor(span.scene_start_s, timeline.output_fps) + 1)
        warnings.append({
            'code': 'native_scene_boundary_off_grid', 'severity': 'warning',
            'scene_id': span.scene_id, 'scene': span.scene_name,
            'boundary': 'end', 'clock': 'result', 'seconds': span.end_s,
            'fps': timeline.output_fps,
            'suggested': format_timecode(frame / timeline.output_fps, timeline.output_fps, precision=12),
            'message': f"Scene {span.scene_name!r} ends between output frames at "
                       f"{span.end_s}s ({timeline.output_fps} fps). Native preview cannot "
                       "cross this boundary. Use rendered preview, or explicitly adjust "
                       "scene durations to place this result boundary on the suggested frame. "
                       "No timing was changed.",
        })
    return warnings
