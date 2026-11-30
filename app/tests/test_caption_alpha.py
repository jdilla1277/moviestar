"""CSS alpha must survive authoring and real highlighted-caption rendering (#347)."""
import json
import subprocess
import pytest
from click.testing import CliRunner
from moviestar.cli import cli


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.stdout
    return json.loads(result.stdout)


@pytest.fixture
def gray(loaded_project, tmp_path):
    source = tmp_path / 'gray.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',
                    'color=gray:s=320x240:r=30:d=1','-c:v','mpeg4',str(source)], check=True)
    loaded_project(source, frames=False)
    return tmp_path


@pytest.mark.parametrize('command', ['screenshot', 'watch', 'preview', 'export'])
@pytest.mark.parametrize('composition', [False, True])
@pytest.mark.parametrize('highlight', [False, True])
@pytest.mark.parametrize('color', ['rgba(255, 255, 255, 0)', '#ffffff00'])
def test_zero_alpha_survives_authoring_and_render(gray, composition, highlight, color, command):
    if composition:
        invoke('scenes','set','--canvas','320x240','--scene','intro=single',
               '--slot','intro:main=src_0','--from','0','--to','0.5')
    css = f'font-size: 32px; color: {"#ffffff" if highlight else color}; -moviestar-stroke: 0px; opacity: 0.5'
    record = {'kind':'caption','text':'Hello','from':'0','to':'0.5',
              'position':{'x':0.5,'y':0.5},
              'style':{'preset':'caption-default','css':css}}
    if highlight:
        record.update(highlight={'mode':'spoken-word','color':color},
                      tokens=[{'text':'Hello','from':'0','to':'0.5'}])
    doc = gray / 'overlays.json'
    doc.write_text(json.dumps({'overlays':[record]}))
    spec_path = gray/'moviestar/spec.json'
    before = spec_path.read_bytes() if spec_path.exists() else None
    preview = invoke('overlays','set',str(doc),'--dry-run')
    assert preview['overlays'][0]['style']['resolved']['color'] == ('#ffffff' if highlight else color)
    assert (spec_path.read_bytes() if spec_path.exists() else None) == before
    invoke('overlays','set',str(doc))
    stored = json.loads((gray/'moviestar/spec.json').read_text())['overlays'][0]
    assert stored['style']['resolved']['color'] == ('#ffffff' if highlight else color)
    if highlight:
        assert stored['highlight']['color'] == color
    invoke('overlays','dump','--out',str(gray/'dump.json'))
    dumped = json.loads((gray/'dump.json').read_text())['overlays'][0]
    assert dumped['style'] == stored['style']
    out = gray/('frame.png' if command == 'screenshot' else 'clip.mp4')
    args = (['screenshot','--at','0.25'] if command == 'screenshot' else
            ['watch','--from','0','--to','0.5','--precise'] if command == 'watch' else
            ['export', *(['--preview'] if command == 'preview' else [])])
    before = spec_path.read_bytes()
    invoke(*args, '--out', str(out))
    assert spec_path.read_bytes() == before
    pixels = subprocess.check_output(['ffmpeg','-v','error', *([] if command == 'screenshot' else ['-ss','0.25']),
                                      '-i',str(out),'-frames:v','1',
                                      '-pix_fmt','rgb24','-f','rawvideo','-'])
    assert max(pixels) - min(pixels) <= 2, 'Zero-alpha caption changed uniform gray pixels'


@pytest.mark.parametrize('value,expected', [
    ('rgba(255, 0, 80, 0.5)', '&HBF5000FF'),
    ('rgb(255, 0, 80)', '&H805000FF'),
    ('#ff005080', '&HBF5000FF'),
])
def test_ass_alpha_multiplies_color_and_overall_opacity(value, expected):
    from moviestar.ffmpeg import _ass_color
    assert _ass_color(value, 0.5) == expected


def test_ass_overrides_set_and_restore_alpha_separately_from_rgb():
    from moviestar.ffmpeg import _ass_event_text
    text = _ass_event_text({'lines':['Hello world']}, 0, '&H80FFFFFF', '&HFF5000FF')
    assert text == r'{\1c&H5000FF&\1a&HFF&}Hello{\1c&HFFFFFF&\1a&H80&} world'


