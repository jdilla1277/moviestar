"""Deterministic local/Cloud OCR powered by Tesseract + FFmpeg.

Uses zero additional Python dependencies:
- Tesseract CLI (`tesseract <image> stdout -l <lang> --psm 3 tsv`) for CPU OCR.
- FFmpeg `drawbox` via `-filter_script:v` for optional boxed/annotated images.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from moviestar.ffmpeg import (
    FFmpegNotFoundError,
    _command_with_filter_script,
    check_ffmpeg_available,
    run_ffprobe,
)

OCR_DEFAULT_LANGUAGE = "eng"
# Benchmark-verified reading resolution cap: 640px loses small (~18px) Zoom
# nameplates on 1080p footage, whereas 1920px achieves ~96% confidence in ~175ms.
OCR_MAX_READ_WIDTH = 1920
# Bounded batch size for multi-timestamp screenshot requests (3 MCP pages of 8).
SCREENSHOT_BATCH_MAX_TIMESTAMPS = 24
_MAX_DRAWBOX_FILTERS = 600


class OCRNotAvailableError(RuntimeError):
    """Raised when Tesseract or the requested language data is unavailable."""

    def __init__(self, message: str, *, code: str, hint: str) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


def _tesseract_install_hint() -> str:
    return (
        "Install Tesseract OCR with English data. "
        "macOS/Homebrew: 'brew install tesseract'. "
        "Ubuntu/Debian: 'sudo apt-get install tesseract-ocr tesseract-ocr-eng'. "
        "Then run 'moviestar doctor' to verify OCR readiness."
    )


def _language_install_hint(language: str) -> str:
    return (
        f"Install Tesseract language data for '{language}'. "
        f"Ubuntu/Debian: 'sudo apt-get install tesseract-ocr-{language}'. "
        "macOS/Homebrew: 'brew install tesseract-lang' (or 'brew install tesseract' for eng). "
        "Then run 'moviestar doctor' to verify OCR readiness."
    )


def _parse_tesseract_version(text: str) -> str | None:
    first_line = (text.strip().splitlines() or [""])[0].strip()
    match = re.search(r"tesseract\s+v?([0-9][^\s]*)", first_line, re.IGNORECASE)
    if match:
        return match.group(1)
    return first_line or None


def _parse_tesseract_languages(text: str) -> list[str]:
    langs: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("list of available languages"):
            continue
        langs.append(stripped)
    return sorted(set(langs))


def ocr_capability_report(language: str = OCR_DEFAULT_LANGUAGE) -> dict[str, Any]:
    """Probe local Tesseract binary, version, and available language packs."""
    binary = shutil.which("tesseract")
    if not binary:
        return {
            "engine": "tesseract",
            "available": False,
            "path": None,
            "version": None,
            "languages": None,
            "default_language": language,
            "default_language_available": False,
            "code": "tesseract_not_found",
            "hint": _tesseract_install_hint(),
        }

    version: str | None = None
    try:
        ver_proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        version = _parse_tesseract_version(ver_proc.stdout or ver_proc.stderr)
    except (OSError, subprocess.SubprocessError):
        version = None

    languages: list[str] | None = None
    try:
        lang_proc = subprocess.run(
            [binary, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if lang_proc.returncode == 0:
            languages = _parse_tesseract_languages(
                (lang_proc.stdout or "") + "\n" + (lang_proc.stderr or "")
            )
    except (OSError, subprocess.SubprocessError):
        languages = None

    lang_ok = languages is not None and language in languages
    report: dict[str, Any] = {
        "engine": "tesseract",
        "available": lang_ok,
        "path": binary,
        "version": version,
        "languages": languages,
        "default_language": language,
        "default_language_available": lang_ok,
    }
    if not lang_ok:
        report["code"] = "ocr_language_not_found"
        report["hint"] = _language_install_hint(language)
    return report


def check_ocr_available(language: str = OCR_DEFAULT_LANGUAGE) -> dict[str, Any]:
    """Verify Tesseract and the requested language pack are ready; raise otherwise."""
    report = ocr_capability_report(language)
    if not report["available"]:
        code = report.get("code") or "tesseract_not_found"
        if code == "tesseract_not_found":
            msg = "Tesseract OCR binary ('tesseract') not found on PATH."
        else:
            msg = (
                f"Tesseract OCR is installed ({report.get('path')}), "
                f"but language data '{language}' is not available."
            )
        raise OCRNotAvailableError(msg, code=code, hint=report["hint"])
    return report


def _clamp01(value: float) -> float:
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return round(value, 6)


def _normalize_box(
    left: float, top: float, width: float, height: float, img_w: int, img_h: int
) -> dict[str, float]:
    x0 = _clamp01(left / img_w)
    y0 = _clamp01(top / img_h)
    x1 = _clamp01((left + max(0.0, width)) / img_w)
    y1 = _clamp01((top + max(0.0, height)) / img_h)
    return {
        "x": x0,
        "y": y0,
        "width": round(max(0.0, x1 - x0), 6),
        "height": round(max(0.0, y1 - y0), 6),
    }


def _union_boxes(boxes: list[dict[str, float]]) -> dict[str, float]:
    x0 = min(b["x"] for b in boxes)
    y0 = min(b["y"] for b in boxes)
    x1 = max(b["x"] + b["width"] for b in boxes)
    y1 = max(b["y"] + b["height"] for b in boxes)
    return {
        "x": round(x0, 6),
        "y": round(y0, 6),
        "width": round(max(0.0, x1 - x0), 6),
        "height": round(max(0.0, y1 - y0), 6),
    }


def parse_tesseract_tsv(
    tsv_text: str,
    image_width: int,
    image_height: int,
    *,
    language: str = OCR_DEFAULT_LANGUAGE,
    engine_version: str | None = None,
) -> dict[str, Any]:
    """Parse Tesseract TSV output into grouped blocks, lines, words, and normalized boxes."""
    if image_width <= 0 or image_height <= 0:
        raise ValueError(
            f"Image dimensions must be positive, got {image_width}x{image_height}"
        )

    grouped_blocks: dict[tuple[int, int], dict[tuple[int, int], list[dict[str, Any]]]] = {}
    # Tesseract TSV does not CSV-escape literal quotes (e.g. "Public Comment", 6" Main).
    reader = csv.DictReader(
        io.StringIO(tsv_text), delimiter="\t", quoting=csv.QUOTE_NONE
    )
    for row in reader:
        try:
            level = int(row.get("level") or 0)
        except ValueError:
            continue
        if level != 5:
            continue
        raw_text = (row.get("text") or "").strip()
        if not raw_text:
            continue
        try:
            conf = float(row.get("conf") or -1.0)
            left = float(row.get("left") or 0.0)
            top = float(row.get("top") or 0.0)
            width = float(row.get("width") or 0.0)
            height = float(row.get("height") or 0.0)
            page_num = int(row.get("page_num") or 1)
            block_num = int(row.get("block_num") or 0)
            par_num = int(row.get("par_num") or 0)
            line_num = int(row.get("line_num") or 0)
        except ValueError:
            continue
        if conf < 0:
            continue

        word_entry = {
            "text": raw_text,
            "confidence": round(max(0.0, min(1.0, conf / 100.0)), 4),
            "box": _normalize_box(left, top, width, height, image_width, image_height),
        }
        block_key = (page_num, block_num)
        line_key = (par_num, line_num)
        grouped_blocks.setdefault(block_key, {}).setdefault(line_key, []).append(
            word_entry
        )

    blocks_out: list[dict[str, Any]] = []
    flat_lines: list[dict[str, Any]] = []
    total_words = 0

    for block_key in sorted(grouped_blocks):
        lines_map = grouped_blocks[block_key]
        block_lines: list[dict[str, Any]] = []
        block_word_confs: list[float] = []
        for line_key in sorted(lines_map):
            words = lines_map[line_key]
            total_words += len(words)
            confs = [w["confidence"] for w in words]
            block_word_confs.extend(confs)
            line_entry = {
                "text": " ".join(w["text"] for w in words),
                "confidence": round(sum(confs) / len(confs), 4),
                "box": _union_boxes([w["box"] for w in words]),
                "words": words,
            }
            block_lines.append(line_entry)
            flat_lines.append(line_entry)

        blocks_out.append(
            {
                "text": "\n".join(line["text"] for line in block_lines),
                "confidence": round(sum(block_word_confs) / len(block_word_confs), 4),
                "box": _union_boxes([line["box"] for line in block_lines]),
                "lines": block_lines,
            }
        )

    return {
        "engine": "tesseract",
        "engine_version": engine_version,
        "language": language,
        "source_dimensions": {"width": int(image_width), "height": int(image_height)},
        "text": "\n\n".join(block["text"] for block in blocks_out),
        "blocks": blocks_out,
        "lines": flat_lines,
        "word_count": total_words,
    }


def _probe_image_dimensions(image_path: str | Path) -> tuple[int, int]:
    data = run_ffprobe(str(image_path))
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video":
            w = int(stream.get("width") or 0)
            h = int(stream.get("height") or 0)
            if w > 0 and h > 0:
                return w, h
    raise RuntimeError(f"Could not determine image dimensions for OCR: {image_path}")


def run_ocr_on_image(
    image_path: str | Path,
    *,
    language: str = OCR_DEFAULT_LANGUAGE,
    image_dimensions: tuple[int, int] | None = None,
    capability_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run Tesseract OCR on an image file and return structured lines/blocks/words."""
    if (
        isinstance(capability_report, dict)
        and capability_report.get("available") is True
        and (
            (
                isinstance(capability_report.get("languages"), list)
                and language in capability_report["languages"]
            )
            or (
                capability_report.get("languages") is None
                and capability_report.get("default_language", OCR_DEFAULT_LANGUAGE)
                == language
            )
        )
    ):
        report = capability_report
    else:
        report = check_ocr_available(language)
    binary = report.get("path") or "tesseract"
    path_str = str(image_path)
    if not os.path.exists(path_str):
        raise FileNotFoundError(f"OCR image not found: {path_str}")

    if image_dimensions is None:
        width, height = _probe_image_dimensions(path_str)
    else:
        width, height = image_dimensions

    proc = subprocess.run(
        [binary, path_str, "stdout", "-l", language, "--psm", "3", "tsv"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Tesseract OCR failed (exit {proc.returncode}): {err}")

    return parse_tesseract_tsv(
        proc.stdout,
        width,
        height,
        language=language,
        engine_version=report.get("version"),
    )


def render_ocr_boxed_image(
    input_path: str | Path,
    output_path: str | Path,
    ocr_result: dict[str, Any],
    *,
    target_dimensions: tuple[int, int] | None = None,
) -> None:
    """Draw normalized OCR line and word boxes onto an image using FFmpeg drawbox.

    Supports in-place updates safely (when input_path == output_path).
    When no text was recognized, preserves the clean image without error.
    """
    src = Path(input_path)
    dst = Path(output_path)
    if not src.exists():
        raise FileNotFoundError(f"Image not found for boxed rendering: {src}")

    lines = ocr_result.get("lines") or []
    if not lines:
        if src.resolve() != dst.resolve():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        return

    check_ffmpeg_available()
    if target_dimensions is None:
        width, height = _probe_image_dimensions(src)
    else:
        width, height = target_dimensions

    thickness = 2 if width >= 960 else 1
    filters: list[str] = []
    for line in lines:
        lb = line["box"]
        lx = max(0, min(width - 1, int(round(lb["x"] * width))))
        ly = max(0, min(height - 1, int(round(lb["y"] * height))))
        lw = max(2, min(width - lx, int(round(lb["width"] * width))))
        lh = max(2, min(height - ly, int(round(lb["height"] * height))))
        filters.append(
            f"drawbox=x={lx}:y={ly}:w={lw}:h={lh}:color=yellow@0.9:t={thickness}"
        )
        for word in line.get("words") or []:
            if len(filters) >= _MAX_DRAWBOX_FILTERS:
                break
            wb = word["box"]
            wx = max(0, min(width - 1, int(round(wb["x"] * width))))
            wy = max(0, min(height - 1, int(round(wb["y"] * height))))
            ww = max(2, min(width - wx, int(round(wb["width"] * width))))
            wh = max(2, min(height - wy, int(round(wb["height"] * height))))
            filters.append(
                f"drawbox=x={wx}:y={wy}:w={ww}:h={wh}:color=cyan@0.75:t=1"
            )
        if len(filters) >= _MAX_DRAWBOX_FILTERS:
            break

    dst.parent.mkdir(parents=True, exist_ok=True)
    suffix = dst.suffix or ".jpg"
    fd, tmp_out = tempfile.mkstemp(
        prefix=".ocr_boxed_", suffix=suffix, dir=str(dst.parent)
    )
    os.close(fd)
    try:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-filter_complex",
            ",".join(filters),
            "-frames:v",
            "1",
        ]
        if suffix.lower() in {".jpg", ".jpeg"}:
            cmd += ["-q:v", "2"]
        cmd.append(tmp_out)

        with _command_with_filter_script(cmd) as exec_cmd:
            proc = subprocess.run(exec_cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(
                f"FFmpeg boxed OCR overlay failed: {(proc.stderr or '').strip()}"
            )
        os.replace(tmp_out, str(dst))
    except FFmpegNotFoundError:
        raise
    finally:
        if os.path.exists(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass


def scale_image_to_width(
    input_path: str | Path, output_path: str | Path, scale_width: int
) -> None:
    """Downscale a single extracted image to ``scale_width`` preserving aspect ratio."""
    check_ffmpeg_available()
    src = Path(input_path)
    dst = Path(output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    suffix = dst.suffix or ".jpg"
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src),
        "-vf",
        f"scale='min({scale_width},iw)':-1",
        "-frames:v",
        "1",
    ]
    if suffix.lower() in {".jpg", ".jpeg"}:
        cmd += ["-q:v", "2"]
    cmd.append(str(dst))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"FFmpeg thumbnail scale failed: {(proc.stderr or '').strip()}"
        )
