"""Compare the installed compositor with the frozen pre-optimization oracle."""

from fractions import Fraction
from pathlib import Path
import runpy

import av
import numpy as np
import pytest

from moviestar import spatial_render


REFERENCE = runpy.run_path(str(Path(__file__).parents[2] / 'experiments' /
                              'spatial_preview_performance' / 'compositors.py'))['ffmpeg_reference']


def _write_png(path, pixels):
    frame = av.VideoFrame.from_ndarray(pixels, format='rgb24')
    encoder = av.CodecContext.create('png', 'w')
    encoder.thread_count = 1
    encoder.width, encoder.height = frame.width, frame.height
    encoder.pix_fmt, encoder.time_base = 'rgb24', Fraction(1, 25)
    frame.pts, frame.time_base = 0, Fraction(1, 25)
    path.write_bytes(b''.join(bytes(packet) for packet in encoder.encode(frame)))


def _rgb(path):
    with av.open(str(path)) as container:
        return next(container.decode(video=0)).to_ndarray(format='rgb24')


@pytest.fixture
def composition(tmp_path):
    def prepare(size, rectangles):
        width, height = size
        rng = np.random.default_rng(20261107)
        _write_png(tmp_path / 'base.png', rng.integers(0, 256, (height, width, 3), dtype=np.uint8))
        planes, videos = [], {}
        for index, (x, y, w, h) in enumerate(rectangles):
            identity = f'video{index}'
            _write_png(tmp_path / f'{identity}-white.png', rng.integers(0, 256, (height, width, 3), dtype=np.uint8))
            source = tmp_path / f'{identity}-source.png'
            _write_png(source, rng.integers(0, 256, (17, 23, 3), dtype=np.uint8))
            planes.append({'id': identity, 'path': ['scene', identity],
                           'rect': {'x': x, 'y': y, 'width': w, 'height': h}})
            videos[identity] = {'decoded': source}
        return {'width': width, 'height': height}, planes, videos
    return prepare


@pytest.mark.parametrize('size,rectangles', [
    ((37, 29), []),
    ((37, 29), [(3, 2, 27, 21)]),
    ((29, 73), [(0, 0, 29, 73)]),
    ((65, 129), [(-11, -5, 47, 83)]),
    ((37, 29), [(22, 16, 41, 33)]),
    ((37, 29), [(50, 50, 23, 17)]),
    ((37, 29), [(-36, -28, 37, 29)]),
    ((37, 29), [(36, 28, 37, 29)]),
    ((37, 29), [(4, 7, 1, 1)]),
    ((37, 29), [(0, -40, 8, 10)]),
    ((37, 29), [(0, 0, 37, 29), (5, 3, 30, 24), (-4, 7, 37, 31)]),
])
def test_composition_matches_ffmpeg_without_starting_processes(tmp_path, composition, monkeypatch, size, rectangles):
    canvas, planes, videos = composition(size, rectangles)
    expected, actual = tmp_path / 'expected.png', tmp_path / 'actual.png'
    REFERENCE(tmp_path, canvas, planes, videos, expected)
    def unexpected(*args, **kwargs):
        raise AssertionError('Composition must not launch FFmpeg')
    monkeypatch.setattr(spatial_render, '_ffmpeg', unexpected)
    spatial_render._compose(tmp_path, canvas, planes, videos, actual)
    assert np.array_equal(_rgb(actual), _rgb(expected))


def test_invalid_geometry_keeps_the_component_address(tmp_path, composition):
    canvas, planes, videos = composition((37, 29), [(0, 0, 10, 10)])
    planes[0]['rect']['width'] = 0
    with pytest.raises(spatial_render.SpatialRenderError, match='scene/video0: unresolved video geometry'):
        spatial_render._compose(tmp_path, canvas, planes, videos, tmp_path / 'output.png')


def test_small_placement_allocates_only_its_visible_rectangle():
    from moviestar.spatial_composite import _place_video
    source=av.VideoFrame.from_ndarray(np.zeros((9,13,3),dtype=np.uint8),format='rgb24')
    placed,bounds=_place_video(source,{'x':-3,'y':7,'width':20,'height':11},320,180)
    assert bounds==(0,7,17,18)
    assert (placed.width,placed.height)==(17,11)


