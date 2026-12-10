"""Tests for core OCR extraction, TSV parsing, boxed annotation, and doctor readiness."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

import moviestar.cli as cli_mod
from moviestar.cli import cli
from moviestar.ocr import (
    OCR_DEFAULT_LANGUAGE,
    OCR_MAX_READ_WIDTH,
    OCRNotAvailableError,
    check_ocr_available,
    ocr_capability_report,
    parse_tesseract_tsv,
    render_ocr_boxed_image,
    run_ocr_on_image,
)

SAMPLE_TSV = "\n".join(
    [
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
        "1\t1\t0\t0\t0\t0\t0\t0\t1920\t1080\t-1\t",
        "2\t1\t1\t0\t0\t0\t120\t860\t720\t120\t-1\t",
        "3\t1\t1\t1\t0\t0\t120\t860\t720\t120\t-1\t",
        "4\t1\t1\t1\t1\t0\t150\t878\t240\t42\t-1\t",
        "5\t1\t1\t1\t1\t1\t150\t878\t100\t42\t96.0\tDana",
        "5\t1\t1\t1\t1\t2\t260\t878\t130\t42\t94.0\tReyes",
        "4\t1\t1\t1\t2\t0\t150\t932\t300\t28\t-1\t",
        "5\t1\t1\t1\t2\t1\t150\t932\t90\t28\t95.0\tCity",
        "5\t1\t1\t1\t2\t2\t250\t932\t200\t28\t91.0\tEngineer",
        "5\t1\t2\t1\t1\t1\t30\t500\t120\t20\t88.0\tZoom",
    ]
)

EMPTY_TSV = "\n".join(
    [
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
        "1\t1\t0\t0\t0\t0\t0\t0\t1920\t1080\t-1\t",
        "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t-1\t   ",
    ]
)


class TestParseTesseractTSV:
    def test_groups_blocks_lines_and_normalizes_boxes(self):
        parsed = parse_tesseract_tsv(
            SAMPLE_TSV, 1920, 1080, language="eng", engine_version="5.5.3"
        )
        assert parsed["engine"] == "tesseract"
        assert parsed["engine_version"] == "5.5.3"
        assert parsed["language"] == "eng"
        assert parsed["source_dimensions"] == {"width": 1920, "height": 1080}
        assert parsed["word_count"] == 5
        assert len(parsed["blocks"]) == 2
        assert len(parsed["lines"]) == 3

        first_line = parsed["blocks"][0]["lines"][0]
        assert first_line["text"] == "Dana Reyes"
        assert first_line["confidence"] == pytest.approx(0.95, abs=1e-4)
        assert [w["text"] for w in first_line["words"]] == ["Dana", "Reyes"]

        dana_box = first_line["words"][0]["box"]
        assert dana_box["x"] == pytest.approx(150 / 1920, abs=1e-5)
        assert dana_box["y"] == pytest.approx(878 / 1080, abs=1e-5)
        assert dana_box["width"] == pytest.approx(100 / 1920, abs=1e-5)
        assert dana_box["height"] == pytest.approx(42 / 1080, abs=1e-5)
        for coord in dana_box.values():
            assert 0.0 <= coord <= 1.0

        # Line box unions both words: x=150..390 (width=240)
        assert first_line["box"]["x"] == pytest.approx(150 / 1920, abs=1e-5)
        assert first_line["box"]["width"] == pytest.approx(240 / 1920, abs=1e-5)

        assert parsed["blocks"][0]["text"] == "Dana Reyes\nCity Engineer"
        assert parsed["blocks"][1]["text"] == "Zoom"
        assert parsed["text"] == "Dana Reyes\nCity Engineer\n\nZoom"

    def test_quoted_text_in_tsv_does_not_swallow_subsequent_rows(self):
        quoted_tsv = "\n".join(
            [
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
                "5\t1\t1\t1\t1\t1\t100\t200\t120\t40\t95.0\t\"Public",
                "5\t1\t1\t1\t1\t2\t230\t200\t150\t40\t94.0\tComment\"",
                "5\t1\t1\t1\t2\t1\t100\t260\t60\t40\t91.0\t6\"",
                "5\t1\t1\t1\t2\t2\t170\t260\t90\t40\t93.0\tMain",
            ]
        )
        parsed = parse_tesseract_tsv(quoted_tsv, 1920, 1080)
        assert parsed["word_count"] == 4
        assert [line["text"] for line in parsed["lines"]] == [
            '"Public Comment"',
            '6" Main',
        ]
        assert "\t" not in parsed["text"]

    def test_blank_frame_returns_clean_empty_structure(self):
        parsed = parse_tesseract_tsv(EMPTY_TSV, 1920, 1080)
        assert parsed["text"] == ""
        assert parsed["blocks"] == []
        assert parsed["lines"] == []
        assert parsed["word_count"] == 0
        assert parsed["source_dimensions"] == {"width": 1920, "height": 1080}


class TestOCRCapabilityAndPreflight:
    def test_missing_tesseract_binary_reports_actionable_error(self, monkeypatch):
        monkeypatch.setattr("moviestar.ocr.shutil.which", lambda name: None)
        report = ocr_capability_report()
        assert report["available"] is False
        assert report["engine"] == "tesseract"
        assert report["code"] == "tesseract_not_found"
        assert "brew install tesseract" in report["hint"]

        with pytest.raises(OCRNotAvailableError) as exc_info:
            check_ocr_available()
        assert exc_info.value.code == "tesseract_not_found"
        assert "tesseract" in exc_info.value.hint.lower()

    def test_missing_language_pack_reports_language_error(self, monkeypatch):
        monkeypatch.setattr("moviestar.ocr.shutil.which", lambda name: "/usr/bin/tesseract")

        def fake_run(cmd, **kwargs):
            if "--version" in cmd:
                return subprocess.CompletedProcess(cmd, 0, "tesseract 5.5.0\n", "")
            if "--list-langs" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0, "List of available languages in \"/share/\" (1):\nosd\n", ""
                )
            raise AssertionError(f"unexpected cmd: {cmd}")

        monkeypatch.setattr("moviestar.ocr.subprocess.run", fake_run)
        report = ocr_capability_report("eng")
        assert report["available"] is False
        assert report["default_language_available"] is False
        assert report["code"] == "ocr_language_not_found"
        assert "eng" in report["hint"]

        with pytest.raises(OCRNotAvailableError) as exc_info:
            check_ocr_available("eng")
        assert exc_info.value.code == "ocr_language_not_found"


class TestDoctorOCRReadiness:
    def test_doctor_reports_ocr_section_without_degrading_ready_status(
        self, monkeypatch
    ):
        monkeypatch.setattr(
            "moviestar.spatial_ffmpeg_health.probe_spatial_encoding",
            lambda encoder: {"status": "passed", "encoder": encoder, "stages": []},
        )
        monkeypatch.setattr(
            cli_mod,
            "ffmpeg_capability_report",
            lambda: {
                "ffmpeg": {"available": True, "path": "/usr/bin/ffmpeg", "version": "7.1"},
                "ffprobe": {"available": True, "path": "/usr/bin/ffprobe", "version": "7.1"},
                "filters": ["alphamerge", "ass", "drawtext", "geq", "scale"],
                "encoders": ["aac", "libx264"],
                "probe_errors": [],
            },
        )
        monkeypatch.setattr(
            cli_mod,
            "ocr_capability_report",
            lambda: {
                "engine": "tesseract",
                "available": False,
                "path": None,
                "version": None,
                "languages": None,
                "default_language": OCR_DEFAULT_LANGUAGE,
                "default_language_available": False,
                "code": "tesseract_not_found",
                "hint": "Install Tesseract (macOS: brew install tesseract).",
            },
        )
        runner = CliRunner()
        result = runner.invoke(cli, ["doctor"])
        assert result.exit_code == 0, result.stdout
        data = json.loads(result.stdout)
        # OCR is opt-in, so missing Tesseract does not degrade FFmpeg readiness.
        assert data["status"] == "ready"
        assert data["ocr"]["engine"] == "tesseract"
        assert data["ocr"]["available"] is False
        assert data["ocr"]["code"] == "tesseract_not_found"


@pytest.mark.skipif(
    not ocr_capability_report()["available"],
    reason="Tesseract with eng language data is required for live OCR tests",
)
class TestLiveOCRAndBoxedRendering:
    def _make_meeting_frame(self, path: Path, *, mode: str) -> None:
        font = Path(__file__).resolve().parents[1] / "src" / "moviestar" / "fonts" / "Inter-Regular.ttf"
        if mode == "zoom":
            vf = (
                "drawbox=x=20:y=495:w=260:h=34:color=black@0.8:t=fill,"
                f"drawtext=fontfile={font}:text='Dana Reyes (Zoom)':x=30:y=503:fontsize=18:fontcolor=white"
            )
        elif mode == "lower_third":
            vf = (
                "drawbox=x=120:y=860:w=720:h=120:color=0x0b2545@0.92:t=fill,"
                f"drawtext=fontfile={font}:text='Dana Reyes':x=150:y=878:fontsize=42:fontcolor=white,"
                f"drawtext=fontfile={font}:text='City Engineer':x=150:y=932:fontsize=26:fontcolor=white"
            )
        else:
            vf = None

        cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=0x1e2430:s=1920x1080:d=1"]
        if vf:
            cmd += ["-vf", vf]
        cmd += ["-frames:v", "1", "-q:v", "2", str(path)]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_reads_small_zoom_label_and_draws_boxed_image(self, tmp_path):
        frame = tmp_path / "zoom.jpg"
        self._make_meeting_frame(frame, mode="zoom")

        ocr = run_ocr_on_image(frame)
        assert "Dana" in ocr["text"]
        assert "Reyes" in ocr["text"]
        assert ocr["word_count"] >= 2
        assert ocr["source_dimensions"] == {"width": 1920, "height": 1080}

        boxed = tmp_path / "zoom_boxed.jpg"
        render_ocr_boxed_image(frame, boxed, ocr)
        assert boxed.exists()
        assert boxed.read_bytes() != frame.read_bytes()

    def test_blank_frame_returns_empty_ocr_and_boxed_preserves_image(self, tmp_path):
        frame = tmp_path / "blank.jpg"
        self._make_meeting_frame(frame, mode="blank")

        ocr = run_ocr_on_image(frame)
        assert ocr["text"] == ""
        assert ocr["blocks"] == []
        assert ocr["lines"] == []
        assert ocr["word_count"] == 0

        boxed = tmp_path / "blank_boxed.jpg"
        render_ocr_boxed_image(frame, boxed, ocr)
        assert boxed.exists()
        assert boxed.stat().st_size > 0


def test_run_ocr_on_image_validates_capability_report_availability_and_language(
    monkeypatch, tmp_path
):
    img = tmp_path / "frame.jpg"
    img.write_bytes(b"\xff\xd8\xff\xd9")

    # Passing an unavailable capability_report must raise OCRNotAvailableError,
    # not bypass check_ocr_available and fail with FileNotFoundError.
    monkeypatch.setattr("moviestar.ocr.shutil.which", lambda _: None)
    unavailable_report = ocr_capability_report("eng")
    assert unavailable_report["available"] is False
    with pytest.raises(OCRNotAvailableError) as exc_info:
        run_ocr_on_image(img, capability_report=unavailable_report)
    assert exc_info.value.code == "tesseract_not_found"

    # Passing a report probed only for "eng" alongside language="fra" must
    # re-validate "fra" via check_ocr_available and raise ocr_language_not_found.
    monkeypatch.setattr("moviestar.ocr.shutil.which", lambda _: "/usr/bin/tesseract")

    class _FakeProc:
        def __init__(self, stdout: str, rc: int = 0) -> None:
            self.stdout = stdout
            self.stderr = ""
            self.returncode = rc

    def _fake_run(cmd, **_kwargs):
        if "--version" in cmd:
            return _FakeProc("tesseract 5.5.0\n")
        if "--list-langs" in cmd:
            return _FakeProc("List of available languages in \"/usr/share/\" (1):\neng\n")
        raise AssertionError(f"Unexpected subprocess call: {cmd}")

    monkeypatch.setattr("moviestar.ocr.subprocess.run", _fake_run)
    eng_report = ocr_capability_report("eng")
    assert eng_report["available"] is True
    with pytest.raises(OCRNotAvailableError) as lang_exc:
        run_ocr_on_image(img, language="fra", capability_report=eng_report)
    assert lang_exc.value.code == "ocr_language_not_found"
