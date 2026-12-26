"""Measure the supported spatial layout subset in local Chromium.

This stage consumes the temporal frame without changing its media clock. The
browser owns CSS layout and text measurement. This command uses media
placeholders; spatial_render fills the same scene geometry with asset pixels.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from importlib.resources import files
from tempfile import TemporaryDirectory

from moviestar.spatial_startup import StartupDiagnostics, format_stderr_excerpt
from moviestar.spatial_motion import SpatialMotionError, sample_motion
from moviestar.spatial_format import SpatialFormatError, expand_properties, matches_canvas, validate_format_rules
from moviestar.spatial_regions import SpatialRegionError, inspect_reserved_regions, validate_reserved_regions


class SpatialLayoutError(ValueError):
    """A visual tree cannot be measured with the supported layout subset."""

    def __init__(self, *args, diagnostics=None):
        super().__init__(*args)
        self.diagnostics = diagnostics or []


_LAYOUT = {
    "display": "display", "columns": "grid-template-columns", "rows": "grid-template-rows",
    "grid_template_columns": "grid-template-columns", "grid_template_rows": "grid-template-rows",
    "grid_template_areas": "grid-template-areas", "grid_auto_columns": "grid-auto-columns",
    "grid_auto_rows": "grid-auto-rows", "grid_auto_flow": "grid-auto-flow",
    "grid_area": "grid-area", "grid_column": "grid-column", "grid_row": "grid-row",
    "grid_column_start": "grid-column-start", "grid_column_end": "grid-column-end",
    "grid_row_start": "grid-row-start", "grid_row_end": "grid-row-end",
    "gap": "gap", "row_gap": "row-gap", "column_gap": "column-gap",
    "padding": "padding", "margin": "margin", "width": "width", "height": "height",
    "min_width": "min-width", "max_width": "max-width", "min_height": "min-height",
    "max_height": "max-height", "aspect_ratio": "aspect-ratio", "overflow": "overflow",
    "position": "position", "top": "top", "right": "right", "bottom": "bottom",
    "left": "left", "z_index": "z-index", "flex_direction": "flex-direction",
    "flex_wrap": "flex-wrap", "flex": "flex", "align_items": "align-items",
    "align_self": "align-self", "justify_content": "justify-content",
    "justify_items": "justify-items", "justify_self": "justify-self",
}
_STYLE = {
    "highlight_color": "--moviestar-highlight-color", "highlight_mode": "--moviestar-highlight-mode",
    "stroke_color": "-webkit-text-stroke-color", "stroke_width": "-webkit-text-stroke-width",
    "background_color": "background-color", "color": "color", "font_family": "font-family",
    "font_size": "font-size", "font_weight": "font-weight", "line_height": "line-height",
    "text_align": "text-align", "white_space": "white-space", "border_color": "border-color",
    "border_width": "border-width", "border_style": "border-style",
    "border_radius": "border-radius", "opacity": "opacity", "object_fit": "object-fit", "object_position": "object-position",
    "text_shadow": "text-shadow", "text_transform": "text-transform",
}
_ROOT = {key: value for key, value in {**_LAYOUT, **_STYLE}.items()
         if key not in {"width", "height", "min_width", "max_width", "min_height",
                        "max_height", "aspect_ratio", "position", "top", "right",
                        "bottom", "left"}}
_FRAME_FIELDS = {
    "scene_id", "children", "diagnostics", "result_time_s", "sample_time_s",
    "scene_time_s", "scene_duration_s", "scene_source_time_s",
    "scene_source_duration_s", "canvas", "pacing_segment_id",
    "format_rules", "reserved_regions",
}
_UNSAFE_CSS = re.compile(r"url\s*\(|@import|expression\s*\(|javascript\s*:|[;{}]", re.I)
_LENGTH_PROPERTIES = {
    "grid-template-columns", "grid-template-rows", "grid-auto-columns", "grid-auto-rows",
    "gap", "row-gap", "column-gap", "padding", "margin", "width", "height",
    "min-width", "max-width", "min-height", "max-height", "top", "right", "bottom", "left",
    "font-size", "border-width", "border-radius", "-webkit-text-stroke-width",
}


def _css(properties: dict, allowed: dict[str, str], path: str) -> dict[str, str]:
    if not isinstance(properties, dict):
        raise SpatialLayoutError(f"{path}: expected an object")
    result = {}
    for raw_key, raw_value in properties.items():
        if not isinstance(raw_key, str):
            raise SpatialLayoutError(f"{path}: property names must be strings")
        key = raw_key.replace("-", "_")
        if key not in allowed:
            hint = ('; for an element, put format_rules alongside layout and style'
                    if key == 'format_rules' else '')
            raise SpatialLayoutError(f"{path}.{raw_key}: unsupported CSS property{hint}")
        css_key = allowed[key]
        if css_key in result:
            raise SpatialLayoutError(f"{path}.{raw_key}: duplicate rule for {css_key}")
        if isinstance(raw_value, bool) or not isinstance(raw_value, (str, int, float)):
            raise SpatialLayoutError(f"{path}.{raw_key}: expected a CSS value")
        if isinstance(raw_value, (int, float)):
            try:
                finite = math.isfinite(raw_value)
            except OverflowError:
                finite = False
            if not finite:
                raise SpatialLayoutError(f"{path}.{raw_key}: expected a finite CSS value")
        value = str(raw_value)
        if css_key == '--moviestar-highlight-mode' and value not in {'auto', 'none', 'spoken-word'}:
            raise SpatialLayoutError(f'{path}.{raw_key}: expected auto, none, or spoken-word')
        if not value.strip() or _UNSAFE_CSS.search(value):
            raise SpatialLayoutError(f"{path}.{raw_key}: unsafe or empty CSS value")
        if isinstance(raw_value, (int, float)) and css_key in _LENGTH_PROPERTIES:
            value += "px"
        result[css_key] = value
    try:
        return expand_properties(result, path)
    except SpatialFormatError as exc:
        raise SpatialLayoutError(str(exc)) from exc


def validate_spatial_design(spatial: dict) -> None:
    """Check authored properties after structural validation, without rendering.

    Visit stored nodes rather than expanded occurrences so unplaced definitions,
    inactive format rules and unresolved draft bindings receive the same CSS
    property/value safety checks as rendered scenes. Browser-dependent geometry,
    glyph fit and asset availability remain later rendering checks.
    """
    def properties(owner, path, *, root=False):
        layout = ({key: value for key, value in owner.items()
                   if key not in {'children', 'format_rules', 'reserved_regions'}}
                  if root else owner.get('layout', {}))
        allowed = _ROOT if root else _LAYOUT
        _css(layout, allowed, f'{path}.layout' if not root else path)
        if not root:
            _css(owner.get('style', {}), _STYLE, f'{path}.style')
        for index, rule in enumerate(owner.get('format_rules', [])):
            where = f'{path}.format_rules[{index}]'
            _css(rule.get('layout', {}), allowed, f'{where}.layout')
            _css(rule.get('style', {}), _STYLE, f'{where}.style')

    def node(value, path):
        instance = 'instance_id' in value
        if instance and 'children' in value:
            raise SpatialLayoutError(f'{path}.children: component instances use customizations; '
                                     'put shared children in the component definition')
        if not instance and 'customizations' in value:
            raise SpatialLayoutError(f'{path}.customizations: only component instances support customizations')
        properties(value, path)
        if not instance:
            children(value.get('children', []), f'{path}.children')
            return
        for index, edit in enumerate(value.get('customizations', [])):
            where = f'{path}.customizations[{index}]'
            if edit['op'] == 'child_add':
                node(edit['node'], f'{where}.node')
            elif edit['op'] == 'property_set':
                group, key = edit['property'].split('.')
                if group in {'layout', 'style'}:
                    _css({key: edit['value']}, _LAYOUT if group == 'layout' else _STYLE,
                         f'{where}.{group}')

    def children(values, path):
        for index, value in enumerate(values):
            node(value, f'{path}[{index}]')

    for identity, definition in spatial.get('definitions', {}).items():
        children(definition['children'], f'spatial.definitions.{identity}.children')
    for collection in ('scenes', 'layouts'):
        for identity, scene in spatial.get(collection, {}).items():
            path = f'spatial.{collection}.{identity}.layout'
            properties(scene['layout'], path, root=True)
            children(scene['layout']['children'], f'{path}.children')


def _canvas(value: dict) -> dict[str, int]:
    if not isinstance(value, dict):
        raise SpatialLayoutError("canvas: expected width and height")
    result = {}
    for dimension in ("width", "height"):
        size = value.get(dimension)
        if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= 8192:
            raise SpatialLayoutError(f"canvas.{dimension}: expected an integer from 1 to 8192")
        result[dimension] = size
    return result


def _resolve_styles(base: dict, rules: list, local: dict, canvas: dict,
                    path: list[str], diagnostics: list[dict], *, root: bool = False) -> dict:
    """Cascade base, highest-priority matching rules, and occurrence edits."""
    where = 'scene' if root else '/'.join(path)
    allowed_layout = _ROOT if root else _LAYOUT
    style = _css(base.get('layout', {}), allowed_layout, f'{where}.layout')
    style.update(_css(base.get('style', {}), _STYLE, f'{where}.style'))
    sources = {key: {'layer': 'base'} for key in style}
    overrides = _css(local.get('layout', {}), allowed_layout, f'{where}.customizations.layout')
    overrides.update(_css(local.get('style', {}), _STYLE, f'{where}.customizations.style'))
    try:
        validate_format_rules(rules, f'{where}.format_rules')
    except SpatialFormatError as exc:
        raise SpatialLayoutError(str(exc)) from exc
    matched = []
    candidates: dict[str, list[tuple[int, str, str]]] = {}
    for rule in rules:
        if not matches_canvas(rule['when'], canvas):
            continue
        identity = rule['id']
        matched.append(identity)
        patch = _css(rule.get('layout', {}), allowed_layout, f'{where}.format_rules.{identity}.layout')
        patch.update(_css(rule.get('style', {}), _STYLE, f'{where}.format_rules.{identity}.style'))
        for key, value in patch.items():
            candidates.setdefault(key, []).append((rule.get('priority', 0), identity, value))
    for key, choices in sorted(candidates.items(), key=lambda item: max(choice[0] for choice in item[1])):
        if key in overrides:
            continue
        priority = max(choice[0] for choice in choices)
        winners = [choice for choice in choices if choice[0] == priority]
        identities = [choice[1] for choice in winners]
        if len({choice[2] for choice in winners}) > 1:
            diagnostics.append({'code': 'ambiguous_format_rule', 'severity': 'error', 'path': path,
                                'property': key, 'rule_ids': identities, 'priority': priority})
            sources[key] = {'layer': 'ambiguous', 'rule_ids': identities, 'priority': priority}
            # Inspection can still show draft base geometry; preview rejects it.
            continue
        # Every candidate now owns effective longhands, so Chrome declaration
        # order cannot silently resolve conflicts between different shorthands.
        style.pop(key, None)
        style[key] = winners[0][2]
        sources[key] = {'layer': 'format_rule', 'rule_ids': identities, 'priority': priority}
    for key, value in overrides.items():
        style.pop(key, None)
        style[key] = value
    sources.update({key: {'layer': 'local_customization'} for key in overrides})
    return {'style': style, 'rule_sources': sources, 'matched_format_rules': matched}


def prepare_layout_frame(frame: dict, canvas: dict, *, project_root=None, on_font=None) -> dict:
    """Translate a resolved temporal frame to a safe, explicit CSS layout tree."""
    if isinstance(frame, dict) and frame.get('kind') == 'transition':
        from moviestar.spatial_transition import prepare_transition_frame
        return prepare_transition_frame(frame, canvas, project_root=project_root)
    if isinstance(frame, dict) and frame.get('kind') == 'preset':
        from moviestar.spatial_preset import prepare_preset_frame
        return prepare_preset_frame(frame, canvas)
    if not isinstance(frame, dict) or not isinstance(frame.get("children"), list):
        raise SpatialLayoutError("frame.children: expected an expanded scene")
    size = _canvas(canvas)
    try:
        validate_reserved_regions(frame.get('reserved_regions', []), 'scene.reserved_regions')
    except SpatialRegionError as exc:
        raise SpatialLayoutError(str(exc)) from exc
    diagnostics = list(frame.get('diagnostics', []))
    root_properties = {key: value for key, value in frame.items() if key not in _FRAME_FIELDS}
    scene_layout = _resolve_styles({'layout': root_properties}, frame.get('format_rules', []), {},
                                    size, [frame.get('scene_id') or 'scene'], diagnostics, root=True)

    def prepare_node(node: dict, inherited_mode=scene_layout['style'].get('--moviestar-highlight-mode', 'auto')) -> dict:
        if not isinstance(node, dict) or not isinstance(node.get("occurrence_path"), list):
            raise SpatialLayoutError("frame.children: expected identified nodes")
        path = node["occurrence_path"]
        where = "/".join(path)
        resolved = _resolve_styles(node.get('base_rules', node), node.get('format_rules', []),
                                   node.get('local_overrides', {}), size, path, diagnostics)
        mode = resolved['style'].get('--moviestar-highlight-mode', inherited_mode)
        kind = node.get("type", "component")
        content = node.get("content")
        text = content.get("text", "") if kind == "text" and isinstance(content, dict) else ""
        caption = node.get("caption") if kind == "caption" else None
        if kind == "caption":
            if not isinstance(caption, dict):
                raise SpatialLayoutError(f"{where}: resolve caption cues with model frame first")
            from copy import deepcopy
            caption = deepcopy(caption)
            for cue in caption['cues']:
                effective = cue.get('highlight_mode', 'none') if mode == 'auto' else mode
                if effective == 'spoken-word':
                    if not cue.get('word_spans'):
                        diagnostics.append({'code': 'invalid_caption_tokens', 'severity': 'error',
                            'path': path, 'overlay_id': cue['id'], 'message': cue.get('word_error') or
                            'Regenerate captions with word timing or correct the cue text and tokens together.'})
                    cue['highlight_mode'] = effective
                elif 'highlight_mode' in cue or mode != 'auto':
                    cue['highlight_mode'] = 'none';cue['active_word'] = None
            text = caption["text"]
        prepared = {"path": path, "kind": kind, "content": text, **resolved,
                    "children": [prepare_node(child, mode) for child in node.get("children", [])]}
        if node.get('motion'):
            try:
                prepared['motion_transform'] = bool(set(node['motion']) & {'translate_x', 'translate_y', 'scale', 'scale_x', 'scale_y', 'rotate'})
                prepared['motion'] = sample_motion(node['motion'], frame.get('scene_time_s'), f'{where}.motion')
            except SpatialMotionError as exc:
                raise SpatialLayoutError(str(exc)) from exc
        if 'media_motion' in node:
            if kind not in {'video','image'}:
                raise SpatialLayoutError(f'{where}.media_motion: use a video or image element')
            try:
                prepared['media_motion'] = sample_motion(node['media_motion'], frame.get('scene_time_s'), f'{where}.media_motion')
            except SpatialMotionError as exc:
                raise SpatialLayoutError(str(exc)) from exc
        if caption is not None:
            prepared["caption"] = caption
        return prepared

    prepared = {"scene_id": frame.get("scene_id"), "canvas": size,
            'reserved_regions': frame.get('reserved_regions', []),
            "scene_time_s": frame.get("scene_time_s"),
            "result_time_s": frame.get("result_time_s"),
            "root_style": scene_layout['style'], "scene_layout": scene_layout,
            "nodes": [prepare_node(child) for child in frame["children"]],
            "diagnostics": diagnostics}
    from moviestar.spatial_fonts import font_faces
    prepared['fonts'] = font_faces(prepared, project_root, on_font=on_font)
    return prepared


def _chrome_path() -> str | None:
    configured = os.environ.get("MOVIESTAR_CHROME_PATH")
    if configured:
        return configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else None
    for name in ("chrome-headless-shell", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return mac_chrome if os.path.isfile(mac_chrome) else None


def browser_available() -> bool:
    """Whether local layout measurement prerequisites can be found."""
    node = shutil.which("node")
    if _chrome_path() is None or node is None:
        return False
    try:
        check = subprocess.run([node, "-p", "Boolean(globalThis.WebSocket) && "
                                "Number(process.versions.node.split('.')[0]) >= 22"],
                               text=True, capture_output=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return check.returncode == 0 and check.stdout.strip() == "true"


def measure_spatial_layout(frame: dict, canvas: dict, *, output_path: Path | None = None, browser_session=None, project_root=None) -> dict:
    """Return browser-measured boxes and optionally write the labeled layout PNG."""
    if frame.get('kind') == 'transition':
        from moviestar.spatial_transition import measure_transition_layout
        return measure_transition_layout(frame, canvas, output_path=output_path, browser_session=browser_session,
                                         project_root=project_root)
    if frame.get('kind') == 'preset':
        from moviestar.spatial_preset import measure_preset_layout
        return measure_preset_layout(frame, canvas, output_path=output_path, browser_session=browser_session)
    prepared = prepare_layout_frame(frame, canvas, project_root=project_root)
    request = {**prepared, "output_path": str(output_path.resolve()) if output_path else None}
    measured = browser_session.run(request) if browser_session is not None else _run_browser(request)
    regions = inspect_reserved_regions(frame, prepared['canvas'], measured['boxes'])
    return {"view": "layout", "canvas": prepared["canvas"],
            "scene_layout": measured['scene_layout'],
            "boxes": measured["boxes"], 'reserved_regions': regions['reserved_regions'],
            "diagnostics": [*prepared["diagnostics"], *measured["diagnostics"], *regions['diagnostics']],
            "artifact": str(output_path.resolve()) if output_path else None}


_CLEANUP_TIMEOUT = 2


def _run_browser(request: dict) -> dict:
    """Run the shared page used by measurement and rendered frame preparation."""
    chrome = _chrome_path()
    node = shutil.which("node")
    if chrome is None:
        raise SpatialLayoutError("Chrome or chrome-headless-shell is required; set MOVIESTAR_CHROME_PATH to its executable")
    if node is None:
        raise SpatialLayoutError("Node.js 22 or newer is required for browser layout measurement")
    script = files("moviestar").joinpath("spatial_browser.mjs")
    def kill_owned_browser(process):
        try:
            if os.name == 'posix':
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError):
            # Darwin can report EPERM for an already reaped group.
            if process.poll() is None:
                process.kill()

    def _to_bytes(chunk):
        if not chunk:
            return b''
        return bytes(chunk) if isinstance(chunk, (bytes, bytearray)) else str(chunk).encode('utf-8', errors='replace')

    def _cleanup_after_abort(process, initial_stderr=None):
        kill_owned_browser(process)
        captured = _to_bytes(initial_stderr)
        try:
            _, tail_stderr = process.communicate(timeout=_CLEANUP_TIMEOUT)
            tail = _to_bytes(tail_stderr)
            if tail:
                captured = tail if not captured or tail.startswith(captured) else captured + tail
        except subprocess.TimeoutExpired as cleanup_exc:
            tail = _to_bytes(cleanup_exc.stderr)
            if tail:
                captured = tail if not captured or tail.startswith(captured) else captured + tail
            kill_owned_browser(process)
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        finally:
            for pipe in (process.stdin, process.stdout, process.stderr):
                try:
                    if pipe is not None:
                        pipe.close()
                except (OSError, ValueError):
                    pass
        return captured.decode('utf-8', errors='replace')

    startup = StartupDiagnostics()
    retained = False
    timeout_stderr = ''
    try:
        try:
            # The parent owns both the profile and a separate process group, so a
            # timed-out/crashed Node driver cannot strand Chrome or its profile.
            # Binary pipes prevent undecodable stderr bytes or truncated UTF-8 at
            # termination from replacing a timeout with UnicodeDecodeError.
            with TemporaryDirectory(prefix='moviestar-layout-', ignore_cleanup_errors=True) as profile:
                process = subprocess.Popen([node, str(script), chrome, profile, startup.argument], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=os.name == 'posix')
                try:
                    stdout, stderr = process.communicate(input=json.dumps(request).encode('utf-8'), timeout=60)
                except subprocess.TimeoutExpired as exc:
                    timeout_stderr = _cleanup_after_abort(process, exc.stderr)
                    raise
                except BaseException:
                    _cleanup_after_abort(process)
                    raise
                # The driver can exit while Chrome helpers still hold inherited
                # pipes. Reap the owned group before releasing the profile.
                kill_owned_browser(process)
        except (OSError, subprocess.TimeoutExpired) as exc:
            retained = True
            excerpt = format_stderr_excerpt(timeout_stderr) if timeout_stderr else ''
            extra = f': {excerpt}' if excerpt else ''
            raise SpatialLayoutError(f"browser layout failed: {exc}{extra}{startup.failure_detail()}") from exc
        if process.returncode:
            stderr_text = _to_bytes(stderr).decode('utf-8', errors='replace').strip()
            detail = stderr_text.splitlines()[-1] if stderr_text else 'unknown browser error'
            retained = True
            raise SpatialLayoutError(f"browser layout failed: {detail}{startup.failure_detail()}")
        try:
            return json.loads(stdout)
        except ValueError as exc:
            retained = True
            raise SpatialLayoutError("browser layout returned invalid JSON" + startup.failure_detail()) from exc
    finally:
        if not retained:
            startup.discard()
