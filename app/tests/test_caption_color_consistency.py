"""Every caption color lane must validate and render the same supported colors."""
import json
import subprocess

import pytest
from click.testing import CliRunner
from moviestar.cli import cli
from moviestar.ffmpeg import _ass_color
from tests.test_caption_alpha import gray, invoke


@pytest.mark.parametrize('color,expected', [('navy', '&H80800000'), ('grey', '&H80808080'), ('Gold', '&H8000D7FF'),
                                           ('LightSeaGreen', '&H80AAB220')])
def test_named_colors_are_supported_in_highlight_lane(color, expected):
    assert _ass_color(color, .5) == expected


@pytest.mark.parametrize('css,path', [
    ('color: madeupcolor', 'color'),
    ('background-color: madeupcolor', 'background_color'),
    ('-moviestar-stroke: 2px madeupcolor', 'stroke_color'),
    ('-moviestar-highlight-color: madeupcolor', 'highlight_color'),
    ('text-shadow: 2px 3px madeupcolor', 'text_shadow'),
    ('text-shadow: nonsense', 'text_shadow'),
    ('color: rgb(1, 2, 3, .5)', 'color'),
    ('color: rgba(1, 2, 3)', 'color'),
])
def test_invalid_css_colors_fail_atomically_with_field_path(gray, css, path):
    invoke('overlays', 'add', '--text', 'Before', '--from', '0', '--to', '.5')
    spec = gray/'moviestar/spec.json'
    before = spec.read_bytes()
    document = gray/'bad.json'
    document.write_text(json.dumps({'overlays': [{'text':'After','from':'0','to':'.5',
        'style':{'preset':'title','css':css}}]}))
    for flags in (['--dry-run'], []):
        result = CliRunner().invoke(cli, ['overlays','set',str(document),*flags])
        assert result.exit_code == 1, result.stdout
        assert f'style.resolved.{path}' in str(json.loads(result.stdout))
        assert spec.read_bytes() == before


@pytest.mark.parametrize('field,value', [('color','madeupcolor'), ('stroke_color','#gggggg'),
    ('background_color','rgba(1, 2, 3)'), ('highlight_color','madeupcolor'), ('text_shadow','nonsense')])
def test_resolved_only_spec_import_validates_color_paths(gray, field, value):
    invoke('overlays','add','--text','Before','--from','0','--to','.5')
    spec = gray/'moviestar/spec.json'
    before = spec.read_bytes()
    document = json.loads(before)
    document['overlays'][0]['style'] = {'resolved': {'font_size':32,'color':'white',field:value}}
    path = gray/'spec.json'; path.write_text(json.dumps(document))
    for flags in (['--dry-run'], []):
        result = CliRunner().invoke(cli, ['spec','--edit',str(path),*flags])
        assert result.exit_code == 1, result.stdout
        assert f'overlays[0].style.resolved.{field}' in str(json.loads(result.stdout))
        assert spec.read_bytes() == before


@pytest.mark.parametrize('composition', [False, True])
@pytest.mark.parametrize('highlight', [False, True])
@pytest.mark.parametrize('command', ['screenshot', 'watch', 'preview', 'export'])
def test_all_color_fields_round_trip_and_render_equivalently(gray, composition, highlight, command):
    if composition:
        invoke('scenes','set','--canvas','320x240','--scene','intro=single',
               '--slot','intro:main=src_0','--from','0','--to','.5')
    rgba = ['rgba(255, 255, 255, 0.5019607843137255)', 'rgba(255, 0, 0, 0.5019607843137255)',
            'rgba(0, 255, 0, 0.5019607843137255)', 'rgba(0, 0, 255, 0.5019607843137255)']
    hexa = ['#ffffff80','#ff000080','#00ff0080','#0000ff80']
    frames=[]
    for i, colors in enumerate((rgba, hexa)):
        css=f'font-size: 40px; color: {colors[0]}; -moviestar-stroke: 2px {colors[1]}; text-shadow: 4px 4px {colors[2]}; opacity: 0.5'
        if not highlight: css += f'; background-color: {colors[3]}; padding: 4px'
        record={'text':'Hello','kind':'caption','from':'0','to':'.5','position':{'x':.5,'y':.5},
                'style':{'preset':'caption-default','css':css}}
        if highlight:
            record.update(highlight={'mode':'spoken-word','color':('Navy' if i==0 else '#000080')},tokens=[{'text':'Hello','from':'0','to':'.5'}])
        document=gray/'colors.json';document.write_text(json.dumps({'overlays':[record]}))
        before=(gray/'moviestar/spec.json').read_bytes() if (gray/'moviestar/spec.json').exists() else None
        dry=invoke('overlays','set',str(document),'--dry-run')
        assert ((gray/'moviestar/spec.json').read_bytes() if (gray/'moviestar/spec.json').exists() else None)==before
        invoke('overlays','set',str(document))
        saved=json.loads((gray/'moviestar/spec.json').read_text())
        assert dry['overlays'][0]['style']==saved['overlays'][0]['style']
        invoke('overlays','dump','--out',str(gray/'dump.json'))
        assert json.loads((gray/'dump.json').read_text())['overlays'][0]['style']==saved['overlays'][0]['style']
        output=gray/f'output-{i}.{ "png" if command=="screenshot" else "mp4"}'
        args=['screenshot','--at','.25'] if command=='screenshot' else ['watch','--from','0','--to','.5','--precise'] if command=='watch' else ['export',*(['--preview'] if command=='preview' else [])]
        snapshot=(gray/'moviestar/spec.json').read_bytes()
        invoke(*args,'--out',str(output))
        assert (gray/'moviestar/spec.json').read_bytes()==snapshot
        frames.append(subprocess.check_output(['ffmpeg','-v','error',*([] if command=='screenshot' else ['-ss','0.25']),'-i',str(output),'-frames:v','1','-pix_fmt','rgb24','-f','rawvideo','-']))
    assert frames[0]==frames[1], 'Equivalent RGBA/hex colors changed decoded output'
    if command == 'watch' and not composition:
        # Flat watch is source-clock analysis, deliberately not an edited render.
        assert max(frames[0])-min(frames[0]) <= 2
    else:
        assert max(frames[0])-min(frames[0])>10, 'Control must actually render visible caption/effects'
