"""End-to-end preset reuse through the ordinary CLI and real FFmpeg."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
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


def test_default_reuse_and_explicit_opt_out(preset):
    ordinary = export("normal", "--dry-run", "--no-scene-cache")
    assert "scene_cache" not in ordinary
    assert ordinary["ffmpeg_command"][ordinary["ffmpeg_command"].index("-c:v") + 1] == "libx264"
    planned = export("test", "--dry-run")
    assert planned == export("test", FLAG, "--dry-run")
    assert planned["scene_cache"]["status"] == "would_enable"
    cmd = planned["ffmpeg_command"]
    assert cmd[cmd.index("-c:v") + 1] == "copy"
    for row in planned["scene_render_commands"]:
        clip = row["command"]
        assert clip[clip.index("-frames:v") + 1] == "4"
    assert not Path("moviestar/.cache").exists()


def test_preset_revision(preset):
    assert export("cold")["scene_cache"]["rendered"] == 3
    assert export("warm")["scene_cache"]["reused"] == 3
    preset["overlays"][0]["text"] = "After"
    save_spec(preset)
    result = export("edit")
    assert result["scene_cache"] == dict(status="enabled", reason=None, reused=2, rendered=1,
                                         rendered_scene_ids=["middle"])
    assert Path("cold.mp4").read_bytes() != Path("edit.mp4").read_bytes()
    _invoke(["clean", "--scene-cache", "--force"])
    assert export("clean", FLAG)["scene_cache"]["rendered"] == 3
    assert Path("edit.mp4").read_bytes() == Path("clean.mp4").read_bytes()
    assert _rms("edit.mp4") > .01
    probe = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v",
        "-show_entries", "packet=pts_time,dts_time", "-of", "json", "edit.mp4"])
    packets = json.loads(probe)["packets"]
    assert sorted(float(p["pts_time"]) for p in packets) == pytest.approx(
        [i / 10 for i in range(12)])
    assert [float(p["dts_time"]) for p in packets] == pytest.approx(
        [(i - 2) / 10 for i in range(12)])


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
    export("before")
    title["text"] = "New"
    save_spec(preset)
    result = export("after")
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
    ordinary = export("normal", "--no-scene-cache", *args)
    automatic = export("normal", *args)
    requested = export("normal", FLAG, *args)
    reason = {"off-grid": "unsupported_plan", "disabled": "disabled"}.get(option, "unsupported_mode")
    assert requested.pop("scene_cache") == {"status": "would_bypass", "reason": reason}
    if option in {"off-grid", "disabled"}:
        assert automatic.pop("scene_cache") == {"status": "would_bypass", "reason": reason}
    assert ordinary == requested == automatic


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
    hint = json.loads(result.stdout)["hint"]
    assert "Retry" in hint and "media" in hint and "doctor" not in hint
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


@pytest.mark.parametrize("rate,shortest", [
    ("30", 1), ("30000/1001", 2), ("24000/1001", 3), ("30000/1001", 4),
    ("60000/1001", 3), ("30", 3),
])
def test_preset_join_decode_and_presentation_clocks(preset, video_project, rate, shortest):
    from fractions import Fraction
    import av
    from moviestar.project import save_project
    from moviestar.timecodes import format_timecode

    fps = float(Fraction(rate))
    meta = video_project[1]
    source = Path("motion.mp4").resolve()
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate={rate}",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-t", "2", "-c:v", "libx264", "-c:a", "aac", str(source),
    ], check=True)
    meta["sources"][0].update(path=str(source), fps=fps, audio_codec="aac")
    save_project(meta)
    preset["sources"][0]["path"] = str(source)
    preset["overlays"] = []
    lengths = (13, shortest, 19)
    for scene, length in zip(preset["composition"], lengths):
        for slot in scene["slots"]:
            slot["source_to"] = format_timecode(length / fps, precision=12)["text"]
    save_spec(preset)
    planned = export("joined", FLAG, "--dry-run")
    assert planned["scene_cache"]["status"] == "would_enable"
    for row in planned["scene_render_commands"]:
        cmd = row["command"]
        assert cmd[cmd.index("-bf") + 1] == ("3" if shortest >= 3 else "0")
    assert export("joined", FLAG)["scene_cache"]["rendered"] == 3
    assert export("again", FLAG)["scene_cache"]["reused"] == 3
    assert Path("joined.mp4").read_bytes() == Path("again.mp4").read_bytes()
    with av.open("joined.mp4") as media:
        stream = media.streams.video[0]
        tick = float(stream.time_base)
        packets = [p for p in media.demux(stream) if p.size]
        delay = 2 if shortest >= 3 else 0
        assert [p.dts * tick for p in packets] == pytest.approx(
            [(i - delay) / fps for i in range(sum(lengths))], abs=tick / 2)
        assert all(abs(p.duration * tick - 1 / fps) <= tick / 2 for p in packets)
    with av.open("joined.mp4") as media:
        frames = list(media.decode(video=0))
        assert [f.time for f in frames] == pytest.approx(
            [i / fps for i in range(sum(lengths))], abs=tick / 2)
        assert all(frames[i].key_frame for i in (0, 13, 13 + shortest))


def test_long_fractional_sequence_rounds_absolute_cuts():
    fps = 60000 / 1001
    plans = [dict(result_start_s=i * 4 / fps, result_end_s=(i + 1) * 4 / fps)
             for i in range(300)]
    durations = command._scene_concat_durations(dict(preset_copy=True, render_plans=plans))
    # The concat demuxer reads each duration to microsecond accuracy.
    elapsed = 0
    for duration, plan in zip(durations, plans):
        elapsed += round(duration * 1_000_000)
        assert elapsed == round(plan["result_end_s"] * 1_000_000)


@pytest.mark.parametrize("pts,dts", [
    ([0, 2, 1, 1], [-2, -1, 0, 1]),  # duplicate
    ([0, 2, 1, 4], [-2, -1, 0, 1]),  # runs into the next scene
    ([0, 2, 1, 3], [-2, -1, 1, 2]),  # decode gap
])
def test_reordered_grid_rejects_bad_packets(pts, dts):
    from types import SimpleNamespace
    from moviestar.spatial_clip_store import _verify_packet_grid, Clip

    packets = [SimpleNamespace(pts=p, dts=d, duration=1, size=1, is_corrupt=False, is_keyframe=i == 0)
               for i, (p, d) in enumerate(zip(pts, dts))]
    media = SimpleNamespace(demux=lambda stream: packets)
    clip = Clip("key", Path("video"), 320, 180, 30, 4, b_frames=True)
    with pytest.raises(ValueError):
        _verify_packet_grid(media, SimpleNamespace(time_base=1 / 30), [clip])


def test_failed_verification_retries_ordinary_encode(preset, monkeypatch):
    from moviestar import spatial_clip_store

    export("first")
    expected = export("reference", "--no-scene-cache")

    def reject(path, clips):
        raise ValueError("bad grid")

    monkeypatch.setattr(spatial_clip_store, "verify_assembled_video", reject)
    result = export("fallback")
    assert result["scene_cache"] == dict(status="bypassed", reason="verification_failed",
        rendered=3, reused=0, rendered_scene_ids=["interview", "middle", "end"])
    assert Path("fallback.mp4").read_bytes() == Path("reference.mp4").read_bytes()
    assert "scene_cache" not in expected


def test_housekeeping_only_on_real_local_exports(preset, monkeypatch, tmp_path):
    from moviestar import scene_expiry

    index = tmp_path / "cache-home"
    monkeypatch.setenv("MOVIESTAR_CACHE_HOME", str(index))
    export("one")
    entries = list(Path("moviestar/.cache/scene-video/v1").iterdir())
    assert entries and len(list((index / "scene-stores-v1").iterdir())) == 1
    later = max(p.stat().st_mtime for p in entries) + 15 * 86400
    monkeypatch.setattr(scene_expiry, "time", lambda: later)
    export("plan", "--dry-run")
    export("off", "--no-scene-cache")
    with monkeypatch.context() as m:
        m.setenv("MOVIESTAR_SCENE_CACHE_BYTES", "0")
        export("disabled")
    result = CliRunner().invoke(command.cli, ["export", "--out", "cloud.mp4"], standalone_mode=False)
    assert result.exit_code == 0
    assert all(p.exists() for p in entries)
    # Even a source export in another project can retire abandoned clips.
    other = tmp_path / "another"
    (other / "moviestar").mkdir(parents=True)
    for name in ("project.json", "spec.json"):
        shutil.copyfile(Path("moviestar") / name, other / "moviestar" / name)
    with monkeypatch.context() as m:
        m.chdir(other)
        export("source", "--source", "camera")
    assert not any(p.exists() for p in entries)
    assert Path("one.mp4").exists()
    assert export("expired")["scene_cache"]["rendered"] == 3


@pytest.mark.parametrize("change_during_retry", [False, True])
def test_verification_retry_requires_stable_media(preset, monkeypatch, change_during_retry):
    from moviestar import spatial_clip_store

    export("previous")
    original = Path("previous.mp4").read_bytes()
    source = Path(preset["sources"][0]["path"])
    render = command._render_scene_video_artifacts
    attempts = []

    def reject(path, clips):
        if not change_during_retry:
            source.touch()
        raise ValueError("bad grid")

    def record(**kwargs):
        attempts.append(kwargs["artifacts"]["preset_copy"])
        result = render(**kwargs)
        if len(attempts) == 2:
            source.touch()
        return result

    monkeypatch.setattr(spatial_clip_store, "verify_assembled_video", reject)
    monkeypatch.setattr(command, "_render_scene_video_artifacts", record)
    result = CliRunner().invoke(command.cli, ["export", "--out", "previous.mp4"])
    assert result.exit_code == 1 and "changed" in json.loads(result.stdout)["error"]
    assert attempts == ([True, False] if change_during_retry else [True])
    assert Path("previous.mp4").read_bytes() == original
