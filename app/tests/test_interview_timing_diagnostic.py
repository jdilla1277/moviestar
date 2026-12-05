"""Diagnostic instrumentation must retain both first outcomes, never accept a retry."""
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sys

import pytest


@pytest.fixture
def diagnostic():
    path=Path(__file__).parents[2]/'experiments/live_browser_preview/interview_timing_diagnostic.py'
    spec=importlib.util.spec_from_file_location('interview_timing_diagnostic',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('control,trace',[(7,0),(0,9),(7,9),(0,0)])
def test_control_failure_cannot_be_overwritten_by_trace_success(tmp_path,diagnostic,control,trace):
    child=tmp_path/'driver.py'
    child.write_text('''import json,os,sys
from pathlib import Path
flag=os.environ['MOVIESTAR_BROWSER_PRIORITY_TRACE']
out=Path(sys.argv[sys.argv.index('--out')+1]);out.mkdir()
media=out/'history-50/project/media';media.mkdir(parents=True)
for name in ('alice','bob','casey'):
    (media/(name+'.mp4')).write_bytes(('fixture-'+name).encode())
(out/'first-result.json').write_text(json.dumps({'flag':flag,'argv':sys.argv[1:]}))
print('original outcome '+flag)
raise SystemExit(CONTROL if flag=='0' else TRACE)
'''.replace('CONTROL',str(control)).replace('TRACE)',str(trace)+')'))
    out=tmp_path/'pair'
    result=diagnostic.run_pair(out,driver=[sys.executable,str(child)])
    assert [r['exit_code']for r in result['trials']]==[control,trace]
    assert result['exit_code']==int(control!=0 or trace!=0)
    expected={name+'.mp4':sha256(('fixture-'+name).encode()).hexdigest()
              for name in ('alice','bob','casey')}
    assert result['generated_media_identical'] is True
    assert all(r['media_sha256']==expected for r in result['trials'])
    assert json.loads((out/'comparison.json').read_text())==result
    for label,flag in [('control-trace-off','0'),('diagnostic-trace-on','1')]:
        record=json.loads((out/label/'first-result.json').read_text())
        assert record['flag']==flag
        assert '--capture-pcm' in record['argv']
        assert record['argv'][record['argv'].index('--history')+1]=='50'
        assert record['argv'][record['argv'].index('--scene')+1]=='all'
        assert (out/(label+'.log')).read_text()=='original outcome '+flag+'\n'


def test_existing_evidence_is_never_reused_or_overwritten(tmp_path,diagnostic):
    out=tmp_path/'existing';out.mkdir();marker=out/'first.json';marker.write_text('first failure')
    with pytest.raises(FileExistsError):
        diagnostic.run_pair(out,driver=[sys.executable,'must-not-run.py'])
    assert marker.read_text()=='first failure'
    assert sorted(p.name for p in out.iterdir())==['first.json']


def test_spawn_failures_are_retained_for_both_fixed_trials(tmp_path,diagnostic):
    out=tmp_path/'pair'
    result=diagnostic.run_pair(out,driver=[str(tmp_path/'missing-executable')])
    assert result['exit_code']==1
    assert len(result['trials'])==2
    assert all(r['exit_code'] is None and 'error' in r for r in result['trials'])
    assert json.loads((out/'comparison.json').read_text())==result


@pytest.mark.parametrize('problem',['missing','changed'])
def test_successful_trials_require_complete_identical_fixture_media(tmp_path,diagnostic,problem):
    child=tmp_path/'driver.py'
    child.write_text("""import os,sys
from pathlib import Path
out=Path(sys.argv[sys.argv.index('--out')+1])
media=out/'history-50/project/media';media.mkdir(parents=True)
for name in ('alice','bob','casey'):
    if PROBLEM=='missing' and name=='casey':continue
    data=name+ (os.environ['MOVIESTAR_BROWSER_PRIORITY_TRACE'] if PROBLEM=='changed' and name=='casey' else '')
    (media/(name+'.mp4')).write_bytes(data.encode())
""".replace('PROBLEM',repr(problem)))
    result=diagnostic.run_pair(tmp_path/'pair',driver=[sys.executable,str(child)])
    assert [r['exit_code']for r in result['trials']]==[0,0]
    assert result['generated_media_identical'] is False
    assert result['exit_code']==1
