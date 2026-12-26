"""Reuse browser paint only when the complete visual request is unchanged."""
from copy import deepcopy
from pathlib import Path

import pytest

from moviestar.spatial_paint import PaintCache
from tests.test_spatial_render import project


def request(directory, **extra):
    directory.mkdir(exist_ok=True)
    return {'canvas': {'width': 320, 'height': 180}, 'scene_id': 'scene',
            'root_style': {}, 'nodes': [{'kind': 'video', 'path': ['scene', 'clip'],
            'children': [], 'video': {'id': 'video0', 'width': 160, 'height': 90}}],
            'scene_time_s': .1, 'result_time_s': .1, 'paint_dir': str(directory), **extra}


def seed(cache, req):
    root = Path(req['paint_dir'])
    (root/'base.png').write_bytes(b'base')
    (root/'video0-white.png').write_bytes(b'mask')
    result = {'video_planes': [{'id': 'video0'}], 'diagnostics': [], 'boxes': []}
    cache.store(req, result)
    return result


def test_reuse_ignores_only_output_directory_and_unused_root_clocks(tmp_path):
    cache = PaintCache()
    first = request(tmp_path/'first'); seed(cache, first)
    other = request(tmp_path/'second', scene_time_s=2, result_time_s=4)
    actual = cache.restore(other)
    assert actual == {'video_planes': [{'id': 'video0'}], 'diagnostics': [], 'boxes': []}
    assert (tmp_path/'second/base.png').read_bytes() == b'base'
    assert (tmp_path/'second/video0-white.png').read_bytes() == b'mask'
    actual['diagnostics'].append({'severity': 'error'})
    assert cache.restore(other)['diagnostics'] == []
    cache.clear()
    assert cache.restore(other) is None


@pytest.mark.parametrize('change', ['canvas', 'scene', 'style', 'crop', 'content', 'image', 'caption', 'regions', 'unknown'])
def test_visual_changes_invalidate_paint(tmp_path, change):
    cache = PaintCache(); first = request(tmp_path/'first'); seed(cache, first)
    import numpy as np
    cache.pixels(Path(first['paint_dir'])/'base.png', (),
                 lambda: [np.zeros((2, 3), dtype=np.uint16)] * 3)
    assert cache.decoded_bytes
    other = deepcopy(first); other['paint_dir'] = str(tmp_path/'second')
    if change == 'canvas': other['canvas']['width'] = 321
    elif change == 'scene': other['scene_id'] = 'new'
    elif change == 'style': other['root_style']['font-family'] = 'monospace'
    elif change == 'crop': other['nodes'][0]['style'] = {'object-position': 'left top'}
    elif change == 'content': other['nodes'][0]['content'] = 'new'
    elif change == 'image': other['nodes'][0]['image'] = 'data:image/png;base64,new'
    elif change == 'caption': other['nodes'][0]['caption'] = {'text': 'next', 'cues': [{'active_word': 1}]}
    elif change == 'regions': other['reserved_regions'] = [{'id': 'new'}]
    elif change == 'unknown': other['future_timing'] = .2
    assert cache.restore(other) is None
    Path(other['paint_dir']).mkdir()
    seed(cache, other)  # A completed fresh browser capture replaces both forms.
    assert cache.decoded_bytes == 0


@pytest.mark.parametrize('special', ['motion', 'media_motion', 'raster_image', 'reference_image', 'reference_path', 'layout_output_path', 'output_path', 'live_dom'])
def test_dynamic_and_auxiliary_views_bypass_reuse(tmp_path, special):
    cache = PaintCache(); req = request(tmp_path/'first')
    if special in ('motion', 'media_motion'): req['nodes'][0][special] = {'scale': 1}
    elif special.endswith('_image'): req['nodes'][0]['video'][special] = 'data:image/png;base64,x'
    else: req[special] = True
    seed(cache, req)
    assert cache.restore(req) is None


def test_budget_and_single_entry_replacement(tmp_path):
    cache = PaintCache(max_bytes=1)
    req = request(tmp_path/'first'); seed(cache, req)
    assert cache.restore(req) is None
    cache = PaintCache()
    seed(cache, req)
    different = request(tmp_path/'second', scene_id='different'); seed(cache, different)
    assert cache.restore(req) is None
    assert cache.restore(different) is not None
    assert cache.retained_bytes <= cache.max_bytes


