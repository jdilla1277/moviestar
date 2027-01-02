"""Overlay render planning.

Turns stored overlay records (spec.json shape: string timecodes,
``position`` dict, ``style.resolved``) into renderer-ready plans:
wrapped text lines, pixel anchors, resolved font files, ffmpeg color
strings, and timing local to a render window. The ffmpeg module
consumes plans to build drawtext filter chains; the CLI consumes the
same plans for envelope reporting (fonts, estimated bounds, warnings).

Line fitting uses the selected font's HarfBuzz advances, independently of
outline ink bounds (including italic overhang). Drawtext positions single
lines via ``text_w``/``text_h``. Block bounds remain estimates for vertical
placement, effects, rotation, and renderer shaping/rasterization differences;
measurement provenance and any unsupported-font fallback are reported.
"""

from __future__ import annotations

import math
import re

from .color_names import NAMED_COLORS
from .fonts import resolve_font
from .text_metrics import TextMeasurer
from .timecodes import format_timecode, parse_timecode

DEFAULT_LINE_HEIGHT = 1.25

# ffmpeg's color parser accepts hex (0xRRGGBB) and its own name table,
# which covers the CSS names agents actually send. rgb()/rgba() forms
# are converted below.
_RGBA_RE = re.compile(
    r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)",
    re.IGNORECASE,
)
_ROTATE_RE = re.compile(r"rotate\(\s*(-?[\d.]+)\s*(deg)?\s*\)", re.IGNORECASE)
_SCALE_RE = re.compile(r"scale\(\s*([\d.]+)\s*\)", re.IGNORECASE)
_SHADOW_RE = re.compile(
    r"^\s*(-?[\d.]+)px\s+(-?[\d.]+)px(?:\s+(-?[\d.]+)px)?\s+(.+?)\s*$"
)


def ffmpeg_color(value: str, alpha: float = 1.0) -> str:
    """Convert a CSS-ish color value to an ffmpeg color string with an
    explicit alpha component."""
    value = str(value).strip()
    # Preserve the legacy ASS spelling while making it valid in drawtext too.
    if value.lower() == "grey":
        value = "gray"
    # CSS transparent is zero-alpha black, not an FFmpeg named color.
    # Multiplying by overlay/background opacity must leave it invisible.
    if value.lower() == "transparent":
        return "0x000000@0.0"
    match = _RGBA_RE.fullmatch(value)
    if value.lower().startswith(("rgb(", "rgba(")) and match is None:
        raise ValueError(f"Invalid RGB/RGBA color {value!r}.")
    if match:
        if value.lower().startswith("rgba(") != (match.group(4) is not None):
            raise ValueError(f"Invalid RGB/RGBA color {value!r}; rgb() needs three channels and rgba() needs an alpha.")
        r, g, b = (int(match.group(i)) for i in (1, 2, 3))
        if max(r, g, b) > 255:
            raise ValueError(f"RGB channels must be between 0 and 255: {value!r}.")
        if match.group(4) is not None:
            color_alpha = float(match.group(4))
            if not math.isfinite(color_alpha) or not 0 <= color_alpha <= 1:
                raise ValueError(f"RGBA alpha must be between 0 and 1: {value!r}.")
            alpha *= color_alpha
        value = f"0x{r:02x}{g:02x}{b:02x}"
    elif value.startswith("#"):
        hex_part = value[1:]
        if not re.fullmatch(r"(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", hex_part):
            raise ValueError(
                f"Invalid hex color {value!r}; use #RGB, #RRGGBB or #RRGGBBAA."
            )
        if len(hex_part) == 3:
            hex_part = "".join(ch * 2 for ch in hex_part)
        if len(hex_part) == 8:
            alpha *= int(hex_part[6:8], 16) / 255.0
            hex_part = hex_part[:6]
        value = f"0x{hex_part.lower()}"
    elif "(" in value or ")" in value:
        raise ValueError(
            f"Unsupported color syntax {value!r}; use a color name, hex, rgb() or rgba()."
        )
    elif value.lower() not in NAMED_COLORS:
        raise ValueError(f"Unknown color {value!r}; use a supported named color, hex, rgb() or rgba().")
    alpha = min(max(alpha, 0.0), 1.0)
    return f"{value}@{round(alpha, 4)}"


