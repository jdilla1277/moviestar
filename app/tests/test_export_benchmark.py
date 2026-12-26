"""The benchmark must fail on bypass, stale captions, or missing frames."""
import importlib
from pathlib import Path

import pytest

from moviestar.spec import empty_spec, validate_spec


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / 'experiments/spatial_export_cache'))
    return importlib.import_module("measure_revisions")


@pytest.mark.parametrize("layout,count", [
    ("portrait", 5), ("interview", 6), ("speaker", 3), ("recap", 50),
])
def test_workload(bench, layout, count):
    sources = [{"id": name, "path": f"/tmp/{name}.mp4"} for name in ("primary", "guest")]
    cues = [{"from_s": start, "to_s": end, "text": "One sample line"}
            for start, end in [(8, 11), (11, 13), (13, 14), (10 + count*2 - 1, 200)]]
    spec = empty_spec(sources)
    bench.compose(spec, cues, layout, 10, count, 2)
    validate_spec(spec)
    assert len(spec["composition"]) == len(spec["spatial"]["scenes"]) == count
    assert spec["composition"][0]["slots"][0]["source_from"] == "0:00:10.000"
    assert spec["overlays"][0]["from"] == "0:00:00.000"
    assert spec["overlays"][-1]["to"] == bench.tc(count * 2)
    assert (spec["composition_canvas"]["width"] == 1080) == (layout == "portrait")
    edited, scene = bench.revise(spec, 2)
    assert scene in spec["spatial"]["scenes"]
    assert sum(a["text"] != b["text"] for a,b in zip(spec["overlays"],edited["overlays"])) == 1
    assert edited["composition"] == spec["composition"]
    validate_spec(edited)


def test_reject_cross_cut_only_revision(bench):
    spec = dict(composition=[dict(id="a"),dict(id="b")],
                overlays=[{"from":"0:00:01.900","to":"0:00:02.100","text":"Across a cut"}])
    with pytest.raises(ValueError, match="single scene"):
        bench.revise(spec, 2)


@pytest.mark.parametrize("blank", ["", " \t\n "])
def test_revision_skips_blank_midpoint_cue(bench, blank):
    spec = dict(composition=[dict(id="a"), dict(id="b")], overlays=[
        {"from": "0:00:02.000", "to": "0:00:02.500", "text": blank},
        {"from": "0:00:00.200", "to": "0:00:01.000", "text": "Visible line"},
    ])
    edited, scene = bench.revise(spec, 2)
    assert scene == "a"
    assert edited["overlays"][0]["text"] == blank
    assert edited["overlays"][1]["text"] == "Edit line"
    spec["overlays"].pop()
    with pytest.raises(ValueError, match="visible cue"):
        bench.revise(spec, 2)


def test_verify_counts_and_content(bench):
    receipt = dict(status="enabled", reused=2, rendered=1, rendered_scene_ids=["b"])
    bench.check_receipt(receipt, 3, ["b"])
    for patch in [dict(status="bypassed"), dict(reused=1), dict(rendered_scene_ids=["a"]),
                  dict(write_skipped_reason="unverified_environment")]:
        with pytest.raises(ValueError):
            bench.check_receipt({**receipt, **patch}, 3, ["b"])
    original = dict(video="original", audio="voice")
    revision = dict(video="edit", audio="voice")
    bench.check_revision(original, revision, revision.copy())
    for bad in [original, dict(video="edit",audio="bad")]:
        with pytest.raises(ValueError):
            bench.check_revision(original, bad, bad)
    with pytest.raises(ValueError):
        bench.check_revision(original, revision, original)


def test_hashes_check_streams_and_clock(bench):
    rows = ["#tb 0: 1/24", "#tb 1: 1/48000",
            "0, 0, 0, 1, 64, first", "1, 0, 0, 1024, 512, voice", "0, 1, 1, 1, 64, last"]
    result = bench.digest(rows, 2)
    assert result != bench.digest(rows[:-1] + ["0, 1, 1, 1, 64, other"], 2)
    assert result != bench.digest(["#tb 0: 1/30", *rows[1:]], 2)
    for invalid in [rows[:-1], rows[:3]+rows[4:], rows[:-1]+[rows[2]]]:
        with pytest.raises(ValueError):
            bench.digest(invalid, 2)


@pytest.mark.parametrize("mismatch", [True, False])
@pytest.mark.parametrize("fps,seconds,expected_frames", [
    (24, 2, 96), (30000/1001, 45, 2698), (24000/1001, 15, 720), (60000/1001, 6, 720),
])
def test_paired_trial_restores_spec(bench, tmp_path, monkeypatch, mismatch, fps, seconds, expected_frames):
    import json
    from types import SimpleNamespace

    args = SimpleNamespace(out=tmp_path, seconds=seconds, count=2, layout="speaker")
    spec = empty_spec([{"id": "primary", "path": "/tmp/camera.mp4"}])
    cues = [{"from_s": seconds, "to_s": seconds + 1, "text": "Example line"}]
    bench.compose(spec, cues, args.layout, 0, 2, seconds)
    edited, scene = bench.revise(spec, seconds)
    saves, calls = [], []
    monkeypatch.setattr(bench, "save_spec", lambda value, cwd: saves.append(value))

    def invoke(root, *argv):
        output = Path(argv[argv.index("--out") + 1])
        assert "--experimental-scene-cache" not in argv
        automatic = "--no-scene-cache" not in argv
        calls.append((output.stem, automatic))
        output.touch()
        result = {"video_encoder": "x264"}
        if automatic:
            rendered = {"cold": ["shot-001", "shot-002"], "unchanged": [], "revision": ["shot-002"]}
            ids = rendered[output.stem]
            result["scene_cache"] = dict(status="enabled", rendered=len(ids), reused=2-len(ids),
                                          rendered_scene_ids=ids)
        return result

    def fingerprint(path, frames):
        assert frames == expected_frames
        picture = "edited" if path.stem.startswith("revision") else "original"
        if mismatch and path.stem == "revision_uncached":
            picture = "different"
        return {"decoded": dict(video=picture, audio="voice")}

    monkeypatch.setattr(bench, "cli", invoke)
    monkeypatch.setattr(bench, "fingerprint", fingerprint)
    plan = dict(output_fps=fps, video_encoder="x264")
    if mismatch:
        with pytest.raises(ValueError, match="reference"):
            bench.measure(args, spec, edited, scene, plan)
    else:
        bench.measure(args, spec, edited, scene, plan)
    assert calls == [("uncached", False), ("cold", True), ("unchanged", True),
                     ("revision", True), ("revision_uncached", False)]
    assert saves == [edited, spec]
    assert json.loads((tmp_path / "results.json").read_text())["verified"] is (not mismatch)


def test_portrait_control_changes_only_caption_motion(bench):
    from copy import deepcopy

    spec = empty_spec([{"id": "primary", "path": "/tmp/camera.mp4"}])
    cues = [{"from_s": 0, "to_s": 1, "text": "Same caption"}]
    control = deepcopy(spec)
    bench.compose(spec, cues, "portrait", 0, 5, 6)
    bench.compose(control, cues, "portrait", 0, 5, 6, static_captions=True)
    for scene in spec["spatial"]["scenes"].values():
        caption = scene["layout"]["children"][-1]
        assert caption["type"] == "caption"
        assert caption.pop("motion")["translate_y"][-1]["value"] == 0
    assert spec == control
