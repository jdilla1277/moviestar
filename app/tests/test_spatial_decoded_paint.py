"""Decoded paint reuse preserves pixels, invalidation and bounded ownership."""
from pathlib import Path

import numpy as np
import pytest

from moviestar import spatial_composite as compositor
from moviestar.spatial_paint import PaintCache
from moviestar.spatial_session import BrowserSession
from tests.test_spatial_composite import composition, _write_png
from tests.test_spatial_paint_cache import request, seed


def test_static_composition_decodes_paint_once_but_keeps_fresh_video(tmp_path, composition, monkeypatch):
    canvas, planes, videos = composition((37, 29), [(3, 2, 10, 7), (-4, 25, 12, 10)])
    cache = PaintCache()
    cache.store(request(tmp_path), {'video_planes': planes, 'diagnostics': []})
    original = compositor._read_png
    reads = []
    def read(path):
        reads.append(Path(path).name)
        return original(path)
    monkeypatch.setattr(compositor, '_read_png', read)
    actual = []
    for value in (20, 100, 220):
        _write_png(videos['video0']['decoded'], np.full((17, 23, 3), value, dtype=np.uint8))
        expected = compositor.compose(tmp_path, canvas, planes, videos, None).to_ndarray(format='rgb24')
        reads.clear()
        picture = compositor.compose(tmp_path, canvas, planes, videos, None, paint_cache=cache)
        actual.append(picture.to_ndarray(format='rgb24'))
        assert np.array_equal(actual[-1], expected)
        if value == 20:
            assert reads.count('base.png') == reads.count('video0-white.png') == reads.count('video1-white.png') == 1
        else:
            assert not any(name == 'base.png' or name.endswith('-white.png') for name in reads)
        assert reads.count('video0-source.png') == reads.count('video1-source.png') == 1
    assert len({pixels.tobytes() for pixels in actual}) == 3
    # Owned, compact uint16 channels: full base plus only the visible mask areas.
    assert cache.decoded_bytes == 3 * 2 * (37 * 29 + 10 * 7 + 8 * 4)
    assert cache.decoded_bytes <= cache.max_decoded_bytes


def test_decoded_budget_counts_owned_channels_and_does_not_thrash(tmp_path):
    cache = PaintCache(max_decoded_bytes=36)
    seed(cache, request(tmp_path))
    backing = np.zeros((4, 16), dtype=np.uint16)
    view = backing[:2, :3]  # Padding/backing storage must not remain retained.
    calls = []
    def load():
        calls.append(True)
        return [view] * 3
    first = cache.pixels(tmp_path/'base.png', ('base',), load)
    assert cache.decoded_bytes == 36
    assert all(channel.flags.owndata and not channel.flags.writeable for channel in first)
    backing.fill(42)
    assert all(not channel.any() for channel in first)
    assert cache.pixels(tmp_path/'base.png', ('base',), load) is first
    for _ in range(3):
        cache.pixels(tmp_path/'video0-white.png', ('mask',), load)
    assert len(calls) == 4, 'An uncacheable mask must not evict the useful base'
    assert cache.pixels(tmp_path/'base.png', ('base',), load) is first
    assert cache.decoded_bytes == 36
    cache.clear()
    assert cache.decoded_bytes == cache.retained_bytes == 0


@pytest.mark.parametrize('budget', [0, 35])
def test_oversized_decoded_entry_uses_uncached_path(tmp_path, budget):
    cache = PaintCache(max_decoded_bytes=budget)
    seed(cache, request(tmp_path))
    calls = []
    def load():
        calls.append(True)
        return [np.zeros((2, 3), dtype=np.uint16)] * 3
    for _ in range(3):
        cache.pixels(tmp_path/'base.png', (), load)
    assert len(calls) == 3 and cache.decoded_bytes == 0


def test_file_replacement_cannot_replay_cached_pixels(tmp_path):
    cache = PaintCache()
    seed(cache, request(tmp_path))
    path = tmp_path/'base.png'
    def load():
        return [np.full((2, 3), path.read_bytes()[0], dtype=np.uint16)] * 3
    before = cache.pixels(path, (), load)
    path.write_bytes(b'next')  # Same name and size; changed contents.
    after = cache.pixels(path, (), load)
    assert before[0][0, 0] != after[0][0, 0]
    assert cache.decoded_bytes == cache.retained_bytes == 0