def validate_style_colors(resolved: dict, *, where: str = "style.resolved") -> None:
    """Reject malformed CSS colors before saving, preserving the style path."""
    colors = {key: resolved[key] for key in (
        "color", "background_color", "stroke_color", "highlight_color"
    ) if resolved.get(key) is not None}
    shadow_value = resolved.get("text_shadow")
    shadow = None
    if shadow_value is not None and str(shadow_value).strip().lower() != "none":
        shadow = _SHADOW_RE.fullmatch(str(shadow_value))
        try:
            if shadow is None or not all(math.isfinite(float(x)) for x in shadow.groups()[:3] if x is not None):
                raise ValueError("invalid shadow")
        except ValueError:
            raise ValueError(f"{where}.text_shadow: use 'Xpx Ypx [BLURpx] color' or 'none'.") from None
    if shadow:
        colors["text_shadow"] = shadow.group(4)
    for key, value in colors.items():
        try:
            ffmpeg_color(value)
        except ValueError as exc:
            raise ValueError(f"{where}.{key}: {exc}") from exc


# CSS viewport units resolve against the render canvas, so one stored
# length reads the same on 1920x1080, a 1080x1920 Short, and a 480p source.
VIEWPORT_UNITS = ("vmin", "vmax", "vw", "vh")
_LENGTH_UNITS = (*VIEWPORT_UNITS, "px", "%")


def length_px(value, canvas: tuple[int, int], axis: str, where: str) -> float:
    """Resolve a px, %, vw, vh, vmin, or vmax length to canvas pixels.

    ``axis`` picks what ``%`` measures against: ``"x"`` (width), ``"y"``
    (height), or ``"min"`` (the shorter side, for sizes such as font-size).
    """
    if isinstance(value, bool):
        raise ValueError(f"{where}: invalid length {value!r}.")
    if isinstance(value, (int, float)):
        return float(value)
    # float() after stripping the unit, as the original px/% parser did:
    # stored values such as "800 px", "+800px", and "8e2px" keep working.
    text = str(value).strip().lower()
    unit = next((u for u in _LENGTH_UNITS if text.endswith(u)), "px")
    if text.endswith(unit):
        text = text[: -len(unit)]
    try:
        number = float(text)
    except ValueError:
        raise ValueError(
            f"{where}: could not parse length {value!r}; use px, %, vw, vh, "
            "vmin, or vmax."
        ) from None
    if unit == "px":
        return number
    width, height = canvas
    extent = {
        "vw": width,
        "vh": height,
        "vmin": min(width, height),
        "vmax": max(width, height),
        "%": {"x": width, "y": height}.get(axis, min(width, height)),
    }[unit]
    return number / 100.0 * extent


def _parse_padding(value, canvas: tuple[int, int]) -> tuple[int, int]:
    """CSS-style padding shorthand -> (vertical_px, horizontal_px)."""
    if value is None:
        return (0, 0)
    # Preserve older accepted spellings such as "18 px 24 px".
    text = re.sub(r"\s+(px|vmin|vmax|vw|vh|%)", r"\1", str(value), flags=re.IGNORECASE)
    parts = text.split()
    try:
        nums = [int(round(length_px(p, canvas, "x", "padding"))) for p in parts]
    except ValueError:
        return (0, 0)
    if not nums:
        return (0, 0)
    if len(nums) == 1:
        return (nums[0], nums[0])
    return (nums[0], nums[1])


def _parse_transform(transform: str | None) -> tuple[float, float]:
    """-> (rotate_degrees, scale_factor). Input was validated to only
    contain rotate()/scale() at authoring time."""
    if not transform:
        return (0.0, 1.0)
    rotate = 0.0
    scale = 1.0
    match = _ROTATE_RE.search(transform)
    if match:
        rotate = float(match.group(1))
    match = _SCALE_RE.search(transform)
    if match:
        scale = float(match.group(1))
    return (rotate, scale)


def _wrap_text(text: str, measurer: TextMeasurer, max_width_px: float | None) -> list[str]:
    """Greedy wrap by shaped advance; keep hard breaks and whole words."""
    lines: list[str] = []
    for raw_line in text.split("\n"):
        words = raw_line.split()
        if not words:
            lines.append("")
            continue
        if max_width_px is None:
            lines.append(" ".join(words))
            continue
        current = words[0]
        for word in words[1:]:
            if measurer.measure(current + " " + word)["advance_width"] <= max_width_px:
                current += " " + word
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def _line_height_px(resolved: dict, font_size: int) -> int:
    value = resolved.get("line_height")
    if value is None:
        return int(round(font_size * DEFAULT_LINE_HEIGHT))
    text = str(value).strip()
    if text.endswith("px"):
        return int(round(float(text[:-2])))
    try:
        return int(round(float(text) * font_size))
    except ValueError:
        return int(round(font_size * DEFAULT_LINE_HEIGHT))