@pytest.mark.parametrize('color', ['rgba(256, 0, 0, .5)', 'rgba(0, 0, 0, 1.1)',
                                    'rgba(0, 0, 0, .5)junk', '#abcdxyz1', 'hsl(0, 0%, 0%)'])
def test_malformed_colors_fail_with_a_style_path(gray, color):
    record = {'kind':'caption','text':'Hello','from':'0','to':'0.5',
              'style':{'preset':'caption-default','css':f'color: {color}'},
              'highlight':{'mode':'spoken-word','color':'#ffffff'},
              'tokens':[{'text':'Hello','from':'0','to':'0.5'}]}
    path = gray/'invalid.json'
    path.write_text(json.dumps({'overlays':[record]}))
    spec_path = gray/'moviestar/spec.json'
    before = spec_path.read_bytes() if spec_path.exists() else None
    errors = []
    for flags in (['--dry-run'], []):
        result = CliRunner().invoke(cli, ['overlays','set',str(path),*flags])
        assert result.exit_code == 1, result.stdout
        data = json.loads(result.stdout)
        assert 'style.resolved.color' in str(data)
        errors.append(data)
        assert (spec_path.read_bytes() if spec_path.exists() else None) == before
    assert errors[0] == errors[1]


@pytest.mark.parametrize('composition', [False, True])
@pytest.mark.parametrize('color', ['rgba(255, 255, 255, 0.5)', '#ffffff80'])
def test_partial_alpha_and_base_restoration_match_decoded_pixels(gray, composition, color):
    if composition:
        invoke('scenes','set','--canvas','320x240','--scene','intro=single',
               '--slot','intro:main=src_0','--from','0','--to','0.5')
    record = {'kind':'caption','text':'MMMM MMMM','from':'0','to':'0.5',
              'position':{'x':0.5,'y':0.5},
              'style':{'preset':'caption-default','css':
                       'font-size: 32px; color: #ffffff; opacity: 0.5; -moviestar-stroke: 0px'},
              'highlight':{'mode':'spoken-word','color':color},
              'tokens':[{'text':'MMMM','from':'0','to':'0.2'},
                        {'text':'MMMM','from':'0.35','to':'0.5'}]}
    doc = gray/'words.json'
    doc.write_text(json.dumps({'overlays':[record]}))
    invoke('overlays','set',str(doc))

    def half_peaks(time):
        out = gray/f'words-{time}.png'
        invoke('screenshot','--at',str(time),'--out',str(out))
        pixels = subprocess.check_output(['ffmpeg','-v','error','-i',str(out),
                     '-frames:v','1','-pix_fmt','rgb24','-f','rawvideo','-'])
        # The identical words straddle the canvas center; glyph interiors give
        # an independent blend oracle: gray 128 + (255 - 128) * color * opacity.
        halves = [bytearray(), bytearray()]
        for row in range(240):
            offset = row * 320 * 3
            halves[0].extend(pixels[offset:offset + 160 * 3])
            halves[1].extend(pixels[offset + 160 * 3:offset + 320 * 3])
        return [max(half) for half in halves]

    first, second = half_peaks(0.1)
    assert 157 <= first <= 162  # 0.5 color alpha * 0.5 overall opacity
    assert 188 <= second <= 194  # restored base alpha, not the active word's
    assert all(188 <= peak <= 194 for peak in half_peaks(0.3))  # token gap
    first, second = half_peaks(0.4)
    assert 188 <= first <= 194
    assert 157 <= second <= 162


def test_rgba_stroke_and_shadow_match_hex_ass_style():
    from moviestar.ffmpeg import build_highlight_ass
    from moviestar.overlays import plan_overlays
    from tests.test_overlays import _caption_record
    record = _caption_record()
    record['style']['resolved'].update(
        color='rgba(255, 255, 255, 0.5)', stroke_color='rgba(0, 0, 0, 0.5)',
        text_shadow='3px 4px rgba(255, 0, 0, 0.5)', opacity=0.5)
    record['highlight']['color'] = 'rgba(255, 255, 0, 0.5)'
    plans = plan_overlays([record], (1080, 1920), 0, 2)['plans']
    content = build_highlight_ass(plans, (1080, 1920))
    style = next(line for line in content.splitlines() if line.startswith('Style:'))
    assert '&HBFFFFFFF' in style
    assert '&HBF000000' in style
    assert '&HBF0000FF' in style
