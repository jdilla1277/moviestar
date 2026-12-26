"""Local revision exports exercise real x264 clips, joins and audio."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess

import click
from click.testing import CliRunner
import pytest

from moviestar import cli as command, spatial_clip_keys, spatial_ffmpeg_health
from moviestar.spatial_clip_store import ClipStore
from moviestar.spatial_export_cache import ExportCache, plan_cache
from moviestar.spec import save_spec
from tests.test_spatial_render import project
from tests.test_spatial_video import _invoke, browser_sessions, video_project


FLAG = "--experimental-scene-cache"


@pytest.fixture
def timeline(video_project, tmp_path):
    spec, _ = video_project
    for name in ("middle", "end"):
        spec["composition"].append(dict(deepcopy(spec["composition"][0]), id=name, name=name))
        scenes = spec["spatial"]["scenes"]
        scenes[name] = deepcopy(scenes["interview"])
    save_spec(spec, cwd=tmp_path)
    return spec


def export(name, *args):
    return _invoke(["export", FLAG, "--quiet", "--video-encoder", "x264",
                    "--out", name + ".mp4", *args])["scene_cache"]


def streams(name, *, decode):
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-xerror", "-i", name + ".mp4", "-map", "0:v", "-map", "0:a",
        *([] if decode else ["-c", "copy"]), "-f", "framehash", "-",
    ])


@pytest.mark.parametrize("extra", [[], [FLAG]])
def test_revision_reuses_pixels_and_preserves_audio(timeline, browser_sessions, monkeypatch, extra):
    def render_export(name):
        return _invoke(["export", "--quiet", "--out", name + ".mp4", *extra])["scene_cache"]

    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: "consistent")
    encodes, checks = [], []
    render = command.render_layout_video
    check = spatial_ffmpeg_health.check_spatial_encoding

    def count(*args, **kwargs):
        encodes.append(Path(args[1]).name)
        return render(*args, **kwargs)

    def probe(encoder):
        checks.append(encoder)
        return check(encoder)

    monkeypatch.setattr(command, "render_layout_video", count)
    monkeypatch.setattr(spatial_ffmpeg_health, "check_spatial_encoding", probe)
    assert render_export("cold")["rendered"] == 3
    assert len(encodes) == 3
    encodes.clear()
    browser_sessions.clear()
    probes = []
    with monkeypatch.context() as patch:
        def fingerprint(root):
            probes.append(root)
            return "consistent" if len(probes) == 1 else None

        patch.setattr(spatial_clip_keys, "renderer_fingerprint", fingerprint)
        assert render_export("warm") == dict(status="enabled", reason=None, reused=3, rendered=0, rendered_scene_ids=[])
        assert len(probes) == 1
    assert not encodes and not browser_sessions and checks == ["x264", "x264"]
    assert streams("cold", decode=True) == streams("warm", decode=True)

    timeline["spatial"]["scenes"]["middle"]["layout"]["children"][-1]["content"]["text"] = "Updated"
    save_spec(timeline)
    assert render_export("revision") == dict(status="enabled", reason=None, reused=2, rendered=1,
                                             rendered_scene_ids=["middle"])
    assert encodes == ["scene_0002.mp4"] and len(browser_sessions) == 1
    assert streams("revision", decode=True) != streams("warm", decode=True)
    monkeypatch.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
    assert render_export("reference")["reason"] == "disabled"
    assert len(encodes) == 4
    for decode in (True, False):
        assert streams("reference", decode=decode) == streams("revision", decode=decode)


def test_cache_defaults_and_read_only_dry_run(timeline, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("ineligible or dry export touched cache dependencies")

    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", unexpected)
    monkeypatch.setattr(ClipStore, "__init__", unexpected)
    assert export("dry", "--dry-run") == dict(status="would_enable", reason=None)
    assert export("small", "--preview", "--dry-run")["status"] == "would_bypass"
    assert _invoke(["export", "--dry-run"])["scene_cache"] == dict(status="would_enable", reason=None)
    for option in ("--preview", "--review", "--no-scene-cache"):
        assert "scene_cache" not in _invoke(["export", option, "--dry-run"])
    assert "scene_cache" not in _invoke(["watch", "--from", "0", "--to", ".4", "--dry-run"])
    monkeypatch.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
    assert export("off", "--dry-run") == dict(status="would_bypass", reason="disabled")
    assert not Path("moviestar/.cache").exists()


@pytest.mark.parametrize("embedded", [True, False])
def test_worker_and_explicit_opt_out_skip_even_a_warm_cache(video_project, monkeypatch, embedded):
    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: "consistent")
    assert export("seed")["rendered"] == 1

    def unexpected(*args, **kwargs):
        pytest.fail("uncached export touched cache dependencies")

    with monkeypatch.context() as patch:
        patch.setattr(spatial_clip_keys, "renderer_fingerprint", unexpected)
        patch.setattr(ClipStore, "__init__", unexpected)
        args = ["export", "--quiet", "--out", "independent.mp4", "--video-encoder", "x264"]
        if not embedded:
            args.append("--no-scene-cache")
        result = CliRunner().invoke(command.cli, args, standalone_mode=not embedded)
        assert result.exit_code == 0, result.output
        assert "scene_cache" not in json.loads(result.stdout)
    assert streams("seed", decode=True) == streams("independent", decode=True)
    assert _invoke(["export", "--out", "automatic.mp4"])["scene_cache"]["reused"] == 1


def test_auto_hardware_fallback_is_quiet_and_explained(video_project, monkeypatch):
    monkeypatch.setattr(command, "resolve_video_encoder", lambda *a, **kw: "videotoolbox")
    result = CliRunner().invoke(command.cli, ["export", "--dry-run"], env={"MOVIESTAR_QUIET": None})
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["scene_cache"] == dict(status="would_bypass", reason="unsupported_encoder")
    assert FLAG not in result.stderr


def test_unverified_environment_falls_back(video_project, monkeypatch):
    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: None)
    result = CliRunner().invoke(command.cli, ["export", FLAG, "--video-encoder", "x264",
                                              "--out", "fallback.mp4"], env={"MOVIESTAR_QUIET": None})
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["scene_cache"] == dict(
        status="bypassed", reason="unverified_environment", reused=0, rendered=1,
        rendered_scene_ids=["interview"])
    assert FLAG in result.stderr and "verify" in result.stderr
    assert not Path("moviestar/.cache").exists()


def test_mixed_export_rechecks_renderer_before_publishing(tmp_path, monkeypatch):
    store = ClipStore(tmp_path)
    cache = ExportCache(store, spatial_clip_keys.ExportInputs(environment="before"),
                        [object(), object()], ["first", "second"], misses=[1])
    monkeypatch.setattr(store, "publish", lambda clip: pytest.fail("published unverified clip"))
    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: None)
    report = cache.finish()
    assert report["reused"] == report["rendered"] == 1
    assert report["write_skipped_reason"] == "unverified_environment"
    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: "after")
    with pytest.raises(ValueError, match="changed"):
        cache.finish()


@pytest.mark.parametrize("dry_run", [True, False])
def test_preset_only_render_plan_uses_active_scenes(tmp_path, dry_run):
    artifacts = dict(render_plans=[{"scene": {}}, {"scene": {"id": "title"}}],
                     video_encoder="x264", stream_copy_scenes=False)
    cache, receipt = plan_cache(artifacts, project_root=tmp_path, timeline=None, from_s=0,
                                to_s=None, preview=False, review=False, render_size=None,
                                needs_finish=False, dry_run=dry_run)
    assert cache is None and receipt["reason"] == "non_spatial_composition"
    if not dry_run:
        assert receipt["rendered"] == 2 and receipt["rendered_scene_ids"] == ["title"]


@pytest.mark.parametrize("preset,window,reason", [
    (True, {}, "non_spatial_composition"),
    (False, {"from_s": .1}, "unsupported_mode"),
    (False, {"to_s": .3}, "unsupported_mode"),
])
def test_automatic_requires_full_spatial_plan(video_project, capsys, preset, window, reason):
    from moviestar.spatial_video import spatial_video_command

    spec, project = video_project
    if preset:
        spec["spatial"]["scenes"].clear()
    for requested in (None, True):
        with click.Context(command.cli, info_name="export"):
            spatial_video_command(project=project, spec=spec, command="export", output="test.mp4",
                                  local_cache_requested=requested, dry_run=True, **window)
        output = capsys.readouterr()
        result = json.loads(output.out)
        assert bool(result["spatial_render_plan"]) != preset
        if requested:
            assert result["scene_cache"] == dict(status="would_bypass", reason=reason)
            assert FLAG in output.err
        else:
            assert "scene_cache" not in result and FLAG not in output.err


@pytest.mark.parametrize("encoder,options,reason", [
    ("x264", ["--preview"], "unsupported_mode"),
    ("videotoolbox", [], "unsupported_encoder"),
])
def test_spatial_bypass_warns_unless_quiet(video_project, monkeypatch, encoder, options, reason):
    monkeypatch.setattr(command, "resolve_video_encoder", lambda requested, **kwargs: encoder)
    runner = CliRunner()
    args = ["export", FLAG, "--dry-run", "--video-encoder", "auto", *options]
    for extra, quiet in [([], None), (["--quiet"], None), ([], "1")]:
        result = runner.invoke(command.cli, [*args, *extra], env={"MOVIESTAR_QUIET": quiet})
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["scene_cache"]["reason"] == reason
        assert (FLAG in result.stderr) == (not extra and not quiet)


def test_failed_cache_publication_warns_once_and_keeps_movie(video_project, monkeypatch):
    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: "consistent")
    monkeypatch.setattr(ClipStore, "publish", lambda self, clip: False)
    result = CliRunner().invoke(command.cli, ["export", FLAG, "--video-encoder", "x264",
                                              "--out", "finished.mp4"], env={"MOVIESTAR_QUIET": None})
    assert result.exit_code == 0 and Path("finished.mp4").is_file(), result.output
    assert json.loads(result.stdout)["scene_cache"]["reason"] == "store_unavailable"
    assert result.stderr.count(FLAG) == 1


@pytest.mark.parametrize("retarget", [False, True])
def test_changed_input_during_warm_export_preserves_final(video_project, monkeypatch, retarget):
    logo = Path("logo.png")
    if retarget:
        logo.rename("old.png")
        logo.symlink_to("old.png")
        Path("other.png").write_bytes(logo.read_bytes())
    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: "consistent")
    export("previous")
    old = Path("previous.mp4").read_bytes()
    stage = ClipStore.stage

    def change(self, clip):
        assert stage(self, clip)
        if retarget:
            logo.unlink()
            logo.symlink_to("other.png")
        else:
            logo.touch()
        return True

    monkeypatch.setattr(ClipStore, "stage", change)
    result = CliRunner().invoke(command.cli, ["export", FLAG, "--out", "previous.mp4", "--video-encoder", "x264"])
    assert result.exit_code == 1 and "changed" in json.loads(result.stdout)["error"]
    hint = json.loads(result.stdout)["hint"]
    assert "Retry" in hint and "media" in hint and "doctor" not in hint
    assert Path("previous.mp4").read_bytes() == old


def test_gain_edit_refreshes_audio_without_repainting(video_project, browser_sessions, monkeypatch):
    from tests.test_spatial_video import _rms

    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: "consistent")
    export("original")
    browser_sessions.clear()
    _invoke(["audio", "source", "--gain-db", "-12"])
    assert export("quieter")["reused"] == 1
    assert not browser_sessions
    assert _rms("quieter.mp4") == pytest.approx(_rms("original.mp4") * 10 ** (-12 / 20), rel=.06)


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("route", ["preset", "source", "implicit_source"])
@pytest.mark.parametrize("disabled", [False, True])
def test_non_spatial_export_explains_cache_bypass(timeline, monkeypatch, route, dry_run, disabled):
    def unexpected(*args, **kwargs):
        pytest.fail("cache bypass touched the store or fingerprinted the environment")

    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", unexpected)
    monkeypatch.setattr(ClipStore, "__init__", unexpected)
    if disabled:
        monkeypatch.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
    args = ["export", "--video-encoder", "x264", "--out", "test.mp4"]
    if route == "source":
        args.extend(["--source", "camera"])
    else:
        timeline.pop("spatial")
        if route == "implicit_source":
            timeline.pop("composition")
        save_spec(timeline)
    if dry_run:
        args.append("--dry-run")
    runner = CliRunner()
    result = runner.invoke(command.cli, [*args, FLAG], env={"MOVIESTAR_QUIET": None})
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    if route == "preset":
        assert data["mode"] == "scene_composition"
    assert Path("test.mp4").exists() == (not dry_run)
    expected = dict(status="would_bypass" if dry_run else "bypassed",
                    reason="non_spatial_composition" if route == "preset" else "source_export")
    if disabled:
        expected["reason"] = "disabled"
    if not dry_run:
        ids = ["interview", "middle", "end"] if route == "preset" else []
        expected.update(reused=0, rendered=len(ids), rendered_scene_ids=ids)
    assert data["scene_cache"] == expected
    assert FLAG in result.stderr
    if disabled:
        assert "disabled" in result.stderr and "spatial composition" not in result.stderr
    else:
        assert "spatial composition" in result.stderr
    if dry_run:
        quiet = runner.invoke(command.cli, [*args, FLAG, "--quiet"])
        assert quiet.exit_code == 0 and quiet.stderr == ""
        assert json.loads(quiet.stdout) == data
        ordinary = runner.invoke(command.cli, args)
        assert ordinary.exit_code == 0 and FLAG not in ordinary.stderr
        del data["scene_cache"]
        assert json.loads(ordinary.stdout) == data
    assert not Path("moviestar/.cache").exists()