def test_errors_and_oversized_entries_drop_prior_paint(tmp_path):
    cache = PaintCache(); req = request(tmp_path/'first'); seed(cache, req)
    result = {'video_planes': [], 'diagnostics': [{'severity': 'error'}]}
    cache.store(req, result)
    assert cache.restore(req) is None


def test_css_declaration_order_is_part_of_identity(tmp_path):
    cache = PaintCache(); first = request(tmp_path/'first')
    first['root_style'] = {'padding': '0px', 'padding-left': '20px'}
    seed(cache, first)
    other = deepcopy(first)
    other['root_style'] = {'padding-left': '20px', 'padding': '0px'}
    assert cache.restore(other) is None


@pytest.mark.parametrize('canvas', [{'width': 320, 'height': 180}, {'width': 180, 'height': 320}])
def test_real_frames_reuse_paint_but_keep_fresh_video(project, tmp_path, canvas):
    import av
    from moviestar.spatial_layout import browser_available
    from moviestar.spatial_render import render_spatial_frame
    from moviestar.spatial_session import BrowserSession
    from tests.test_spatial_render import _frame
    if not browser_available():
        pytest.skip('Chrome and Node required')
    spec, metadata = project
    def rgb(path):
        with av.open(str(path)) as source:
            return next(source.decode(video=0)).to_ndarray(format='rgb24').tobytes()
    pixels = []
    from moviestar import spatial_composite
    original = spatial_composite._read_png
    reads = []
    def read(path):
        reads.append(path.name)
        return original(path)
    # Count cached rendering separately from the independent reference session.
    from unittest.mock import patch
    with BrowserSession() as session, BrowserSession() as reference:
        reference._paint_cache.max_bytes = 0
        for index, at in enumerate([.05, .15, .25]):
            frame = _frame(spec, metadata, at)
            before, after = tmp_path/f'old-{index}.png', tmp_path/f'new-{index}.png'
            old = render_spatial_frame(spec, frame, canvas, project_root=tmp_path,
                output_path=before, browser_session=reference)
            reads.clear()
            with patch.object(spatial_composite, '_read_png', read):
                new = render_spatial_frame(spec, frame, canvas, project_root=tmp_path,
                    output_path=after, browser_session=session)
            paint_reads = [name for name in reads if name == 'base.png' or name.endswith('-white.png')]
            assert len(paint_reads) == (1 + len(new['media']) if index == 0 else 0)
            assert rgb(before) == rgb(after)
            pixels.append(rgb(after))
            assert new['boxes'] == old['boxes'] and new['media'] == old['media']
        assert session._counter == 1
        assert reference._counter == 3
        assert len(set(pixels)) == 3, 'Reuse must never freeze source frames'
    assert session._paint_cache.retained_bytes == 0
    assert session._paint_cache.decoded_bytes == 0


def test_only_uniform_caption_motion_can_reuse_paint(tmp_path):
    req = request(tmp_path)
    leaf = req['nodes'][0]
    leaf['motion'] = {'scene_time_s': .1, 'translate_x': '0px', 'translate_y': '20%',
                      'scale': 1, 'opacity': .8}
    assert PaintCache.key(req) is None  # Video motion still needs a fresh raster.
    caption = {'kind': 'caption', 'path': ['scene', 'group', 'words'], 'children': [],
               'motion_transform': True, 'motion': leaf.pop('motion')}
    req['nodes'].append({'kind': 'component', 'path': ['scene', 'group'], 'children': [caption]})
    key = PaintCache.key(req)
    assert key is not None
    caption['motion']['scene_time_s'] = .2
    assert PaintCache.key(req) == key
    for field, value in [('translate_x', '2px'), ('translate_y', '21%'), ('scale', 2), ('opacity', 1)]:
        original = caption['motion'][field]
        caption['motion'][field] = value
        assert PaintCache.key(req) != key
        caption['motion'][field] = original
    for extra in ('rotate', 'scale_x', 'scale_y', 'future'):
        caption['motion'][extra] = 1
        assert PaintCache.key(req) is None
        del caption['motion'][extra]
    del caption['motion']['opacity']
    assert PaintCache.key(req) is None


