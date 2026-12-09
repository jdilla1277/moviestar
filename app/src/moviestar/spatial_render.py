"""Single-frame spatial rendering using browser graphics and FFmpeg media.

For normal source-over paint, each opaque video's contribution is linear in its
RGB pixels. Chrome captures the scene with black video planes, then with each
plane white in turn. The difference measures that plane's visibility through
every foreground, clip, and opacity group. In-process PyAV/NumPy composition fills those measured regions
with decoded source frames. Moving subtrees instead paint the decoded still in
Chrome, keeping transformed media sampling and graphics together. Neither path
needs a second implementation of CSS stacking.
"""

from __future__ import annotations

import base64
from fractions import Fraction
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import monotonic
import zlib

from moviestar.spatial_layout import SpatialLayoutError, _run_browser, prepare_layout_frame
from moviestar.spatial_regions import inspect_reserved_regions


class SpatialRenderError(SpatialLayoutError):
    """A selected scene cannot produce a complete rendered frame."""


def _run(command: list[str]) -> bytes:
    try:
        result = subprocess.run(command, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SpatialRenderError(f"{command[0]} failed: {exc}") from exc
    if result.returncode:
        detail = result.stderr.decode('utf-8', errors='replace').strip()
        raise SpatialRenderError(f"{command[0]} failed: {detail[-2000:]}")
    return result.stdout


def _ffmpeg(arguments: list[str]) -> None:
    _run(['ffmpeg', '-v', 'error', '-y', '-filter_complex_threads', '1', *arguments])


def _image_data(path: Path) -> str:
    return 'data:image/png;base64,' + base64.b64encode(path.read_bytes()).decode('ascii')


@lru_cache(maxsize=16)
def _solid_image(value: int, width: int, height: int) -> str:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rows = (b'\0' + bytes([value]) * width * 3) * height
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))
    return 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')


def _png_size(path: Path) -> tuple[int, int]:
    with path.open('rb') as source:
        header = source.read(24)
    if len(header) != 24 or header[:8] != b'\x89PNG\r\n\x1a\n':
        raise SpatialRenderError(f"FFmpeg did not produce a PNG: {path.name}")
    return struct.unpack('>II', header[16:24])


def _walk(nodes: list[dict]):
    for node in nodes:
        yield node
        yield from _walk(node.get('children', []))


def _asset_path(value: str, root: Path) -> Path:
    path = Path(value).expanduser()
    return (root / path).resolve() if not path.is_absolute() else path.resolve()


def _displayed_frame_pts(path: Path, source_time: float) -> int:
    """Find the on-screen frame in presentation order, not by nominal FPS.

    PyAV is already a package dependency. Seek to the preceding keyframe and
    decode only through the first frame after the requested media position.
    Some demuxers overshoot even a backward seek; reopen without seeking when
    that yields no preceding frame. Both attempts share the same deadline.
    Keep integer timestamps for FFmpeg so fractional frame rates cannot round
    a seek forward into the next frame.
    """
    import av

    deadline = monotonic() + 60
    try:
        for seek in (True, False):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise SpatialRenderError(f'frame timestamp probe timed out in {path.name}')
            with av.open(str(path), timeout=remaining) as container:
                stream = container.streams.video[0]
                origin = Fraction(container.start_time or 0, av.time_base)
                target = origin + Fraction(str(source_time))
                if seek:
                    try:
                        container.seek(int(target / stream.time_base), stream=stream, backward=True)
                    except av.error.FFmpegError:
                        continue
                selected = None
                selected_end = None
                for frame in container.decode(stream):
                    if monotonic() > deadline:
                        raise SpatialRenderError(f'frame timestamp probe timed out in {path.name}')
                    if frame.pts is None:
                        continue
                    timestamp = frame.pts * frame.time_base
                    if timestamp > target:
                        break
                    selected = int(timestamp / stream.time_base)
                    duration = getattr(frame, 'duration', None)
                    selected_end = timestamp + duration * frame.time_base if duration else None
                else:
                    # Do not extend the final frame past its actual display interval.
                    if selected_end is None and container.duration is not None:
                        selected_end = origin + Fraction(container.duration, av.time_base)
                    if selected_end is not None and target >= selected_end:
                        selected = None
                if selected is not None:
                    return selected
    except (av.error.FFmpegError, ValueError, TypeError, IndexError) as exc:
        raise SpatialRenderError(f'frame timestamp probe failed in {path.name}: {exc}') from exc
    raise SpatialRenderError(f'no source frame at {source_time}s in {path.name}')