def test_decode_failure_drops_all_paint_and_preserves_error(tmp_path):
    cache = PaintCache()
    seed(cache, request(tmp_path))
    cache.pixels(tmp_path/'base.png', (), lambda: [np.zeros((2, 3), dtype=np.uint16)] * 3)
    error = ValueError('invalid mask')
    def fail():
        raise error
    with pytest.raises(ValueError) as caught:
        cache.pixels(tmp_path/'video0-white.png', (), fail)
    assert caught.value is error
    assert cache.decoded_bytes == cache.retained_bytes == 0


def test_close_releases_decoded_paint_and_sessions_do_not_share_it(tmp_path):
    with BrowserSession() as session:
        cache = session._paint_cache
        seed(cache, request(tmp_path))
        cache.pixels(tmp_path/'base.png', (), lambda: [np.zeros((2, 3), dtype=np.uint16)] * 3)
        assert cache.decoded_bytes > 0
        with BrowserSession() as other:
            assert other._paint_cache.decoded_bytes == 0
    assert cache.decoded_bytes == cache.retained_bytes == 0


def test_changed_geometry_and_canvas_cannot_reuse_old_channel_views(tmp_path, composition):
    canvas, planes, videos = composition((37, 29), [(3, 2, 10, 7)])
    cache = PaintCache()
    cache.store(request(tmp_path), {'video_planes': planes, 'diagnostics': []})
    compositor.compose(tmp_path, canvas, planes, videos, None, paint_cache=cache)
    planes[0]['rect']['x'] = -4
    expected = compositor.compose(tmp_path, canvas, planes, videos, None).to_ndarray(format='rgb24')
    actual = compositor.compose(tmp_path, canvas, planes, videos, None, paint_cache=cache)
    assert np.array_equal(actual.to_ndarray(format='rgb24'), expected)
    with pytest.raises(ValueError, match='dimensions do not match'):
        compositor.compose(tmp_path, {'width': 38, 'height': 29}, planes, videos, None, paint_cache=cache)
    assert cache.decoded_bytes == 0


def test_uncacheable_render_request_never_retains_decoded_pixels(tmp_path):
    cache = PaintCache()
    req = request(tmp_path)
    req['nodes'][0]['motion'] = {'scale': 1}
    seed(cache, req)
    for _ in range(3):
        cache.pixels(tmp_path/'base.png', (), lambda: [np.zeros((2, 3), dtype=np.uint16)] * 3)
    assert cache.decoded_bytes == 0


def test_cached_paint_derives_mask_once_and_skips_occluded_regions(tmp_path, monkeypatch):
    import av

    width, height = 37, 29
    rng = np.random.default_rng(20261208)
    base = rng.integers(10, 80, (height, width, 3), dtype=np.uint8)
    # Plane 0's rect covers the full canvas, but CSS clipping exposes only [4:19, 6:22].
    white0 = base.copy()
    white0[4:19, 6:22] = 255
    # Plane 1 is completely occluded behind foreground elements (white == base everywhere).
    white1 = base.copy()

    _write_png(tmp_path / 'base.png', base)
    _write_png(tmp_path / 'video0-white.png', white0)
    _write_png(tmp_path / 'video1-white.png', white1)
    planes = [
        {'id': 'video0', 'path': ['scene', 'video0'], 'rect': {'x': 0, 'y': 0, 'width': width, 'height': height}},
        {'id': 'video1', 'path': ['scene', 'video1'], 'rect': {'x': 0, 'y': 0, 'width': width, 'height': height}},
    ]
    canvas = {'width': width, 'height': height}
    cache = PaintCache()
    cache.store(request(tmp_path, nodes=[
        {'kind': 'video', 'path': ['scene', 'video0'], 'children': [], 'video': {'id': 'video0', 'width': 23, 'height': 17}},
        {'kind': 'video', 'path': ['scene', 'video1'], 'children': [], 'video': {'id': 'video1', 'width': 23, 'height': 17}},
    ]), {'video_planes': planes, 'diagnostics': []})

    real_subtract = np.subtract
    subtracts = []
    def count_subtract(*args, **kwargs):
        subtracts.append(True)
        return real_subtract(*args, **kwargs)
    monkeypatch.setattr(np, 'subtract', count_subtract)

    for frame_index in range(3):
        f0 = av.VideoFrame.from_ndarray(rng.integers(0, 256, (17, 23, 3), dtype=np.uint8), format='rgb24')
        f1 = av.VideoFrame.from_ndarray(rng.integers(0, 256, (17, 23, 3), dtype=np.uint8), format='rgb24')
        videos = {'video0': {'decoded': f0}, 'video1': {'decoded': f1}}
        expected = compositor.compose(tmp_path, canvas, planes, videos, None).to_ndarray(format='rgb24')
        subtracts.clear()
        actual = compositor.compose(tmp_path, canvas, planes, videos, None, paint_cache=cache).to_ndarray(format='rgb24')
        assert np.array_equal(actual, expected)
        if frame_index == 0:
            assert len(subtracts) > 0
        else:
            assert subtracts == [], 'Cached frames must reuse derived masks without recomputing white - base'

    assert cache.decoded_bytes == 3 * 2 * (width * height * 3)
    cache.clear()
    assert cache.decoded_bytes == 0


