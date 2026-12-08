"""Bounded source preparation owned by one spatial rendering job.

No cross-job state or rendered-clip cache. Each occurrence has an independent
cursor so the same recording can appear at unrelated source times.
"""
from collections import OrderedDict
import base64
from fractions import Fraction
from hashlib import sha256
import math
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic

import av


class SpatialMediaError(ValueError):
    pass


class _TaggedDataUri(str):
    """Immutable data URI carrying a precomputed SHA-256 digest for PaintCache.key."""
    __slots__ = ('digest',)


def _encode_image_uri(raw: bytes) -> _TaggedDataUri:
    uri = _TaggedDataUri('data:image/png;base64,' + base64.b64encode(raw).decode('ascii'))
    uri.digest = sha256(uri.encode('ascii')).hexdigest()
    return uri


def _identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class _Cursor:
    def __init__(self, path):
        self.path = path
        self.container = None
        self.reformatter = None
        self._open()

    def _open(self):
        self.container = av.open(str(self.path), timeout=60)
        try:
            self.stream = self.container.streams.video[0]
            self.stream.codec_context.thread_count = 1
            self.origin = Fraction(self.container.start_time or 0, av.time_base)
            self.reformatter = av.video.reformatter.VideoReformatter()
            self.reset()
        except BaseException:
            self.close()
            raise

    def reset(self):
        self.frames = None
        self.current = self.next = None
        self.eof = False
        self.last_target = None

    def close(self):
        if self.container is not None:
            self.container.close()
            self.container = None
        self.reformatter = None
        self.reset()

    def _next(self, deadline):
        while True:
            if monotonic() > deadline:
                raise SpatialMediaError(f'frame timestamp probe timed out in {self.path.name}')
            try:
                frame = next(self.frames)
            except StopIteration:
                self.eof = True
                return None
            if frame.pts is not None:
                return frame, frame.pts * frame.time_base

    def select(self, at, max_gap):
        target = self.origin + Fraction(str(at))
        deadline = monotonic() + 60
        seek = (self.frames is None or self.current is None or target < self.current[1]
                or (self.last_target is not None and target-self.last_target > max_gap))
        if seek:
            self.reset()
            try:
                self.container.seek(int(target / self.stream.time_base), stream=self.stream, backward=True)
            except av.error.FFmpegError:
                self.close()
                self._open()
            self.frames = self.container.decode(self.stream)
        self.last_target = target
        while True:
            if self.next is None and not self.eof:
                self.next = self._next(deadline)
            if self.next is None or self.next[1] > target:
                break
            self.current, self.next = self.next, None
        if self.current is None and seek:
            # Some demuxers overshoot even backward seeks. Match the reference
            # renderer's recovery by reopening from the beginning once.
            self.close()
            self._open()
            self.frames = self.container.decode(self.stream)
            self.last_target = target
            while True:
                self.next = self._next(deadline)
                if self.next is None or self.next[1] > target:
                    break
                self.current, self.next = self.next, None
        if self.current is None:
            raise SpatialMediaError(f'no source frame at {at}s in {self.path.name}')
        frame, timestamp = self.current
        if self.eof:
            duration = getattr(frame, 'duration', None)
            end = (timestamp + duration*frame.time_base if duration else
                   self.origin + Fraction(self.container.duration, av.time_base)
                   if self.container.duration is not None else None)
            if end is not None and target >= end:
                raise SpatialMediaError(f'no source frame at {at}s in {self.path.name}')
        return frame


