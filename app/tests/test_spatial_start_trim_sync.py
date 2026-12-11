"""Warn when trimming a spatial scene start leaves picture out of sync with dialogue."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pytest

from moviestar.project import load_project
from moviestar.resolved import resolve_project
from moviestar.spatial_layout import browser_available
from moviestar.spatial_model import compile_spatial_frame
from moviestar.spec import load_spec, parse_timecode_string
from tests.conftest import make_segment, make_word


def _cli(root: Path, *args: str) -> dict:
    result = subprocess.run(
        [sys.executable, "-m", "moviestar.cli", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _nodes(children: list[dict]):
    for node in children:
        yield node
        yield from _nodes(node.get("children", []))


def _make_distinct_footage(media_dir: Path) -> tuple[Path, Path]:
    """Generate two 30fps clips with distinct color/tone intervals.

    camera.mp4 (6.0s):
      - 0.0s..4.0s: red (#e02020) + 440 Hz tone
      - 4.0s..6.0s: blue (#2060e0) + 880 Hz tone
    intro.mp4 (2.0s):
      - 0.0s..2.0s: green (#20b040) + 330 Hz tone
    """
    media_dir.mkdir(parents=True, exist_ok=True)
    camera = media_dir / "camera.mp4"
    intro = media_dir / "intro.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=#e02020:s=320x180:r=30:d=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=4",
            "-f",
            "lavfi",
            "-i",
            "color=c=#2060e0:s=320x180:r=30:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=48000:duration=2",
            "-filter_complex",
            "[0:v][1:a][2:v][3:a]concat=n=2:v=1:a=1[v][a]",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(camera),
        ],
        check=True,
        timeout=30,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=#20b040:s=320x180:r=30:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:sample_rate=48000:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(intro),
        ],
        check=True,
        timeout=30,
    )
    return camera, intro


@pytest.fixture(scope="module")
def distinct_media(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg required")
    return _make_distinct_footage(tmp_path_factory.mktemp("spatial-sync-media"))


def _init_direct_project(root: Path, camera: Path, intro: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _cli(
        root,
        "load",
        str(intro),
        str(camera),
        "--as",
        "intro_cam",
        "--as",
        "camera",
        "--force",
        "--no-transcribe",
        "--no-frames",
    )
    scenes = {
        "canvas": "320x180",
        "scenes": [
            {
                "id": "lead",
                "name": "Lead",
                "layout": "single",
                "audio_from": "intro_cam",
                "slots": [
                    {
                        "slot": "main",
                        "source": "intro_cam",
                        "from": "0:00:00.000",
                        "to": "0:00:00.500",
                    }
                ],
            },
            {
                "id": "opening",
                "name": "Opening",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:02.667",
                        "to": "0:00:05.467",
                    }
                ],
            },
        ],
    }
    (root / "scenes.json").write_text(json.dumps(scenes, indent=2))
    _cli(root, "scenes", "set", "scenes.json")
    spatial = {
        "definitions": {},
        "scenes": {
            "lead": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "id": "lead_video",
                            "type": "video",
                            "content": {
                                "asset_id": "intro_cam",
                                "source": {"start": 0.0, "end": 0.5},
                            },
                            "layout": {
                                "position": "absolute",
                                "left": 0,
                                "top": 0,
                                "width": "100%",
                                "height": "100%",
                            },
                            "style": {"object_fit": "cover"},
                        }
                    ],
                }
            },
            "opening": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "id": "main_video",
                            "type": "video",
                            "content": {
                                "asset_id": "camera",
                                "source": {"start": 2.65, "end": 5.467},
                            },
                            "layout": {
                                "position": "absolute",
                                "left": 0,
                                "top": 0,
                                "width": "100%",
                                "height": "72%",
                            },
                            "style": {"object_fit": "cover"},
                        },
                        {
                            "id": "captions",
                            "type": "caption",
                            "content": {"track": "captions"},
                            "layout": {
                                "position": "absolute",
                                "left": 0,
                                "bottom": 0,
                                "width": "100%",
                                "height": "28%",
                            },
                            "style": {
                                "font_family": "sans-serif",
                                "font_size": "18px",
                                "color": "#ffffff",
                                "background_color": "#101010",
                                "text_align": "center",
                            },
                        },
                    ],
                }
            },
        },
    }
    (root / "spatial.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial.json")
    return root


def _sync_warnings(output: dict) -> list[dict]:
    return [
        w
        for w in output.get("warnings", [])
        if w.get("code") == "spatial_video_source_out_of_sync"
    ]


def test_start_trim_warns_in_dry_run_and_save_for_direct_video_element(
    distinct_media, tmp_path
):
    camera, intro = distinct_media
    root = _init_direct_project(tmp_path / "direct", camera, intro)

    scenes = json.loads((root / "scenes.json").read_text())
    scenes["scenes"][1]["slots"][0]["from"] = "0:00:04.467"
    (root / "trimmed.json").write_text(json.dumps(scenes, indent=2))

    before_bytes = (root / "moviestar/spec.json").read_bytes()
    dry_run = _cli(root, "scenes", "set", "trimmed.json", "--dry-run")
    assert (root / "moviestar/spec.json").read_bytes() == before_bytes

    saved = _cli(root, "scenes", "set", "trimmed.json")

    for response in (dry_run, saved):
        warnings = _sync_warnings(response)
        assert len(warnings) == 1, response.get("warnings")
        warning = warnings[0]
        assert warning["severity"] == "warning"
        assert warning["scene_id"] == "opening"
        assert warning["scene"] == "Opening"
        assert warning["element_id"] == "main_video"
        assert warning["occurrence_path"] == ["opening", "main_video"]
        assert warning["asset_id"] == "camera"
        assert warning["picture_source"]["start_s"] == pytest.approx(2.65)
        assert warning["picture_source"]["end_s"] == pytest.approx(5.467)
        assert warning["picture_source"]["from"] == "0:00:02.650"
        assert warning["dialogue_source"]["start_s"] == pytest.approx(4.467)
        assert warning["dialogue_source"]["end_s"] == pytest.approx(5.467)
        assert warning["dialogue_source"]["from"] == "0:00:04.467"
        assert warning["previous_dialogue_source_start_s"] == pytest.approx(2.667)
        assert warning["offset_s"] == pytest.approx(-1.817)
        assert "Opening" in warning["message"]
        assert "main_video" in warning["message"]
        assert "0:00:02.650" in warning["message"]
        assert "0:00:04.467" in warning["message"]
        assert "behind" in warning["message"]
        assert "composition model apply" in warning["hint"]
        assert warning["realign"]["method"] == "composition model apply"
        assert warning["realign"]["occurrence_path"] == ["opening", "main_video"]
        assert warning["realign"]["content"] == {
            "asset_id": "camera",
            "source": {"start": 4.467, "end": 5.467},
        }
        assert response["warning_count"] == len(response["warnings"])

    # Confirm reproduction before realignment: dialogue moved to 4.467s while
    # compiled picture at 0.1s into scene 'opening' (result t=0.6s) is still ~2.75s.
    spec = load_spec(root)
    timeline = resolve_project(load_project(root), spec)
    frame = compile_spatial_frame(spec, timeline, 0.6)
    video_node = next(
        n for n in _nodes(frame["children"]) if n.get("occurrence_path") == ["opening", "main_video"]
    )
    assert video_node["media"]["source_time_s"] == pytest.approx(2.75)
    assert timeline.span_at(0.6).audio.anchor_s == pytest.approx(4.467)

    # Moving the start backward from an aligned position warns that picture is ahead.
    spatial = json.loads((root / "spatial.json").read_text())
    spatial["scenes"]["opening"]["layout"]["children"][0]["content"]["source"] = {
        "start": 4.467,
        "end": 5.467,
    }
    (root / "spatial-realigned.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial-realigned.json")

    earlier = _cli(root, "scenes", "set", "scenes.json", "--dry-run")
    earlier_warnings = _sync_warnings(earlier)
    assert len(earlier_warnings) == 1
    assert earlier_warnings[0]["offset_s"] == pytest.approx(1.8)
    assert "ahead" in earlier_warnings[0]["message"]


def test_start_trim_warns_for_component_and_saved_layout_bindings_and_request_realigns(
    distinct_media, tmp_path
):
    camera, intro = distinct_media
    root = tmp_path / "component"
    root.mkdir()
    _cli(
        root,
        "load",
        str(camera),
        str(intro),
        "--as",
        "camera",
        "--as",
        "broll",
        "--force",
        "--no-transcribe",
        "--no-frames",
    )
    scenes = {
        "canvas": "320x180",
        "scenes": [
            {
                "id": "nested_scene",
                "name": "Nested Scene",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:02.667",
                        "to": "0:00:05.467",
                    }
                ],
            },
            {
                "id": "saved_scene",
                "name": "Saved Scene",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:02.667",
                        "to": "0:00:05.467",
                    }
                ],
            },
        ],
    }
    (root / "scenes.json").write_text(json.dumps(scenes, indent=2))
    _cli(root, "scenes", "set", "scenes.json")

    spatial = {
        "definitions": {
            "speaker_card": {
                "name": "SpeakerCard",
                "inputs": [{"name": "clip", "type": "video", "required": True}],
                "children": [
                    {
                        "id": "video",
                        "type": "video",
                        "content": {"input": "clip"},
                        "layout": {
                            "position": "absolute",
                            "left": 0,
                            "top": 0,
                            "width": "100%",
                            "height": "100%",
                        },
                    }
                ],
            },
            "pair_wrapper": {
                "name": "PairWrapper",
                "inputs": [{"name": "primary", "type": "video", "required": True}],
                "children": [
                    {
                        "instance_id": "inner_card",
                        "definition_id": "speaker_card",
                        "bindings": {"clip": {"forward": "primary"}},
                        "layout": {
                            "position": "absolute",
                            "left": 0,
                            "top": 0,
                            "width": "100%",
                            "height": "100%",
                        },
                    }
                ],
            },
        },
        "scenes": {
            "nested_scene": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "instance_id": "stage",
                            "definition_id": "pair_wrapper",
                            "bindings": {
                                "primary": {
                                    "asset_id": "camera",
                                    "source": {"start": 2.65, "end": 5.467},
                                }
                            },
                            "layout": {
                                "position": "absolute",
                                "left": 0,
                                "top": 0,
                                "width": "100%",
                                "height": "100%",
                            },
                        }
                    ],
                }
            }
        },
    }
    (root / "spatial.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial.json")

    # Save nested_scene as a reusable layout and apply it to saved_scene.
    saved_layout = _cli(
        root,
        "composition",
        "model",
        "layouts",
        "save",
        "speaker_tpl",
        "--scene",
        "nested_scene",
    )
    input_name = saved_layout["inputs"][0]["name"]
    (root / "bindings.json").write_text(
        json.dumps(
            {
                input_name: {
                    "asset_id": "camera",
                    "source": {"start": 2.65, "end": 5.467},
                }
            }
        )
    )
    _cli(
        root,
        "composition",
        "model",
        "layouts",
        "apply",
        "saved:speaker_tpl",
        "--scene",
        "saved_scene",
        "--bindings",
        "bindings.json",
    )

    # Trim the start of BOTH scenes from 2.667 to 4.467.
    scenes["scenes"][0]["slots"][0]["from"] = "0:00:04.467"
    scenes["scenes"][1]["slots"][0]["from"] = "0:00:04.467"
    (root / "trimmed.json").write_text(json.dumps(scenes, indent=2))

    dry_run = _cli(root, "scenes", "set", "trimmed.json", "--dry-run")
    saved = _cli(root, "scenes", "set", "trimmed.json")
    assert _sync_warnings(dry_run) == _sync_warnings(saved)
    by_scene = {w["scene_id"]: w for w in _sync_warnings(saved)}
    assert set(by_scene) == {"nested_scene", "saved_scene"}

    nested_w = by_scene["nested_scene"]
    assert nested_w["occurrence_path"] == ["nested_scene", "stage", "inner_card", "video"]
    assert nested_w["realign"]["method"] == "composition model edit"
    assert nested_w["realign"]["request"] == {
        "op": "input.bind",
        "target": {"occurrence_path": ["nested_scene", "stage"]},
        "input": "primary",
        "value": {"asset_id": "camera", "source": {"start": 4.467, "end": 5.467}},
    }
    assert "input.bind" in nested_w["hint"]

    saved_w = by_scene["saved_scene"]
    assert saved_w["realign"]["method"] == "composition model edit"
    assert saved_w["realign"]["request"] == {
        "op": "scene.bind",
        "target": {"scene_id": "saved_scene"},
        "input": input_name,
        "value": {"asset_id": "camera", "source": {"start": 4.467, "end": 5.467}},
    }
    assert "scene.bind" in saved_w["hint"]

    # Execute the emitted realign requests directly to prove they work as emitted.
    for index, warning in enumerate((nested_w, saved_w)):
        req_path = root / f"realign-{index}.json"
        req_path.write_text(json.dumps(warning["realign"]["request"], indent=2))
        _cli(root, "composition", "model", "edit", str(req_path))

    spec = load_spec(root)
    timeline = resolve_project(load_project(root), spec)
    for sample_t in (0.1, 1.1):
        frame = compile_spatial_frame(spec, timeline, sample_t)
        video = next(n for n in _nodes(frame["children"]) if n.get("type") == "video")
        assert video["media"]["source_time_s"] == pytest.approx(4.567)


def test_cutaways_and_end_only_trim_emit_no_sync_warning(distinct_media, tmp_path):
    camera, intro = distinct_media
    root = tmp_path / "cutaways"
    root.mkdir()
    _cli(
        root,
        "load",
        str(camera),
        str(intro),
        "--as",
        "camera",
        "--as",
        "broll",
        "--force",
        "--no-transcribe",
        "--no-frames",
    )
    scenes = {
        "canvas": "320x180",
        "scenes": [
            {
                "id": "interview",
                "name": "Interview",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:02.667",
                        "to": "0:00:05.667",
                    }
                ],
            }
        ],
    }
    (root / "scenes.json").write_text(json.dumps(scenes, indent=2))
    _cli(root, "scenes", "set", "scenes.json")

    spatial = {
        "definitions": {},
        "scenes": {
            "interview": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "id": "same_source_cutaway",
                            "type": "video",
                            "content": {
                                "asset_id": "camera",
                                "source": {"start": 0.25, "end": 3.25},
                            },
                            "layout": {"width": "50%", "height": "100%"},
                        },
                        {
                            "id": "other_source_cutaway",
                            "type": "video",
                            "content": {
                                "asset_id": "broll",
                                "source": {"start": 0.0, "end": 2.0},
                            },
                            "layout": {"width": "50%", "height": "100%"},
                        },
                    ],
                }
            }
        },
    }
    (root / "spatial.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial.json")

    # Start trim on a scene whose elements are independently timed cutaways: no warning.
    trimmed_start = json.loads((root / "scenes.json").read_text())
    trimmed_start["scenes"][0]["slots"][0]["from"] = "0:00:04.467"
    (root / "trimmed-start.json").write_text(json.dumps(trimmed_start, indent=2))
    assert _sync_warnings(_cli(root, "scenes", "set", "trimmed-start.json", "--dry-run")) == []
    assert _sync_warnings(_cli(root, "scenes", "set", "trimmed-start.json")) == []

    # Undo back to 2.667 and add an aligned video element, then perform an end-only trim.
    _cli(root, "undo")
    spatial["scenes"]["interview"]["layout"]["children"].append(
        {
            "id": "aligned_camera",
            "type": "video",
            "content": {
                "asset_id": "camera",
                "source": {"start": 2.65, "end": 5.667},
            },
            "layout": {"width": "50%", "height": "100%"},
        }
    )
    (root / "spatial-aligned.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial-aligned.json")

    end_only = json.loads((root / "scenes.json").read_text())
    end_only["scenes"][0]["slots"][0]["to"] = "0:00:04.667"
    (root / "end-only.json").write_text(json.dumps(end_only, indent=2))
    assert _sync_warnings(_cli(root, "scenes", "set", "end-only.json", "--dry-run")) == []
    assert _sync_warnings(_cli(root, "scenes", "set", "end-only.json")) == []

    # Now trim the start: only aligned_camera warns; both cutaways are preserved silently.
    both_trim = json.loads((root / "end-only.json").read_text())
    both_trim["scenes"][0]["slots"][0]["from"] = "0:00:03.667"
    (root / "both-trim.json").write_text(json.dumps(both_trim, indent=2))
    warnings = _sync_warnings(_cli(root, "scenes", "set", "both-trim.json", "--dry-run"))
    assert [w["element_id"] for w in warnings] == ["aligned_camera"]


def test_implicit_zero_start_video_warns_when_trimmed_away_from_zero(
    distinct_media, tmp_path
):
    camera, _intro = distinct_media
    root = tmp_path / "implicit-source"
    root.mkdir()
    _cli(
        root,
        "load",
        str(camera),
        "--as",
        "camera",
        "--force",
        "--no-transcribe",
        "--no-frames",
    )
    scenes = {
        "canvas": "320x180",
        "scenes": [
            {
                "id": "clip",
                "name": "Clip",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:00.000",
                        "to": "0:00:03.000",
                    }
                ],
            }
        ],
    }
    (root / "scenes.json").write_text(json.dumps(scenes, indent=2))
    _cli(root, "scenes", "set", "scenes.json")
    spatial = {
        "definitions": {},
        "scenes": {
            "clip": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "id": "full_clip",
                            "type": "video",
                            "content": {"asset_id": "camera"},
                            "layout": {"width": "100%", "height": "100%"},
                        }
                    ],
                }
            }
        },
    }
    (root / "spatial.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial.json")

    scenes["scenes"][0]["slots"][0]["from"] = "0:00:01.500"
    (root / "trimmed.json").write_text(json.dumps(scenes, indent=2))
    warnings = _sync_warnings(_cli(root, "scenes", "set", "trimmed.json", "--dry-run"))
    assert len(warnings) == 1
    assert warnings[0]["element_id"] == "full_clip"
    assert warnings[0]["picture_source"]["start_s"] == pytest.approx(0.0)
    assert warnings[0]["dialogue_source"]["start_s"] == pytest.approx(1.5)


def test_inferred_audio_from_warns_and_reorder_without_start_change_stays_quiet(
    distinct_media, tmp_path
):
    camera, intro = distinct_media
    root = _init_direct_project(tmp_path / "inferred-reorder", camera, intro)

    # Reorder scenes without changing slot starts -> no sync warning.
    scenes = json.loads((root / "scenes.json").read_text())
    reordered = {**scenes, "scenes": list(reversed(scenes["scenes"]))}
    (root / "reordered.json").write_text(json.dumps(reordered, indent=2))
    assert _sync_warnings(_cli(root, "scenes", "set", "reordered.json", "--dry-run")) == []

    # Omit explicit audio_from (inferred from single audio-capable slot) and trim start -> warns.
    inferred = json.loads((root / "scenes.json").read_text())
    for scene in inferred["scenes"]:
        scene.pop("audio_from", None)
    inferred["scenes"][1]["slots"][0]["from"] = "0:00:04.467"
    (root / "inferred-trimmed.json").write_text(json.dumps(inferred, indent=2))
    warnings = _sync_warnings(
        _cli(root, "scenes", "set", "inferred-trimmed.json", "--dry-run")
    )
    assert len(warnings) == 1
    assert warnings[0]["scene_id"] == "opening"
    assert warnings[0]["element_id"] == "main_video"


def test_replaced_instance_child_targets_surviving_leaf_not_removed_input(
    distinct_media, tmp_path
):
    camera, _intro = distinct_media
    root = tmp_path / "replaced-child"
    root.mkdir()
    _cli(
        root,
        "load",
        str(camera),
        "--as",
        "camera",
        "--force",
        "--no-transcribe",
        "--no-frames",
    )
    scenes = {
        "canvas": "320x180",
        "scenes": [
            {
                "id": "literal_scene",
                "name": "Literal Replacement",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:02.667",
                        "to": "0:00:05.467",
                    }
                ],
            },
            {
                "id": "rebound_scene",
                "name": "Input Replacement",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:02.667",
                        "to": "0:00:05.467",
                    }
                ],
            },
        ],
    }
    (root / "scenes.json").write_text(json.dumps(scenes, indent=2))
    _cli(root, "scenes", "set", "scenes.json")

    spatial = {
        "definitions": {
            "card": {
                "name": "Card",
                "inputs": [
                    {"name": "clip", "type": "video", "required": True},
                    {"name": "alt_clip", "type": "video", "required": False},
                ],
                "children": [
                    {
                        "id": "main_video",
                        "type": "video",
                        "content": {"input": "clip"},
                        "layout": {
                            "position": "absolute",
                            "left": 0,
                            "top": 0,
                            "width": "100%",
                            "height": "100%",
                        },
                    }
                ],
            }
        },
        "scenes": {
            "literal_scene": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "instance_id": "stage",
                            "definition_id": "card",
                            "bindings": {
                                "clip": {
                                    "asset_id": "camera",
                                    "source": {"start": 0.1, "end": 1.0},
                                }
                            },
                            "customizations": [
                                {"op": "child_remove", "path": ["main_video"]},
                                {
                                    "op": "child_add",
                                    "path": [],
                                    "node": {
                                        "id": "main_video",
                                        "type": "video",
                                        "content": {
                                            "asset_id": "camera",
                                            "source": {"start": 2.65, "end": 5.467},
                                        },
                                        "layout": {
                                            "position": "absolute",
                                            "left": 0,
                                            "top": 0,
                                            "width": "100%",
                                            "height": "100%",
                                        },
                                    },
                                },
                            ],
                            "layout": {"width": "100%", "height": "100%"},
                        }
                    ],
                }
            },
            "rebound_scene": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "instance_id": "stage",
                            "definition_id": "card",
                            "bindings": {
                                "clip": {
                                    "asset_id": "camera",
                                    "source": {"start": 0.1, "end": 1.0},
                                },
                                "alt_clip": {
                                    "asset_id": "camera",
                                    "source": {"start": 2.65, "end": 5.467},
                                },
                            },
                            "customizations": [
                                {"op": "child_remove", "path": ["main_video"]},
                                {
                                    "op": "child_add",
                                    "path": [],
                                    "node": {
                                        "id": "main_video",
                                        "type": "video",
                                        "content": {"input": "alt_clip"},
                                        "layout": {
                                            "position": "absolute",
                                            "left": 0,
                                            "top": 0,
                                            "width": "100%",
                                            "height": "100%",
                                        },
                                    },
                                },
                            ],
                            "layout": {"width": "100%", "height": "100%"},
                        }
                    ],
                }
            },
        },
    }
    (root / "spatial.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial.json")

    scenes["scenes"][0]["slots"][0]["from"] = "0:00:04.467"
    scenes["scenes"][1]["slots"][0]["from"] = "0:00:04.467"
    (root / "trimmed.json").write_text(json.dumps(scenes, indent=2))
    dry_run = _cli(root, "scenes", "set", "trimmed.json", "--dry-run")
    saved = _cli(root, "scenes", "set", "trimmed.json")
    assert _sync_warnings(dry_run) == _sync_warnings(saved)

    by_scene = {w["scene_id"]: w for w in _sync_warnings(saved)}
    assert set(by_scene) == {"literal_scene", "rebound_scene"}

    # Surviving leaf is literal -> must NOT suggest input.bind on the removed 'clip' input.
    literal_w = by_scene["literal_scene"]
    assert literal_w["occurrence_path"] == ["literal_scene", "stage", "main_video"]
    assert literal_w["realign"]["method"] == "composition model apply"
    assert "composition model apply" in literal_w["hint"]
    assert "input.bind" not in literal_w["hint"]

    # Surviving leaf binds 'alt_clip' -> must target 'alt_clip' and actually realign on edit.
    rebound_w = by_scene["rebound_scene"]
    assert rebound_w["realign"]["method"] == "composition model edit"
    assert rebound_w["realign"]["request"] == {
        "op": "input.bind",
        "target": {"occurrence_path": ["rebound_scene", "stage"]},
        "input": "alt_clip",
        "value": {"asset_id": "camera", "source": {"start": 4.467, "end": 5.467}},
    }
    (root / "realign-alt.json").write_text(
        json.dumps(rebound_w["realign"]["request"], indent=2)
    )
    _cli(root, "composition", "model", "edit", "realign-alt.json")
    spec = load_spec(root)
    timeline = resolve_project(load_project(root), spec)
    frame = compile_spatial_frame(spec, timeline, 1.1)
    video = next(n for n in _nodes(frame["children"]) if n.get("type") == "video")
    assert video["media"]["source_time_s"] == pytest.approx(4.567)


def test_video_only_audio_from_source_emits_no_dialogue_sync_warning(
    distinct_media, tmp_path
):
    camera, _intro = distinct_media
    silent_camera = tmp_path / "camera-silent.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(camera),
            "-c:v",
            "copy",
            "-an",
            str(silent_camera),
        ],
        check=True,
        timeout=20,
    )
    root = tmp_path / "video-only"
    root.mkdir()
    _cli(
        root,
        "load",
        str(silent_camera),
        "--as",
        "camera",
        "--force",
        "--no-transcribe",
        "--no-frames",
    )
    project = load_project(root)
    assert project["sources"][0]["audio_codec"] is None

    scenes = {
        "canvas": "320x180",
        "scenes": [
            {
                "id": "opening",
                "name": "Opening",
                "layout": "single",
                "audio_from": "camera",
                "slots": [
                    {
                        "slot": "main",
                        "source": "camera",
                        "from": "0:00:02.667",
                        "to": "0:00:05.467",
                    }
                ],
            }
        ],
    }
    (root / "scenes.json").write_text(json.dumps(scenes, indent=2))
    _cli(root, "scenes", "set", "scenes.json")
    spatial = {
        "definitions": {},
        "scenes": {
            "opening": {
                "layout": {
                    "background_color": "#000000",
                    "children": [
                        {
                            "id": "main_video",
                            "type": "video",
                            "content": {
                                "asset_id": "camera",
                                "source": {"start": 2.65, "end": 5.467},
                            },
                            "layout": {"width": "100%", "height": "100%"},
                        }
                    ],
                }
            }
        },
    }
    (root / "spatial.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial.json")

    scenes["scenes"][0]["slots"][0]["from"] = "0:00:04.467"
    (root / "trimmed.json").write_text(json.dumps(scenes, indent=2))
    assert _sync_warnings(_cli(root, "scenes", "set", "trimmed.json", "--dry-run")) == []
    assert _sync_warnings(_cli(root, "scenes", "set", "trimmed.json")) == []


def _decode_rgb_frame(video_path: Path, at_s: float, width: int, height: int) -> np.ndarray:
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{at_s:.4f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        timeout=20,
    )
    return np.frombuffer(raw, dtype=np.uint8).reshape((height, width, 3))


def _tone_amplitude(video_path: Path, at_s: float, frequency_hz: float, duration_s: float = 0.2) -> float:
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{at_s:.4f}",
            "-t",
            f"{duration_s:.4f}",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "48000",
            "-f",
            "f32le",
            "pipe:1",
        ],
        timeout=20,
    )
    samples = np.frombuffer(raw, dtype="<f4")
    assert len(samples) > 0
    carrier = np.exp(-2j * np.pi * frequency_hz * np.arange(len(samples)) / 48000.0)
    return float(abs(np.dot(samples, carrier)) * 2.0 / len(samples))


def _inject_source_transcript(
    root: Path, source_id: str, words: list[dict], segments: list[dict]
) -> None:
    project_path = root / "moviestar" / "project.json"
    project = json.loads(project_path.read_text())
    source = next(item for item in project["sources"] if item["id"] == source_id)
    transcript = {
        "source_id": source_id,
        "source_path": source["path"],
        "model": "synthetic",
        "backend": "synthetic",
        "language": "en",
        "text": " ".join(word["text"] for word in words),
        "duration": source["duration"],
        "words": words,
        "segments": segments,
    }
    transcripts_dir = root / "moviestar" / "transcripts"
    transcripts_dir.mkdir(exist_ok=True)
    (transcripts_dir / f"{source_id}.json").write_text(json.dumps(transcript))
    source["transcript"] = {
        "model": "synthetic",
        "source": "synthetic",
        "path": f"transcripts/{source_id}.json",
    }
    source.pop("transcription_skipped_reason", None)
    project_path.write_text(json.dumps(project, indent=2))


@pytest.mark.skipif(not browser_available(), reason="Chrome and Node are required")
def test_render_corrected_join_verifies_picture_dialogue_captions_and_undo(
    distinct_media, tmp_path
):
    camera, intro = distinct_media
    root = _init_direct_project(tmp_path / "render-join", camera, intro)

    # Inject source-timed cues on both sources: distinct text for the red vs blue
    # camera intervals, then generate live captions so caption mapping follows slots.
    _inject_source_transcript(
        root,
        "intro_cam",
        [make_word("GREEN", 0.05, 0.25), make_word("LEAD", 0.25, 0.45)],
        [make_segment("GREEN LEAD", 0.05, 0.45)],
    )
    words = [
        make_word("RED", 2.70, 3.00),
        make_word("SHOT", 3.00, 3.25),
        make_word("LINE.", 3.25, 3.50),
        make_word("BLUE", 4.50, 4.80),
        make_word("SHOT", 4.80, 5.10),
        make_word("LINE.", 5.10, 5.40),
    ]
    segments = [
        make_segment("RED SHOT LINE.", 2.70, 3.50),
        make_segment("BLUE SHOT LINE.", 4.50, 5.40),
    ]
    _inject_source_transcript(root, "camera", words, segments)
    _cli(
        root,
        "captions",
        "generate",
        "--track",
        "captions",
        "--style",
        "caption-default",
    )

    def model_frame_at(at_tc: str) -> dict:
        return _cli(root, "composition", "model", "frame", "--at", at_tc)["frame"]

    def caption_text_at(at_tc: str) -> str:
        compiled = model_frame_at(at_tc)
        caption_node = next(
            n for n in _nodes(compiled["children"]) if n.get("type") == "caption"
        )
        return caption_node["caption"]["text"]

    # Before the trim, t=0.85s (0.35s into opening) maps to camera ~3.017s (red interval).
    assert caption_text_at("0:00:00.850") == "RED SHOT LINE."

    spec_before_trim = load_spec(root)
    assert parse_timecode_string(
        spec_before_trim["composition"][1]["slots"][0]["source_from"], "source_from"
    ) == pytest.approx(2.667)
    assert spec_before_trim["spatial"]["scenes"]["opening"]["layout"]["children"][0][
        "content"
    ]["source"]["start"] == pytest.approx(2.65)

    # Step 1: Start-trim scene 'opening' from 2.667s to 4.467s (entering blue/880Hz interval).
    scenes = json.loads((root / "scenes.json").read_text())
    scenes["scenes"][1]["slots"][0]["from"] = "0:00:04.467"
    (root / "trimmed.json").write_text(json.dumps(scenes, indent=2))
    dry_run = _cli(root, "scenes", "set", "trimmed.json", "--dry-run")
    saved = _cli(root, "scenes", "set", "trimmed.json")
    assert len(_sync_warnings(dry_run)) == 1
    assert len(_sync_warnings(saved)) == 1

    # Right after the start trim, live captions already follow the blue interval at t=0.85s.
    assert caption_text_at("0:00:00.850") == "BLUE SHOT LINE."

    # Step 2: Realign spatial video element using the warning's suggested content range.
    realign = _sync_warnings(saved)[0]["realign"]
    spatial = json.loads((root / "spatial.json").read_text())
    spatial["scenes"]["opening"]["layout"]["children"][0]["content"] = realign["content"]
    (root / "spatial-corrected.json").write_text(json.dumps(spatial, indent=2))
    _cli(root, "composition", "model", "apply", "spatial-corrected.json")

    # Step 3: Render the corrected join and verify picture, dialogue, and captions.
    out_video = root / "corrected.mp4"
    export_result = _cli(
        root, "export", "--out", str(out_video), "--video-encoder", "x264"
    )
    assert export_result["mode"] == "spatial_composition"
    assert out_video.exists()

    # Lead scene (0.0..0.5s): green video + 330 Hz audio.
    lead_rgb = _decode_rgb_frame(out_video, 0.25, 320, 180)
    lead_mean = lead_rgb[30:100, 60:260].mean(axis=(0, 1))
    assert lead_mean[1] > lead_mean[0] + 60 and lead_mean[1] > lead_mean[2] + 60
    assert _tone_amplitude(out_video, 0.15, 330.0) > 0.1

    # Trimmed opening scene after join (0.5..1.5s): blue video + 880 Hz audio + visible caption.
    opening_rgb = _decode_rgb_frame(out_video, 0.85, 320, 180)
    video_region = opening_rgb[20:100, 60:260].mean(axis=(0, 1))
    assert video_region[2] > video_region[0] + 80, (
        f"Expected blue video frame from 4.467s+ interval, got RGB={video_region}"
    )
    assert _tone_amplitude(out_video, 0.65, 880.0) > 0.1
    assert _tone_amplitude(out_video, 0.65, 440.0) < 0.05

    # Caption band (bottom 28%, y=130..180) renders white caption text over #101010 background.
    caption_band = opening_rgb[132:176, 20:300]
    bright_caption_pixels = int(np.sum(np.all(caption_band > 180, axis=2)))
    assert bright_caption_pixels > 50, "Expected visible caption text in rendered output"

    # Also verify compiled frame caption text and media source time at t=0.85s (0.35s into opening).
    compiled = model_frame_at("0:00:00.850")
    video_node = next(
        n for n in _nodes(compiled["children"]) if n.get("type") == "video"
    )
    caption_node = next(
        n for n in _nodes(compiled["children"]) if n.get("type") == "caption"
    )
    assert video_node["media"]["source_time_s"] == pytest.approx(4.817)
    assert caption_node["caption"]["text"] == "BLUE SHOT LINE."

    # Step 4: Undo both the spatial realignment and the scene start trim -> restores prior alignment and red caption.
    _cli(root, "undo")
    _cli(root, "undo")
    restored = load_spec(root)
    assert restored["composition"] == spec_before_trim["composition"]
    assert restored["spatial"] == spec_before_trim["spatial"]
    assert restored["overlays"] == spec_before_trim["overlays"]
    assert caption_text_at("0:00:00.850") == "RED SHOT LINE."
    restored_slot_start = parse_timecode_string(
        restored["composition"][1]["slots"][0]["source_from"], "source_from"
    )
    restored_picture_start = restored["spatial"]["scenes"]["opening"]["layout"][
        "children"
    ][0]["content"]["source"]["start"]
    assert restored_slot_start == pytest.approx(2.667)
    assert restored_picture_start == pytest.approx(2.65)
    assert abs(restored_picture_start - restored_slot_start) <= 1.0 / 30.0
