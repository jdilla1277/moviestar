"""In-process composition of browser masks and decoded video pixels.

Chrome still owns layout, clipping and paint order. Integer placement retains
FFmpeg's 8-bit bilinear/overlay boundary; fractional preview placement samples
the exact scaled rectangle. Mask math retains the old 16-bit intermediates.
Placement and row-sized arithmetic buffers cover only visible media rectangles.
"""

from fractions import Fraction
from math import ceil, floor
from pathlib import Path

import av
import numpy as np


_ROWS = 128


class _ComposerScratch:
    """Session-owned native swscale contexts and bounded row buffers."""

    def __init__(self):
        self._scalers = {}
        self._to_gbrp16 = {}
        self._placed = {}
        self.to_rgb24 = av.video.reformatter.VideoReformatter()
        self.result = None
        self.generation = None
        self.base_token = None
        self.dirty_boxes = []
        self._buf_a = None
        self._buf_b = None

    def invalidate_base(self):
        self.generation = None
        self.base_token = None
        self.dirty_boxes = []

    def clear_buffers(self):
        self.invalidate_base()
        self._placed.clear()
        self._to_gbrp16.clear()
        self._scalers.clear()
        self.result = None
        self._buf_a = None
        self._buf_b = None

    def prune_slots(self, active_slots: int):
        for table in (self._scalers, self._to_gbrp16, self._placed):
            for slot in [s for s in table if s >= active_slots]:
                del table[slot]

    @staticmethod
    def _slot_get(table, slot: int, dims: tuple[int, int], factory):
        existing = table.get(slot)
        if existing is not None and existing[0] == dims:
            return existing[1]
        item = factory()
        table[slot] = (dims, item)
        return item

    def scaler(self, slot: int, width: int, height: int):
        return self._slot_get(self._scalers, slot, (width, height), av.video.reformatter.VideoReformatter)

    def to_gbrp16(self, slot: int, width: int, height: int):
        return self._slot_get(self._to_gbrp16, slot, (width, height), av.video.reformatter.VideoReformatter)

    def placed_frame(self, slot: int, width: int, height: int):
        def make():
            frame = av.VideoFrame(width, height, format='rgb24')
            np.frombuffer(frame.planes[0], dtype=np.uint8).fill(0)
            return frame
        return self._slot_get(self._placed, slot, (width, height), make)

    def result_frame(self, width: int, height: int):
        if self.result is None or (self.result.width, self.result.height) != (width, height):
            frame = av.VideoFrame(width, height, format='gbrp16le')
            frame.pts, frame.time_base = 0, Fraction(1, 25)
            for plane in frame.planes:
                np.frombuffer(plane, dtype='<u2').fill(0)
            self.result = frame
            self.invalidate_base()
        return self.result

    def row_buffers(self, rows: int, width: int):
        if self._buf_a is None or self._buf_a.shape[0] < rows or self._buf_a.shape[1] < width:
            alloc_rows = max(rows, _ROWS)
            self._buf_a = np.empty((alloc_rows, width), dtype=np.uint32)
            self._buf_b = np.empty((alloc_rows, width), dtype=np.uint32)
        return self._buf_a[:rows, :width], self._buf_b[:rows, :width]


class _PreparedMask:
    __slots__ = ('channels', 'subslice', 'bands', 'scratch', 'overlaps_prior')

    def __init__(self, channels, subslice, bands=None, scratch=None, overlaps_prior=True):
        self.channels = channels
        self.subslice = subslice
        self.bands = bands
        self.scratch = scratch
        self.overlaps_prior = overlaps_prior


class _PlacementSource:
    __slots__ = ('source', 'subslice', 'scratch', 'slot')

    def __init__(self, source, subslice, scratch, slot):
        self.source = source
        self.subslice = subslice
        self.scratch = scratch
        self.slot = slot


def _read_png(path: Path):
    with av.open(str(path)) as container:
        container.streams.video[0].codec_context.thread_count = 1
        frame = next(container.decode(video=0))
    frame.pts, frame.time_base = 0, Fraction(1, 25)
    return frame