def test_fractional_placement_preserves_sampling_phase_after_canvas_clip():
    from moviestar.spatial_composite import _place_video
    # Linear color ramps give an analytic oracle independent of the sampler.
    pixels = np.zeros((3, 4, 3), dtype=np.uint8)
    pixels[:, :, 0] = [0, 40, 80, 120]
    pixels[:, :, 1] = np.array([0, 60, 120])[:, None]
    source = av.VideoFrame.from_ndarray(pixels, format='rgb24')
    placed, bounds = _place_video(source,
        {'x': 1/3, 'y': -2/3, 'width': 8/3, 'height': 2}, 320, 180)
    assert bounds == (0, 0, 3, 2)
    # Visible centers map to source x=(-.25,1.25,2.75), y=(1.25,2.75).
    # Clamp the first column and final row to the source edge, not black.
    expected = np.array([[[0,75,0], [50,75,0], [110,75,0]],
                         [[0,120,0], [50,120,0], [110,120,0]]])
    assert np.abs(placed.to_ndarray(format='rgb24').astype(int) - expected).max() <= 1


def _float64_bilinear_oracle(pixels, rect, width, height, _subslice=None):
    from math import ceil, floor
    x, y = rect['x'], rect['y']
    left, top = max(0, floor(x)), max(0, floor(y))
    right, bottom = min(width, ceil(x + rect['width'])), min(height, ceil(y + rect['height']))
    if _subslice is None:
        nl, nt, nr, nb = left, top, right, bottom
    else:
        y0, y1, x0, x1 = _subslice
        nl, nt, nr, nb = left + x0, top + y0, left + x1, top + y1
    sh, sw = pixels.shape[:2]
    sx = np.clip((np.arange(nl, nr) + .5 - x) * sw / rect['width'] - .5, 0, sw - 1)
    sy = np.clip((np.arange(nt, nb) + .5 - y) * sh / rect['height'] - .5, 0, sh - 1)
    x0, y0 = np.floor(sx).astype(np.intp), np.floor(sy).astype(np.intp)
    x1, y1 = np.minimum(x0 + 1, sw - 1), np.minimum(y0 + 1, sh - 1)
    wx, wy = (sx - x0)[None, :, None], (sy - y0)[:, None, None]
    out = ((pixels[y0[:, None], x0] * (1 - wx) + pixels[y0[:, None], x1] * wx) * (1 - wy)
           + (pixels[y1[:, None], x0] * (1 - wx) + pixels[y1[:, None], x1] * wx) * wy)
    return np.rint(out).astype(np.uint8)


def test_fractional_placement_small_subpixel_weight_matches_float64_oracle():
    """Guard against coarse fixed-point quantization on tiny subpixel offsets."""
    from moviestar.spatial_composite import _place_fractional_video

    pixels = np.full((4, 4, 3), 255, dtype=np.uint8)
    pixels[0, 0] = 0
    source = av.VideoFrame.from_ndarray(pixels, format='rgb24')
    rect = {'x': -0.0039, 'y': -0.0039, 'width': 4.0, 'height': 4.0}
    placed, bounds = _place_fractional_video(source, rect, 4, 4)
    assert bounds == (0, 0, 4, 4)
    actual = placed.to_ndarray(format='rgb24')
    expected = _float64_bilinear_oracle(pixels, rect, 4, 4)
    assert tuple(expected[0, 0]) == (2, 2, 2)
    assert tuple(actual[0, 0]) == (2, 2, 2)
    assert int(np.abs(actual.astype(int) - expected.astype(int)).max()) <= 1


