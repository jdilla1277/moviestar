"""End-to-end tests for multi-timestamp screenshot and OCR on screenshot + inspect."""

from __future__ import annotations

import json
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
