"""Revision dependencies for full-length spatial video clips."""

from copy import deepcopy
from pathlib import Path
import os

import pytest

from moviestar.cli import _scene_render_plans_for_range
from moviestar.resolved import resolve_project
from moviestar.spatial_clip_keys import clip_keys, eligible_for_reuse, plan_export_keys
from tests.test_spatial_captions import caption_project
from tests.test_spatial_render import project


@pytest.fixture
def cards(caption_project):
    spec, metadata = caption_project
    spec["composition"].append(dict(deepcopy(spec["composition"][0]), id="third", name="third"))
    scenes = spec["spatial"]["scenes"]
    scenes["third"] = deepcopy(scenes["first"])
    for scene in scenes.values():
        scene["layout"]["children"][0]["bindings"]["track"]["track"] = "names"
    spec["overlays"] = [
        {"id": name, "kind": "manual", "track": "names", "text": name,
         "timing": {"space": "scene", "scene": name,
                    "from": "0:00:00.000", "to": "0:00:02.000"}}
        for name in scenes
    ]
    return spec, metadata


def keys(pair, root, *, environment="verified", adjust=None):
    spec, metadata = pair
    timeline = resolve_project(metadata, spec)
    _, plans = _scene_render_plans_for_range(
        project=metadata, spec=spec, composition=spec["composition"], command="export",
        start_s=0, end_s=timeline.duration_s, prepare_assets=False,
    )
    if adjust:
        adjust(plans)
    return clip_keys(spec, metadata, timeline, plans, project_root=root, environment=environment)


def changed(before, after):
    assert before and after
    return [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]


def test_one_name_shared_definition_and_track(cards, tmp_path):
    spec, _ = cards
    original = deepcopy(spec)
    cold = keys(cards, tmp_path)
    assert cold and len(set(cold)) == 3
    assert spec == original
    spec["overlays"][1]["text"] = "Corrected spelling"
    revised = keys(cards, tmp_path)
    assert changed(cold, revised) == [1]
    spec["overlays"].reverse()
    spec["audio_mix"] = {"tracks": []}
    assert keys(cards, tmp_path) == revised
    spec["spatial"]["definitions"]["subtitles"]["children"][0]["style"]["font_size"] += 1
    assert changed(revised, keys(cards, tmp_path)) == [0, 1, 2]


def test_track_visibility_and_equal_time_order(cards, tmp_path):
    spec, _ = cards
    spec["overlays"] = spec["overlays"][:1]
    one = keys(cards, tmp_path)
    spec["overlays"].clear()
    assert changed(one, keys(cards, tmp_path)) == [0, 1, 2]
    spec["overlays"] = [
        dict(id=name, kind="caption", track="names", text=name,
             **{"from": "0:00:01.500", "to": "0:00:02.500"})
        for name in ("a", "b")
    ]
    before = keys(cards, tmp_path)
    spec["overlays"][0]["id"] = "z"
    assert changed(before, keys(cards, tmp_path)) == [0, 1]
    spec["overlays"][0]["track"] = "unused"
    unused = keys(cards, tmp_path)
    spec["overlays"][0]["text"] = "invisible"
    assert keys(cards, tmp_path) == unused


def test_paced_clips_include_whole_scene_bounds(cards, tmp_path):
    spec, _ = cards
    spec["motion"] = {"version": 1, "scenes": [{
        "scene": "third", "scene_id": "third", "slots": [{"slot": "main", "pacing": [
            {"id": "pause", "mode": "hold", "at": "0:00:01.000",
             "space": "source-local", "duration": "0:00:00.500"}
        ]}]
    }]}
    before = keys(cards, tmp_path)
    assert before and len(set(before)) == 5
    spec["composition"][-1]["slots"][0]["source_to"] = "0:00:01.900"
    assert changed(before, keys(cards, tmp_path)) == [2, 3, 4]


