"""One bounded browser-paint entry owned by a single rendering session."""
from hashlib import sha256
from copy import deepcopy
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory


_UNIFORM_MOTION_FIELDS = {'scene_time_s', 'translate_x', 'translate_y', 'scale', 'opacity'}
_MOTION_KEYS = ('media_motion', 'motion')


def _walk(nodes):
    for node in nodes:
        yield node
        yield from _walk(node.get('children', []))


def _image_token(value: str) -> dict[str, str]:
    digest = getattr(value, 'digest', None)
    if not isinstance(digest, str):
        digest = sha256(value.encode('utf-8')).hexdigest()
    return {'__sha256__': digest}


def _visual_nodes(nodes):
    """Copy changed branches, removing unused motion clocks and compacting image blobs."""
    result = []
    for node in nodes:
        visual = node
        for field in _MOTION_KEYS:
            if node.get(field):
                visual = {**visual, field: {
                    k: v for k, v in node[field].items() if k != 'scene_time_s'}}
        image = node.get('image')
        if isinstance(image, str) and len(image) > 128:
            visual = {**visual, 'image': _image_token(image)}
        if node.get('children'):
            children = _visual_nodes(node['children'])
            if any(a is not b for a, b in zip(children, node['children'])):
                visual = {**visual, 'children': children}
        result.append(visual)
    return result


def _visual_fonts(fonts):
    result = []
    changed = False
    for entry in fonts:
        url = entry.get('url')
        if isinstance(url, str) and len(url) > 128:
            result.append({**entry, 'url': _image_token(url)})
            changed = True
        else:
            result.append(entry)
    return result if changed else fonts


