"""Resolved uniform crop reuse retains current metadata and visual identity."""
from copy import deepcopy
import pytest

from moviestar.spatial_paint import PaintCache
from tests.test_spatial_paint_cache import request
from tests.test_spatial_render import project


def crop_request(tmp_path):
    req = request(tmp_path)
    req['nodes'][0]['media_motion'] = {
        'scene_time_s': .1, 'translate_x': '-25%', 'translate_y': '3px',
        'scale': 2, 'opacity': .75}
    return req


def seed_crop(cache, req):
    from pathlib import Path
    folder = Path(req['paint_dir'])
    (folder/'base.png').write_bytes(b'base')
    (folder/'video0-white.png').write_bytes(b'mask')
    result = {'video_planes': [{'id': 'video0'}], 'diagnostics': [],
              'boxes': [{'path': req['nodes'][0]['path'],
                         'media_motion': deepcopy(req['nodes'][0]['media_motion'])}]}
    cache.store(req, result)


def test_crop_reuses_paint_and_refreshes_only_returned_metadata(tmp_path):
    cache = PaintCache()
    first = crop_request(tmp_path/'first'); original = deepcopy(first)
    seed_crop(cache, first)
    other = deepcopy(first)
    other['scene_time_s'] = other['result_time_s'] = 2
    other['nodes'][0]['media_motion']['scene_time_s'] = 2
    actual = cache.restore(other)
    assert actual is not None
    assert actual['boxes'][0]['media_motion'] == other['nodes'][0]['media_motion']
    actual['boxes'][0]['media_motion']['scale'] = 99
    assert cache.restore(first)['boxes'][0]['media_motion'] == first['nodes'][0]['media_motion']
    assert first == original and other['nodes'][0]['media_motion']['scale'] == 2


@pytest.mark.parametrize('field,value', [
    ('scale', 2.1), ('translate_x', '-24%'), ('translate_y', '4px'), ('opacity', .7),
])
def test_resolved_crop_changes_invalidate(tmp_path, field, value):
    cache = PaintCache(); req = crop_request(tmp_path/'first'); seed_crop(cache, req)
    assert cache.restore(req) is not None
    changed = deepcopy(req); changed['nodes'][0]['media_motion'][field] = value
    assert cache.restore(changed) is None


@pytest.mark.parametrize('extra', ['rotate', 'scale_x', 'scale_y', 'rotate_origin_x', 'future'])
def test_affine_and_unknown_media_fields_stay_uncached(tmp_path, extra):
    req = crop_request(tmp_path/'first')
    req['nodes'][0]['media_motion'][extra] = 1
    assert PaintCache.key(req) is None


def test_nested_crop_keeps_caption_state_and_future_fields_keyed(tmp_path):
    cache = PaintCache(); req = crop_request(tmp_path/'first')
    leaf = req['nodes'][0]
    leaf['caption'] = {'active_word': 0, 'scene_time_s': .1}
    req['nodes'] = [{'path': ['scene'], 'children': [leaf]}]
    original = deepcopy(req)
    key = cache.key(req)
    assert key is not None
    leaf['media_motion']['scene_time_s'] = 3
    assert cache.key(req) == key
    leaf['caption']['active_word'] = 1
    assert cache.key(req) != key
    leaf['caption']['active_word'] = 0
    leaf['caption']['scene_time_s'] = 3
    assert cache.key(req) != key
    assert original['nodes'][0]['children'][0]['media_motion']['scene_time_s'] == .1


@pytest.mark.parametrize('missing', sorted({'scene_time_s', 'translate_x', 'translate_y', 'scale', 'opacity'}))
def test_incomplete_media_records_stay_uncached(tmp_path, missing):
    req = crop_request(tmp_path/'first')
    del req['nodes'][0]['media_motion'][missing]
    assert PaintCache.key(req) is None


@pytest.mark.parametrize('canvas', [{'width': 320, 'height': 180}, {'width': 180, 'height': 320}])
@pytest.mark.parametrize('media_kind', ['video', 'image'])
@pytest.mark.parametrize('reduced', [False, True])
def test_real_crop_reuse_matches_fresh_browser_with_caption_changes(project, tmp_path, canvas, media_kind, reduced):
    import av
    from moviestar.spatial_layout import browser_available
    from moviestar.spatial_render import render_spatial_frame
    from moviestar.spatial_session import BrowserSession
    from tests.test_spatial_render import _frame
    if not browser_available():
        pytest.skip('Chrome and Node required')
    spec, metadata = project
    leaf = (spec['spatial']['definitions']['card']['children'][0]['children'][0]
            if media_kind == 'video' else next(node for node in
                spec['spatial']['scenes']['interview']['layout']['children'] if node.get('id') == 'logo'))
    leaf['media_motion'] = {
        'scale': [{'at': 0, 'value': 1.6}],
        'translate_x': [{'at': 0, 'value': '-20%'}],
        'translate_y': [{'at': 0, 'value': '-2px'}],
        'opacity': [{'at': 0, 'value': .8}],
    }
    def rgb(path):
        with av.open(str(path)) as source:
            return next(source.decode(video=0)).to_ndarray(format='rgb24').tobytes()
    pixels = []
    raster = {'_render_size': (canvas['width']//2, canvas['height']//2)} if reduced else {}
    with BrowserSession() as cached, BrowserSession() as fresh:
        fresh._paint_cache.max_bytes = 0
        for index, at in enumerate([.05, .15, .25, .35]):
            if index == 2:
                leaf['media_motion']['scale'][0]['value'] = 1.8
            frame = _frame(spec, metadata, at)
            frame['children'].append({
                'type': 'caption', 'occurrence_path': ['interview', 'words'],
                'content': {'track': 'test'}, 'layout': {'position': 'absolute', 'left': 0, 'top': 0,
                    'width': 170, 'height': 30, 'z_index': 10},
                'style': {'font_size': 16, 'color': '#ffffff'},
                'caption': {'track': 'test', 'visible': True, 'text': 'two words', 'cues': [{
                    'id': 'cue', 'text': 'two words', 'highlight_mode': 'spoken-word',
                    'word_spans': [{'start': 0, 'end': 3}, {'start': 4, 'end': 9}],
                    'active_word': int(index == 3), 'highlight_color': '#ff0000'}]},
            })
            before, after = tmp_path/f'fresh-{index}.png', tmp_path/f'cached-{index}.png'
            expected = render_spatial_frame(spec, frame, canvas, project_root=tmp_path,
                                           output_path=before, browser_session=fresh, **raster)
            actual = render_spatial_frame(spec, frame, canvas, project_root=tmp_path,
                                         output_path=after, browser_session=cached, **raster)
            assert rgb(before) == rgb(after)
            assert actual['boxes'] == expected['boxes']
            assert actual['media'] == expected['media']
            assert actual['diagnostics'] == expected['diagnostics']
            for box in actual['boxes']:
                if 'media_motion' in box:
                    assert box['media_motion']['scene_time_s'] == frame['scene_time_s']
            pixels.append(rgb(after))
        assert cached._counter == 3 and fresh._counter == 4
        assert pixels[0] != pixels[1], 'Reused graphics must not freeze decoded video'