def _anchor_bounds(
    anchor: str,
    canvas: tuple[int, int],
    est_w: float,
    est_h: float,
    margin_x: int,
    margin_y: int,
    norm_x: float | None,
    norm_y: float | None,
) -> tuple[float, float]:
    """Top-left corner of the estimated text block for an anchor."""
    width, height = canvas
    if norm_x is not None and norm_y is not None:
        cx, cy = norm_x * width, norm_y * height
        if anchor == "center":
            return (cx - est_w / 2, cy - est_h / 2)
        x = cx - est_w / 2
        y = cy - est_h / 2
        if "left" in anchor:
            x = cx
        elif "right" in anchor:
            x = cx - est_w
        if "top" in anchor:
            y = cy
        elif "bottom" in anchor:
            y = cy - est_h
        return (x, y)
    x = (width - est_w) / 2
    y = (height - est_h) / 2
    if "left" in anchor:
        x = margin_x
    elif "right" in anchor:
        x = width - est_w - margin_x
    if "top" in anchor:
        y = margin_y
    elif "bottom" in anchor:
        y = height - est_h - margin_y
    return (x, y)


def _drawtext_xy(
    anchor: str,
    canvas: tuple[int, int],
    margin_x: int,
    margin_y: int,
    norm_x: float | None,
    norm_y: float | None,
    line_index: int,
    line_count: int,
    line_height: int,
    block_h: float,
    pad_y: int,
) -> tuple[str, str]:
    """Exact drawtext x/y expressions for one wrapped line. x uses
    text_w so horizontal placement is glyph-accurate; y distributes
    lines across the estimated block."""
    width, height = canvas
    if norm_x is not None and norm_y is not None:
        x_expr = f"{norm_x}*{width}-text_w/2"
        block_top = f"{norm_y}*{height}-{block_h / 2}"
        if "left" in anchor:
            x_expr = f"{norm_x}*{width}"
        elif "right" in anchor:
            x_expr = f"{norm_x}*{width}-text_w"
        if "top" in anchor:
            block_top = f"{norm_y}*{height}"
        elif "bottom" in anchor:
            block_top = f"{norm_y}*{height}-{block_h}"
    else:
        x_expr = "(w-text_w)/2"
        if "left" in anchor:
            x_expr = str(margin_x)
        elif "right" in anchor:
            x_expr = f"w-text_w-{margin_x}"
        block_top = f"(h-{block_h})/2"
        if "top" in anchor:
            block_top = str(margin_y)
        elif "bottom" in anchor:
            block_top = f"h-{block_h}-{margin_y}"
    line_offset = pad_y + line_index * line_height
    y_expr = f"{block_top}+{line_offset}"
    return (x_expr, y_expr)


def render_order_key(record: dict):
    return (record.get("z_index", 0), record["track"], record["id"])


def _anchor_point(
    anchor: str,
    canvas: tuple[int, int],
    margin_x: int,
    margin_y: int,
    norm_x: float | None,
    norm_y: float | None,
) -> tuple[float, float]:
    """The pixel the anchor pins to — the point libass \\pos targets."""
    width, height = canvas
    if norm_x is not None and norm_y is not None:
        return (norm_x * width, norm_y * height)
    x = width / 2
    y = height / 2
    if "left" in anchor:
        x = margin_x
    elif "right" in anchor:
        x = width - margin_x
    if "top" in anchor:
        y = margin_y
    elif "bottom" in anchor:
        y = height - margin_y
    return (x, y)


def _plan_highlight(
    record: dict,
    window_from: float,
    window_to: float,
) -> dict:
    """Build the spoken-word highlight plan for one validated overlay.

    Missing tokens are an error, not a warning: spoken-word highlighting
    without word timing fails with a fix, never
    silently renders unhighlighted.
    """
    oid = record["id"]
    tokens = record.get("tokens")
    if not tokens:
        raise ValueError(
            f"Overlay {oid!r} has highlight mode 'spoken-word' but no word "
            f"tokens. Regenerate captions from a word-timed transcript with "
            f"'moviestar captions generate --highlight spoken-word', or set "
            f"the overlay's highlight mode to 'none' via 'moviestar overlays "
            f"dump' -> 'moviestar overlays set'."
        )
    from moviestar.spatial_caption import require_caption_tokens
    require_caption_tokens(record)
    color = record.get("highlight", {}).get("color") or "#ffe94a"
    token_plans = []
    for index, token in enumerate(tokens):
        t_from = parse_timecode(token["from"])
        t_to = parse_timecode(token["to"])
        if t_to <= t_from:
            # Zero-duration tokens (a whisper-tiny artifact) become
            # gaps: the word never highlights but the cue still renders.
            continue
        if t_to <= window_from or t_from >= window_to:
            continue
        token_plans.append(
            {
                "word_index": index,
                "from_local": round(max(t_from, window_from) - window_from, 6),
                "to_local": round(min(t_to, window_to) - window_from, 6),
            }
        )
    return {"mode": "spoken-word", "color": color, "tokens": token_plans}