class PaintCache:
    def __init__(self, *, max_bytes=64*1024*1024, max_decoded_bytes=128*1024*1024):
        if max_bytes < 0 or max_decoded_bytes < 0:
            raise ValueError('paint budget must be nonnegative')
        self.max_bytes = max_bytes
        self.max_decoded_bytes = max_decoded_bytes
        self._generation = 0
        self._streaming_dir = None
        self._scratch = None
        self._paint_scratch = None
        self.clear()

    def paint_scratch(self) -> Path:
        if self._paint_scratch is None:
            self._paint_scratch = TemporaryDirectory(prefix='moviestar-paint-session-')
        return Path(self._paint_scratch.name)

    def _prune_streaming_paint_dir(self, paint_dir: str) -> None:
        folder = Path(paint_dir)
        (folder / 'base.png').unlink(missing_ok=True)
        for stale in folder.glob('video*-white.png'):
            stale.unlink(missing_ok=True)
        self._synced_dir = None

    def _clear_entry(self):
        self._generation += 1
        self._entry = None
        self.retained_bytes = 0
        self._pixels = {}
        self._meta = {}
        self.decoded_bytes = 0
        self._synced_dir = None
        if self._scratch is not None:
            self._scratch.clear_buffers()

    def clear(self):
        self._clear_entry()
        self._streaming_dir = None
        self._scratch = None
        if self._paint_scratch is not None:
            self._paint_scratch.cleanup()
            self._paint_scratch = None

    def pixels(self, path, key, load, *, with_meta=False):
        """Borrow read-only channels of this entry, never source video pixels.

        Copy only admitted channels into compact owned arrays, so a mask crop
        cannot keep a full-canvas decoder frame or padded native plane alive.
        Keep the first fitting channels until visual invalidation: replacing a
        useful entry on every oversized miss would thrash across many layers.
        """
        try:
            if self._entry is None or self.max_decoded_bytes == 0:
                return load()
            path = Path(path)
            artifact = next((data for name, data in self._entry[2] if name == path.name), None)
            trusted_stream = (self._streaming_dir is not None
                              and str(path.parent) == self._streaming_dir
                              and self._synced_dir == self._streaming_dir)
            if trusted_stream:
                if artifact is None:
                    self.clear()
                    return load()
            else:
                # Temporary paths are reused. Verify the captured bytes, not a
                # filename/mtime, before lending any decoded content to a caller.
                if (artifact is None or path.stat().st_size != len(artifact)
                        or path.read_bytes() != artifact):
                    self.clear()
                    return load()
            identity = path.name, key
            if identity in self._pixels:
                cached = self._pixels[identity]
                return (cached, self._meta.get(identity)) if with_meta else cached
            loaded = load()
            channels, computed_meta = loaded if with_meta else (loaded, None)
            size = sum(channel.nbytes for channel in channels)
            if size <= self.max_decoded_bytes - self.decoded_bytes:
                owned = tuple(channel.copy(order='C') for channel in channels)
                for channel in owned:
                    channel.setflags(write=False)
                self._pixels[identity] = owned
                if with_meta:
                    self._meta[identity] = computed_meta
                self.decoded_bytes += size
                return (owned, computed_meta) if with_meta else owned
            return (channels, computed_meta) if with_meta else channels
        except BaseException:
            self.clear()
            raise

    @staticmethod
    def key(request):
        # Fail closed for future request modes/fields. All node data, including
        # captions/active words, images, styles, dimensions and paths stays keyed.
        allowed = {'scene_id', 'canvas', 'reserved_regions', 'scene_time_s',
                   'result_time_s', 'root_style', 'scene_layout', 'nodes',
                   'diagnostics', 'paint_dir', 'reference_path', 'layout_output_path',
                   'output_path', 'fonts', 'raster_canvas'}
        if (not request.get('paint_dir') or set(request)-allowed
                or any(request.get(k) for k in ('reference_path', 'layout_output_path', 'output_path'))):
            return None
        if 'raster_canvas' in request:
            raster, logical = request['raster_canvas'], request.get('canvas', {})
            if (not isinstance(raster, dict) or set(raster) != {'width', 'height'}
                    or any(type(raster[k]) is not int or not 0 < raster[k] <= logical.get(k, 0)
                           for k in ('width', 'height'))):
                return None
        if 'fonts' in request:
            fonts = request['fonts']
            if not isinstance(fonts, list):
                return None
            for entry in fonts:
                if (not isinstance(entry, dict)
                        or set(entry) - {'family', 'weight', 'url'}
                        or ('url' in entry and not isinstance(entry['url'], str))):
                    return None
        for node in _walk(request.get('nodes', [])):
            if ((node.get('motion') and node.get('kind') != 'caption')
                    or ('image' in node and not isinstance(node['image'], str))
                    or any(node.get('video', {}).get(k) for k in ('raster_image', 'reference_image'))):
                return None
            for field in _MOTION_KEYS:
                if field in node:
                    motion = node[field]
                    if not isinstance(motion, dict) or set(motion) != _UNIFORM_MOTION_FIELDS:
                        return None
        # spatial_dom.mjs consumes resolved visual state, never these two root
        # clocks. Caption transforms and media crops are already sampled. Only
        # their clocks can be ignored, so a new cue, highlight or pose repaints.
        visual = {k: v for k, v in request.items() if k not in {
            'paint_dir', 'reference_path', 'layout_output_path', 'output_path',
            'scene_time_s', 'result_time_s'}}
        if 'nodes' in visual:
            visual['nodes'] = _visual_nodes(visual['nodes'])
        if 'fonts' in visual:
            visual['fonts'] = _visual_fonts(visual['fonts'])
        # CSS shorthand/longhand application order can affect paint. Preserve
        # object insertion order too; equivalent-but-reordered maps may miss.
        return sha256(json.dumps(visual, separators=(',', ':'), allow_nan=False).encode()).digest()

    def restore(self, request):
        paint_dir = request.get('paint_dir')
        if self._entry is None:
            if self._streaming_dir is not None and paint_dir == self._streaming_dir:
                self._prune_streaming_paint_dir(paint_dir)
            return None
        key, report, artifacts = self._entry
        if self.key(request) != key:
            if self._streaming_dir is not None and paint_dir == self._streaming_dir:
                self._prune_streaming_paint_dir(paint_dir)
            return None
        if not (self._streaming_dir is not None
                and paint_dir == self._streaming_dir
                and paint_dir == self._synced_dir):
            for name, data in artifacts:
                (Path(paint_dir) / name).write_bytes(data)
            self._synced_dir = paint_dir
        # Callers append per-frame reservation diagnostics. Never lend mutable
        # report state back to a consumer or let a hit poison the next frame.
        current = json.loads(report)
        motions = {tuple(node['path']): node for node in _walk(request.get('nodes', []))
                   if node.get('media_motion') or node.get('motion')}
        # The browser echoes the sampled records, including their current clocks.
        for box in current.get('boxes', []):
            node = motions.get(tuple(box.get('path', [])))
            if node:
                for field in _MOTION_KEYS:
                    if field in node:
                        box[field] = deepcopy(node[field])
        return current

    def store(self, request, result):
        self._clear_entry()
        key = self.key(request)
        if (key is None or not isinstance(result.get('video_planes'), list)
                or any(d.get('severity') == 'error' for d in result.get('diagnostics', []))):
            return
        paint_dir = request['paint_dir']
        names = ['base.png']
        for plane in result['video_planes']:
            identity = plane.get('id', '')
            if not re.fullmatch(r'video[0-9]+', identity):
                return
            if 'raster_clip' in plane:
                rc = plane['raster_clip']
                if (not isinstance(rc, list) or len(rc) != 4
                        or any(type(v) is not int or v < 0 for v in rc)
                        or rc[2] < rc[0] or rc[3] < rc[1]):
                    return
                if rc[2] == rc[0] or rc[3] == rc[1]:
                    continue
            names.append(f'{identity}-white.png')
        report = json.dumps(result).encode()
        paths = [Path(paint_dir) / name for name in names]
        if len(report) + sum(path.stat().st_size for path in paths) > self.max_bytes:
            return
        artifacts = tuple((name, path.read_bytes()) for name, path in zip(names, paths))
        size = len(report) + sum(len(data) for _, data in artifacts)
        if size <= self.max_bytes:
            self._entry = key, report, artifacts
            self.retained_bytes = size
            self._synced_dir = paint_dir
