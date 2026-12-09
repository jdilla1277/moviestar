"""Differential parity and capture-size tests for incremental Chrome DOM and clipped masks."""
from copy import deepcopy
from pathlib import Path

import av
import numpy as np
import pytest

from moviestar.spatial_composite import _read_png
from moviestar.spatial_layout import browser_available, prepare_layout_frame
from moviestar.spatial_media import MediaSession
from moviestar.spatial_render import _png_size, _prepare_assets, render_spatial_frame, render_spatial_pixels
from moviestar.spatial_session import BrowserSession
from tests.test_spatial_render import _frame, project


def _rgb_array(path: Path) -> np.ndarray:
    return _read_png(path).reformat(format='rgb24').to_ndarray(format='rgb24')


def test_video_placeholders_use_compact_1x1_data_uris(project, tmp_path):
    spec, metadata = project
    canvas = {'width': 1920, 'height': 1080}
    frame = _frame(spec, metadata, 0.05)
    prepared = prepare_layout_frame(frame, canvas, project_root=tmp_path)
    scratch = tmp_path / 'prep'
    scratch.mkdir()
    _prepare_assets(spec, frame, prepared, tmp_path, scratch, reference=False)

    def walk(nodes):
        for n in nodes:
            yield n
            yield from walk(n.get('children', ()))

    video_nodes = [n['video'] for n in walk(prepared['nodes']) if 'video' in n]
    assert video_nodes
    for video in video_nodes:
        assert (video['width'], video['height']) == (160, 90)
        assert len(video['black_image']) < 256
        assert len(video['white_image']) < 256


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
@pytest.mark.parametrize('render_size', [None, (161, 91)])
def test_clipped_and_offscreen_video_masks_match_fresh_reference(project, tmp_path, render_size):
    spec, metadata = project
    # Build a 2-video scene: one zoomed split-screen card and one completely off-screen video.
    spec['spatial']['scenes']['interview'] = {'layout': {
        'background_color': '#102030',
        'children': [
            {'id': 'card', 'type': 'shape', 'content': {},
             'layout': {'position': 'absolute', 'left': 18, 'top': 22, 'width': 140, 'height': 110, 'overflow': 'hidden'},
             'style': {'background_color': '#203040', 'border_radius': 14},
             'children': [
                 {'id': 'visible_vid', 'type': 'video',
                  'content': {'asset_id': 'camera', 'source': {'start': 0, 'end': 1.5}},
                  'layout': {'position': 'absolute', 'left': 10, 'top': 12, 'width': 120, 'height': 84},
                  'style': {'object_fit': 'cover', 'border_radius': 10},
                  'media_motion': {
                      'scale': [{'at': 0, 'value': 2.1}],
                      'translate_x': [{'at': 0, 'value': '-15%'}],
                      'translate_y': [{'at': 0, 'value': '4px'}],
                      'opacity': [{'at': 0, 'value': 0.9}],
                  }},
             ]},
            {'id': 'offscreen_vid', 'type': 'video',
             'content': {'asset_id': 'camera', 'source': {'start': 0.2, 'end': 1.7}},
             'layout': {'position': 'absolute', 'left': 420, 'top': 260, 'width': 96, 'height': 54}},
        ],
    }}
    canvas = {'width': 320, 'height': 180}
    expected_canvas = render_size or (canvas['width'], canvas['height'])

    with MediaSession() as media, BrowserSession() as browser:
        for idx, at in enumerate([0.05, 0.15]):
            frame = _frame(spec, metadata, at)
            picture = render_spatial_pixels(
                spec, frame, canvas, project_root=tmp_path,
                browser_session=browser, media_session=media, render_size=render_size,
            ).to_ndarray(format='rgb24')
            assert (picture.shape[1], picture.shape[0]) == expected_canvas

            paint_dir = browser._paint_cache.paint_scratch()
            assert _png_size(paint_dir / 'base.png') == expected_canvas
            clipped_w, clipped_h = _png_size(paint_dir / 'video0-white.png')
            assert 0 < clipped_w < expected_canvas[0]
            assert 0 < clipped_h < expected_canvas[1]
            assert not (paint_dir / 'video1-white.png').exists(), 'Off-screen 0x0 video plane must skip screenshot'
            assert browser._paint_cache.retained_bytes > 0

            if render_size is None:
                ref_png = tmp_path / f'browser-ref-{idx}.png'
                out_png = tmp_path / f'fresh-out-{idx}.png'
                render_spatial_frame(
                    spec, frame, canvas, output_path=out_png, reference_path=ref_png, project_root=tmp_path,
                )
                assert np.array_equal(picture, _rgb_array(out_png))
                assert int(np.abs(picture.astype(int) - _rgb_array(ref_png).astype(int)).max()) <= 3
        assert browser._counter == 1


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
def test_incremental_browser_session_matches_fresh_browser_across_dynamic_updates(project, tmp_path):
    spec, metadata = project
    canvas = {'width': 320, 'height': 180}

    with MediaSession() as media, BrowserSession() as session:
        # 1. Spoken-word active_word transitions + cue text reflow within the same scene.
        caption_variants = [
            ('two words', [{'id': 'c1', 'text': 'two words', 'highlight_mode': 'spoken-word',
                            'word_spans': [{'start': 0, 'end': 3}, {'start': 4, 'end': 9}],
                            'active_word': 0, 'highlight_color': '#ff3300'}]),
            ('two words', [{'id': 'c1', 'text': 'two words', 'highlight_mode': 'spoken-word',
                            'word_spans': [{'start': 0, 'end': 3}, {'start': 4, 'end': 9}],
                            'active_word': 1, 'highlight_color': '#ff3300'}]),
            ('longer second cue\nwith two lines', [{'id': 'c2', 'text': 'longer second cue\nwith two lines',
                            'highlight_mode': 'spoken-word',
                            'word_spans': [{'start': 0, 'end': 6}, {'start': 7, 'end': 13}],
                            'active_word': 1, 'highlight_color': '#00ffcc'}]),
        ]
        for idx, (text, cues) in enumerate(caption_variants):
            frame = _frame(spec, metadata, 0.05 + 0.1 * idx)
            frame['children'].append({
                'type': 'caption', 'occurrence_path': ['interview', 'captions'],
                'content': {'track': 'main'},
                'layout': {'position': 'absolute', 'left': 12, 'top': 118, 'width': 260, 'height': 54, 'z_index': 20},
                'style': {'font_family': 'Inter', 'font_size': 15, 'color': '#ffffff'},
                'caption': {'track': 'main', 'visible': True, 'text': text, 'cues': cues},
            })
            inc_png = tmp_path / f'cap-inc-{idx}.png'
            fresh_png = tmp_path / f'cap-fresh-{idx}.png'
            inc_report = render_spatial_frame(
                spec, frame, canvas, output_path=inc_png, project_root=tmp_path,
                browser_session=session, media_session=media,
            )
            fresh_report = render_spatial_frame(
                spec, frame, canvas, output_path=fresh_png, project_root=tmp_path,
                browser_session=None, media_session=None,
            )
            assert np.array_equal(_rgb_array(inc_png), _rgb_array(fresh_png))
            assert inc_report['boxes'] == fresh_report['boxes']
            assert inc_report['media'] == fresh_report['media']
            assert inc_report['diagnostics'] == fresh_report['diagnostics']

        # 2. Reduced raster_canvas followed immediately by full logical canvas in the same session.
        frame_reduced = _frame(spec, metadata, 0.25)
        red_inc = render_spatial_pixels(
            spec, frame_reduced, canvas, project_root=tmp_path,
            browser_session=session, media_session=media, render_size=(160, 90),
        ).to_ndarray(format='rgb24')
        red_fresh_png = tmp_path / 'red-fresh.png'
        render_spatial_frame(
            spec, frame_reduced, canvas, output_path=red_fresh_png, project_root=tmp_path,
            _render_size=(160, 90),
        )
        assert np.array_equal(red_inc, _rgb_array(red_fresh_png))

        # Immediately render at full logical canvas after raster_canvas scaled document.body.
        frame_full = _frame(spec, metadata, 0.35)
        full_inc_png = tmp_path / 'full-after-red-inc.png'
        full_fresh_png = tmp_path / 'full-after-red-fresh.png'
        rep_inc = render_spatial_frame(
            spec, frame_full, canvas, output_path=full_inc_png, project_root=tmp_path,
            browser_session=session, media_session=media,
        )
        rep_fresh = render_spatial_frame(
            spec, frame_full, canvas, output_path=full_fresh_png, project_root=tmp_path,
        )
        assert rep_inc['boxes'] == rep_fresh['boxes']
        assert np.array_equal(_rgb_array(full_inc_png), _rgb_array(full_fresh_png))

        # 3. Animated moving video subtree (raster_image swaps across frames) + media_motion zoom animation.
        moving_spec = deepcopy(spec)
        speaker = moving_spec['spatial']['scenes']['interview']['layout']['children'][0]
        speaker['motion'] = {
            'translate_x': [{'at': 0, 'value': 0}, {'at': 1, 'value': 18}],
            'translate_y': [{'at': 0, 'value': 0}, {'at': 1, 'value': -8}],
            'scale': [{'at': 0, 'value': 1.0}, {'at': 1, 'value': 1.12}],
            'opacity': [{'at': 0, 'value': 1.0}, {'at': 1, 'value': 0.75}],
        }
        listeners = moving_spec['spatial']['scenes']['interview']['layout']['children'][1]
        listeners['style'] = {'opacity': 0.85}
        moving_pixels = []
        for idx, at in enumerate([0.05, 0.25, 0.55]):
            m_frame = _frame(moving_spec, metadata, at)
            m_inc = tmp_path / f'mov-inc-{idx}.png'
            m_fresh = tmp_path / f'mov-fresh-{idx}.png'
            r_inc = render_spatial_frame(
                moving_spec, m_frame, canvas, output_path=m_inc, project_root=tmp_path,
                browser_session=session, media_session=media,
            )
            r_fresh = render_spatial_frame(
                moving_spec, m_frame, canvas, output_path=m_fresh, project_root=tmp_path,
            )
            arr_inc = _rgb_array(m_inc)
            assert np.array_equal(arr_inc, _rgb_array(m_fresh))
            assert r_inc['boxes'] == r_fresh['boxes']
            assert r_inc['media'] == r_fresh['media']
            moving_pixels.append(arr_inc.tobytes())
        assert len(set(moving_pixels)) == 3, 'Moving video subtree must decode and swap raster_image each frame'

        # 4. Auxiliary layout_output_path / reference_path mutates DOM; next normal render must recover cleanly.
        aux_frame = _frame(moving_spec, metadata, 0.15)
        render_spatial_frame(
            moving_spec, aux_frame, canvas,
            output_path=tmp_path / 'aux-out.png',
            layout_output_path=tmp_path / 'aux-layout.png',
            reference_path=tmp_path / 'aux-ref.png',
            project_root=tmp_path, browser_session=session, media_session=media,
        )
        post_aux_frame = _frame(moving_spec, metadata, 0.35)
        post_inc = tmp_path / 'post-aux-inc.png'
        post_fresh = tmp_path / 'post-aux-fresh.png'
        render_spatial_frame(
            moving_spec, post_aux_frame, canvas, output_path=post_inc, project_root=tmp_path,
            browser_session=session, media_session=media,
        )
        render_spatial_frame(
            moving_spec, post_aux_frame, canvas, output_path=post_fresh, project_root=tmp_path,
        )
        assert np.array_equal(_rgb_array(post_inc), _rgb_array(post_fresh))


