"""Runner evidence contracts; no media or browser processes are launched."""

import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


RUNNER = Path(__file__).resolve().parents[2] / 'experiments/animation_joins/qualify.py'


@pytest.fixture
def runner(tmp_path, monkeypatch):
    pytest.importorskip('av')
    pytest.importorskip('numpy')
    spec = importlib.util.spec_from_file_location('animation_join_qualification', RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    repo = tmp_path / 'repo'
    source = repo / 'experiments/animation_joins/qualify.py'
    source.parent.mkdir(parents=True)
    source.write_bytes(RUNNER.read_bytes())
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    subprocess.run(['git', 'add', '.'], cwd=repo, check=True)
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture'],
                   cwd=repo, check=True)
    monkeypatch.setattr(module, '__file__', str(source))
    monkeypatch.chdir(repo)
    return module, repo


@pytest.mark.parametrize('stdout,stderr', [(b'partial output\x00', b'partial error'), (None, None)])
def test_timeout_retains_command_and_partial_streams(runner, tmp_path, monkeypatch, stdout, stderr):
    module, repo = runner
    out = tmp_path / 'evidence'
    qualification = module.Qualification(out)
    args = ['fake-export', '--out', 'movie.mp4']
    timeout = subprocess.TimeoutExpired(args, 180, output=stdout, stderr=stderr)

    def run(*actual_args, **kwargs):
        # The launch itself must already be recorded, even if it never returns.
        command = json.loads((out / 'commands.json').read_text())[0]
        assert command['argv'] == args
        assert command['cwd'] == str(repo)
        assert command['outcome'] == 'running'
        raise timeout

    monkeypatch.setattr(module.subprocess, 'run', run)
    with pytest.raises(subprocess.TimeoutExpired) as error:
        qualification.run(args, cwd=repo)
    assert error.value is timeout
    assert (out / '0000.stdout').read_bytes() == (stdout or b'')
    assert (out / '0000.stderr').read_bytes() == (stderr or b'')
    command = json.loads((out / 'commands.json').read_text())[0]
    assert command['outcome'] == 'timeout'
    assert command['timeout_s'] == 180
    assert command['returncode'] is None


@pytest.mark.parametrize('change', ['staged', 'unstaged', 'untracked'])
def test_dirty_source_is_rejected_before_creating_evidence(runner, tmp_path, change):
    module, repo = runner
    source = repo / 'experiments/animation_joins/qualify.py'
    if change == 'untracked':
        (repo / 'new_source.py').write_text('VALUE = 1\n')
    else:
        source.write_text(source.read_text() + '\n# changed source\n')
        if change == 'staged':
            subprocess.run(['git', 'add', str(source)], cwd=repo, check=True)
    out = tmp_path / 'evidence'
    with pytest.raises(RuntimeError, match='clean source tree'):
        module.Qualification(out)
    assert not out.exists()


def test_clean_source_record_uses_runner_repository_from_other_cwd(runner, tmp_path, monkeypatch):
    module, repo = runner
    expected = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
    monkeypatch.chdir(tmp_path)
    qualification = module.Qualification(tmp_path / 'evidence')
    assert qualification.report['candidate_sha'] == expected
    assert qualification.report['dirty_diff'] == ''
    assert (qualification.out / 'runner.py').read_bytes() == Path(module.__file__).read_bytes()


@pytest.mark.parametrize('returncode', [0, 7])
def test_completed_command_retains_output_and_exit_status(runner, tmp_path, monkeypatch, returncode):
    module, repo = runner
    qualification = module.Qualification(tmp_path / 'evidence')
    result = subprocess.CompletedProcess(['fake-command'], returncode, b'output\x00', b'error')
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: result)
    if returncode:
        with pytest.raises(AssertionError):
            qualification.run(['fake-command'], binary=True)
    else:
        assert qualification.run(['fake-command'], binary=True) == b'output\x00'
    out = qualification.out
    assert (out / '0000.stdout').read_bytes() == b'output\x00'
    assert (out / '0000.stderr').read_bytes() == b'error'
    command = json.loads((out / 'commands.json').read_text())[0]
    assert command['outcome'] == 'exited'
    assert command['returncode'] == returncode