@pytest.mark.parametrize("filename", ["logo.png", "numbered.mkv"])
def test_same_path_same_size_restored_mtime(project, tmp_path, filename):
    before = keys(project, tmp_path)
    path = tmp_path / filename
    saved = path.stat()
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    assert changed(before, keys(project, tmp_path)) == [0]
    path.unlink()
    assert keys(project, tmp_path) is None


def test_grid_raster_and_runtime(cards, tmp_path):
    before = keys(cards, tmp_path)
    assert keys(cards, tmp_path, environment=None) is None
    assert changed(before, keys(cards, tmp_path, environment="different")) == [0, 1, 2]
    for update in ({"output_fps": 60}, {"raster_canvas": (320, 180)}):
        assert changed(before, keys(cards, tmp_path, adjust=lambda plans: plans[1].update(update))) == [1]
    cards[0]["composition"][0]["slots"][0]["source_to"] = "0:00:01.999"
    assert changed(before, keys(cards, tmp_path)) == [0, 1, 2]


def test_only_local_full_final_exports_qualify():
    args = dict(local_cache_requested=True, budget_bytes=1, command="export",
                from_s=0., to_s=None, preview=False, review=False, render_size=None,
                stream_copy_scenes=True, needs_finish=False, video_encoder="x264")
    assert eligible_for_reuse(**args)
    for override in [
        dict(local_cache_requested=False), dict(budget_bytes=0), dict(command="watch"),
        dict(command="watch", from_s=2, to_s=5),
        dict(command="watch", review=True, render_size=(1280, 720)),
        dict(from_s=2), dict(to_s=5), dict(preview=True), dict(review=True),
        dict(render_size=(1280, 720)), dict(stream_copy_scenes=False),
        dict(needs_finish=True), dict(video_encoder="videotoolbox"), dict(video_encoder="auto"),
    ]:
        assert not eligible_for_reuse(**{**args, **override})


def test_coretext_without_fontconfig_and_cpu_change(tmp_path, monkeypatch):
    from moviestar import spatial_clip_environment as env

    font = tmp_path / "fallback.ttf"
    font.write_bytes(b"font")
    root = tmp_path / "moviestar"
    root.mkdir()
    monkeypatch.setattr(env, "_coretext_fonts", lambda: [font])
    monkeypatch.setattr(env, "_font_dependencies", lambda *_: pytest.fail("Fontconfig on macOS"))
    monkeypatch.setattr(env, "_tool_paths", lambda: {"chrome": font, "ffmpeg": font})
    monkeypatch.setattr(env, "_version", lambda path, flag: "test")
    monkeypatch.setattr(env, "_x264_version", lambda path: "test")
    monkeypatch.setattr(env, "_cpu_allocation", lambda: (8, 8))
    monkeypatch.setattr(env, "platform", "darwin")
    before = env.renderer_fingerprint(root)
    assert before and before == env.renderer_fingerprint(root)
    monkeypatch.setattr(env, "_cpu_allocation", lambda: (8, 4))
    reduced = env.renderer_fingerprint(root)
    assert reduced and reduced != before
    (root / "fonts").mkdir()
    (root / "fonts" / "fonts.json").write_text("{}")
    managed = env.renderer_fingerprint(root)
    assert managed and managed != reduced
    font.write_bytes(b"edit")
    assert env.renderer_fingerprint(root) != managed
    font.unlink()
    assert env.renderer_fingerprint(root) is None


def test_unavailable_environment_disables_planning(tmp_path, monkeypatch):
    from moviestar import spatial_clip_environment as env

    monkeypatch.setattr(env, "_cpu_allocation", lambda: None)
    assert env.renderer_fingerprint(tmp_path) is None


def test_unstable_input_disables_planning(project, tmp_path, monkeypatch):
    from moviestar import spatial_clip_keys as module

    calls = []
    original = module._file_digest

    def changing(path):
        calls.append(path.name)
        identity = original(path)
        if path.name == "logo.png":
            path.write_bytes(b"changed")
        return identity

    monkeypatch.setattr(module, "_file_digest", changing)
    assert keys(project, tmp_path) is None
    assert sorted(calls) == ["logo.png", "numbered.mkv"]