@pytest.mark.skipif(not browser_available(), reason='Chrome and Node are required')
def test_mounted_dom_persists_across_intra_scene_updates_and_rebuilds_on_structural_change(
    project, tmp_path, monkeypatch,
):
    import json
    from moviestar import spatial_session

    spec, metadata = project
    # Add a static image (>1 KiB PNG) and Inter font so we verify both DOM persistence and CDP blob deduplication.
    icon_png = tmp_path / 'icon.png'
    from tests.test_spatial_composite import _write_png
    rng = np.random.default_rng(20261210)
    _write_png(icon_png, rng.integers(0, 256, (48, 64, 3), dtype=np.uint8))
    spec.setdefault('spatial', {}).setdefault('assets', {})['badge'] = {'type': 'image', 'path': str(icon_png)}
    spec['spatial']['scenes']['interview']['layout']['children'].append({
        'id': 'badge_node', 'type': 'image', 'content': {'asset_id': 'badge'},
        'layout': {'position': 'absolute', 'left': 8, 'top': 8, 'width': 24, 'height': 18},
    })

    original_files = spatial_session.files
    package = Path(str(original_files('moviestar'))).resolve()
    source = (package / 'spatial_browser.mjs').read_text()
    obs_path = tmp_path / 'dom-observations.jsonl'
    eval_hook = """let lastLayoutChars = 0;
async function evaluate(expression) {
  if (!expression.startsWith('window.') && !expression.startsWith('document.') && !expression.startsWith('(() =>')) {
    lastLayoutChars = expression.length;
  }"""
    hook = f"""
  const domObs = await evaluate(`(() => {{
    if (!window.__obsInstalled) {{
      window.__obsInstalled = true;
      window.__imageDecodes = 0;
      const origDecode = HTMLImageElement.prototype.decode;
      HTMLImageElement.prototype.decode = function() {{
        window.__imageDecodes += 1;
        return origDecode.apply(this, arguments);
      }};
    }}
    const root = document.body.firstElementChild;
    if (root && !root.dataset.obsRootId) {{
      window.__obsRootSeq = (window.__obsRootSeq || 0) + 1;
      root.dataset.obsRootId = String(window.__obsRootSeq);
    }}
    return {{
      mounted: Boolean(window.moviestarMountedScene),
      sameScene: Boolean(window.moviestarMountedScene && window.moviestarMountedScene.scene === root),
      rootId: root ? Number(root.dataset.obsRootId) : null,
      imageDecodes: window.__imageDecodes,
    }};
  }})()`);
  domObs.layoutEvalChars = lastLayoutChars;
  writeFileSync({json.dumps(str(obs_path))}, JSON.stringify(domObs) + '\\n', {{flag: 'a'}});
  return measured;"""
    assert source.count('async function evaluate(expression) {') == 1
    assert source.count('  return measured;\n}') == 1
    patched = (
        source
        .replace("'./spatial_dom.mjs'", json.dumps((package / 'spatial_dom.mjs').as_uri()), 1)
        .replace("'./spatial_browser_lifecycle.mjs'", json.dumps((package / 'spatial_browser_lifecycle.mjs').as_uri()), 1)
        .replace('async function evaluate(expression) {', eval_hook, 1)
        .replace('  return measured;\n}', hook + '\n}', 1)
    )
    patched_driver = tmp_path / 'obs-spatial-browser.mjs'
    patched_driver.write_text(patched)

    class _PatchedResources:
        def __init__(self, orig):
            self._orig = orig

        def joinpath(self, name):
            return patched_driver if name == 'spatial_browser.mjs' else self._orig.joinpath(name)

    monkeypatch.setattr(spatial_session, 'files', lambda pkg: _PatchedResources(original_files(pkg)))

    canvas = {'width': 320, 'height': 180}

    def frame_with_word(at: float, active_word: int, cue_text: str = 'hello world'):
        f = _frame(spec, metadata, at)
        f['children'].append({
            'type': 'caption', 'occurrence_path': ['interview', 'captions'],
            'content': {'track': 'main'},
            'layout': {'position': 'absolute', 'left': 12, 'top': 120, 'width': 240, 'height': 48},
            'style': {'font_family': 'Inter', 'font_size': 15, 'color': '#ffffff'},
            'caption': {'track': 'main', 'visible': True, 'text': cue_text, 'cues': [{
                'id': 'c1', 'text': cue_text, 'highlight_mode': 'spoken-word',
                'word_spans': [{'start': 0, 'end': 5}, {'start': 6, 'end': 11}],
                'active_word': active_word, 'highlight_color': '#ff4400',
            }]},
        })
        return f

    with MediaSession() as media, BrowserSession() as session:
        # Request 1: initial mount.
        render_spatial_pixels(spec, frame_with_word(0.05, 0), canvas,
                              project_root=tmp_path, browser_session=session, media_session=media)
        # Request 2: spoken-word highlight change (same DOM root, zero extra image decodes).
        render_spatial_pixels(spec, frame_with_word(0.15, 1), canvas,
                              project_root=tmp_path, browser_session=session, media_session=media)
        # Request 3: cue text change + reduced raster_canvas (same DOM root, zero extra image decodes).
        render_spatial_pixels(spec, frame_with_word(0.25, 0, 'fresh words'), canvas,
                              project_root=tmp_path, browser_session=session, media_session=media,
                              render_size=(160, 90))
        # Request 4: auxiliary layout_output_path invalidates mounted state cleanly.
        render_spatial_frame(spec, frame_with_word(0.35, 1, 'fresh words'), canvas,
                             output_path=tmp_path / 'aux-out.png',
                             layout_output_path=tmp_path / 'aux-layout.png',
                             project_root=tmp_path, browser_session=session, media_session=media)
        # Request 5 & 6: remounts cleanly after auxiliary render, then reuses again.
        render_spatial_pixels(spec, frame_with_word(0.45, 0, 'fresh words'), canvas,
                              project_root=tmp_path, browser_session=session, media_session=media)
        render_spatial_pixels(spec, frame_with_word(0.55, 1, 'fresh words'), canvas,
                              project_root=tmp_path, browser_session=session, media_session=media)
        # Request 7: structural CSS style change triggers a fresh DOM root.
        styled_frame = frame_with_word(0.65, 1, 'fresh words')
        styled_frame['children'][-1]['style']['font_size'] = 18
        render_spatial_pixels(spec, styled_frame, canvas,
                              project_root=tmp_path, browser_session=session, media_session=media)

    observations = [json.loads(line) for line in obs_path.read_text().splitlines() if line.strip()]
    assert len(observations) == 7
    # Requests 1..3 share the exact same mounted scene element (rootId == 1).
    assert [obs['mounted'] for obs in observations[:3]] == [True, True, True]
    assert [obs['sameScene'] for obs in observations[:3]] == [True, True, True]
    assert [obs['rootId'] for obs in observations[:3]] == [1, 1, 1]
    # Requests 2 and 3 decoded zero static images or placeholders!
    assert observations[1]['imageDecodes'] == observations[0]['imageDecodes']
    assert observations[2]['imageDecodes'] == observations[0]['imageDecodes']
    # Request 4 (layout_output_path) invalidated mounted scene.
    assert observations[3]['mounted'] is False
    # Requests 5 & 6 share the remounted DOM root (rootId == 3), with zero decodes on request 6.
    assert observations[4]['mounted'] is True and observations[5]['mounted'] is True
    assert observations[4]['rootId'] == observations[5]['rootId'] > 1
    assert observations[5]['imageDecodes'] == observations[4]['imageDecodes']
    # Request 7 (structural style change) built a new DOM root.
    assert observations[6]['mounted'] is True
    assert observations[6]['rootId'] > observations[5]['rootId']
    # Request 1 carries Inter font + static PNG data URIs (>500 KB), while subsequent requests send compact tokens (<40 KB).
    assert observations[0]['layoutEvalChars'] > 500_000
    assert all(obs['layoutEvalChars'] < 40_000 for obs in observations[1:])