def _decode(path: Path, output: Path, *, source_time: float | None = None) -> None:
    arguments = []
    filters = []
    if source_time is not None:
        pts = _displayed_frame_pts(path, source_time)
        arguments = ['-ss', str(source_time), '-noaccurate_seek', '-copyts']
        filters.append(f'select=eq(pts\\,{pts})')
    filters.extend(['scale=trunc(iw*sar):ih', 'setsar=1'])
    attempts = [arguments] if source_time is None else [arguments, ['-copyts']]
    for input_arguments in attempts:
        _ffmpeg([*input_arguments, '-i', str(path), '-map', '0:v:0', '-frames:v', '1',
                 '-vf', ','.join(filters), '-fps_mode', 'vfr',
                 '-pix_fmt', 'rgba' if source_time is None else 'rgb24',
                 '-threads', '1', str(output)])
        if output.is_file() and output.stat().st_size:
            return
        # FFmpeg's independent demuxer seek can also skip the selected PTS.
        # Keep that exact timestamp, but retry from the start before failing.
        output.unlink(missing_ok=True)
    raise SpatialRenderError(f"no source frame at {source_time}s in {path.name}")


def _prepare_assets(spec: dict, frame: dict, prepared: dict, root: Path, temporary: Path,
                    *, reference: bool, media_session=None, pixels=False,
                    _scratch_files: list[Path] | None = None) -> dict[str, dict]:
    sources = {source['id']: _asset_path(source['path'], root) for source in spec['sources']}
    images = {name: _asset_path(asset['path'], root)
              for name, asset in spec.get('spatial', {}).get('assets', {}).items()}
    nodes = {tuple(node['occurrence_path']): node for node in _walk(frame['children'])}
    moving_paths = [tuple(node['path']) for node in _walk(prepared['nodes'])
                    if node.get('motion') or bool({'rotate', 'scale_x', 'scale_y'} & node.get('media_motion', {}).keys())]
    decoded = {}
    probed = set()
    videos = {}
    for node in _walk(prepared['nodes']):
        path = '/'.join(node['path'])
        original = nodes[tuple(node['path'])]
        kind = node['kind']
        if kind not in {'component', 'shape', 'text', 'image', 'video', 'caption'}:
            raise SpatialRenderError(f"{path}: {kind} rendering is not supported by this preview slice")
        content = original.get('content')
        if kind not in {'video', 'image'} or content is None:
            continue
        asset_id = content.get('asset_id')
        source = (sources if kind == 'video' else images).get(asset_id)
        if source is None or not source.is_file():
            raise SpatialRenderError(f"{path}: unavailable {kind} asset {asset_id!r}")
        address = tuple(node['path'])
        raster = reference or any(address[:len(parent)] == parent for parent in moving_paths)
        if kind == 'video':
            media = original.get('media')
            if media is None:
                raise SpatialRenderError(f"{path}: unresolved video timing")
            if not media['visible']:
                continue
            if source not in probed:
                probe = (media_session.probe(source) if media_session is not None else
                         json.loads(_run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                         '-show_entries', 'stream=pix_fmt:stream_tags', '-of', 'json', str(source)])))
                stream = (probe.get('streams') or [{}])[0]
                pixel_format = stream.get('pix_fmt', '')
                tags = {key.lower(): str(value) for key, value in stream.get('tags', {}).items()}
                if (tags.get('alpha_mode', '0') != '0' or pixel_format == 'pal8'
                        or re.match(r'^(yuva|gbrap|rgba|bgra|argb|abgr|ya)', pixel_format)):
                    raise SpatialRenderError(f"{path}: video alpha is not supported by this preview slice")
                probed.add(source)
            source_time = media['source_time_s']
            # Raster motion needs a file even when an ordinary occurrence uses
            # these same source pixels. Their preparation formats cannot share
            # one cache entry, regardless of traversal order.
            key = (source, source_time, raster if pixels else False)
        else:
            if media_session is not None:
                key = (source, None)
                if key not in decoded:
                    try:
                        decoded[key] = media_session.image_data(source)
                    except ValueError as exc:
                        raise SpatialRenderError(f"{path}: {exc}") from exc
                node['image'] = decoded[key]
                continue
            source_time = None
            key = (source, None)
        if key not in decoded:
            png = temporary / f'asset-{len(decoded)}.png'
            try:
                if pixels and kind == 'video' and media_session is not None and not raster:
                    decoded[key] = media_session.pixels(source, source_time=source_time, occurrence=address)
                elif media_session is None:
                    _decode(source, png, source_time=source_time)
                else:
                    media_session.decode(source, png, source_time=source_time, occurrence=tuple(node['path']))
            except ValueError as exc:
                raise SpatialRenderError(f"{path}: {exc}") from exc
            if key not in decoded:
                decoded[key] = png
                if _scratch_files is not None:
                    _scratch_files.append(png)
        png = decoded[key]
        if kind == 'image':
            node['image'] = _image_data(png)
        else:
            identity = f'video{len(videos)}'
            width, height = ((png.width, png.height) if not isinstance(png, Path) else _png_size(png))
            node['video'] = {'id': identity, 'width': width, 'height': height,
                             'black_image': _solid_image(0, 1, 1),
                             'white_image': _solid_image(255, 1, 1)}
            # Browser transforms resample media together with its graphics.
            # Paint a decoded still there so fractional translation/scale cannot
            # diverge from the browser's clip and interpolation at sharp edges.
            address = tuple(node['path'])
            if any(address[:len(parent)] == parent for parent in moving_paths):
                node['video']['raster_image'] = _image_data(png)
            if reference:
                node['video']['reference_image'] = _image_data(png)
            videos[identity] = {'path': node['path'], 'asset_id': asset_id,
                                'source_time_s': source_time, 'decoded': png}
    return videos