@pytest.mark.parametrize('animated,expected_requests', [
    (False, [1, 1, 1, 1, 2, 2, 2]),
    (True,  [1, 2, 3, 3, 4, 4, 5]),
])
def test_active_word_changes_repaint_and_keep_current_reports(tmp_path, animated, expected_requests):
    from moviestar.spatial_layout import browser_available
    from moviestar.spatial_motion import sample_motion
    from moviestar.spatial_session import BrowserSession
    if not browser_available():
        pytest.skip('Chrome and Node required')
    with BrowserSession() as session, BrowserSession() as reference:
        reference._paint_cache.max_bytes = 0
        # Slide in, hold across a word change, then slide out.
        motion = {'translate_y': [{'at': 0, 'value': 24}, {'at': 2/24, 'value': 0},
                                  {'at': 5/24, 'value': 0}, {'at': 6/24, 'value': -24}]}
        for index, active in enumerate([0, 0, 0, 0, 1, 1, 1]):
            folder = tmp_path/f'cached-{index}';folder.mkdir()
            req = {'scene_id': 'caption', 'canvas': {'width': 320, 'height': 180},
                'root_style': {'background-color': '#000000'}, 'scene_layout': {},
                'scene_time_s': index/24, 'paint_dir': str(folder),
                'nodes': [{'kind': 'caption', 'path': ['caption','words'], 'content': '',
                    'style': {'font-size': '24px', 'color': '#ffffff'}, 'children': [],
                    'caption': {'track': 'test', 'text': 'two words', 'cues': [{
                        'id': 'cue', 'text': 'two words', 'highlight_mode': 'spoken-word',
                        'word_spans': [{'start': 0, 'end': 3}, {'start': 4, 'end': 9}],
                        'active_word': active, 'highlight_color': '#ff0000'}]}}]}
            if animated:
                node = req['nodes'][0]
                node['style']['position'] = 'absolute'
                node['motion_transform'] = True
                node['motion'] = sample_motion(motion, index/24, 'words')
            actual = session.run(req)
            before = tmp_path/f'uncached-{index}';before.mkdir()
            expected = reference.run({**req, 'paint_dir': str(before)})
            assert actual == expected
            assert (folder/'base.png').read_bytes() == (before/'base.png').read_bytes()
            assert [w['active'] for w in actual['boxes'][0]['caption_words']] == [active==0,active==1]
            if animated:
                assert actual['boxes'][0]['motion']['scene_time_s'] == index/24
            assert session._counter == expected_requests[index]
        assert reference._counter == len(expected_requests)


def test_large_image_data_uri_uses_compact_digest_in_paint_key(tmp_path, monkeypatch):
    from hashlib import sha256
    import moviestar.spatial_paint as paint_mod

    payload_a = 'data:image/png;base64,' + ('A' * 4096)
    payload_b = 'data:image/png;base64,' + ('A' * 4095) + 'B'

    class Tagged(str):
        __slots__ = ('digest',)

    tagged_a = Tagged(payload_a)
    tagged_a.digest = sha256(payload_a.encode('utf-8')).hexdigest()

    plain_req = request(tmp_path / 'plain')
    plain_req['nodes'].append({'kind': 'image', 'path': ['scene', 'logo'], 'children': [], 'image': payload_a})
    tagged_req = deepcopy(plain_req)
    tagged_req['nodes'][1]['image'] = tagged_a

    plain_key = PaintCache.key(plain_req)
    assert plain_key is not None
    assert PaintCache.key(tagged_req) == plain_key

    changed_req = deepcopy(plain_req)
    changed_req['nodes'][1]['image'] = payload_b
    assert PaintCache.key(changed_req) != plain_key

    dumped = []
    real_dumps = paint_mod.json.dumps
    def tracked_dumps(obj, *args, **kwargs):
        out = real_dumps(obj, *args, **kwargs)
        dumped.append(len(out))
        return out
    monkeypatch.setattr(paint_mod.json, 'dumps', tracked_dumps)
    assert PaintCache.key(tagged_req) == plain_key
    assert dumped == [len(dumped) and dumped[0]] and dumped[0] < 1024