def test_font_faces_caches_encoded_font_bytes_and_invalidates_on_file_replace(tmp_path, monkeypatch):
    from hashlib import sha256
    import os
    import shutil
    from moviestar import fonts as fonts_mod
    from moviestar import spatial_fonts

    bundled = fonts_mod.bundled_font_dir() / 'Inter-Regular.ttf'
    proj_fonts = tmp_path / 'moviestar' / 'fonts'
    proj_fonts.mkdir(parents=True)
    custom_ttf = proj_fonts / 'CustomTest.ttf'
    shutil.copyfile(bundled, custom_ttf)
    (proj_fonts / 'fonts.json').write_text(
        '{"fonts": [{"family": "CustomTest", "weight": "normal", "path": "CustomTest.ttf"}]}'
    )

    prepared = {
        'root_style': {},
        'nodes': [{
            'kind': 'text',
            'style': {'font-family': 'CustomTest', 'font-weight': '400'},
            'children': [],
        }],
    }

    real_read_bytes = Path.read_bytes
    ttf_reads = []
    def tracked_read_bytes(self):
        if self.suffix.lower() == '.ttf':
            ttf_reads.append(self.name)
        return real_read_bytes(self)
    monkeypatch.setattr(Path, 'read_bytes', tracked_read_bytes)

    faces_1 = spatial_fonts.font_faces(prepared, project_root=tmp_path)
    faces_2 = spatial_fonts.font_faces(prepared, project_root=tmp_path)
    assert ttf_reads == ['CustomTest.ttf'], 'Unchanged font file must be read and base64-encoded once'
    url_1 = faces_1[0]['url']
    assert faces_2[0]['url'] == url_1
    assert getattr(url_1, 'digest', None) == sha256(url_1.encode('utf-8')).hexdigest()

    # Overwrite font file with same-length or different bytes while preserving old mtime_ns; ctime_ns invalidates cache.
    st_before = custom_ttf.stat()
    bold_bytes = real_read_bytes(fonts_mod.bundled_font_dir() / 'Inter-Bold.ttf')
    custom_ttf.write_bytes(bold_bytes)
    os.utime(custom_ttf, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))

    ttf_reads.clear()
    faces_3 = spatial_fonts.font_faces(prepared, project_root=tmp_path)
    assert ttf_reads == ['CustomTest.ttf']
    assert faces_3[0]['url'] != url_1
    assert getattr(faces_3[0]['url'], 'digest', None) == sha256(faces_3[0]['url'].encode('utf-8')).hexdigest()
