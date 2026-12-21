"""Opt-in revision exports exercise real x264 clips, joins and audio."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess

from click.testing import CliRunner
import pytest

from moviestar import cli as command, spatial_clip_keys, spatial_ffmpeg_health
from moviestar.spatial_clip_store import ClipStore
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


def test_revision_reuses_pixels_and_preserves_audio(timeline, browser_sessions, monkeypatch):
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
    assert export("cold")["rendered"] == 3
    assert len(encodes) == 3
    encodes.clear()
    browser_sessions.clear()
    assert export("warm") == dict(status="enabled", reason=None, reused=3, rendered=0, rendered_scene_ids=[])
    assert not encodes and not browser_sessions and checks == ["x264", "x264"]
    assert streams("cold", decode=True) == streams("warm", decode=True)

    timeline["spatial"]["scenes"]["middle"]["layout"]["children"][-1]["content"]["text"] = "Updated"
    save_spec(timeline)
    assert export("revision") == dict(status="enabled", reason=None, reused=2, rendered=1,
                                      rendered_scene_ids=["middle"])
    assert encodes == ["scene_0002.mp4"] and len(browser_sessions) == 1
    assert streams("revision", decode=True) != streams("warm", decode=True)
    monkeypatch.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
    assert export("reference")["reason"] == "disabled"
    assert len(encodes) == 4
    for decode in (True, False):
        assert streams("reference", decode=decode) == streams("revision", decode=decode)


def test_cache_is_explicit_and_dry_run_is_read_only(timeline, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("ineligible or dry export touched cache dependencies")

    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", unexpected)
    monkeypatch.setattr(ClipStore, "__init__", unexpected)
    assert export("dry", "--dry-run") == dict(status="would_enable", reason=None)
    assert export("small", "--preview", "--dry-run")["status"] == "would_bypass"
    assert "scene_cache" not in _invoke(["export", "--dry-run"])
    assert "scene_cache" not in _invoke(["watch", "--from", "0", "--to", ".4", "--dry-run"])
    monkeypatch.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
    assert export("off", "--dry-run") == dict(status="would_bypass", reason="disabled")
    assert not Path("moviestar/.cache").exists()


def test_unverified_environment_falls_back(video_project, monkeypatch):
    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda root: None)
    assert export("fallback") == dict(status="bypassed", reason="unverified_environment",
                                      reused=0, rendered=1, rendered_scene_ids=["interview"])
    assert not Path("moviestar/.cache").exists()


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
def test_non_spatial_export_explains_cache_bypass(timeline, monkeypatch, route, dry_run):
    def unexpected(*args, **kwargs):
        pytest.fail("cache bypass touched the store or fingerprinted the environment")

    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", unexpected)
    monkeypatch.setattr(ClipStore, "__init__", unexpected)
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
    if not dry_run:
        ids = ["interview", "middle", "end"] if route == "preset" else []
        expected.update(reused=0, rendered=len(ids), rendered_scene_ids=ids)
    assert data["scene_cache"] == expected
    assert FLAG in result.stderr and "spatial composition" in result.stderr
    if dry_run:
        quiet = runner.invoke(command.cli, [*args, FLAG, "--quiet"])
        assert quiet.exit_code == 0 and quiet.stderr == ""
        assert json.loads(quiet.stdout) == data
        ordinary = runner.invoke(command.cli, args)
        assert ordinary.exit_code == 0 and FLAG not in ordinary.stderr
        del data["scene_cache"]
        assert json.loads(ordinary.stdout) == data
    assert not Path("moviestar/.cache").exists()