def _channels(frame):
    return [np.frombuffer(plane, dtype='<u2').reshape(frame.height, plane.line_size // 2)[:, :frame.width]
            for plane in frame.planes]


def _visible_bounds(rect: dict, width: int, height: int) -> tuple[int, int, int, int]:
    if any(not float(value).is_integer() for value in rect.values()):
        x, y = rect['x'], rect['y']
        left, top = max(0, floor(x)), max(0, floor(y))
        right, bottom = min(width, ceil(x + rect['width'])), min(height, ceil(y + rect['height']))
    else:
        x, y = int(rect['x']), int(rect['y'])
        left, top = max(0, x), max(0, y)
        right, bottom = min(width, x + int(rect['width'])), min(height, y + int(rect['height']))
    return (0, 0, 0, 0) if right <= left or bottom <= top else (left, top, right, bottom)


def _place_video(path, rect: dict, width: int, height: int):
    if isinstance(path, _PlacementSource):
        raw_source, _subslice, _scratch, _slot = path.source, path.subslice, path.scratch, path.slot
    else:
        raw_source, _subslice, _scratch, _slot = path, None, None, 0
    source = raw_source if isinstance(raw_source, av.VideoFrame) else _read_png(raw_source)
    if any(not float(value).is_integer() for value in rect.values()):
        return _place_fractional_video(source, rect, width, height, _subslice=_subslice, _scratch=_scratch, _slot=_slot)
    rect = {key: int(value) for key, value in rect.items()}
    x, y, rw, rh = rect['x'], rect['y'], rect['width'], rect['height']
    left, top = max(0, x), max(0, y)
    right, bottom = min(width, x + rw), min(height, y + rh)
    if right <= left or bottom <= top:
        return None
    if _subslice is None:
        nl, nt, nr, nb = left, top, right, bottom
    else:
        y0, y1, x0, x1 = _subslice
        nl, nt, nr, nb = left + x0, top + y0, left + x1, top + y1
    pw, ph = nr - nl, nb - nt
    # Preserve the full bilinear resize before cropping: rescaling the crop
    # instead would shift its sampling phase. Pixels outside the active mask
    # intersection contribute zero and need no 16-bit format conversion.
    media = (_scratch.scaler(_slot, rw, rh).reformat(source, width=rw, height=rh, format='rgb24', interpolation='BILINEAR')
             if _scratch is not None else
             source.reformat(width=rw, height=rh, format='rgb24', interpolation='BILINEAR'))
    if _scratch is not None:
        placed = _scratch.placed_frame(_slot, pw, ph)
    else:
        placed = av.VideoFrame(pw, ph, format='rgb24')
        np.frombuffer(placed.planes[0], dtype=np.uint8).fill(0)
    target = np.frombuffer(placed.planes[0], dtype=np.uint8).reshape(ph, placed.planes[0].line_size)
    media_buf = np.frombuffer(media.planes[0], dtype=np.uint8).reshape(media.height, media.planes[0].line_size)
    target[:, :pw * 3] = media_buf[nt - y : nb - y, (nl - x) * 3 : (nr - x) * 3]
    converted = (_scratch.to_gbrp16(_slot, pw, ph).reformat(placed, format='gbrp16le')
                 if _scratch is not None else placed.reformat(format='gbrp16le'))
    return converted, (left, top, right, bottom)


def _place_fractional_video(source, rect, width, height, *, _subslice=None, _scratch=None, _slot=0):
    """Sample the exact media rectangle; Chrome's mask supplies edge coverage.

    Include every intersected pixel, but do not stretch the source to that
    integer bounding box. Map pixel centers through the original rectangle,
    clamping outside centers to the edge texel as Chrome does. Cropping to the
    canvas therefore cannot change sampling phase. Intermediate arrays remain
    bounded to a cache-resident row block using float32 separable bilinear
    interpolation while keeping gathers uint8-to-uint8 for NumPy 1.24+
    safe-casting compatibility.
    """
    x, y = rect['x'], rect['y']
    left, top = max(0, floor(x)), max(0, floor(y))
    right, bottom = min(width, ceil(x + rect['width'])), min(height, ceil(y + rect['height']))
    if right <= left or bottom <= top:
        return None
    if _subslice is None:
        nl, nt, nr, nb = left, top, right, bottom
    else:
        y0, y1, x0, x1 = _subslice
        nl, nt, nr, nb = left + x0, top + y0, left + x1, top + y1
    pw, ph = nr - nl, nb - nt
    if pw <= 0 or ph <= 0:
        return None
    if source.format.name == 'rgb24':
        plane0 = source.planes[0]
        pixels = np.frombuffer(plane0, dtype=np.uint8).reshape(
            source.height, plane0.line_size)[:, :source.width * 3].reshape(source.height, source.width, 3)
    else:
        pixels = source.to_ndarray(format='rgb24')
    sx = np.clip((np.arange(nl, nr) + .5 - x) * source.width / rect['width'] - .5,
                 0, source.width - 1)
    x0 = np.floor(sx).astype(np.intp)
    x1 = np.minimum(x0 + 1, source.width - 1)
    x_min, x_max = int(x0[0]), int(x1[-1]) + 1
    lx0, lx1 = x0 - x_min, x1 - x_min
    wx = (sx - x0).astype(np.float32)[None, :, None]
    sy = np.clip((np.arange(nt, nb) + .5 - y) * source.height / rect['height'] - .5,
                 0, source.height - 1)
    y0 = np.floor(sy).astype(np.intp)
    y1 = np.minimum(y0 + 1, source.height - 1)
    wy = (sy - y0).astype(np.float32)[:, None, None]
    if _scratch is not None:
        placed = _scratch.placed_frame(_slot, pw, ph)
    else:
        placed = av.VideoFrame(pw, ph, format='rgb24')
        np.frombuffer(placed.planes[0], dtype=np.uint8).fill(0)
    target = np.frombuffer(placed.planes[0], dtype=np.uint8).reshape(ph, placed.planes[0].line_size)
    chunk_rows = 64
    v_buf = np.empty((min(chunk_rows, ph), pw, 3), dtype=np.float32)
    v_tmp = np.empty((min(chunk_rows, ph), pw, 3), dtype=np.float32)
    u8_buf = np.empty((min(chunk_rows, ph), pw, 3), dtype=np.uint8)
    g_buf = h_buf = h_tmp = None
    for start in range(0, ph, chunk_rows):
        end = min(start + chunk_rows, ph)
        n = end - start
        sy0, sy1 = y0[start:end], y1[start:end]
        ym0, ym1 = int(sy0[0]), int(sy1[-1]) + 1
        span = ym1 - ym0
        if span > 2 * n:
            uniq_y, inv = np.unique(np.concatenate((sy0, sy1)), return_inverse=True)
            sub = pixels[uniq_y, x_min:x_max]
            ry0, ry1 = inv[:n], inv[n:]
            m = uniq_y.size
        else:
            sub = pixels[ym0:ym1, x_min:x_max]
            ry0, ry1 = sy0 - ym0, sy1 - ym0
            m = span
        if h_buf is None or h_buf.shape[0] < m:
            g_buf = np.empty((m, pw, 3), dtype=np.uint8)
            h_buf = np.empty((m, pw, 3), dtype=np.float32)
            h_tmp = np.empty((m, pw, 3), dtype=np.float32)
        gb, hb, ht = g_buf[:m], h_buf[:m], h_tmp[:m]
        np.take(sub, lx0, axis=1, out=gb)
        np.copyto(hb, gb)
        np.take(sub, lx1, axis=1, out=gb)
        np.copyto(ht, gb)
        ht -= hb
        ht *= wx
        hb += ht
        vb, vt = v_buf[:n], v_tmp[:n]
        np.take(hb, ry0, axis=0, out=vb)
        np.take(hb, ry1, axis=0, out=vt)
        vt -= vb
        vt *= wy[start:end]
        vb += vt
        np.rint(vb, out=vb)
        np.clip(vb, 0.0, 255.0, out=vb)
        np.copyto(u8_buf[:n], vb, casting='unsafe')
        target[start:end, :pw * 3] = u8_buf[:n].reshape(n, pw * 3)
    converted = (_scratch.to_gbrp16(_slot, pw, ph).reformat(placed, format='gbrp16le')
                 if _scratch is not None else placed.reformat(format='gbrp16le'))
    return converted, (left, top, right, bottom)


def _blend_rows(accumulator, mask, media, buf, shift_buf, bands=None, overlaps_prior=True):
    height, width = mask.shape
    if bands is None:
        for start in range(0, height, _ROWS):
            end = min(start + _ROWS, height)
            rows = slice(start, end)
            b = buf[:end - start, :width]
            s = shift_buf[:end - start, :width]
            # 65535**2 fits in uint32, and (z + (z >> 16) + 1) >> 16 == z // 65535
            # holds identically for every integer 0 <= z <= 65535**2 without uint32
            # overflow or hardware integer division.
            np.multiply(media[rows], mask[rows], out=b, dtype=np.uint32)
            np.right_shift(b, 16, out=s)
            np.add(b, s, out=b)
            np.add(b, 1, out=b)
            np.right_shift(b, 16, out=b)
            np.add(b, accumulator[rows], out=b)
            np.minimum(b, 65535, out=b)
            accumulator[rows] = b
        return
    for start, end, const_mask, base_zero in bands:
        if const_mask == 0:
            continue
        rows = slice(start, end)
        b = buf[:end - start, :width]
        s = shift_buf[:end - start, :width]
        if const_mask > 0:
            np.multiply(media[rows], np.uint32(const_mask), out=b, dtype=np.uint32)
        else:
            np.multiply(media[rows], mask[rows], out=b, dtype=np.uint32)
        np.right_shift(b, 16, out=s)
        np.add(b, s, out=b)
        np.add(b, 1, out=b)
        np.right_shift(b, 16, out=b)
        if overlaps_prior or not base_zero:
            np.add(b, accumulator[rows], out=b)
            np.minimum(b, 65535, out=b)
        accumulator[rows] = b


def _accumulate(accumulators, base_channels, white_channels, media_channels):
    if isinstance(white_channels, _PreparedMask):
        subslice = white_channels.subslice
        if subslice is None:
            return
        y0, y1, x0, x1 = subslice
        ph, pw = y1 - y0, x1 - x0
        if white_channels.scratch is not None:
            buf, shift_buf = white_channels.scratch.row_buffers(min(_ROWS, ph), pw)
        else:
            r = min(_ROWS, ph)
            buf = np.empty((r, pw), dtype=np.uint32)
            shift_buf = np.empty((r, pw), dtype=np.uint32)
        channel_bands = white_channels.bands or (None, None, None)
        for acc_full, mask_full, media, bands in zip(
                accumulators, white_channels.channels, media_channels, channel_bands):
            media_sub = media if media.shape == (ph, pw) else media[y0:y1, x0:x1]
            _blend_rows(acc_full[y0:y1, x0:x1], mask_full[y0:y1, x0:x1], media_sub,
                        buf, shift_buf, bands=bands, overlaps_prior=white_channels.overlaps_prior)
        return
    height, width = base_channels[0].shape
    r = min(_ROWS, height) if height else 0
    buf = np.empty((r, width), dtype=np.uint32)
    shift_buf = np.empty((r, width), dtype=np.uint32)
    for accumulator, background, foreground, media in zip(
            accumulators, base_channels, white_channels, media_channels):
        for start in range(0, height, _ROWS):
            end = min(start + _ROWS, height)
            rows = slice(start, end)
            # Subtraction must be signed; clamp before blending in uint32.
            mask = foreground[rows].astype(np.int32)
            np.subtract(mask, background[rows], out=mask)
            np.maximum(mask, 0, out=mask)
            _blend_rows(accumulator[rows], mask.view(np.uint32), media[rows], buf, shift_buf)


def _mask_subslice(masks):
    if not masks or masks[0].size == 0:
        return None
    height, width = masks[0].shape
    y0 = y1 = None
    col_mask = np.zeros(width, dtype=np.uint16)
    for start in range(0, height, _ROWS):
        end = min(start + _ROWS, height)
        combined = np.bitwise_or(masks[0][start:end], masks[1][start:end])
        np.bitwise_or(combined, masks[2][start:end], out=combined)
        row_nz = np.flatnonzero(combined.any(axis=1))
        if row_nz.size:
            if y0 is None:
                y0 = start + int(row_nz[0])
            y1 = start + int(row_nz[-1]) + 1
            np.bitwise_or(col_mask, np.bitwise_or.reduce(combined, axis=0), out=col_mask)
    if y0 is None:
        return None
    col_nz = np.flatnonzero(col_mask)
    return y0, y1, int(col_nz[0]), int(col_nz[-1]) + 1


def _paint_channels(path, width, height, bounds=None, *, paint_cache=None):
    def load():
        frame = _read_png(path).reformat(format='gbrp16le')
        if (frame.width, frame.height) != (width, height):
            label = 'browser capture' if path.name == 'base.png' else 'visibility mask'
            raise ValueError(f'{label} dimensions do not match the canvas')
        channels = _channels(frame)
        if bounds is not None:
            left, top, right, bottom = bounds
            channels = [channel[top:bottom, left:right] for channel in channels]
        return channels
    return (load() if paint_cache is None else
            paint_cache.pixels(path, ((width, height), bounds), load))


def _mask_bands(masks, base_channels, bounds, subslice):
    if subslice is None:
        return None
    left, top, _, _ = bounds
    y0, y1, x0, x1 = subslice
    ph = y1 - y0
    all_bands = []
    for mask_ch, base_ch in zip(masks, base_channels):
        m_sub = mask_ch[y0:y1, x0:x1]
        b_sub = base_ch[top + y0 : top + y1, left + x0 : left + x1]
        ch_bands = []
        for start in range(0, ph, _ROWS):
            end = min(start + _ROWS, ph)
            m_band = m_sub[start:end]
            lo, hi = int(m_band.min()), int(m_band.max())
            const_mask = lo if lo == hi else -1
            base_zero = not b_sub[start:end].any()
            ch_bands.append((start, end, const_mask, base_zero))
        all_bands.append(tuple(ch_bands))
    return tuple(all_bands)


def _paint_mask(path, width, height, bounds, base_channels, *, paint_cache=None, scratch=None, clipped=False):
    def load():
        frame = _read_png(path).reformat(format='gbrp16le')
        left, top, right, bottom = bounds
        if (left < 0 or top < 0 or right > width or bottom > height
                or right < left or bottom < top):
            raise ValueError('visibility mask dimensions do not match the canvas')
        full_size = (frame.width, frame.height) == (width, height)
        clip_size = (clipped and right > left and bottom > top
                     and (frame.width, frame.height) == (right - left, bottom - top))
        if not (full_size or clip_size):
            raise ValueError('visibility mask dimensions do not match the canvas')
        if right <= left or bottom <= top:
            empty = np.empty((0, 0), dtype=np.uint16)
            return (empty, empty, empty), (None, None)
        channels = _channels(frame)
        masks = []
        for channel, base in zip(channels, base_channels):
            fg = channel if clip_size else channel[top:bottom, left:right]
            bg = base[top:bottom, left:right]
            out = np.empty(fg.shape, dtype=np.uint16)
            for start in range(0, fg.shape[0], _ROWS):
                rows = slice(start, start + _ROWS)
                diff = fg[rows].astype(np.int32)
                np.subtract(diff, bg[rows], out=diff)
                np.maximum(diff, 0, out=diff)
                out[rows] = diff
            masks.append(out)
        subslice = _mask_subslice(masks)
        return tuple(masks), (subslice, _mask_bands(masks, base_channels, bounds, subslice))
    channels, meta = (load() if paint_cache is None else
                      paint_cache.pixels(path, ('mask', (width, height), bounds, clipped), load, with_meta=True))
    subslice, bands = meta if meta is not None else (None, None)
    return _PreparedMask(channels, subslice, bands=bands, scratch=scratch)


def compose(temporary: Path, canvas: dict, planes: list[dict], videos: dict, output: Path | None,
            *, paint_cache=None):
    width, height = canvas['width'], canvas['height']
    base_channels = _paint_channels(temporary / 'base.png', width, height, paint_cache=paint_cache)
    scratch = None
    if (paint_cache is not None
            and getattr(paint_cache, '_entry', None) is not None
            and getattr(paint_cache, 'max_bytes', 0) > 0
            and getattr(paint_cache, 'max_decoded_bytes', 0) > 0):
        scratch = getattr(paint_cache, '_scratch', None)
        if scratch is None:
            scratch = _ComposerScratch()
            paint_cache._scratch = scratch
    if scratch is not None:
        result = scratch.result_frame(width, height)
        accumulators = _channels(result)
        generation = getattr(paint_cache, '_generation', None)
        if scratch.generation == generation and scratch.base_token is base_channels:
            for dl, dt, dr, db in scratch.dirty_boxes:
                for accumulator, background in zip(accumulators, base_channels):
                    accumulator[dt:db, dl:dr] = background[dt:db, dl:dr]
        else:
            for accumulator, background in zip(accumulators, base_channels):
                accumulator[:] = background
        scratch.invalidate_base()
    else:
        result = av.VideoFrame(width, height, format='gbrp16le')
        result.pts, result.time_base = 0, Fraction(1, 25)
        for plane in result.planes:
            np.frombuffer(plane, dtype='<u2').fill(0)
        accumulators = _channels(result)
        for accumulator, background in zip(accumulators, base_channels):
            accumulator[:] = background

    next_dirty = []
    for slot, plane in enumerate(planes):
        rect_bounds = _visible_bounds(plane['rect'], width, height)
        rl, rt, rr, rb = rect_bounds
        mask_path = temporary / f"{plane['id']}-white.png"
        has_clip = 'raster_clip' in plane
        if has_clip:
            rc = plane['raster_clip']
            if (not isinstance(rc, (list, tuple)) or len(rc) != 4
                    or any(type(v) is not int for v in rc)):
                raise ValueError('visibility mask dimensions do not match the canvas')
            ml, mt, mr, mb = rc
            if ml < 0 or mt < 0 or mr > width or mb > height or mr < ml or mb < mt:
                raise ValueError('visibility mask dimensions do not match the canvas')
            mask_bounds = (ml, mt, mr, mb)
            if mr == ml or mb == mt:
                if rr > rl and rb > rt:
                    source_entry = videos[plane['id']]['decoded']
                    if not isinstance(source_entry, av.VideoFrame):
                        _read_png(source_entry)
                continue
        else:
            mask_bounds = rect_bounds
            ml, mt, mr, mb = mask_bounds
        prepared_mask = _paint_mask(mask_path, width, height, mask_bounds, base_channels,
                                    paint_cache=paint_cache, scratch=scratch, clipped=has_clip)
        if rr <= rl or rb <= rt or mr <= ml or mb <= mt:
            continue
        source_entry = videos[plane['id']]['decoded']
        if prepared_mask.subslice is None:
            if not isinstance(source_entry, av.VideoFrame):
                _read_png(source_entry)
            continue
        y0, y1, x0, x1 = prepared_mask.subslice
        raw_nl, raw_nt, raw_nr, raw_nb = ml + x0, mt + y0, ml + x1, mt + y1
        nl, nt = max(rl, raw_nl), max(rt, raw_nt)
        nr, nb = min(rr, raw_nr), min(rb, raw_nb)
        if nr <= nl or nb <= nt:
            if not isinstance(source_entry, av.VideoFrame):
                _read_png(source_entry)
            continue
        overlaps_prior = any(
            not (nr <= dl or nl >= dr or nb <= dt or nt >= db)
            for dl, dt, dr, db in next_dirty
        )
        next_dirty.append((nl, nt, nr, nb))
        place_subslice = (nt - rt, nb - rt, nl - rl, nr - rl)
        scaled = _place_video(
            _PlacementSource(source_entry, place_subslice, scratch, slot),
            plane['rect'], width, height,
        )
        if scaled is not None:
            media = scaled[0]
            if (nl, nt, nr, nb) == (raw_nl, raw_nt, raw_nr, raw_nb):
                prepared_mask.overlaps_prior = overlaps_prior
                active_mask = prepared_mask
            else:
                active_mask = _PreparedMask(
                    prepared_mask.channels,
                    (nt - mt, nb - mt, nl - ml, nr - ml),
                    bands=None,
                    scratch=scratch,
                    overlaps_prior=overlaps_prior,
                )
            region = lambda channels: [channel[mt:mb, ml:mr] for channel in channels]
            _accumulate(region(accumulators), region(base_channels), active_mask, _channels(media))
            del media, active_mask
        del prepared_mask, scaled

    if scratch is not None and getattr(paint_cache, '_scratch', None) is scratch:
        scratch.prune_slots(len(planes))
        scratch.dirty_boxes = next_dirty
        scratch.base_token = base_channels
        scratch.generation = getattr(paint_cache, '_generation', None)
        frame = scratch.to_rgb24.reformat(result, format='rgb24')
    else:
        frame = result.reformat(format='rgb24')
    if output is None:
        return frame
    encoder = av.CodecContext.create('png', 'w')
    encoder.thread_count = 1
    encoder.width, encoder.height = width, height
    encoder.pix_fmt, encoder.time_base = 'rgb24', Fraction(1, 25)
    frame.pts, frame.time_base = 0, Fraction(1, 25)
    packets = [*encoder.encode(frame), *encoder.encode(None)]
    output.write_bytes(b''.join(bytes(packet) for packet in packets))