@pytest.mark.parametrize('src_size,rect,canvas_size,subslice', [
    ((64, 48), {'x': -12.37, 'y': 3.19, 'width': 91.5, 'height': 63.25}, (80, 70), None),
    ((180, 120), {'x': -25.125, 'y': -10.875, 'width': 71.3, 'height': 47.9}, (60, 40), None),
    ((96, 54), {'x': -48.6667, 'y': 0.0, 'width': 169.3333, 'height': 95.25}, (72, 96), (10, 82, 4, 68)),
    ((19, 13), {'x': -0.0039, 'y': -0.0039, 'width': 19.0, 'height': 13.0}, (19, 13), None),
])
def test_fractional_placement_stays_within_one_lsb_of_float64_oracle(
    src_size, rect, canvas_size, subslice
):
    from moviestar.spatial_composite import _place_fractional_video

    rng = np.random.default_rng(20270102)
    sw, sh = src_size
    pixels = rng.integers(0, 256, (sh, sw, 3), dtype=np.uint8)
    source = av.VideoFrame.from_ndarray(pixels, format='rgb24')
    placed, _ = _place_fractional_video(source, rect, canvas_size[0], canvas_size[1], _subslice=subslice)
    actual = placed.to_ndarray(format='rgb24')
    expected = _float64_bilinear_oracle(pixels, rect, canvas_size[0], canvas_size[1], _subslice=subslice)
    assert actual.shape == expected.shape
    assert int(np.abs(actual.astype(int) - expected.astype(int)).max()) <= 1


def test_mask_arithmetic_is_bounded_by_visible_media_area(tmp_path,composition,monkeypatch):
    import moviestar.spatial_composite as compositor
    canvas,planes,videos=composition((37,29),[(3,2,10,7),(-4,25,12,10),(50,50,5,5)])
    original=compositor._accumulate;areas=[]
    def accumulate(accumulators,base,white,media):
        areas.append(sum(channel.size for channel in base))
        return original(accumulators,base,white,media)
    monkeypatch.setattr(compositor,'_accumulate',accumulate)
    spatial_render._compose(tmp_path,canvas,planes,videos,tmp_path/'actual.png')
    assert sum(areas)==3*(10*7+8*4)


def test_realistic_opaque_colored_and_overlapping_masks_match_ffmpeg(tmp_path):
    from moviestar.spatial_paint import PaintCache
    from tests.test_spatial_paint_cache import request

    width, height = 41, 31
    rng = np.random.default_rng(20261207)
    base = np.zeros((height, width, 3), dtype=np.uint8)
    base[:6, :] = [18, 34, 56]          # Pure background header band.
    base[20:26, 8:33] = [240, 120, 15]  # Colored foreground caption fill/stroke.

    white0 = base.copy()
    white0[6:28, 2:27] = 255            # Pure opaque single-plane video region.
    white0[20:26, 8:27] = [255, 140, 90]  # Per-channel colored partial mask over base.

    white1 = base.copy()
    white1[10:29, 18:39] = 255          # Overlaps plane 0 on [10:28, 18:27]!
    white1[20:26, 18:33] = [245, 200, 40]

    _write_png(tmp_path / 'base.png', base)
    _write_png(tmp_path / 'video0-white.png', white0)
    _write_png(tmp_path / 'video1-white.png', white1)

    planes = [
        {'id': 'video0', 'path': ['scene', 'video0'], 'rect': {'x': -5, 'y': 4, 'width': 35, 'height': 26}},
        {'id': 'video1', 'path': ['scene', 'video1'], 'rect': {'x': 16, 'y': 8, 'width': 28, 'height': 25}},
    ]
    canvas = {'width': width, 'height': height}
    cache = PaintCache()
    cache.store(request(tmp_path), {'video_planes': planes, 'diagnostics': []})

    for step in range(3):
        src0 = tmp_path / f'src0-{step}.png'
        src1 = tmp_path / f'src1-{step}.png'
        _write_png(src0, rng.integers(0, 256, (19, 23, 3), dtype=np.uint8))
        _write_png(src1, rng.integers(0, 256, (17, 21, 3), dtype=np.uint8))
        videos = {'video0': {'decoded': src0}, 'video1': {'decoded': src1}}
        expected = tmp_path / f'expected-{step}.png'
        actual_uncached = tmp_path / f'uncached-{step}.png'
        REFERENCE(tmp_path, canvas, planes, videos, expected)
        spatial_render._compose(tmp_path, canvas, planes, videos, actual_uncached)
        cached_frame = spatial_render._compose(tmp_path, canvas, planes, videos, None, paint_cache=cache)
        expected_rgb = _rgb(expected)
        assert np.array_equal(_rgb(actual_uncached), expected_rgb)
        assert np.array_equal(cached_frame.to_ndarray(format='rgb24'), expected_rgb)