@pytest.mark.parametrize('bad_image', [
    {'__sha256__': 'a' * 64},
    None,
    123,
    ['data:image/png;base64,AAAA'],
])
def test_non_string_image_field_fails_closed_in_paint_key(tmp_path, bad_image):
    from hashlib import sha256

    payload = 'data:image/png;base64,' + ('A' * 4096)
    malformed = request(tmp_path / 'malformed')
    digest_value = {'__sha256__': sha256(payload.encode('utf-8')).hexdigest()} if isinstance(bad_image, dict) else bad_image
    malformed['nodes'].append({'kind': 'image', 'path': ['scene', 'logo'], 'children': [], 'image': digest_value})
    assert PaintCache.key(malformed) is None


def test_streaming_zero_plane_frames_reuse_session_scratch_and_decoded_base(project, tmp_path, monkeypatch):
    import base64
    import numpy as np
    from moviestar import spatial_composite, spatial_render
    from moviestar.spatial_layout import browser_available
    from moviestar.spatial_media import MediaSession
    from moviestar.spatial_session import BrowserSession
    from tests.test_spatial_render import _frame

    if not browser_available():
        pytest.skip('Chrome and Node required')

    spec, metadata = project
    # Replace interview scene with a static card + image asset and zero video planes ('end' archetype).
    spec['spatial']['scenes']['interview'] = {'layout': {
        'background_color': '#102030',
        'children': [
            {'id': 'logo', 'type': 'image', 'content': {'asset_id': 'logo'},
             'layout': {'position': 'absolute', 'left': 16, 'top': 16, 'width': 32, 'height': 32}},
            {'id': 'card', 'type': 'text', 'content': {'text': 'Thanks for watching'},
             'layout': {'position': 'absolute', 'left': 16, 'top': 64, 'width': 240, 'height': 40},
             'style': {'font_size': 18, 'color': '#ffffff'}},
        ],
    }}
    canvas = {'width': 320, 'height': 180}

    real_read_png = spatial_composite._read_png
    png_reads = []
    def tracked_read_png(path):
        png_reads.append(Path(path).name)
        return real_read_png(path)
    monkeypatch.setattr(spatial_composite, '_read_png', tracked_read_png)

    real_tempdir = spatial_render.TemporaryDirectory
    frame_tempdirs = []
    def tracked_tempdir(*args, **kwargs):
        if kwargs.get('prefix') == 'moviestar-frame-':
            frame_tempdirs.append(True)
        return real_tempdir(*args, **kwargs)
    monkeypatch.setattr(spatial_render, 'TemporaryDirectory', tracked_tempdir)

    real_b64 = base64.b64encode
    b64_calls = []
    def tracked_b64(data):
        b64_calls.append(len(data))
        return real_b64(data)
    monkeypatch.setattr(base64, 'b64encode', tracked_b64)

    real_write_bytes = Path.write_bytes
    paint_writes = []
    def tracked_write_bytes(self, data):
        if self.name == 'base.png':
            paint_writes.append(self.name)
        return real_write_bytes(self, data)
    monkeypatch.setattr(Path, 'write_bytes', tracked_write_bytes)

    reference_png = tmp_path / 'reference-card.png'
    spatial_render.render_spatial_frame(spec, _frame(spec, metadata, 0.05), canvas,
                                        output_path=reference_png, project_root=tmp_path)
    expected_rgb = real_read_png(reference_png).reformat(format='rgb24').to_ndarray(format='rgb24')

    png_reads.clear()
    frame_tempdirs.clear()
    b64_calls.clear()
    paint_writes.clear()

    with MediaSession() as media, BrowserSession() as browser:
        for index, at in enumerate([0.05, 0.15, 0.25]):
            picture = spatial_render.render_spatial_pixels(
                spec, _frame(spec, metadata, at), canvas,
                project_root=tmp_path, browser_session=browser, media_session=media,
            )
            arr = picture.to_ndarray(format='rgb24')
            assert np.array_equal(arr, expected_rgb)
            # Mutating the returned frame planes in-place must never poison cached frames.
            np.frombuffer(picture.planes[0], dtype=np.uint8).fill(0)
            if index == 0:
                assert png_reads == ['base.png']
            else:
                assert png_reads == [], 'Zero-plane streaming hits must not re-decode base.png'
                assert paint_writes == [], 'Streaming hits in session scratch must not rewrite base.png'
            png_reads.clear()
            paint_writes.clear()
            assert browser._paint_cache._streaming_dir is None
        paint_scratch = getattr(browser._paint_cache, '_paint_scratch', None)
        assert paint_scratch is not None and Path(paint_scratch.name).is_dir()
        assert browser._counter == 1
    assert frame_tempdirs == [], 'Streaming pixels must reuse session scratch instead of per-frame tempdirs'
    assert len(b64_calls) == 1, 'Static image asset must be base64-encoded once per MediaSession'
    assert not Path(paint_scratch.name).exists()