def _estimated_bounds_intersection(first: dict, second: dict) -> dict | None:
    """Return the strict intersection of two estimated bounds.

    Edges that only touch do not overlap, matching the half-open timing
    semantics used by overlay windows.
    """
    left = max(first["x"], second["x"])
    top = max(first["y"], second["y"])
    right = min(
        first["x"] + first["width"],
        second["x"] + second["width"],
    )
    bottom = min(
        first["y"] + first["height"],
        second["y"] + second["height"],
    )
    if left >= right or top >= bottom:
        return None
    return {
        "estimate": True,
        "x": left,
        "y": top,
        "width": right - left,
        "height": bottom - top,
    }


def _find_overlay_collisions(
    plans: list[dict], window_from: float, window_to: float
) -> list[dict]:
    """Find pairs that overlap in both result-time and estimated bounds."""
    collisions: list[dict] = []
    for index, first in enumerate(plans):
        for second in plans[index + 1:]:
            overlap_from = max(
                first["from_result"], second["from_result"], window_from
            )
            overlap_to = min(
                first["to_result"], second["to_result"], window_to
            )
            if overlap_from >= overlap_to:
                continue
            intersection = _estimated_bounds_intersection(
                first["estimated_bounds"], second["estimated_bounds"]
            )
            if intersection is None:
                continue
            overlay_ids = [first["id"], second["id"]]
            from_tc = format_timecode(overlap_from)
            to_tc = format_timecode(overlap_to)
            message = (
                f"{overlay_ids[0]} + {overlay_ids[1]}: estimated bounds "
                f"overlap by {intersection['width']}x{intersection['height']} "
                f"at ({intersection['x']}, {intersection['y']}) while both "
                f"overlays are active from {from_tc['text']} to "
                f"{to_tc['text']}. Adjust timing or position if this "
                f"stacking is not intentional."
            )
            collisions.append(
                {
                    "overlay_ids": overlay_ids,
                    "from": from_tc,
                    "to": to_tc,
                    "estimated_intersection": intersection,
                    "message": message,
                }
            )
    return collisions