def test_clipped_mask_png_and_skipped_offscreen_capture_match_full_masks(tmp_path):
    from moviestar import spatial_composite as compositor
    from moviestar.spatial_paint import PaintCache
    from tests.test_spatial_paint_cache import request

    width, height = 37, 29
    rng = np.random.default_rng(20261209)
    base = rng.integers(0, 80, (height, width, 3), dtype=np.uint8)
    full_white0 = base.copy()
    full_white0[6:20, 8:25] = 255
    full_white0[14:18, 10:22] = [240, 120, 60]
    full_white1 = base.copy()

    src0 = tmp_path / 'src0.png'
    src1 = tmp_path / 'src1.png'
    _write_png(src0, rng.integers(0, 256, (17, 23, 3), dtype=np.uint8))
    _write_png(src1, rng.integers(0, 256, (17, 23, 3), dtype=np.uint8))
    videos = {'video0': {'decoded': src0}, 'video1': {'decoded': src1}}
    canvas = {'width': width, 'height': height}

    # Reference directory uses full-canvas mask PNGs for both planes.
    ref_dir = tmp_path / 'ref'
    ref_dir.mkdir()
    _write_png(ref_dir / 'base.png', base)
    _write_png(ref_dir / 'video0-white.png', full_white0)
    _write_png(ref_dir / 'video1-white.png', full_white1)
    ref_planes = [
        {'id': 'video0', 'path': ['scene', 'video0'], 'rect': {'x': 0, 'y': 2, 'width': 40, 'height': 24}},
        {'id': 'video1', 'path': ['scene', 'video1'], 'rect': {'x': 50, 'y': 50, 'width': 20, 'height': 15}},
    ]
    expected_rgb = compositor.compose(ref_dir, canvas, ref_planes, videos, None).to_ndarray(format='rgb24')

    # Clipped directory stores only the 17x14 clipped mask for video0 and omits off-screen video1-white.png.
    clip_dir = tmp_path / 'clipped'
    clip_dir.mkdir()
    _write_png(clip_dir / 'base.png', base)
    _write_png(clip_dir / 'video0-white.png', full_white0[6:20, 8:25])
    clipped_planes = [
        {**ref_planes[0], 'raster_clip': [8, 6, 25, 20]},
        {**ref_planes[1], 'raster_clip': [0, 0, 0, 0]},
    ]
    cache = PaintCache()
    req = request(clip_dir, nodes=[
        {'kind': 'video', 'path': ['scene', 'video0'], 'children': [], 'video': {'id': 'video0', 'width': 23, 'height': 17}},
        {'kind': 'video', 'path': ['scene', 'video1'], 'children': [], 'video': {'id': 'video1', 'width': 23, 'height': 17}},
    ])
    cache.store(req, {'video_planes': clipped_planes, 'diagnostics': []})
    assert cache.retained_bytes > 0, 'PaintCache.store must admit entries whose off-screen masks were skipped'

    uncached_rgb = compositor.compose(clip_dir, canvas, clipped_planes, videos, None).to_ndarray(format='rgb24')
    assert np.array_equal(uncached_rgb, expected_rgb)
    for _ in range(2):
        cached_rgb = compositor.compose(clip_dir, canvas, clipped_planes, videos, None,
                                        paint_cache=cache).to_ndarray(format='rgb24')
        assert np.array_equal(cached_rgb, expected_rgb)

    # A skipped capture cannot refer to a leftover mask from a previous paint.
    (clip_dir / 'video1-white.png').write_bytes(b'stale capture')
    cache.store(req, {'video_planes': clipped_planes, 'diagnostics': []})
    restored_dir = tmp_path / 'restored'
    restored_dir.mkdir()
    assert cache.restore({**req, 'paint_dir': str(restored_dir)}) is not None
    assert not (restored_dir / 'video1-white.png').exists()
    actual = compositor.compose(clip_dir, canvas, clipped_planes, videos, None)
    assert np.array_equal(actual.to_ndarray(format='rgb24'), expected_rgb)

    # Wrongly-sized clipped mask PNG must still fail closed.
    bad_dir = tmp_path / 'bad'
    bad_dir.mkdir()
    _write_png(bad_dir / 'base.png', base)
    _write_png(bad_dir / 'video0-white.png', full_white0[6:19, 8:25])  # height 13 != expected 14
    with pytest.raises(ValueError, match='visibility mask dimensions do not match'):
        compositor.compose(bad_dir, canvas, clipped_planes[:1], videos, None)