def _compose(temporary: Path, canvas: dict, planes: list[dict], videos: dict, output: Path | None,
             *, paint_cache=None):
    if not planes:
        if output is None:
            from moviestar.spatial_composite import _read_png
            if paint_cache is None:
                return _read_png(temporary / 'base.png').reformat(format='rgb24')
            import av
            base_path = temporary / 'base.png'
            width, height = canvas['width'], canvas['height']
            def load():
                frame = _read_png(base_path).reformat(format='rgb24')
                if (frame.width, frame.height) != (width, height):
                    raise ValueError('browser capture dimensions do not match the canvas')
                return (frame.to_ndarray(format='rgb24'),)
            try:
                rgb = paint_cache.pixels(base_path, ((width, height), 'rgb24'), load)[0]
                return av.VideoFrame.from_ndarray(rgb, format='rgb24')
            except (av.error.FFmpegError, OSError, ValueError, TypeError, StopIteration, MemoryError) as exc:
                raise SpatialRenderError(f'in-process video composition failed: {exc}') from exc
        shutil.copyfile(temporary / 'base.png', output)
        return
    for plane in planes:
        rect = plane['rect']
        if rect['width'] <= 0 or rect['height'] <= 0:
            raise SpatialRenderError(f"{'/'.join(plane['path'])}: unresolved video geometry")
    import av
    from moviestar.spatial_composite import compose
    try:
        return compose(temporary, canvas, planes, videos, output, paint_cache=paint_cache)
    except (av.error.FFmpegError, OSError, ValueError, TypeError, StopIteration, MemoryError) as exc:
        raise SpatialRenderError(f'in-process video composition failed: {exc}') from exc


def _publish(staged: Path, destination: Path) -> None:
    # Staging beside the destination makes replacement atomic across filesystems.
    with NamedTemporaryFile(dir=destination.parent, suffix='.png', delete=False) as handle:
        target = Path(handle.name)
    try:
        shutil.copyfile(staged, target)
        os.replace(target, destination)
    finally:
        target.unlink(missing_ok=True)