def test_fifty_cards_edit_only_one_key(cards, tmp_path):
    spec, _ = cards
    for i in range(3, 50):
        name = f"speaker-{i}"
        spec["composition"].append(dict(deepcopy(spec["composition"][0]), id=name, name=name))
        spec["spatial"]["scenes"][name] = deepcopy(spec["spatial"]["scenes"]["first"])
        cue = deepcopy(spec["overlays"][0])
        cue.update(id=name, text=name)
        cue["timing"]["scene"] = name
        spec["overlays"].append(cue)
    before = keys(cards, tmp_path)
    assert before and len(before) == 50
    spec["overlays"][27]["text"] = "Revised"
    assert changed(before, keys(cards, tmp_path)) == [27]


def test_planned_keys_match_actual_revision_clips(cards, project, tmp_path, monkeypatch):
    from hashlib import sha256
    from moviestar import cli as command
    from moviestar.project import save_project
    from moviestar.spec import save_spec
    from tests.test_spatial_captions import _cue
    from tests.test_spatial_video import _invoke

    spec, metadata = cards
    spec["sources"] = project[0]["sources"]
    metadata["sources"] = project[1]["sources"]
    for scene in spec["composition"]:
        scene["slots"][0]["source_to"] = "0:00:00.300"
    spec["overlays"] = [_cue("name", "0:00:00.300", "0:00:00.600", "ONE", "names")]
    monkeypatch.chdir(tmp_path)
    save_spec(spec, cwd=tmp_path)
    save_project(metadata, cwd=tmp_path)
    render = command._render_scene_video_artifacts
    exports = []

    def observe(**kwargs):
        artifacts = kwargs["artifacts"]
        assert artifacts["stream_copy_scenes"]
        loaded = artifacts["spatial_spec"]
        planned = plan_export_keys(
            artifacts=artifacts, project_root=tmp_path, timeline=resolve_project(metadata, loaded),
            local_cache_requested=True, budget_bytes=1024**3, command="export",
            from_s=0, to_s=None, preview=False, review=False, render_size=None,
            needs_finish=False, dry_run=False,
        )
        result = render(**kwargs)
        clips = [sha256(path.read_bytes()).hexdigest() for path in artifacts["scene_clip_paths"]]
        exports.append((planned, clips))
        return result

    monkeypatch.setattr(command, "_render_scene_video_artifacts", observe)
    for word in ("ONE", "TWO"):
        spec["overlays"][0]["text"] = word
        save_spec(spec, cwd=tmp_path)
        _invoke(["export", "--quiet", "--video-encoder", "x264", "--out", f"{word}.mp4"])
    assert changed(exports[0][0], exports[1][0]) == [1]
    assert changed(exports[0][1], exports[1][1]) == [1]


def test_only_scenes_using_replaced_named_face_change(cards, tmp_path, monkeypatch):
    from moviestar import spatial_fonts

    face = tmp_path / "local.ttf"
    face.write_bytes(b"first")
    monkeypatch.setattr(spatial_fonts, "resolve_font", lambda *a, **kw: {"path": str(face)})
    cards[0]["spatial"]["scenes"]["second"]["layout"]["children"].append({
        "id": "title", "type": "text", "content": {"text": "Title"},
        "style": {"font_family": "Local"},
    })
    before = keys(cards, tmp_path)
    face.write_bytes(b"other")
    assert changed(before, keys(cards, tmp_path)) == [1]