def test_paint_channels_and_paint_mask_do_not_collide_in_paint_cache(tmp_path, composition):
    canvas, planes, videos = composition((37, 29), [(3, 2, 10, 7)])
    bounds = (3, 2, 13, 9)
    mask_path = tmp_path / 'video0-white.png'
    expected_rgb = compositor.compose(tmp_path, canvas, planes, videos, None).to_ndarray(format='rgb24')
    expected_raw = compositor._paint_channels(mask_path, 37, 29, bounds)

    # Order 1: _paint_channels populates raw foreground first, then compose() loads _paint_mask.
    cache_first_raw = PaintCache()
    cache_first_raw.store(request(tmp_path), {'video_planes': planes, 'diagnostics': []})
    cached_raw = compositor._paint_channels(mask_path, 37, 29, bounds, paint_cache=cache_first_raw)
    assert all(np.array_equal(a, b) for a, b in zip(cached_raw, expected_raw))
    actual_after_raw = compositor.compose(tmp_path, canvas, planes, videos, None,
                                          paint_cache=cache_first_raw).to_ndarray(format='rgb24')
    assert np.array_equal(actual_after_raw, expected_rgb)

    # Order 2: compose() populates _paint_mask first, then _paint_channels loads raw foreground.
    cache_first_mask = PaintCache()
    cache_first_mask.store(request(tmp_path), {'video_planes': planes, 'diagnostics': []})
    actual_first_mask = compositor.compose(tmp_path, canvas, planes, videos, None,
                                           paint_cache=cache_first_mask).to_ndarray(format='rgb24')
    assert np.array_equal(actual_first_mask, expected_rgb)
    raw_after_mask = compositor._paint_channels(mask_path, 37, 29, bounds, paint_cache=cache_first_mask)
    assert all(np.array_equal(a, b) for a, b in zip(raw_after_mask, expected_raw))


def test_composer_scratch_respects_zero_budgets_and_releases_frames_on_invalidation(tmp_path, composition):
    canvas, planes, videos = composition((37, 29), [(0, 0, 37, 29)])
    expected = compositor.compose(tmp_path, canvas, planes, videos, None).to_ndarray(format='rgb24')

    for zero_cache in (PaintCache(max_bytes=0), PaintCache(max_decoded_bytes=0)):
        zero_cache.store(request(tmp_path), {'video_planes': planes, 'diagnostics': []})
        actual = compositor.compose(tmp_path, canvas, planes, videos, None,
                                    paint_cache=zero_cache).to_ndarray(format='rgb24')
        assert np.array_equal(actual, expected)
        assert zero_cache._scratch is None

    uncacheable = PaintCache()
    moving_req = request(tmp_path)
    moving_req['nodes'][0]['motion'] = {'scale': 1}
    uncacheable.store(moving_req, {'video_planes': planes, 'diagnostics': []})
    assert uncacheable._entry is None
    actual_moving = compositor.compose(tmp_path, canvas, planes, videos, None,
                                       paint_cache=uncacheable).to_ndarray(format='rgb24')
    assert np.array_equal(actual_moving, expected)
    assert uncacheable._scratch is None

    # Active cache keeps at most one placed buffer per plane slot and drops frame buffers on invalidation.
    cache = PaintCache()
    cache.store(request(tmp_path), {'video_planes': planes, 'diagnostics': []})
    for width_crop in (20, 22, 24, 26):
        planes[0]['rect'] = {'x': 0, 'y': 0, 'width': width_crop, 'height': 18}
        ref = compositor.compose(tmp_path, canvas, planes, videos, None).to_ndarray(format='rgb24')
        got = compositor.compose(tmp_path, canvas, planes, videos, None, paint_cache=cache).to_ndarray(format='rgb24')
        assert np.array_equal(got, ref)
        assert len(cache._scratch._placed) <= 1

    # Re-storing a new entry (e.g., transitioning to a 0-video scene) releases native frame buffers.
    cache.store(request(tmp_path, scene_id='end-card', nodes=[]), {'video_planes': [], 'diagnostics': []})
    assert cache._scratch.result is None
    assert not cache._scratch._placed
    assert cache._scratch._buf_a is None and cache._scratch._buf_b is None
