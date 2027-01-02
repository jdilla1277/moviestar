"""End-to-end preset reuse through the ordinary CLI and real FFmpeg."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess

from click.testing import CliRunner
import pytest

from moviestar import cli as command
from moviestar.spec import save_spec
from tests.test_spatial_render import project
from tests.test_spatial_video import video_project, _invoke, _rms

FLAG = "--experimental-scene-cache"


@pytest.fixture
def preset(video_project):
    spec, _ = video_project
    spec.pop("spatial")
    scene = spec["composition"][0]
    scene["layout"] = dict(preset="two-up", orientation="horizontal")
    scene["slots"] = [dict(scene["slots"][0], slot=slot) for slot in ("left", "right")]
    for name in ("middle", "end"):
        spec["composition"].append(dict(deepcopy(scene), id=name, name=name))
    spec["overlays"] = [dict(id="label", track="captions", kind="manual",
        text="First", position=dict(preset="center"), style=dict(preset="plain"),
        timing={"space": "result", "from": "0:00:00.400", "to": "0:00:00.800"})]
    save_spec(spec)
    return spec


def export(name, *extra):
    return _invoke(["export", "--quiet", "--video-encoder", "x264",
                    "--out", name + ".mp4", *extra])


def test_opt_in_only(preset):
    ordinary = export("normal", "--dry-run")
    assert "scene_cache" not in ordinary
    assert export("normal", "--dry-run", "--no-scene-cache") == ordinary
    planned = export("test", FLAG, "--dry-run")
    assert planned["scene_cache"]["status"] == "would_enable"
    cmd = planned["ffmpeg_command"]
    assert cmd[cmd.index("-c:v") + 1] == "copy"
    for row in planned["scene_render_commands"]:
        clip = row["command"]
        assert clip[clip.index("-frames:v") + 1] == "4"
    assert not Path("moviestar/.cache").exists()


def test_preset_revision(preset):
    assert export("cold", FLAG)["scene_cache"]["rendered"] == 3
    assert export("warm", FLAG)["scene_cache"]["reused"] == 3
    preset["overlays"][0]["text"] = "After"
    save_spec(preset)
    result = export("edit", FLAG)
    assert result["scene_cache"] == dict(status="enabled", reason=None, reused=2, rendered=1,
                                         rendered_scene_ids=["middle"])
    assert Path("cold.mp4").read_bytes() != Path("edit.mp4").read_bytes()
    _invoke(["clean", "--scene-cache", "--force"])
    assert export("clean", FLAG)["scene_cache"]["rendered"] == 3
    assert Path("edit.mp4").read_bytes() == Path("clean.mp4").read_bytes()
    assert _rms("edit.mp4") > .01
    probe = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v",
        "-show_entries", "packet=pts_time", "-of", "json", "edit.mp4"])
    assert [float(p["pts_time"]) for p in json.loads(probe)["packets"]] == pytest.approx(
        [i / 10 for i in range(12)])


def test_picture_in_picture_title_spans_two_clips(preset):
    for scene in preset["composition"]:
        scene["layout"] = {
            "preset": "picture-in-picture", "orientation": "horizontal",
            "geometry": {"inset": {
                "anchor": "bottom-left", "size": 0.46,
                "shape": {"kind": "rounded", "radius": 0.065,
                          "border": {"width": 2, "color": "white"}},
            }},
        }
        for slot, name in zip(scene["slots"], ("main", "inset")):
            slot["slot"] = name
            # Mask and source streams run at different rates. Keep the
            # trailing mask frame out of the next scene.
            slot["source_to"] = "0:00:00.300"
    title = preset["overlays"][0]
    title["timing"]["from"] = "0:00:00.200"
    title["timing"]["to"] = "0:00:00.500"
    save_spec(preset)
    export("before", FLAG)
    title["text"] = "New"
    save_spec(preset)
    result = export("after", FLAG)
    assert result["scene_cache"]["rendered_scene_ids"] == ["interview", "middle"]
    assert result["scene_cache"]["reused"] == 1


@pytest.mark.parametrize("option", ["--preview", "--review", "--fast", "off-grid", "disabled"])
def test_bypasses_keep_original_plan(preset, monkeypatch, option):
    args = ["--dry-run"]
    if option == "off-grid":
        for slot in preset["composition"][0]["slots"]:
            slot["source_to"] = "0:00:00.450"
        save_spec(preset)
    elif option == "disabled":
        monkeypatch.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
    else:
        args.append(option)
    ordinary = export("normal", *args)
    requested = export("normal", FLAG, *args)
    assert requested.pop("scene_cache")["status"] == "would_bypass"
    assert ordinary == requested


def test_no_fingerprint_keeps_regular_encoder(preset, monkeypatch):
    from moviestar import spatial_clip_keys

    monkeypatch.setattr(spatial_clip_keys, "renderer_fingerprint", lambda *a, **k: None)
    result = export("normal", FLAG)
    assert result["scene_cache"]["reason"] == "unverified_environment"
    cmd = result["ffmpeg_command"]
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert not Path("moviestar/.cache").exists()


def test_mid_export_change_preserves_previous_movie(preset, monkeypatch):
    from moviestar.spatial_clip_store import ClipStore

    export("saved", FLAG)
    previous = Path("saved.mp4").read_bytes()
    source = Path(preset["sources"][0]["path"])
    stage = ClipStore.stage

    def change(self, clip):
        hit = stage(self, clip)
        source.touch()
        return hit

    monkeypatch.setattr(ClipStore, "stage", change)
    result = CliRunner().invoke(command.cli, ["export", FLAG, "--out", "saved.mp4"])
    assert result.exit_code == 1 and "changed" in json.loads(result.stdout)["error"]
    assert Path("saved.mp4").read_bytes() == previous


def test_source_replaced_in_place_invalidates_video(preset):
    export("original", FLAG)
    source = Path(preset["sources"][0]["path"])
    replacement = source.with_name("replacement.mkv")
    subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(source), "-vf", "negate",
        "-c:v", "ffv1", "-c:a", "copy", str(replacement),
    ], check=True)
    replacement.replace(source)
    assert export("replaced", FLAG)["scene_cache"]["rendered"] == 3
    assert Path("original.mp4").read_bytes() != Path("replaced.mp4").read_bytes()


def test_uncached_worker_keeps_regular_preset_route(preset):
    result = CliRunner().invoke(command.cli, ["export", "--dry-run", "--out", "worker.mp4"],
                                standalone_mode=False)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert "scene_cache" not in data
    cmd = data["ffmpeg_command"]
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