def test_ineligible_plans_do_no_fingerprinting(monkeypatch, tmp_path):
    from moviestar import spatial_clip_keys as module

    def unexpected(*args, **kwargs):
        pytest.fail("Ineligible request touched renderer or media identities")

    monkeypatch.setattr(module, "renderer_fingerprint", unexpected)
    monkeypatch.setattr(module, "clip_keys", unexpected)
    request = dict(local_cache_requested=True, budget_bytes=1, command="export",
                   from_s=0., to_s=None, preview=False, review=False, render_size=None,
                   needs_finish=False, dry_run=False, project_root=tmp_path, timeline=None,
                   artifacts={"stream_copy_scenes": True, "video_encoder": "x264"})
    for override in (dict(dry_run=True), dict(budget_bytes=0), dict(preview=True),
                     dict(command="watch"), dict(local_cache_requested=False)):
        assert module.plan_export_keys(**{**request, **override}) is None


def test_off_grid_cut_does_not_invalidate_previous_clip(cards, tmp_path):
    # At 10 fps the last picture in the first scene is at 1.9, even
    # though its encoded clip runs to 2.0. The next cue starts at 1.999.
    spec, _ = cards
    spec["composition"][0]["slots"][0]["source_to"] = "0:00:01.999"
    before = keys(cards, tmp_path)
    spec["overlays"][1]["text"] = "New name"
    assert changed(before, keys(cards, tmp_path)) == [1]


def test_snapped_sample_depends_on_preceding_pacing_span(project, tmp_path):
    from moviestar.spatial_model import compile_spatial_scene_frame

    spec, metadata = project
    metadata["sources"][0].update(fps=30, duration={"seconds": 4})
    spec["composition"][0]["slots"][0]["source_to"] = "0:00:04.000"
    spec["spatial"]["scenes"]["interview"]["layout"]["children"] = [
        {"id": "video", "type": "video", "content": {"asset_id": "camera"}}
    ]
    speed = {"id": "fast", "mode": "speed", "speed": 2.99999985,
             "range": {"space": "source-local", "from": "0:00:00.000", "to": "0:00:01.500"}}

    def revision(hold_first):
        hold = {"id": "pause", "mode": "hold", "space": "source-local",
                "at": "0:00:00.000" if hold_first else "0:00:01.500",
                "duration": "0:00:00.500"}
        spec["motion"] = {"version": 1, "scenes": [{
            "scene": "Interview", "scene_id": "interview",
            "slots": [{"slot": "main", "pacing": [hold, speed] if hold_first else [speed, hold]}],
        }]}
        timeline = resolve_project(metadata, spec)
        assert timeline.spans[-1].start_s == 1.000000025
        frame = compile_spatial_scene_frame(spec, timeline, 0, 1., source_durations={"camera": 4})
        return frame["children"][0]["media"]["source_time_s"], keys(project, tmp_path)[-1]

    earlier, first_key = revision(True)
    later, second_key = revision(False)
    assert (earlier, later) == (1.499999925, 1.5)
    assert first_key != second_key


def test_font_replaced_between_scenes_disables_planning(cards, tmp_path, monkeypatch):
    from moviestar import spatial_fonts, spatial_clip_keys

    path = tmp_path / "local.ttf"
    path.write_bytes(b"first")
    saved = path.stat()
    style = cards[0]["spatial"]["definitions"]["subtitles"]["children"][0]["style"]
    style["font_family"] = "Local"
    monkeypatch.setattr(spatial_fonts, "resolve_font", lambda *a, **kw: {"path": str(path)})
    before = keys(cards, tmp_path)
    prepare = spatial_clip_keys.prepare_layout_frame
    calls = []

    def replace_on_second_scene(*args, **kwargs):
        if len(calls) == 1:
            path.write_bytes(b"other")
            os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns))
        calls.append(True)
        return prepare(*args, **kwargs)

    monkeypatch.setattr(spatial_clip_keys, "prepare_layout_frame", replace_on_second_scene)
    assert keys(cards, tmp_path) is None
    assert changed(before, keys(cards, tmp_path)) == [0, 1, 2]