def test_streaming_moving_video_subtree_cleans_per_frame_scratch_assets(project, tmp_path):
    import numpy as np
    from moviestar import spatial_composite, spatial_render
    from moviestar.spatial_layout import browser_available
    from moviestar.spatial_media import MediaSession
    from moviestar.spatial_session import BrowserSession
    from tests.test_spatial_render import _frame

    if not browser_available():
        pytest.skip('Chrome and Node required')

    spec, metadata = project
    speaker = spec['spatial']['scenes']['interview']['layout']['children'][0]
    speaker['motion'] = {
        'translate_x': [{'at': 0, 'value': 0}, {'at': 1, 'value': 6}],
        'scale': [{'at': 0, 'value': 1}, {'at': 1, 'value': 1.1}],
    }
    canvas = {'width': 320, 'height': 180}

    with MediaSession() as media, BrowserSession() as browser:
        for index, at in enumerate([0.05, 0.25]):
            frame = _frame(spec, metadata, at)
            expected_png = tmp_path / f'expected-moving-{index}.png'
            spatial_render.render_spatial_frame(
                spec, frame, canvas, output_path=expected_png, project_root=tmp_path,
            )
            expected_rgb = spatial_composite._read_png(expected_png).reformat(format='rgb24').to_ndarray(format='rgb24')
            actual = spatial_render.render_spatial_pixels(
                spec, frame, canvas, project_root=tmp_path,
                browser_session=browser, media_session=media,
            ).to_ndarray(format='rgb24')
            assert np.array_equal(actual, expected_rgb)
            scratch_path = media.frame_scratch()
            assert list(scratch_path.glob('asset-*.png')) == []


