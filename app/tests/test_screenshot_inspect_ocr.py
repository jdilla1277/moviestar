"""End-to-end tests for multi-timestamp screenshot and OCR on screenshot + inspect."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from tests.conftest import assert_error_envelope

from moviestar.cli import cli
from moviestar.ffmpeg import run_ffprobe
from moviestar.ocr import (
    SCREENSHOT_BATCH_MAX_TIMESTAMPS,
    ocr_capability_report,
)

HAS_OCR = ocr_capability_report()["available"]


def _make_meeting_video(path: Path) -> Path:
    """Create a 4-second 1920x1080 video simulating municipal-meeting moments:
    - 0.0-1.0s: small 18px Zoom label ("Dana Reyes") — unreadable at 640px!
    - 1.0-2.0s: broadcast lower-third ("Dana Reyes" / "City Engineer")
    - 2.0-3.0s: speaker handoff (lower-third persists while "Chair Vance" Zoom label appears)
    - 3.0-4.0s: blank frame (no text)
    """
    font = Path(__file__).resolve().parents[1] / "src" / "moviestar" / "fonts" / "Inter-Regular.ttf"
    vf = (
        # Segment 0 (0..1s): tiny 18px Zoom label
        "drawbox=x=20:y=495:w=260:h=34:color=black@0.8:t=fill:enable='lt(t,1)',"
        f"drawtext=fontfile={font}:text='Dana Reyes (Zoom)':x=30:y=503:fontsize=18:fontcolor=white:enable='lt(t,1)',"
        # Segment 1 (1..2s): broadcast lower-third
        "drawbox=x=120:y=860:w=720:h=120:color=0x0b2545@0.92:t=fill:enable='between(t,1,2.99)',"
        f"drawtext=fontfile={font}:text='Dana Reyes':x=150:y=878:fontsize=42:fontcolor=white:enable='between(t,1,2.99)',"
        f"drawtext=fontfile={font}:text='City Engineer':x=150:y=932:fontsize=26:fontcolor=white:enable='between(t,1,2.99)',"
        # Segment 2 (2..3s): handoff adds Chair Vance Zoom label while Dana Reyes lower-third stays
        "drawbox=x=980:y=495:w=280:h=34:color=black@0.8:t=fill:enable='between(t,2,2.99)',"
        f"drawtext=fontfile={font}:text='Chair Marcus Vance':x=990:y=503:fontsize=18:fontcolor=white:enable='between(t,2,2.99)'"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x1e2430:s=1920x1080:r=10:d=4",
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return path


@pytest.fixture(scope="module")
def meeting_video(tmp_path_factory) -> Path:
    return _make_meeting_video(tmp_path_factory.mktemp("ocr_meeting") / "meeting.mp4")


class TestMultiTimestampScreenshot:
    def test_batch_file_mode_without_ocr_repeated_and_comma_at(
        self, meeting_video, tmp_path
    ):
        runner = CliRunner()
        out_dir = tmp_path / "shots"
        result = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "0.5",
                "--at",
                "1.5,3.5",
                "--out-dir",
                str(out_dir),
            ],
        )
        assert result.exit_code == 0, result.stdout
        data = json.loads(result.stdout)
        assert data["status"] == "extracted"
        assert data["mode"] == "file"
        assert data["time_basis"] == "source_time"
        assert data["batch"] is True
        assert data["frames_returned"] == 3
        assert len(data["frames"]) == 3
        for frame in data["frames"]:
            assert Path(frame["out"]).exists()
            assert Path(frame["out"]).parent == out_dir.resolve()
            assert frame["width"] == 1920
            assert frame["height"] == 1080
            assert "ocr" not in frame

    def test_batch_fail_fast_on_out_of_range_writes_no_files(
        self, meeting_video, tmp_path
    ):
        runner = CliRunner()
        out_dir = tmp_path / "fail_fast_shots"
        result = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "0.5",
                "--at",
                "99.0",
                "--out-dir",
                str(out_dir),
            ],
        )
        assert result.exit_code != 0
        data = json.loads(result.stdout)
        assert_error_envelope(data, command="screenshot")
        assert not out_dir.exists() or list(out_dir.iterdir()) == []

    def test_batch_cap_rejects_excess_timestamps(self, meeting_video, tmp_path):
        runner = CliRunner()
        args = ["screenshot", "--file", str(meeting_video), "--out-dir", str(tmp_path)]
        for i in range(SCREENSHOT_BATCH_MAX_TIMESTAMPS + 1):
            args += ["--at", f"{i * 0.1:.2f}"]
        result = runner.invoke(cli, args)
        assert result.exit_code != 0
        data = json.loads(result.stdout)
        assert_error_envelope(data, command="screenshot")
        assert str(SCREENSHOT_BATCH_MAX_TIMESTAMPS) in data["error"]

    def test_batch_rejects_single_out_file(self, meeting_video, tmp_path):
        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "0.5",
                "--at",
                "1.5",
                "--out",
                str(tmp_path / "single.jpg"),
            ],
        )
        assert result.exit_code != 0
        data = json.loads(result.stdout)
        assert_error_envelope(data, command="screenshot")
        assert "--out-dir" in (data.get("hint") or data.get("error", ""))

    def test_batch_dry_run_reports_planned_frames(self, meeting_video, tmp_path):
        runner = CliRunner()
        out_dir = tmp_path / "dry_shots"
        result = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "0.5",
                "--at",
                "1.5",
                "--out-dir",
                str(out_dir),
                "--ocr",
                "--dry-run",
            ],
        )
        assert result.exit_code == 0, result.stdout
        data = json.loads(result.stdout)
        assert data["dry_run"] is True
        assert data["batch"] is True
        assert data["frames_count"] == 2
        assert data["ocr"]["enabled"] is True
        assert not out_dir.exists()

    def test_single_out_dir_dry_run_file_and_project_does_not_create_dir(
        self, meeting_video, tmp_path, monkeypatch
    ):
        runner = CliRunner()
        out_dir_file = tmp_path / "new_single_file_dir"
        res_file = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "0.5",
                "--out-dir",
                str(out_dir_file),
                "--dry-run",
            ],
        )
        assert res_file.exit_code == 0, res_file.stdout
        assert not out_dir_file.exists()

        monkeypatch.chdir(tmp_path)
        assert runner.invoke(cli, ["load", str(meeting_video), "--no-transcribe"]).exit_code == 0
        out_dir_proj = tmp_path / "new_single_proj_dir"
        res_proj = runner.invoke(
            cli,
            [
                "screenshot",
                "--at",
                "0.5",
                "--out-dir",
                str(out_dir_proj),
                "--dry-run",
            ],
        )
        assert res_proj.exit_code == 0, res_proj.stdout
        assert not out_dir_proj.exists()

    def test_single_out_dir_invalid_timestamp_does_not_create_dir(
        self, meeting_video, tmp_path
    ):
        runner = CliRunner()
        out_dir = tmp_path / "should_not_exist"
        res = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "99.0",
                "--out-dir",
                str(out_dir),
            ],
        )
        assert res.exit_code != 0
        assert not out_dir.exists()

    def test_scene_composition_out_dir_dry_run_and_inspect_ocr_dry_run(
        self, meeting_video, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        assert runner.invoke(cli, ["load", str(meeting_video), "--no-transcribe"]).exit_code == 0
        scenes_file = tmp_path / "scenes.json"
        scenes_file.write_text(
            json.dumps(
                {
                    "canvas": "1280x720",
                    "scenes": [
                        {
                            "name": "meeting",
                            "layout": "single",
                            "slots": [
                                {"slot": "main", "source": "meeting", "from": 0.0, "to": 3.0}
                            ],
                        }
                    ],
                }
            )
        )
        res_scenes = runner.invoke(cli, ["scenes", "set", str(scenes_file)])
        assert res_scenes.exit_code == 0, res_scenes.stdout

        # Multi-timestamp screenshot --out-dir --dry-run on scene_composition
        out_dir = tmp_path / "scene_dry_shots"
        res_shot = runner.invoke(
            cli,
            [
                "screenshot",
                "--at",
                "0.5",
                "--at",
                "1.5",
                "--out-dir",
                str(out_dir),
                "--dry-run",
            ],
        )
        assert res_shot.exit_code == 0, res_shot.stdout
        shot_data = json.loads(res_shot.stdout)
        assert shot_data["batch"] is True
        assert shot_data["mode"] == "scene_composition"
        assert not out_dir.exists()

        # inspect --ocr --dry-run on scene_composition must include time_basis and ocr
        res_inspect = runner.invoke(
            cli,
            [
                "inspect",
                "--from",
                "0.0",
                "--to",
                "1.5",
                "--interval",
                "0.5",
                "--ocr",
                "--dry-run",
            ],
        )
        assert res_inspect.exit_code == 0, res_inspect.stdout
        inspect_data = json.loads(res_inspect.stdout)
        assert inspect_data["dry_run"] is True
        assert inspect_data["time_basis"] == "result_time"
        assert inspect_data["ocr"]["enabled"] is True
        assert inspect_data["ocr"]["boxed"] is False
        assert inspect_data["ocr"]["read_width"] == 1280
        assert "available" in inspect_data["ocr"]

    def test_inspect_ocr_mid_batch_failure_preserves_prior_non_ocr_cache(
        self, meeting_video, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        assert runner.invoke(cli, ["load", str(meeting_video), "--no-transcribe"]).exit_code == 0

        # Populate valid non-OCR inspect cache first
        res1 = runner.invoke(
            cli,
            ["inspect", "--from", "0.0", "--to", "2.0", "--interval", "1.0", "--width", "640"],
        )
        assert res1.exit_code == 0, res1.stdout
        data1 = json.loads(res1.stdout)
        frames_dir = Path(data1["extraction"]["frames_dir"])
        orig_paths = [Path(t["path"]) for t in data1["thumbnails"]]
        orig_bytes = [p.read_bytes() for p in orig_paths]
        orig_manifest = (frames_dir / "source-times.json").read_text()

        # Trigger inspect --ocr and fail on frame 2; prior cache must stay intact
        import moviestar.cli as cli_mod

        monkeypatch.setattr(
            cli_mod,
            "check_ocr_available",
            lambda lang="eng": {
                "engine": "tesseract",
                "available": True,
                "path": "/usr/bin/tesseract",
                "version": "5.5.3",
                "languages": ["eng"],
                "default_language": "eng",
                "default_language_available": True,
            },
        )
        calls = {"n": 0}

        def failing_ocr(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise RuntimeError("simulated mid-batch tesseract crash")
            return {
                "engine": "tesseract",
                "engine_version": "5.5.3",
                "language": "eng",
                "source_dimensions": {"width": 1920, "height": 1080},
                "text": "ok",
                "blocks": [],
                "lines": [],
                "word_count": 0,
            }

        monkeypatch.setattr(cli_mod, "run_ocr_on_image", failing_ocr)
        res2 = runner.invoke(
            cli,
            [
                "inspect",
                "--from",
                "0.0",
                "--to",
                "2.0",
                "--interval",
                "1.0",
                "--width",
                "640",
                "--ocr",
            ],
        )
        assert res2.exit_code != 0
        # Original cached images and manifest must remain completely untouched
        assert (frames_dir / "source-times.json").read_text() == orig_manifest
        for p, b in zip(orig_paths, orig_bytes):
            assert p.exists()
            assert p.read_bytes() == b


class TestSpatialInspectionOCRRegression:
    def test_spatial_screenshot_ocr_runs_before_platform_mask_and_supports_missing_out_dir_dry_run(
        self, tmp_path, monkeypatch
    ):
        import moviestar.cli as cli_mod
        import moviestar.spatial_inspection as si

        monkeypatch.chdir(tmp_path)
        (tmp_path / "moviestar").mkdir()
        monkeypatch.setattr(cli_mod, "get_project_dir", lambda: tmp_path / "moviestar")

        plan = {
            "canvas": {"width": 1280, "height": 720},
            "canvas_tuple": (1280, 720),
            "spatial_spec": {"sources": [], "spatial": {"assets": {}}},
            "spatial_frame": {"scene_id": "s1", "sample_time_s": 0.5},
            "scene_window": {"scene": "s1", "index": 0},
        }
        comp_plan = {"composition_duration": 3.0, "canvas": {"width": 1280, "height": 720}}

        # 1. dry-run with missing --out-dir must succeed without creating it
        missing_dir = tmp_path / "spatial_dry_out"
        dry_res = si.screenshot(
            plan,
            comp_plan,
            output=str(missing_dir / "shot.jpg"),
            at_s=0.5,
            paths_only=True,
            platform=None,
            dry_run=True,
            ocr=True,
            ocr_capability={"available": True},
            emit=False,
            allow_missing_parent=True,
        )
        assert dry_res["dry_run"] is True
        assert not missing_dir.exists()

        # 2. Live spatial screenshot with --platform + --ocr must run OCR BEFORE platform mask
        order: list[str] = []

        def fake_render_spatial(spec, frame, canvas, *, output_path, project_root, browser_session=None):
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=0x1e2430:s=1280x720:d=1",
                    "-frames:v",
                    "1",
                    str(output_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"boxes": [], "media": []}

        def fake_ocr(image_path, **kwargs):
            order.append("ocr")
            return {
                "engine": "tesseract",
                "engine_version": "5.5.3",
                "language": "eng",
                "source_dimensions": {"width": 1280, "height": 720},
                "text": "Dana",
                "blocks": [],
                "lines": [],
                "word_count": 1,
            }

        def fake_platform_render(command, planned):
            if planned is not None:
                order.append("platform")

        monkeypatch.setattr(si, "render_spatial_frame", fake_render_spatial)
        monkeypatch.setattr("moviestar.ocr.run_ocr_on_image", fake_ocr)
        monkeypatch.setattr(cli_mod, "_render_platform_preview_in_place", fake_platform_render)

        live_dir = tmp_path / "spatial_live_out"
        live_res = si.screenshot(
            plan,
            comp_plan,
            output=str(live_dir / "shot.jpg"),
            at_s=0.5,
            paths_only=True,
            platform="tiktok",
            dry_run=False,
            ocr=True,
            ocr_capability={"available": True},
            emit=False,
            allow_missing_parent=True,
        )
        assert order == ["ocr", "platform"]
        assert live_res["ocr"]["text"] == "Dana"
        assert (live_dir / "shot.jpg").exists()

    def test_spatial_inspect_ocr_canvas_dict_and_downscaled_dimensions(
        self, tmp_path, monkeypatch, capsys
    ):
        import moviestar.cli as cli_mod
        import moviestar.spatial_inspection as si

        monkeypatch.chdir(tmp_path)
        (tmp_path / "moviestar").mkdir()
        monkeypatch.setattr(cli_mod, "get_project_dir", lambda: tmp_path / "moviestar")

        canvas = {"width": 1280, "height": 720}
        plan = {
            "scene": {"id": "s1", "name": "s1"},
            "canvas": canvas,
            "canvas_tuple": (1280, 720),
            "spatial_spec": {"sources": [], "spatial": {"assets": {}}},
            "spatial_frame": {"scene_id": "s1", "sample_time_s": 0.0, "kind": "scene"},
            "scene_window": {"scene": "s1", "index": 0},
            "slots": [],
            "render_slots": [],
        }
        comp_plan = {"composition_duration": 2.0, "canvas": canvas}
        samples = [{"result_time": 0.0, "scene_local_time": 0.0, "sample_kind": "window_anchor"}]

        # 1. Dry-run reports read_width=1280 (from canvas dict, not 1920) and available
        si.inspect_frames(
            {},
            {},
            comp_plan,
            [plan],
            samples,
            [plan],
            from_s=0.0,
            to_s=1.0,
            interval=0.5,
            width=640,
            paths_only=True,
            dry_run=True,
            ocr=True,
            ocr_capability={"available": True},
        )
        dry_data = json.loads(capsys.readouterr().out)
        assert dry_data["ocr"]["read_width"] == 1280
        assert dry_data["ocr"]["available"] is True

        # 2. Live inspect reports thumbnail 640x360 image_dimensions in spatial_preview
        class DummyBrowser:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_render_spatial(spec, frame, canvas_arg, *, output_path, project_root, browser_session=None):
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=0x1e2430:s=1280x720:d=1",
                    "-frames:v",
                    "1",
                    str(output_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return {"boxes": [], "media": []}

        monkeypatch.setattr(si, "BrowserSession", DummyBrowser)
        monkeypatch.setattr(si, "render_spatial_frame", fake_render_spatial)
        monkeypatch.setattr(
            "moviestar.ocr.run_ocr_on_image",
            lambda p, **kw: {
                "engine": "tesseract",
                "engine_version": "5.5.3",
                "language": "eng",
                "source_dimensions": {"width": 1280, "height": 720},
                "text": "Hello",
                "blocks": [],
                "lines": [],
                "word_count": 1,
            },
        )
        si.inspect_frames(
            {},
            {},
            comp_plan,
            [plan],
            samples,
            [plan],
            from_s=0.0,
            to_s=1.0,
            interval=0.5,
            width=640,
            paths_only=True,
            dry_run=False,
            ocr=True,
            ocr_capability={"available": True},
        )
        live_data = json.loads(capsys.readouterr().out)
        assert live_data["ocr"]["read_width"] == 1280
        thumb = live_data["thumbnails"][0]
        assert thumb["spatial_preview"]["image_dimensions"] == {
            "width": 640,
            "height": 360,
        }
        probe = run_ffprobe(thumb["path"])
        vstream = next(s for s in probe["streams"] if s["codec_type"] == "video")
        assert vstream["width"] == 640
        assert vstream["height"] == 360
        assert vstream.get("pix_fmt") == "yuvj444p"


class TestScreenshotAndInspectOCRPreflight:
    def test_screenshot_ocr_fails_cleanly_when_tesseract_missing(
        self, meeting_video, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("moviestar.ocr.shutil.which", lambda name: None)
        runner = CliRunner()
        out = tmp_path / "shot.jpg"
        result = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "1.5",
                "--out",
                str(out),
                "--ocr",
            ],
        )
        assert result.exit_code != 0
        data = json.loads(result.stdout)
        assert_error_envelope(data, command="screenshot")
        assert data["code"] == "tesseract_not_found"
        assert "brew install tesseract" in data["hint"]
        assert not out.exists()


@pytest.mark.skipif(
    not HAS_OCR,
    reason="Tesseract with eng language data is required for live OCR CLI tests",
)
class TestLiveScreenshotAndInspectOCR:
    def test_single_screenshot_ocr_clean_and_boxed_replacement(
        self, meeting_video, tmp_path
    ):
        runner = CliRunner()
        clean_out = tmp_path / "clean.jpg"
        res_clean = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "1.5",
                "--out",
                str(clean_out),
                "--ocr",
            ],
        )
        assert res_clean.exit_code == 0, res_clean.stdout
        clean_data = json.loads(res_clean.stdout)
        assert clean_data["time_basis"] == "source_time"
        assert clean_data["ocr_boxed"] is False
        assert "Dana" in clean_data["ocr"]["text"]
        assert "City" in clean_data["ocr"]["text"]
        assert "Engineer" in clean_data["ocr"]["text"]
        assert len(clean_data["ocr"]["lines"]) >= 2

        boxed_out = tmp_path / "boxed.jpg"
        res_boxed = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "1.5",
                "--out",
                str(boxed_out),
                "--ocr-boxed",
            ],
        )
        assert res_boxed.exit_code == 0, res_boxed.stdout
        boxed_data = json.loads(res_boxed.stdout)
        assert boxed_data["ocr_boxed"] is True
        assert "Dana" in boxed_data["ocr"]["text"]
        # 1 image per frame: boxed replaces clean image on disk
        assert boxed_out.read_bytes() != clean_out.read_bytes()
        assert boxed_data["file_size_bytes"] == boxed_out.stat().st_size

    def test_batch_screenshot_ocr_covers_zoom_handoff_and_blank(
        self, meeting_video, tmp_path
    ):
        runner = CliRunner()
        out_dir = tmp_path / "batch_ocr"
        result = runner.invoke(
            cli,
            [
                "screenshot",
                "--file",
                str(meeting_video),
                "--at",
                "0.5",
                "--at",
                "2.5",
                "--at",
                "3.5",
                "--out-dir",
                str(out_dir),
                "--ocr",
            ],
        )
        assert result.exit_code == 0, result.stdout
        data = json.loads(result.stdout)
        assert data["batch"] is True
        assert data["frames_returned"] == 3
        # Frame 0: small Zoom label
        assert "Dana" in data["frames"][0]["ocr"]["text"]
        # Frame 1: handoff (both Dana Reyes lower-third and Chair Marcus Vance Zoom label)
        assert "Dana" in data["frames"][1]["ocr"]["text"]
        assert "Vance" in data["frames"][1]["ocr"]["text"]
        # Frame 2: blank frame succeeds cleanly with empty OCR
        assert data["frames"][2]["ocr"]["text"] == ""
        assert data["frames"][2]["ocr"]["word_count"] == 0

    def test_project_screenshot_ocr_reads_composited_overlay_in_result_time(
        self, meeting_video, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        res_load = runner.invoke(
            cli, ["load", str(meeting_video), "--no-transcribe"]
        )
        assert res_load.exit_code == 0, res_load.stdout

        # Add an overlay over the blank tail (3.0..4.0s) so we prove OCR reads
        # the final composited frame including Moviestar overlays.
        res_ov = runner.invoke(
            cli,
            [
                "overlays",
                "add",
                "--text",
                "AGENDA ITEM FOUR",
                "--from",
                "3.0",
                "--to",
                "4.0",
                "--position",
                "center",
                "--css",
                "font-size: 64px; color: white;",
            ],
        )
        assert res_ov.exit_code == 0, res_ov.stdout

        out = tmp_path / "project_ocr.jpg"
        res_shot = runner.invoke(
            cli,
            ["screenshot", "--at", "3.5", "--out", str(out), "--ocr"],
        )
        assert res_shot.exit_code == 0, res_shot.stdout
        data = json.loads(res_shot.stdout)
        assert data["mode"] == "project"
        assert data["time_basis"] == "result_time"
        assert "AGENDA" in data["ocr"]["text"].upper()
        assert "FOUR" in data["ocr"]["text"].upper()

    def test_inspect_ocr_reads_before_downscaling_and_supports_boxed(
        self, meeting_video, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        res_load = runner.invoke(
            cli, ["load", str(meeting_video), "--no-transcribe"]
        )
        assert res_load.exit_code == 0, res_load.stdout

        # Request 640px thumbnails — tiny 18px Zoom label at t=0.5s would be
        # completely lost at 640px, proving OCR runs before downscaling!
        res_clean = runner.invoke(
            cli,
            [
                "inspect",
                "--from",
                "0.0",
                "--to",
                "4.0",
                "--interval",
                "1.0",
                "--width",
                "640",
                "--ocr",
            ],
        )
        assert res_clean.exit_code == 0, res_clean.stdout
        clean_data = json.loads(res_clean.stdout)
        assert clean_data["time_basis"] == "source_time"
        assert clean_data["ocr"]["enabled"] is True
        assert clean_data["ocr"]["boxed"] is False
        assert clean_data["ocr"]["read_width"] == 1920
        thumbs = clean_data["thumbnails"]
        assert len(thumbs) == 4

        # Returned thumbnails are 640px wide
        probe = run_ffprobe(thumbs[0]["path"])
        vstream = next(s for s in probe["streams"] if s["codec_type"] == "video")
        assert int(vstream["width"]) == 640

        # Frame 0 (small 18px Zoom label) was read at 1920px before downscaling!
        assert "Dana" in thumbs[0]["ocr"]["text"]
        assert "Reyes" in thumbs[0]["ocr"]["text"]
        assert thumbs[0]["ocr_boxed"] is False
        # Frame 1 (lower-third)
        assert "City" in thumbs[1]["ocr"]["text"]
        # Frame 2 (handoff)
        assert "Vance" in thumbs[2]["ocr"]["text"]
        # Frame 3 (blank)
        assert thumbs[3]["ocr"]["text"] == ""
        assert thumbs[3]["ocr"]["word_count"] == 0

        clean_bytes = Path(thumbs[1]["path"]).read_bytes()

        # Now request --ocr-boxed: replaces thumbnail (1 image per frame) in a
        # separate cache dir without mutating the clean cached thumbnail.
        res_boxed = runner.invoke(
            cli,
            [
                "inspect",
                "--from",
                "0.0",
                "--to",
                "4.0",
                "--interval",
                "1.0",
                "--width",
                "640",
                "--ocr-boxed",
            ],
        )
        assert res_boxed.exit_code == 0, res_boxed.stdout
        boxed_data = json.loads(res_boxed.stdout)
        assert boxed_data["ocr"]["boxed"] is True
        boxed_thumbs = boxed_data["thumbnails"]
        assert boxed_thumbs[1]["ocr_boxed"] is True
        assert boxed_thumbs[1]["path"] != thumbs[1]["path"]
        assert Path(boxed_thumbs[1]["path"]).read_bytes() != clean_bytes
        # Clean thumbnail remains untouched
        assert Path(thumbs[1]["path"]).read_bytes() == clean_bytes


def test_inspect_cached_ocr_handles_corrupt_non_dict_json(tmp_path):
    from moviestar.cli import _inspect_cached_ocr

    identity = {"v": 1}
    for payload in ["[]", "null", "123", '{"identity": {"v": 1}, "frames": [123]}', '{"identity": {"v": 1}, "frames": [{"file": "a.jpg", "ocr": "bad"}]}']:
        (tmp_path / "ocr-results.json").write_text(payload)
        assert _inspect_cached_ocr(tmp_path, identity, ["a.jpg"]) is None


def test_parse_screenshot_timecodes_rejects_srt_comma_milliseconds(meeting_video):
    runner = CliRunner()
    res = runner.invoke(
        cli,
        ["screenshot", "--file", str(meeting_video), "--at", "00:00:01,250", "--dry-run"],
    )
    assert res.exit_code == 1
    data = json.loads(res.stdout)
    assert "comma milliseconds" in data["error"].lower()
    assert "00:00:01.250" in data["hint"]


def test_screenshot_file_ancestor_rejected_in_dry_run_and_scene_oserror_handled(
    meeting_video, tmp_path, monkeypatch
):
    video = meeting_video
    blocker_file = tmp_path / "afile.txt"
    blocker_file.write_text("not a dir")
    bad_out_dir = blocker_file / "sub"

    runner = CliRunner()
    # File-mode --dry-run must reject an --out-dir whose ancestor is a regular file.
    res_file = runner.invoke(
        cli,
        [
            "screenshot",
            "--file",
            str(video),
            "--at",
            "0.5",
            "--out-dir",
            str(bad_out_dir),
            "--dry-run",
        ],
    )
    assert res_file.exit_code == 1
    assert "ancestor" in json.loads(res_file.stdout)["error"].lower()

    # Project-mode batch --dry-run includes top-level hint AND rejects file ancestor.
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    monkeypatch.chdir(proj_dir)
    load_res = runner.invoke(
        cli, ["load", str(video), "--no-transcribe", "--no-frames"]
    )
    assert load_res.exit_code == 0, load_res.stdout
    res_proj_dry = runner.invoke(
        cli,
        [
            "screenshot",
            "--at",
            "0.5,1.0",
            "--out-dir",
            str(tmp_path / "fresh_proj_batch"),
            "--dry-run",
        ],
    )
    assert res_proj_dry.exit_code == 0, res_proj_dry.stdout
    proj_data = json.loads(res_proj_dry.stdout)
    assert proj_data["dry_run"] is True
    assert "hint" in proj_data

    res_proj_bad = runner.invoke(
        cli,
        [
            "screenshot",
            "--at",
            "0.5",
            "--out-dir",
            str(bad_out_dir),
            "--dry-run",
        ],
    )
    assert res_proj_bad.exit_code == 1
    assert "ancestor" in json.loads(res_proj_bad.stdout)["error"].lower()

    # Scene composition: OSError from os.makedirs emits structured JSON error,
    # and batch dry-run includes top-level hint.
    scenes_file = proj_dir / "scenes.json"
    scenes_file.write_text(
        json.dumps(
            {
                "canvas": "1280x720",
                "scenes": [
                    {
                        "name": "s1",
                        "layout": "single",
                        "slots": [
                            {"slot": "main", "source": "meeting", "from": 0.0, "to": 2.0}
                        ],
                    }
                ],
            }
        )
    )
    scene_res = runner.invoke(cli, ["scenes", "set", str(scenes_file)])
    assert scene_res.exit_code == 0, scene_res.stdout

    res_scene_dry = runner.invoke(
        cli,
        [
            "screenshot",
            "--at",
            "0.5,1.0",
            "--out-dir",
            str(tmp_path / "fresh_scene_batch"),
            "--dry-run",
        ],
    )
    assert res_scene_dry.exit_code == 0, res_scene_dry.stdout
    scene_dry_data = json.loads(res_scene_dry.stdout)
    assert scene_dry_data["dry_run"] is True
    assert "hint" in scene_dry_data

    res_scene_bad_dry = runner.invoke(
        cli,
        [
            "screenshot",
            "--at",
            "0.5",
            "--out-dir",
            str(bad_out_dir),
            "--dry-run",
        ],
    )
    assert res_scene_bad_dry.exit_code == 1
    assert "ancestor" in json.loads(res_scene_bad_dry.stdout)["error"].lower()

    real_makedirs = os.makedirs

    def _deny_makedirs(path, *args, **kwargs):
        if "unwritable_scene_dir" in str(path):
            raise PermissionError("read-only filesystem")
        return real_makedirs(path, *args, **kwargs)

    monkeypatch.setattr("moviestar.cli.os.makedirs", _deny_makedirs)
    res_scene_perm = runner.invoke(
        cli,
        [
            "screenshot",
            "--at",
            "0.5",
            "--out-dir",
            str(tmp_path / "unwritable_scene_dir"),
        ],
    )
    assert res_scene_perm.exit_code == 1
    perm_data = json.loads(res_scene_perm.stdout)
    assert "Could not write screenshot" in perm_data["error"]
    assert "hint" in perm_data


def test_spatial_preset_ocr_caps_4k_to_max_read_width_and_preserves_ocr_error_code(
    tmp_path, monkeypatch
):
    import moviestar.spatial_inspection as si
    import moviestar.spatial_preset as sp
    import moviestar.ocr as ocr_mod

    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    with pytest.raises(ValueError, match="ancestor"):
        si._validate_image_destination(
            {"sources": []},
            blocker / "nested" / "shot.jpg",
            tmp_path,
            allow_missing_parent=True,
        )

    # Verify spatial_inspection.screenshot preserves OCRNotAvailableError code & hint.
    ws = tmp_path / "ws"
    (ws / "moviestar").mkdir(parents=True)
    monkeypatch.setattr("moviestar.cli.get_project_dir", lambda: ws / "moviestar")
    monkeypatch.setattr(
        si,
        "_render_image",
        lambda *a, **kw: (_ for _ in ()).throw(
            ocr_mod.OCRNotAvailableError(
                "missing tesseract", code="tesseract_not_found", hint="brew install tesseract"
            )
        ),
    )
    plan = {
        "spatial_spec": {"sources": []},
        "spatial_frame": {"scene_id": "s1", "sample_time_s": 0.5},
        "canvas": {"width": 1920, "height": 1080},
        "canvas_tuple": (1920, 1080),
        "scene_window": {"scene": "s1", "index": 0},
    }
    comp_plan = {"canvas": {"width": 1920, "height": 1080}, "composition_duration": 2.0}

    captured_err: dict = {}

    def _capture_exit(cmd, msg, hint, **extra):
        captured_err.update(cmd=cmd, msg=msg, hint=hint, **extra)
        raise SystemExit(1)

    monkeypatch.setattr("moviestar.cli._error_exit_with_hint", _capture_exit)
    with pytest.raises(SystemExit):
        si.screenshot(
            plan,
            comp_plan,
            output=tmp_path / "out.jpg",
            at_s=0.5,
            paths_only=True,
            platform=None,
            dry_run=False,
            ocr=True,
        )
    assert captured_err["code"] == "tesseract_not_found"
    assert captured_err["hint"] == "brew install tesseract"

    # Verify preset branch inside spatial_inspection.inspect_frames caps 4K (3840x2160)
    # preset frame OCR input to OCR_MAX_READ_WIDTH (1920px).
    ocr_widths: list[int] = []

    class _FakeBrowser:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_render_preset(_spec, _preset, _canvas, *, output_path, **_kwargs):
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=3840x2160:d=0.1",
                "-frames:v",
                "1",
                str(output_path),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _fake_run_ocr(image_path, **_kwargs):
        probe = run_ffprobe(str(image_path))
        vs = next(s for s in probe["streams"] if s["codec_type"] == "video")
        w, h = int(vs["width"]), int(vs["height"])
        ocr_widths.append(w)
        return {
            "engine": "tesseract",
            "engine_version": "5.5.0",
            "language": "eng",
            "source_dimensions": {"width": w, "height": h},
            "text": "",
            "blocks": [],
            "lines": [],
            "word_count": 0,
        }

    monkeypatch.setattr(si, "BrowserSession", _FakeBrowser)
    monkeypatch.setattr(sp, "render_preset_frame", _fake_render_preset)
    monkeypatch.setattr(ocr_mod, "run_ocr_on_image", _fake_run_ocr)
    monkeypatch.setattr("moviestar.cli._overlay_render_context", lambda *a, **kw: None)
    monkeypatch.setattr("moviestar.cli._instant_render_slots", lambda *a, **kw: [])

    emitted: list[str] = []
    monkeypatch.setattr("moviestar.cli.click.echo", lambda s: emitted.append(s))

    preset_frame_plan = {
        "scene": {"id": "p1"},
        "canvas": {"width": 3840, "height": 2160},
        "canvas_tuple": (3840, 2160),
        "scene_window": {"scene": "p1", "index": 0},
        "slots": [],
    }
    si.inspect_frames(
        {"sources": []},
        {"sources": []},
        {"canvas": {"width": 3840, "height": 2160}, "composition_duration": 2.0},
        [preset_frame_plan],
        [{"result_time": 0.5, "scene_local_time": 0.5, "sample_kind": "anchor"}],
        [preset_frame_plan],
        from_s=0.0,
        to_s=1.0,
        interval=0.5,
        width=640,
        paths_only=True,
        dry_run=False,
        ocr=True,
    )
    assert ocr_widths == [1920]
    out_json = json.loads(emitted[-1])
    assert out_json["ocr"]["read_width"] == 1920
    assert out_json["thumbnails"][0]["ocr"]["source_dimensions"]["width"] == 1920