class MediaSession:
    def __init__(self, *, max_decoders=5, max_gap_s=2, image_cache_bytes=64*1024*1024):
        if max_decoders < 1 or max_gap_s <= 0 or image_cache_bytes < 0:
            raise ValueError('invalid media session limits')
        self.max_decoders = max_decoders
        self.max_gap = Fraction(str(max_gap_s))
        self.image_budget = image_cache_bytes
        self._identities, self._probes = {}, {}
        self._decoders, self._images = OrderedDict(), OrderedDict()
        self._temporary = TemporaryDirectory(prefix='moviestar-source-job-')
        self._frame_scratch = None
        self._image_bytes = 0
        self._next_image = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.callback(self._temporary.cleanup)
            if self._frame_scratch is not None:
                stack.callback(self._frame_scratch.cleanup)
                self._frame_scratch = None
            stack.callback(self._identities.clear)
            stack.callback(self._probes.clear)
            stack.callback(self._images.clear)
            stack.callback(self._decoders.clear)
            for decoder in self._decoders.values():
                stack.callback(decoder.close)

    def frame_scratch(self) -> Path:
        if self.closed:
            raise SpatialMediaError('media session is closed')
        if self._frame_scratch is None:
            self._frame_scratch = TemporaryDirectory(prefix='moviestar-frame-session-')
        return Path(self._frame_scratch.name)

    def _evict_images_for(self, needed: int) -> None:
        while self._images and self._image_bytes + needed > self.image_budget:
            _, (old_path, old_size, _) = self._images.popitem(last=False)
            self._image_bytes -= old_size
            old_path.unlink(missing_ok=True)

    def image_data(self, path) -> str:
        from moviestar.spatial_render import _decode
        path = self._check(path)
        if path in self._images:
            entry = self._images[path]
            cached, current_size, uri = entry
            if uri is not None:
                self._images.move_to_end(path)
                return uri
            uri = _encode_image_uri(cached.read_bytes())
            self._images.pop(path)
            extra = len(uri)
            if current_size + extra <= self.image_budget:
                self._evict_images_for(extra)
                entry[1] = current_size + extra
                entry[2] = uri
                self._image_bytes += extra
            self._images[path] = entry
            return uri
        scratch = Path(self._temporary.name) / f'{self._next_image}.png'
        self._next_image += 1
        try:
            _decode(path, scratch)
            raw = scratch.read_bytes()
            uri = _encode_image_uri(raw)
            file_size = len(raw)
            total_size = file_size + len(uri)
            if total_size <= self.image_budget:
                self._evict_images_for(total_size)
                self._images[path] = [scratch, total_size, uri]
                self._image_bytes += total_size
            elif file_size <= self.image_budget:
                self._evict_images_for(file_size)
                self._images[path] = [scratch, file_size, None]
                self._image_bytes += file_size
            else:
                scratch.unlink(missing_ok=True)
            return uri
        except BaseException:
            scratch.unlink(missing_ok=True)
            raise

    def _check(self, path):
        if self.closed:
            raise SpatialMediaError('media session is closed')
        path = Path(path).resolve()
        identity = _identity(path)
        if path in self._identities and self._identities[path] != identity:
            raise SpatialMediaError(f'source changed during render: {path.name}')
        self._identities[path] = identity
        return path

    def probe(self, path):
        import json
        from moviestar.spatial_render import _run
        path = self._check(path)
        if path not in self._probes:
            self._probes[path] = json.loads(_run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream=pix_fmt:stream_tags:stream_side_data', '-of', 'json', str(path)]))
        return self._probes[path]

    def pixels(self, path, *, source_time, occurrence=()):
        """Return an owned RGB frame; compatibility decoding stays per-frame."""
        fallback = Path(self._temporary.name) / 'pixel-fallback.png'
        try:
            picture = self.decode(path, fallback, source_time=source_time,
                                  occurrence=occurrence, _return_pixels=True)
            if picture is not None:
                return picture
            with av.open(str(fallback)) as container:
                container.streams.video[0].codec_context.thread_count = 1
                return next(container.decode(video=0)).reformat(format='rgb24')
        finally:
            fallback.unlink(missing_ok=True)

    def decode(self, path, output, *, source_time=None, occurrence=(), _return_pixels=False):
        path = self._check(path)
        output = Path(output)
        if source_time is None:
            from moviestar.spatial_render import _decode
            if path in self._images:
                entry = self._images.pop(path)
                self._images[path] = entry
                shutil.copyfile(entry[0], output)
                return
            _decode(path, output)
            size = output.stat().st_size
            if size <= self.image_budget:
                self._evict_images_for(size)
                cached = Path(self._temporary.name) / f'{self._next_image}.png'
                self._next_image += 1
                shutil.copyfile(output, cached)
                self._images[path] = [cached, size, None]
                self._image_bytes += size
            return
        if not math.isfinite(source_time) or source_time < 0:
            raise SpatialMediaError(f'no source frame at {source_time}s in {path.name}')
        if tuple(map(int, av.__version__.split('.')[:2])) < (18, 1):
            # Older supported PyAV lacks the threading API and its RGB/range
            # conversion differs. Preserve the established FFmpeg pixels and
            # bounded per-frame lifetime, without allocating forward cursors.
            from moviestar.spatial_render import _decode
            try:
                _decode(path, output, source_time=source_time)
            except ValueError as exc:
                raise SpatialMediaError(str(exc)) from exc
            return
        key = path, tuple(occurrence)
        decoder = self._decoders.pop(key, None)
        if decoder is None:
            if len(self._decoders) >= self.max_decoders:
                _, old = self._decoders.popitem(last=False)
                old.close()
            try:
                decoder = _Cursor(path)
            except (av.error.FFmpegError, ValueError, IndexError) as exc:
                raise SpatialMediaError(f'frame timestamp probe failed in {path.name}: {exc}') from exc
        self._decoders[key] = decoder
        try:
            metadata = (self.probe(path).get('streams') or [{}])[0]
            sar = decoder.stream.sample_aspect_ratio or Fraction(1)
            pixel_format = decoder.stream.codec_context.format
            # FFmpeg's anamorphic scaling and display-matrix transforms are
            # authoritative. Keep that path until an in-process equivalent
            # matches its pixels; high-bit-depth RGB quantization also differs.
            # Ordinary 8-bit square-pixel sources decode forward.
            if (pixel_format is None or any(c.bits != 8 for c in pixel_format.components)
                    or sar != 1 or metadata.get('tags', {}).get('rotate') not in (None, '0')
                    or any(s.get('side_data_type') == 'Display Matrix'
                           for s in metadata.get('side_data_list', []))):
                from moviestar.spatial_render import _decode
                _decode(path, output, source_time=source_time)
                return
            frame = decoder.select(source_time, self.max_gap)
            reformatter = decoder.reformatter or av.video.reformatter.VideoReformatter()
            rgb = reformatter.reformat(frame,
                width=int(frame.width*sar), height=frame.height, format='rgb24',
                interpolation='BICUBIC', src_color_range=frame.color_range,
                dst_color_range='JPEG', threads=1)
            if _return_pixels:
                # Reformat can return its input for already-RGB recordings.
                # Consumers must never be able to mutate a retained cursor.
                return (av.VideoFrame.from_ndarray(rgb.to_ndarray(), format='rgb24')
                        if rgb is frame else rgb)
            # Encode an owned copy: PNG timestamp assignment must never change
            # the cursor's retained decoded frame or its presentation clock.
            picture = av.VideoFrame.from_ndarray(rgb.to_ndarray(), format='rgb24')
            picture.pts, picture.time_base = 0, Fraction(1)
            codec = av.CodecContext.create('png', 'w')
            codec.width, codec.height, codec.pix_fmt = picture.width, picture.height, 'rgb24'
            codec.time_base, codec.thread_count = Fraction(1), 1
            # These intermediates live for one frame. Fast lossless compression
            # preserves RGB exactly without spending export time minimizing PNGs.
            codec.options = {'compression_level': '1'}
            output.write_bytes(b''.join(bytes(p) for p in [*codec.encode(picture), *codec.encode(None)]))
        except (av.error.FFmpegError, ValueError, TypeError, IndexError) as exc:
            if isinstance(exc, SpatialMediaError):
                raise
            raise SpatialMediaError(f'frame decode failed in {path.name}: {exc}') from exc