def plan_overlays(
    overlays: list[dict],
    canvas: tuple[int, int],
    window_from: float,
    window_to: float,
) -> dict:
    """Build render plans for the overlays active in a result-time
    window. Timing is half-open [from, to): an overlay ending exactly
    at ``window_from`` is not active.

    Returns ``{"plans", "fonts", "warnings", "collisions"}``. Raises
    :class:`moviestar.fonts.FontResolutionError` when a style requests
    an unavailable font family.
    """
    plans: list[dict] = []
    fonts: dict[str, dict] = {}
    warnings: list[str] = []
    width, height = canvas

    for record in sorted(overlays, key=render_order_key):
        o_from = parse_timecode(record["from"])
        o_to = parse_timecode(record["to"])
        if o_to <= window_from or o_from >= window_to:
            continue

        resolved = record.get("style", {}).get("resolved", {})
        oid = record["id"]
        validate_style_colors(resolved, where=f"{oid}.style.resolved")
        if record.get("highlight", {}).get("color") is not None:
            validate_style_colors({"color": record["highlight"]["color"]}, where=f"{oid}.highlight")

        font = resolve_font(
            resolved.get("font_family", "Inter"),
            resolved.get("font_weight", "normal"),
        )
        fonts.setdefault(f"{font['family']}:{font['weight']}", font)

        rotate_deg, scale = _parse_transform(resolved.get("transform"))
        font_size = int(
            round(
                length_px(
                    resolved.get("font_size", 48), canvas, "min",
                    f"{oid}: font-size",
                )
                * scale
            )
        )

        text = record["text"]
        transform_case = str(resolved.get("text_transform") or "none").lower()
        if transform_case == "uppercase":
            text = text.upper()
        elif transform_case == "lowercase":
            text = text.lower()

        pad_y, pad_x = _parse_padding(resolved.get("padding"), canvas)
        max_width_px: float | None = None
        if resolved.get("max_width") is not None:
            max_width_px = (
                length_px(resolved["max_width"], canvas, "x", f"{oid}: max-width")
                - 2 * pad_x
            )
        measurer = TextMeasurer(font["path"], font_size)
        lines = _wrap_text(text, measurer, max_width_px)
        text_metrics = measurer.summary(lines, max_width_px)
        if measurer.reason:
            warnings.append(
                f"{oid}: font metrics unavailable ({measurer.reason}); wrapping "
                "and bounds use character estimates for the selected font."
            )
        line_height = _line_height_px(resolved, font_size)

        est_text_w = max(
            (line["advance_width"] for line in text_metrics["lines"]), default=0
        )
        est_w = est_text_w + 2 * pad_x
        est_h = len(lines) * line_height + 2 * pad_y

        opacity = float(resolved.get("opacity", 1.0))
        font_color = ffmpeg_color(resolved.get("color", "#ffffff"), opacity)

        stroke = None
        stroke_width = int(
            round(
                length_px(
                    resolved.get("stroke_width") or 0, canvas, "min",
                    f"{oid}: -moviestar-stroke",
                )
            )
        )
        if stroke_width:
            stroke = {
                "width": stroke_width,
                "color": ffmpeg_color(
                    resolved.get("stroke_color", "#000000"), opacity
                ),
            }

        box = None
        if resolved.get("background_color") is not None:
            box_alpha = opacity * float(resolved.get("background_opacity", 1.0))
            box = {
                "color": ffmpeg_color(resolved["background_color"], box_alpha),
                "borderw": max(pad_x, pad_y),
            }
        if resolved.get("border_radius") is not None:
            warnings.append(
                f"{oid}: border-radius is accepted but boxes render with "
                f"square corners in this slice."
            )

        shadow = None
        shadow_value = resolved.get("text_shadow")
        # CSS none explicitly resets a preset shadow. Accept the keyword
        # case-insensitively without rewriting previously stored styles.
        if shadow_value is not None and str(shadow_value).strip().lower() != "none":
            match = _SHADOW_RE.match(str(resolved["text_shadow"]))
            if match:
                shadow = {
                    "x": int(round(float(match.group(1)))),
                    "y": int(round(float(match.group(2)))),
                    "color": ffmpeg_color(match.group(4), opacity),
                }
                if match.group(3) and float(match.group(3)) > 0:
                    warnings.append(
                        f"{oid}: text-shadow blur radius is ignored; "
                        f"shadows render sharp."
                    )
            else:
                warnings.append(
                    f"{oid}: text-shadow {resolved['text_shadow']!r} was not "
                    f"understood; use 'Xpx Ypx color'. Shadow skipped."
                )
        if resolved.get("letter_spacing") is not None:
            warnings.append(
                f"{oid}: letter-spacing is not supported by the renderer "
                f"and was ignored."
            )

        position = record.get("position", {})
        anchor = position.get("anchor", "center")
        margin_x = int(
            round(
                length_px(
                    position.get("margin_x") or 0, canvas, "x",
                    f"{oid}: margin_x",
                )
            )
        )
        margin_y = int(
            round(
                length_px(
                    position.get("margin_y") or 0, canvas, "y",
                    f"{oid}: margin_y",
                )
            )
        )
        norm_x = position.get("x")
        norm_y = position.get("y")

        bounds_x, bounds_y = _anchor_bounds(
            anchor, canvas, est_w, est_h, margin_x, margin_y, norm_x, norm_y
        )
        # Keep advance-based layout independent of ink overhang. Expand only
        # the diagnostic bounds, so italic glyphs cannot change line fitting
        # or shift the anchor used by the renderer.
        ink_left, ink_right = bounds_x, bounds_x + est_w
        anchor_x, _ = _anchor_point(
            anchor, canvas, margin_x, margin_y, norm_x, norm_y
        )
        for metrics in text_metrics["lines"]:
            ink = metrics["ink_bounds"]
            if ink is None or not ink["width"]:
                continue
            advance = math.ceil(metrics["advance_width"])
            origin = anchor_x - advance / 2
            if "left" in anchor:
                origin = anchor_x
            elif "right" in anchor:
                origin = anchor_x - advance
            ink_left = min(ink_left, origin + ink["x"])
            ink_right = max(ink_right, origin + ink["x"] + ink["width"])
        estimated_bounds = {
            "estimate": True,
            "x": math.floor(ink_left),
            "y": int(round(bounds_y)),
            "width": math.ceil(ink_right) - math.floor(ink_left),
            "height": int(round(est_h)),
        }
        canvas_overflow_raw = max(
            0.0,
            -ink_left,
            -bounds_y,
            ink_right - width,
            (bounds_y + est_h) - height,
        )
        canvas_overflow_px = (
            int(math.ceil(canvas_overflow_raw))
            if canvas_overflow_raw > 0.0
            else 0
        )
        max_line_advance = max(
            (line["advance_width"] for line in text_metrics["lines"]),
            default=0.0,
        )
        max_width_overflow_px = 0
        if max_width_px is not None:
            effective_max_width = max(0.0, max_width_px)
            line_excess = max_line_advance - effective_max_width
            if line_excess > 1e-6:
                max_width_overflow_px = int(math.ceil(line_excess))

        overflow: dict | None = None
        is_caption = record.get("kind") == "caption"
        if canvas_overflow_px > 0:
            warnings.append(
                f"{oid}: estimated text block "
                f"{estimated_bounds['width']}x{estimated_bounds['height']} at "
                f"({estimated_bounds['x']}, {estimated_bounds['y']}) may "
                f"overflow the {width}x{height} canvas. Shorten the text, "
                f"reduce font-size, or adjust max-width/position."
            )
            overflow = {
                "kind": "canvas_bounds",
                "code": (
                    "captions_canvas_overflow"
                    if is_caption
                    else "overlay_canvas_overflow"
                ),
                "overflow_px": canvas_overflow_px,
                "canvas_overflow_px": canvas_overflow_px,
                "max_width_overflow_px": max_width_overflow_px,
                "max_width_px": (
                    round(max_width_px, 2) if max_width_px is not None else None
                ),
                "estimated_bounds": estimated_bounds,
                "lines": list(lines),
            }
        elif max_width_overflow_px > 0:
            assert max_width_px is not None
            warnings.append(
                f"{oid}: shaped line advance ({math.ceil(max_line_advance)}px) "
                f"exceeds max-width ({math.floor(max(0.0, max_width_px))}px) "
                f"by {max_width_overflow_px}px. Reduce font-size, widen "
                f"max-width, or split the long token."
            )
            overflow = {
                "kind": "max_width",
                "code": (
                    "captions_line_exceeds_max_width"
                    if is_caption
                    else "overlay_line_exceeds_max_width"
                ),
                "overflow_px": max_width_overflow_px,
                "canvas_overflow_px": 0,
                "max_width_overflow_px": max_width_overflow_px,
                "max_width_px": round(max_width_px, 2),
                "estimated_bounds": estimated_bounds,
                "lines": list(lines),
            }

        highlight_plan = None
        if record.get("highlight", {}).get("mode") == "spoken-word":
            highlight_plan = _plan_highlight(
                record, window_from, window_to
            )
        if highlight_plan is not None:
            if box is not None:
                box = None
                warnings.append(
                    f"{oid}: background boxes are not rendered on "
                    f"spoken-word-highlighted captions; remove "
                    f"background-color or use highlight mode 'none'."
                )
            if rotate_deg:
                rotate_deg = 0.0
                warnings.append(
                    f"{oid}: transforms are not rendered on spoken-word-"
                    f"highlighted captions; the rotation was ignored."
                )

        line_exprs = [
            _drawtext_xy(
                anchor,
                canvas,
                margin_x,
                margin_y,
                norm_x,
                norm_y,
                i,
                len(lines),
                line_height,
                est_h,
                pad_y,
            )
            for i in range(len(lines))
        ]

        plans.append(
            {
                "id": oid,
                "track": record["track"],
                "kind": record["kind"],
                "z_index": record.get("z_index", 0),
                "text": text,
                "lines": lines,
                "text_metrics": text_metrics,
                "line_exprs": line_exprs,
                "font": font,
                "font_size": font_size,
                "padding": {"x": pad_x, "y": pad_y},
                "font_color": font_color,
                "stroke": stroke,
                "box": box,
                "shadow": shadow,
                "line_height": line_height,
                "rotate_deg": rotate_deg,
                "opacity": opacity,
                "anchor": anchor,
                "estimated_bounds": estimated_bounds,
                "overflow": overflow,
                "from_result": o_from,
                "to_result": o_to,
                "enable_from": round(max(o_from, window_from) - window_from, 6),
                "enable_to": round(min(o_to, window_to) - window_from, 6),
                "lane_center": (
                    bounds_x + est_w / 2,
                    bounds_y + est_h / 2,
                ),
                "anchor_point": _anchor_point(
                    anchor, canvas, margin_x, margin_y, norm_x, norm_y
                ),
                "highlight": highlight_plan,
                "resolved_style": resolved,
                **(
                    {"timing": record["resolved_timing"]}
                    if record.get("resolved_timing")
                    else {}
                ),
            }
        )

    collisions = _find_overlay_collisions(plans, window_from, window_to)
    warnings.extend(collision["message"] for collision in collisions)
    overflows = [
        {
            "id": plan["id"],
            "from_result": plan["from_result"],
            "to_result": plan["to_result"],
            **plan["overflow"],
        }
        for plan in plans
        if plan.get("overflow") is not None
    ]
    return {
        "plans": plans,
        "fonts": sorted(fonts.values(), key=lambda f: (f["family"], f["weight"])),
        "warnings": warnings,
        "collisions": collisions,
        "overflows": overflows,
    }


