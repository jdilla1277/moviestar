"""Matched diagnostics use one canvas/fixture and retain raw failed clocks."""
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


@pytest.fixture
def comparison():
    path=Path(__file__).parents[2]/'experiments/live_browser_preview/compare_visual.py'
    spec=importlib.util.spec_from_file_location('visual_comparison',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('canvas',['360x640','1080x1920'])
def test_setup_and_trial_use_the_same_selected_canvas_and_immutable_fixture(comparison,tmp_path,monkeypatch,canvas):
    producer=tmp_path/'producer';producer.mkdir()
    (producer/'edit_benchmark.py').write_text('''
from pathlib import Path
import json

def prepare_generated(root,canvas):
    root.mkdir();(root/'media.mp4').write_bytes(b'unchanged fixture bytes')
    (root/'canvas.json').write_text(json.dumps(canvas))

def run_case(folder,depth,chrome,canvas):
    folder.mkdir();prepare_generated(folder/'project',canvas)
    assert json.loads((folder/'project/canvas.json').read_text())==list(canvas)
    (folder/'result.json').write_text(json.dumps({'canvas':canvas,'depth':depth,'chrome':chrome}))
    return 0
''')
    package=producer/'moviestar';package.mkdir();(package/'__init__.py').write_text('')
    (package/'spatial_layout.py').write_text("def _chrome_path():return 'test-chrome'\n")
    monkeypatch.setattr(comparison,'HERE',producer)
    fixture=tmp_path/'fixture';folder=tmp_path/'trial'
    subprocess.run(comparison.fixture_command(fixture,canvas),check=True,capture_output=True,text=True,timeout=10)
    before=(fixture/'media.mp4').read_bytes()
    subprocess.run(comparison.trial_command(fixture,folder,canvas),check=True,capture_output=True,text=True,timeout=10)
    result=json.loads((folder/'result.json').read_text())
    assert result=={'canvas':list(map(int,canvas.split('x'))),'depth':0,'chrome':'test-chrome'}
    assert (folder/'project/media.mp4').read_bytes()==before==(fixture/'media.mp4').read_bytes()


def test_trial_summary_retains_first_frame_phase_outlier_and_program_drift(comparison):
    report={'label':'edited','audio_display_phases_ms':[140.8228821614357,9.355833333311239,-23.944215494814216],
        'program_drift_ms':-148.26684570312491,'clock_diagnostics':{'picture_steps':[{'delta_ms':-131.467}]},
        'metrics':{'stalls':0,'error':None,'video_quality':[{'dropped_frames':0}]}}
    summary=comparison.playback_summary(report)
    assert summary['audio_display_phases_ms']==report['audio_display_phases_ms']
    assert summary['program_drift_ms']==report['program_drift_ms']
    assert summary['clock_diagnostics']==report['clock_diagnostics']
    assert summary['quality']==report['metrics']['video_quality']
