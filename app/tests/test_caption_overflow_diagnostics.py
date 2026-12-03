"""Measured caption errors explain their geometry without weakening clipping."""
import json

from click.testing import CliRunner
import pytest

from moviestar.cli import cli
from moviestar.project import save_project
from moviestar.spec import save_spec
from moviestar.spatial_layout import browser_available, measure_spatial_layout
from moviestar.spatial_render import render_spatial_frame, SpatialRenderError
from tests.test_spatial_captions import caption_project, _frame

pytestmark = pytest.mark.skipif(not browser_available(), reason='Chrome and Node required')


@pytest.mark.parametrize('stroke', [0, 3])
@pytest.mark.parametrize('text', ['Caption', 'Caption with wrapping\nSecond line'])
def test_overflow_reports_bounds_edges_and_stroke(caption_project, stroke, text):
    spec, project = caption_project
    spec['overlays'][0]['text'] = text
    node = spec['spatial']['definitions']['subtitles']['children'][0]
    node['layout'].update(width=200, height=40, padding=0)
    node['style'].update(font_size=54, line_height=1.25, stroke_width=stroke)
    measured = measure_spatial_layout(_frame(spec, project, .5), {'width':640, 'height':360})
    box = measured['boxes'][1]
    error, = [d for d in measured['diagnostics'] if d['code']=='caption_overflow']
    detail = error['overflow_details']
    assert box['overflow_details'] == detail
    assert detail['coordinate_space'] == 'untransformed_canvas_px'
    assert detail['tolerance_px'] == 1
    assert detail['stroke_expansion_px'] == stroke / 2
    content, glyphs, paint = [detail[k] for k in ('content_bounds', 'glyph_bounds', 'paint_bounds')]
    assert paint['y'] == pytest.approx(glyphs['y'] - stroke/2, abs=.001)
    assert paint['height'] == pytest.approx(glyphs['height'] + stroke, abs=.001)
    assert detail['edges']['bottom']['overflow_px'] == pytest.approx(
        max(0, paint['y']+paint['height']-content['y']-content['height']), abs=.002)
    assert any(edge['exceeds_tolerance'] for edge in detail['edges'].values())
    assert error['suggestions'] and 'px' in error['message']


def test_layout_cli_and_render_failure_share_measured_explanation(caption_project, tmp_path, monkeypatch):
    spec, project = caption_project
    node=spec['spatial']['definitions']['subtitles']['children'][0]
    node['layout'].update(width=100, height=20)
    save_spec(spec, cwd=tmp_path); save_project(project, cwd=tmp_path)
    monkeypatch.chdir(tmp_path)
    result=CliRunner().invoke(cli,['composition','model','layout','--at','0:00:00.500'])
    assert result.exit_code==0, result.output
    data=json.loads(result.stdout)
    assert data['diagnostics']==data['layout']['diagnostics']
    error=next(d for d in data['diagnostics'] if d['code']=='caption_overflow')
    output=tmp_path/'previous.png'; output.write_bytes(b'previous preview')
    with pytest.raises(SpatialRenderError) as caught:
        render_spatial_frame(spec,_frame(spec,project,.5),{'width':640,'height':360},output_path=output)
    assert error['message'] in str(caught.value)
    assert caught.value.diagnostics == [error]
    assert output.read_bytes()==b'previous preview'
    result=CliRunner().invoke(cli,['composition','model','preview','--at','0:00:00.500','--out',str(output)])
    assert result.exit_code==1, result.output
    assert json.loads(result.stdout)['diagnostics']==[error]
    assert output.read_bytes()==b'previous preview'


@pytest.mark.parametrize('stroke,overflows', [(0,False),(2,False),(2.0002,True),(3,True)])
def test_stroke_only_overflow_keeps_the_one_pixel_tolerance(caption_project, stroke, overflows):
    spec,project=caption_project
    spec['overlays'][0]['text']='Fits'
    node=spec['spatial']['definitions']['subtitles']['children'][0]
    node['layout'].update(width=400,height=200,padding=0)
    node['style'].update(font_size=54,line_height=1.6,stroke_width=stroke,text_align='left')
    measured=measure_spatial_layout(_frame(spec,project,.5),{'width':640,'height':360})
    box=measured['boxes'][1]; detail=box['overflow_details']
    assert box['overflow'] is overflows
    assert detail['edges']['left']['content_overflow_px']==0
    assert detail['edges']['left']['overflow_px']==pytest.approx(stroke/2,abs=1e-6)
    assert detail['stroke_caused_overflow'] is overflows
    assert bool(measured['diagnostics']) is overflows


def test_line_height_fix_is_measured_without_mutating_authored_style(caption_project):
    spec,project=caption_project
    spec['overlays'][0]['text']='Fits'
    node=spec['spatial']['definitions']['subtitles']['children'][0]
    node['layout'].update(width=400,height=200,padding=0)
    node['style'].update(font_size=54,line_height=1,stroke_width=3,text_align='center')
    narrow=measure_spatial_layout(_frame(spec,project,.5),{'width':640,'height':360})
    assert narrow['boxes'][1]['overflow']
    assert node['style']['line_height']==1
    node['style']['line_height']=1.6
    roomy=measure_spatial_layout(_frame(spec,project,.5),{'width':640,'height':360})
    assert not roomy['boxes'][1]['overflow']
    assert roomy['diagnostics']==[]


def test_normal_line_height_is_not_reported_as_zero_pixels(caption_project):
    spec,project=caption_project
    spec['spatial']['definitions']['subtitles']['children'][0]['style']['line_height']='normal'
    detail=measure_spatial_layout(_frame(spec,project,.5),{'width':640,'height':360})['boxes'][1]['overflow_details']
    assert detail['line_height_px'] is None
    assert detail['line_height_css']=='normal'