def _validate_frame_destinations(spec, root, output_path, layout_output_path, reference_path):
    destinations = [Path(path).resolve() for path in (output_path, layout_output_path, reference_path) if path]
    asset_paths = {_asset_path(source['path'], root) for source in spec['sources']}
    asset_paths.update(_asset_path(asset['path'], root) for asset in spec.get('spatial', {}).get('assets', {}).values())
    if len(set(destinations)) != len(destinations):
        raise SpatialRenderError('preview output paths must be distinct')
    for destination in destinations:
        if destination.suffix.lower() != '.png' or not destination.parent.is_dir():
            raise SpatialRenderError('preview output must be a PNG in an existing directory')
        if destination in asset_paths:
            raise SpatialRenderError('preview output cannot overwrite a project asset')


def _raster_planes(planes, logical, raster):
    """Convert placement only; layout reports and authored geometry stay logical."""
    scale = {key: raster[axis]/logical[axis] for axis, keys in
             [('width', ('x', 'width')), ('height', ('y', 'height'))] for key in keys}
    result = []
    for plane in planes:
        # Chrome scales the mask at these exact coordinates. Rounding each
        # field can exclude partially covered edge pixels and shift sampling.
        rect = {key: value*scale[key] for key, value in plane['rect'].items()}
        updated = {**plane, 'rect': rect}
        if 'clip' in plane:
            updated['clip'] = {key: value*scale[key] for key, value in plane['clip'].items()}
        result.append(updated)
    return result