def _timing_summary(timing: dict) -> dict:
    summary = {
        "space": timing["space"],
        "from": format_timecode(timing["from_s"]),
        "to": format_timecode(timing["to_s"]),
    }
    if timing["space"] == "scene":
        summary.update(
            {
                "scene": timing["scene"],
                "scene_name": timing["scene_name"],
                "visibility": timing["visibility"],
                "resolved_result_range": {
                    "from": format_timecode(timing["result_from_s"]),
                    "to": format_timecode(timing["result_to_s"]),
                },
            }
        )
    return summary


def overlay_plan_summary(plan: dict) -> dict:
    """Envelope-facing summary of one render plan."""
    return {
        "id": plan["id"],
        "track": plan["track"],
        "kind": plan["kind"],
        "z_index": plan["z_index"],
        "text": plan["text"],
        "lines": plan["lines"],
        "text_metrics": plan["text_metrics"],
        "from": format_timecode(plan["from_result"]),
        "to": format_timecode(plan["to_result"]),
        "font": {
            "family": plan["font"]["family"],
            "weight": plan["font"]["weight"],
            "source": plan["font"]["source"],
        },
        "font_size": plan["font_size"],
        "anchor": plan["anchor"],
        "rotate_deg": plan["rotate_deg"],
        "opacity": plan["opacity"],
        "estimated_bounds": plan["estimated_bounds"],
        **(
            {"overflow": plan["overflow"]}
            if plan.get("overflow") is not None
            else {}
        ),
        **(
            {"timing": _timing_summary(plan["timing"])}
            if plan.get("timing")
            else {}
        ),
        **(
            {
                "highlight": {
                    "mode": plan["highlight"]["mode"],
                    "color": plan["highlight"]["color"],
                    "rendered": True,
                    "tokens_count": len(plan["highlight"]["tokens"]),
                }
            }
            if plan.get("highlight")
            else {}
        ),
    }