def test_numeric_identity(cards, tmp_path):
    baseline = keys(cards, tmp_path)
    assert baseline and keys(cards, tmp_path, adjust=lambda plans: plans[0].update(output_fps=10)) == baseline
    assert keys(cards, tmp_path, adjust=lambda plans: plans[0].update(raster_canvas=(float("nan"), 180))) is None


def test_linux_font_discovery_uses_export_deadline(tmp_path, monkeypatch):
    from time import perf_counter
    from moviestar import spatial_clip_environment as env

    deadlines = []

    def discover(jobs, deadline=None):
        deadlines.append(deadline)
        return {tmp_path}

    monkeypatch.setattr(env, "platform", "linux")
    monkeypatch.setattr(env, "_font_dependencies", discover)
    start = perf_counter()
    env._font_paths(tmp_path)
    assert deadlines[0] is not None and deadlines[0] >= start + 5


@pytest.mark.parametrize("change", ["chrome", "ffmpeg", "x264", "sandbox", "timeout", "empty"])
def test_external_runtime_changes(tmp_path, monkeypatch, change):
    import subprocess
    from moviestar import spatial_clip_environment as env

    tools = {}
    for name in ("chrome", "node", "ffmpeg", "ffprobe"):
        tools[name] = tmp_path / name
        tools[name].touch()
    monkeypatch.setattr(env, "_chrome_path", lambda: str(tools["chrome"]))
    monkeypatch.setattr(env.shutil, "which", lambda name: str(tools[name]))
    monkeypatch.setattr(env, "_font_paths", lambda root: {tmp_path})
    monkeypatch.setattr(env, "_cpu_allocation", lambda: (4, 4))
    monkeypatch.delenv("MOVIESTAR_CHROME_NO_SANDBOX", raising=False)
    versions = {"chrome": "Chrome 1", "ffmpeg": "ffmpeg 1", "x264": "164"}
    monkeypatch.setattr(env, "_x264_version", lambda path: versions["x264"])

    def probe(args, **kwargs):
        name, flag = args
        tool = Path(name).name
        assert flag == ("--version" if tool == "chrome" else "-version")
        assert kwargs["timeout"] > 0 and kwargs["check"]
        if versions[tool] is None:
            raise subprocess.TimeoutExpired(args, 5)
        return subprocess.CompletedProcess(args, 0, stdout=versions[tool])

    monkeypatch.setattr(env.subprocess, "run", probe)
    before = env.renderer_fingerprint(tmp_path)
    assert before
    if change == "sandbox":
        monkeypatch.setenv("MOVIESTAR_CHROME_NO_SANDBOX", "1")
    elif change in ("timeout", "empty"):
        versions["chrome"] = None if change == "timeout" else ""
        assert env.renderer_fingerprint(tmp_path) is None
        return
    else:
        versions[change] += " updated"
    after = env.renderer_fingerprint(tmp_path)
    assert after and after != before


def test_linked_x264_fingerprint_ignores_log_address(tmp_path, monkeypatch):
    import subprocess
    from moviestar import spatial_clip_environment as env

    messages = iter(["[libx264 @ 0xab] 264 - core 164 r1 - H.264/MPEG-4 AVC codec",
                     "[libx264 @ 0xcd] 264 - core 164 r1 - H.264/MPEG-4 AVC codec",
                     "[libx264 @ 0xcd] 264 - core 165 r2 - H.264/MPEG-4 AVC codec",
                     "missing encoder identity"])

    def probe(args, **kwargs):
        assert args[args.index("-frames:v") + 1] == "0"
        return subprocess.CompletedProcess(args, 0, stderr=next(messages))

    monkeypatch.setattr(env.subprocess, "run", probe)
    ffmpeg = tmp_path / "ffmpeg"
    assert env._x264_version(ffmpeg) == env._x264_version(ffmpeg) == "164 r1"
    assert env._x264_version(ffmpeg) == "165 r2"
    with pytest.raises(ValueError):
        env._x264_version(ffmpeg)