def render_spatial_frame(spec: dict, frame: dict, canvas: dict, *,
                         output_path: Path, project_root: Path | None = None,
                         layout_output_path: Path | None = None,
                         reference_path: Path | None = None, browser_session=None, media_session=None,
                         _pixel_sink=None, _render_size=None) -> dict:
    """Render a single PNG; the optional browser reference supports parity tests."""
    from moviestar.spatial_dependencies import require_spatial_dependencies
    require_spatial_dependencies()
    root = (project_root or Path.cwd()).resolve()
    for diagnostic in frame.get('diagnostics', []):
        if diagnostic.get('severity') != 'warning':
            raise SpatialRenderError(f"{diagnostic['code']} at {'/'.join(diagnostic['path'])}")
    if _render_size is not None and frame.get('kind') in {'transition', 'preset'}:
        raise SpatialRenderError('direct preview raster requires a structured scene frame')
    if frame.get('kind') == 'transition':
        from moviestar.spatial_transition import render_transition_frame
        return render_transition_frame(spec, frame, canvas, output_path=output_path, project_root=root,
            layout_output_path=layout_output_path, reference_path=reference_path,
            browser_session=browser_session, media_session=media_session)
    if frame.get('kind') == 'preset':
        from moviestar.spatial_preset import render_preset_frame
        return render_preset_frame(spec, frame, canvas, output_path=output_path, project_root=root,
            layout_output_path=layout_output_path, reference_path=reference_path, browser_session=browser_session)
    _validate_frame_destinations(spec, root, output_path, layout_output_path, reference_path)
    prepared = prepare_layout_frame(frame, canvas, project_root=root)
    raster_canvas = prepared['canvas']
    if _render_size is not None:
        width, height = _render_size
        if any(type(n) is not int or n <= 0 for n in (width, height)) or width > canvas['width'] or height > canvas['height']:
            raise SpatialRenderError('preview raster must have positive integer dimensions within the logical canvas')
        raster_canvas = {'width': width, 'height': height}
    for diagnostic in prepared['diagnostics']:
        if diagnostic.get('severity') == 'error':
            raise SpatialRenderError(f"{diagnostic['code']} at {'/'.join(diagnostic['path'])}")
    from contextlib import nullcontext
    paint_cache = getattr(browser_session, '_paint_cache', None)
    use_session_scratch = (_pixel_sink is not None and browser_session is not None
                           and paint_cache is not None and media_session is not None
                           and output_path is None and layout_output_path is None
                           and reference_path is None)
    scratch_context = (nullcontext(paint_cache.paint_scratch()) if use_session_scratch
                       else TemporaryDirectory(prefix='moviestar-frame-'))
    scratch_files: list[Path] = []
    with scratch_context as directory:
        temporary = Path(directory)
        asset_directory = media_session.frame_scratch() if use_session_scratch else temporary
        if paint_cache is not None:
            paint_cache._streaming_dir = str(temporary) if use_session_scratch else None
        try:
            videos = _prepare_assets(spec, frame, prepared, root, asset_directory,
                                     reference=reference_path is not None, media_session=media_session,
                                     pixels=_pixel_sink is not None,
                                     _scratch_files=scratch_files if use_session_scratch else None)
            request = {**prepared, 'paint_dir': str(temporary),
                       'reference_path': str(temporary / 'reference.png') if reference_path else None,
                       'layout_output_path': str(temporary / 'layout.png') if layout_output_path else None}
            if _render_size is not None:
                request['raster_canvas'] = raster_canvas
            measured = browser_session.run(request) if browser_session is not None else _run_browser(request)
            regions = inspect_reserved_regions(frame, prepared['canvas'], measured['boxes'])
            measured['diagnostics'].extend(regions['diagnostics'])
            for diagnostic in measured['diagnostics']:
                if diagnostic.get('severity') == 'error':
                    region = f"; reserved region {diagnostic['region_id']!r}" if 'region_id' in diagnostic else ''
                    detail = diagnostic.get('message', diagnostic.get('reason', ''))
                    suffix = f": {detail}" if detail else ''
                    raise SpatialRenderError(f"{diagnostic['code']} at {'/'.join(diagnostic['path'])}{region}{suffix}",
                        diagnostics=[diagnostic])
            staged = temporary / 'rendered.png'
            try:
                planes = measured['video_planes']
                if _render_size is not None:
                    planes = _raster_planes(planes, canvas, raster_canvas)
                picture = _compose(temporary, raster_canvas, planes, videos,
                                   None if _pixel_sink is not None else staged, paint_cache=paint_cache)
            except BaseException:
                if paint_cache is not None:
                    paint_cache.clear()
                raise
            if _pixel_sink is not None:
                _pixel_sink(picture)
            else:
                _publish(staged, output_path.resolve())
            if layout_output_path:
                _publish(temporary / 'layout.png', layout_output_path.resolve())
            if reference_path:
                _publish(temporary / 'reference.png', reference_path.resolve())
        finally:
            if paint_cache is not None:
                paint_cache._streaming_dir = None
            for asset_file in scratch_files:
                asset_file.unlink(missing_ok=True)
    return {'view': 'rendered', 'canvas': prepared['canvas'], 'boxes': measured['boxes'],
            'reserved_regions': regions['reserved_regions'],
            'scene_layout': measured['scene_layout'],
            'diagnostics': [*prepared['diagnostics'], *measured['diagnostics']],
            'media': [{**{key: value for key, value in videos[plane['id']].items() if key != 'decoded'},
                       'rect': plane['rect']} for plane in measured['media_planes']],
            'artifact': str(output_path.resolve()) if output_path else None,
            'layout_artifact': str(layout_output_path.resolve()) if layout_output_path else None}


def render_spatial_pixels(spec, frame, canvas, *, project_root, browser_session, media_session, render_size=None):
    """Internal streaming adapter; still/reference commands retain PNG output."""
    if frame.get('kind') in {'transition', 'preset'}:
        if render_size is not None:
            raise SpatialRenderError('direct preview raster requires a structured scene frame')
        # Preserve the established blend/preset algorithms with bounded scratch
        # images for this frame, never a sequence proportional to movie length.
        from moviestar.spatial_composite import _read_png
        with TemporaryDirectory(prefix='moviestar-pixel-fallback-') as folder:
            path = Path(folder) / 'frame.png'
            render_spatial_frame(spec, frame, canvas, output_path=path, project_root=project_root,
                browser_session=browser_session, media_session=media_session)
            return _read_png(path).reformat(format='rgb24')
    pictures = []
    render_spatial_frame(spec, frame, canvas, output_path=None, project_root=project_root,
        browser_session=browser_session, media_session=media_session, _pixel_sink=pictures.append, _render_size=render_size)
    return pictures[0]