def truncate_utf8_bytes(text: str, max_bytes: int = 80) -> str:
    """Truncate ``text`` cleanly on a Unicode codepoint boundary so its UTF-8
    encoding never exceeds ``max_bytes``."""
    collapsed = " ".join(str(text).split())
    encoded = collapsed.encode("utf-8")
    if len(encoded) <= max_bytes:
        return collapsed
    if max_bytes <= 3:
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    prefix = encoded[: max_bytes - 3].decode("utf-8", errors="ignore").rstrip()
    return prefix + "..."


def summarize_caption_overflows(
    records: list[dict],
    canvas: tuple[int, int],
    *,
    result_duration_s: float | None = None,
    max_items: int = 5,
    max_buckets: int = 8,
) -> tuple[dict, list[dict]]:
    """Measure HarfBuzz canvas and single-token max-width overflow across all
    active caption records in ``O(N)`` time (planning each cue independently so
    thousands of cues never trigger ``O(N^2)`` collision checks).

    Returns ``(overflows_summary, aggregated_warnings)`` where
    ``aggregated_warnings`` emits at most one entry per warning ``code``.
    """
    offenders: list[dict] = []
    canvas_count = 0
    max_width_only_count = 0
    max_line_count = 0
    first_canvas_offender: dict | None = None
    first_max_width_offender: dict | None = None
    canvas_span_ms: list[int] | None = None
    max_width_span_ms: list[int] | None = None

    for cue_index, record in enumerate(records):
        from_s = parse_timecode(record["from"])
        to_s = parse_timecode(record["to"])
        if to_s <= from_s:
            continue
        plan = plan_overlays([record], canvas, from_s, to_s)["plans"][0]
        max_line_count = max(max_line_count, len(plan["lines"]))
        overflow = plan.get("overflow")
        if overflow is None:
            continue
        from_ms = round(from_s * 1000)
        to_ms = round(to_s * 1000)
        tokens = record.get("tokens") or []
        source_from_tc = (
            tokens[0].get("source_from")
            if tokens and isinstance(tokens[0], dict)
            else None
        )
        source_from_ms = (
            round(parse_timecode(source_from_tc) * 1000)
            if source_from_tc is not None
            else None
        )
        item = {
            "cue_index": cue_index,
            "result_range_ms": [from_ms, to_ms],
            "source_id": record.get("source"),
            "source_from_ms": source_from_ms,
            "text_preview": truncate_utf8_bytes(record.get("text", ""), 80),
            "lines": [
                truncate_utf8_bytes(line, 80) for line in plan["lines"][:3]
            ],
            "kind": overflow["kind"],
            "overflow_px": overflow["overflow_px"],
            "estimated_bounds": overflow["estimated_bounds"],
        }
        offenders.append(item)
        if overflow["kind"] == "canvas_bounds":
            canvas_count += 1
            if (
                first_canvas_offender is None
                or item["overflow_px"] > first_canvas_offender["overflow_px"]
            ):
                first_canvas_offender = item
            if canvas_span_ms is None:
                canvas_span_ms = [from_ms, to_ms]
            else:
                canvas_span_ms = [
                    min(canvas_span_ms[0], from_ms),
                    max(canvas_span_ms[1], to_ms),
                ]
        else:
            max_width_only_count += 1
            if (
                first_max_width_offender is None
                or item["overflow_px"] > first_max_width_offender["overflow_px"]
            ):
                first_max_width_offender = item
            if max_width_span_ms is None:
                max_width_span_ms = [from_ms, to_ms]
            else:
                max_width_span_ms = [
                    min(max_width_span_ms[0], from_ms),
                    max(max_width_span_ms[1], to_ms),
                ]

    total = len(offenders)
    worst_px = max((item["overflow_px"] for item in offenders), default=0)
    affected_span = (
        [
            min(item["result_range_ms"][0] for item in offenders),
            max(item["result_range_ms"][1] for item in offenders),
        ]
        if offenders
        else None
    )
    ranked = sorted(
        offenders, key=lambda item: (-item["overflow_px"], item["cue_index"])
    )
    kept_items = ranked[: max(0, max_items)]

    total_ms = (
        max(1, round(result_duration_s * 1000))
        if result_duration_s is not None and result_duration_s > 0
        else (affected_span[1] if affected_span else 0)
    )
    buckets: list[dict] = []
    if offenders and max_buckets > 0 and total_ms > 0:
        bucket_count = min(max_buckets, max(1, total))
        for b_idx in range(bucket_count):
            b_start = (total_ms * b_idx) // bucket_count
            b_end = (
                total_ms
                if b_idx == bucket_count - 1
                else (total_ms * (b_idx + 1)) // bucket_count
            )
            in_bucket = [
                item
                for item in offenders
                if (
                    b_start <= item["result_range_ms"][0] < b_end
                    or (
                        b_idx == bucket_count - 1
                        and item["result_range_ms"][0] >= b_start
                    )
                )
            ]
            if not in_bucket:
                continue
            worst = max(
                in_bucket,
                key=lambda item: (item["overflow_px"], -item["cue_index"]),
            )
            buckets.append(
                {
                    "result_range_ms": [b_start, max(b_end, worst["result_range_ms"][1])],
                    "overflow_cue_count": len(in_bucket),
                    "worst_cue_index": worst["cue_index"],
                    "worst_result_ms": worst["result_range_ms"][0],
                    "worst_source_id": worst["source_id"],
                    "worst_source_ms": worst["source_from_ms"],
                    "worst_overflow_px": worst["overflow_px"],
                }
            )

    remediation_hint = (
        "Reduce placement.size / CSS font-size, add a break or replace/split "
        "rule on the long token, or widen placement.width."
        if total
        else None
    )
    summary = {
        "total_cue_count": total,
        "canvas_bounds_cue_count": canvas_count,
        "max_width_only_cue_count": max_width_only_count,
        "omitted_cue_count": total - len(kept_items),
        "truncated": total > len(kept_items),
        "worst_overflow_px": worst_px,
        "affected_result_span_ms": affected_span,
        "remediation_hint": remediation_hint,
        "buckets": buckets,
        "items": kept_items,
        "max_line_count": max_line_count,
    }

    aggregated_warnings: list[dict] = []
    if canvas_count and first_canvas_offender is not None:
        aggregated_warnings.append(
            {
                "code": "captions_canvas_overflow",
                "severity": "warning",
                "affected_cue_count": canvas_count,
                "affected_result_span_ms": canvas_span_ms,
                "worst_cue_index": first_canvas_offender["cue_index"],
                "worst_overflow_px": first_canvas_offender["overflow_px"],
                "message": (
                    f"{canvas_count} caption cue(s) extend outside the "
                    f"{canvas[0]}x{canvas[1]} canvas (worst overflow "
                    f"{first_canvas_offender['overflow_px']}px at cue "
                    f"#{first_canvas_offender['cue_index']})."
                ),
                "hint": (
                    "Reduce placement.size or CSS font-size, split long "
                    "tokens, or adjust placement margins."
                ),
            }
        )
    if max_width_only_count and first_max_width_offender is not None:
        aggregated_warnings.append(
            {
                "code": "captions_line_exceeds_max_width",
                "severity": "warning",
                "affected_cue_count": max_width_only_count,
                "affected_result_span_ms": max_width_span_ms,
                "worst_cue_index": first_max_width_offender["cue_index"],
                "worst_overflow_px": first_max_width_offender["overflow_px"],
                "message": (
                    f"{max_width_only_count} caption cue(s) contain an "
                    "unbreakable token wider than max-width (worst overflow "
                    f"{first_max_width_offender['overflow_px']}px at cue "
                    f"#{first_max_width_offender['cue_index']})."
                ),
                "hint": (
                    "Reduce font-size, widen placement.width, or split the "
                    "long token with a replace/split rule."
                ),
            }
        )
    return summary, aggregated_warnings