def test_shared_media_session_isolates_browser_paint_dirs_and_prunes_stale_masks(project, tmp_path):
    from copy import deepcopy
    import numpy as np
    from moviestar import spatial_composite, spatial_render
    from moviestar.spatial_layout import browser_available
    from moviestar.spatial_media import MediaSession
    from moviestar.spatial_session import BrowserSession
    from tests.test_spatial_render import _frame

    if not browser_available():
        pytest.skip('Chrome and Node required')

    spec_a, metadata = project
    # Scene B is a distinct zero-video solid card sharing the same MediaSession.
    spec_b = deepcopy(spec_a)
    spec_b['spatial']['scenes']['interview'] = {'layout': {
        'background_color': '#dd1144',
        'children': [
            {'id': 'banner', 'type': 'text', 'content': {'text': 'Other session scene'},
             'layout': {'position': 'absolute', 'left': 12, 'top': 12, 'width': 200, 'height': 40},
             'style': {'font_size': 18, 'color': '#ffffff'}},
        ],
    }}
    canvas = {'width': 320, 'height': 180}

    ref_png = tmp_path / 'expected-a-1.png'
    spatial_render.render_spatial_frame(spec_a, _frame(spec_a, metadata, 0.15), canvas,
                                        output_path=ref_png, project_root=tmp_path)
    expected_a1 = spatial_composite._read_png(ref_png).reformat(format='rgb24').to_ndarray(format='rgb24')

    with MediaSession() as shared_media, BrowserSession() as browser_a, BrowserSession() as browser_b:
        # Force browser_a to read paint_dir files from disk on cache hits (as on oversized 4K scenes).
        browser_a._paint_cache.max_decoded_bytes = 0

        # 1. Populate browser_a's PaintCache at t=0.05s (has video0/video1/video2 masks).
        spatial_render.render_spatial_pixels(
            spec_a, _frame(spec_a, metadata, 0.05), canvas,
            project_root=tmp_path, browser_session=browser_a, media_session=shared_media,
        )
        assert browser_a._paint_cache._streaming_dir is None
        dir_a = Path(browser_a._paint_cache._paint_scratch.name)
        assert list(dir_a.glob('video*-white.png'))

        # 2. Interleave browser_b and a browser_session=None render sharing shared_media.
        spatial_render.render_spatial_pixels(
            spec_b, _frame(spec_b, metadata, 0.05), canvas,
            project_root=tmp_path, browser_session=browser_b, media_session=shared_media,
        )
        pictures = []
        spatial_render.render_spatial_frame(
            spec_b, _frame(spec_b, metadata, 0.05), canvas,
            output_path=None, project_root=tmp_path,
            browser_session=None, media_session=shared_media, _pixel_sink=pictures.append,
        )

        # 3. Cache hit in browser_a at t=0.15s must still read browser_a's own intact paint_dir!
        actual_a1 = spatial_render.render_spatial_pixels(
            spec_a, _frame(spec_a, metadata, 0.15), canvas,
            project_root=tmp_path, browser_session=browser_a, media_session=shared_media,
        ).to_ndarray(format='rgb24')
        assert np.array_equal(actual_a1, expected_a1)
        assert browser_a._counter == 1

        # 4. Transitioning browser_a to a 0-video scene must prune stale video*-white.png files.
        spatial_render.render_spatial_pixels(
            spec_b, _frame(spec_b, metadata, 0.05), canvas,
            project_root=tmp_path, browser_session=browser_a, media_session=shared_media,
        )
        assert (dir_a / 'base.png').is_file()
        assert list(dir_a.glob('video*-white.png')) == []

    assert not dir_a.exists()


def test_large_font_data_uri_uses_compact_digest_and_rejects_malformed_fonts(tmp_path, monkeypatch):
    from hashlib import sha256
    import moviestar.spatial_paint as paint_mod

    url_a = 'data:font/ttf;base64,' + ('F' * 8192)
    url_b = 'data:font/ttf;base64,' + ('F' * 8191) + 'G'

    class Tagged(str):
        __slots__ = ('digest',)

    tagged_a = Tagged(url_a)
    tagged_a.digest = sha256(url_a.encode('utf-8')).hexdigest()

    plain_req = request(tmp_path / 'plain-font', fonts=[{'family': 'Inter', 'weight': '400', 'url': url_a}])
    tagged_req = deepcopy(plain_req)
    tagged_req['fonts'][0]['url'] = tagged_a

    plain_key = PaintCache.key(plain_req)
    assert plain_key is not None
    assert PaintCache.key(tagged_req) == plain_key
    assert PaintCache.key(request(tmp_path / 'changed-url',
                                  fonts=[{'family': 'Inter', 'weight': '400', 'url': url_b}])) != plain_key
    assert PaintCache.key(request(tmp_path / 'changed-weight',
                                  fonts=[{'family': 'Inter', 'weight': '700', 'url': url_a}])) != plain_key

    dumped = []
    real_dumps = paint_mod.json.dumps
    def tracked_dumps(obj, *args, **kwargs):
        out = real_dumps(obj, *args, **kwargs)
        dumped.append(len(out))
        return out
    monkeypatch.setattr(paint_mod.json, 'dumps', tracked_dumps)
    assert PaintCache.key(tagged_req) == plain_key
    assert len(dumped) == 1 and dumped[0] < 1024

    for bad_fonts in [
        'not-a-list',
        ['not-a-dict'],
        [{'family': 'Inter', 'weight': '400', 'url': {'__sha256__': '0' * 64}}],
        [{'family': 'Inter', 'weight': '400', 'url': 123}],
        [{'family': 'Inter', 'weight': '400', 'url': url_a, 'extra': True}],
    ]:
        assert PaintCache.key(request(tmp_path / 'bad-font', fonts=bad_fonts)) is None
