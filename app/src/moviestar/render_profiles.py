"""Delivery settings independent of the project's authored geometry."""

import math

REVIEW_PROFILE_NAME = "review-720p"
REVIEW_LONG_EDGE = 1280
REVIEW_SHORT_EDGE = 720
PREVIEW_HEIGHT = 480

# Pad odd authored dimensions consistently with full H.264 exports, then fit
# inside an orientation-aware box. min(input, limit) prevents upscaling.
REVIEW_VIDEO_FILTER = (
    "pad=ceil(iw/2)*2:ceil(ih/2)*2,"
    f"scale=w='if(gte(iw,ih),min(iw,{REVIEW_LONG_EDGE}),min(iw,{REVIEW_SHORT_EDGE}))':"
    f"h='if(gte(iw,ih),min(ih,{REVIEW_SHORT_EDGE}),min(ih,{REVIEW_LONG_EDGE}))':"
    "force_original_aspect_ratio=decrease:force_divisible_by=2"
)


def review_direct_raster_size(logical_width: int, logical_height: int) -> tuple[int, int] | None:
    """Return exact even target dimensions for direct-raster --review, or None to fall back.

    Matches ``REVIEW_VIDEO_FILTER`` (orientation-aware 1280x720 box, ``upscale=False``,
    divisible by 2) and falls back whenever the target would exceed the logical canvas
    (for example odd-sized canvases that require padding before scaling).
    """
    if logical_width <= 0 or logical_height <= 0:
        return None
    pw = logical_width + (logical_width % 2)
    ph = logical_height + (logical_height % 2)
    box_w = min(pw, REVIEW_LONG_EDGE) if pw >= ph else min(pw, REVIEW_SHORT_EDGE)
    box_h = min(ph, REVIEW_SHORT_EDGE) if pw >= ph else min(ph, REVIEW_LONG_EDGE)
    ow, oh = box_w, box_h
    if ow * ph > oh * pw:
        ow = max(2, int(oh * pw / ph))
        if ow % 2:
            ow += 1
        if ow > box_w:
            ow -= 2
    elif ow * ph < oh * pw:
        oh = max(2, int(ow * ph / pw))
        if oh % 2:
            oh += 1
        if oh > box_h:
            oh -= 2
    if ow < 2 or oh < 2 or ow % 2 or oh % 2 or ow > logical_width or oh > logical_height:
        return None
    return (ow, oh)


def preview_direct_raster_size(logical_width: int, logical_height: int) -> tuple[int, int] | None:
    """Return exact even (width, 480) dimensions for direct-raster --preview, or None to fall back.

    Matches FFmpeg ``scale=-2:480`` while never upscaling canvases shorter than 480px
    or exceeding the logical canvas width.
    """
    if logical_width <= 0 or logical_height < PREVIEW_HEIGHT:
        return None
    ow = max(2, int(math.floor((logical_width * PREVIEW_HEIGHT / logical_height) / 2.0 + 0.5)) * 2)
    if ow < 2 or ow % 2 or ow > logical_width:
        return None
    return (ow, PREVIEW_HEIGHT)


def review_video_settings(encoder: str) -> dict:
    if encoder == "x264":
        return {"encoder": encoder, "codec": "libx264", "preset": "fast",
                "crf": 23, "pixel_format": "yuv420p"}
    if encoder == "videotoolbox":
        return {"encoder": encoder, "codec": "h264_videotoolbox",
                "target_bitrate": "4M", "profile": "high", "pixel_format": "yuv420p"}
    raise ValueError(f"Unknown review-profile video encoder: {encoder!r}")


def review_video_args(encoder: str) -> list[str]:
    settings = review_video_settings(encoder)
    args = ["-c:v", settings["codec"]]
    if encoder == "x264":
        args += ["-preset", settings["preset"], "-crf", str(settings["crf"])]
    else:
        args += ["-b:v", settings["target_bitrate"], "-profile:v", settings["profile"]]
    return [*args, "-pix_fmt", settings["pixel_format"]]


def review_profile_receipt(
    encoder: str,
    *,
    resize_stage: str = "after_composition_and_text",
) -> dict:
    return {
        "name": REVIEW_PROFILE_NAME,
        "max_dimensions": {"long_edge": REVIEW_LONG_EDGE, "short_edge": REVIEW_SHORT_EDGE},
        "upscale": False,
        "resize_stage": resize_stage,
        "video_encoding": review_video_settings(encoder),
        "actual_dimensions": None,
    }
