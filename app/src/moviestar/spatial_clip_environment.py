"""Process and renderer identity for spatial x264 revision planning."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
from sys import platform
from time import perf_counter

from moviestar.ffmpeg import _h264_video_args
from moviestar.fonts import bundled_font_dir, project_font_dir, user_font_dir
from moviestar.json_identity import canonical_digest
from moviestar.native_caption_reuse import (
    MAX_FILES, _coretext_fonts, _font_dependencies, file_stamp,
)
from moviestar.spatial_layout import _chrome_path


def _cpu_allocation():
    # x264 uses automatic threading. A different affinity can change the
    # bitstream even with identical frames and otherwise identical arguments.
    logical = os.cpu_count()
    if not logical:
        return None
    if hasattr(os, "sched_getaffinity"):
        return logical, sorted(os.sched_getaffinity(0))
    if platform == "darwin":
        return logical, logical
    return None


def _tool_paths():
    tools = {name: shutil.which(name) for name in ("node", "ffmpeg", "ffprobe")}
    tools["chrome"] = _chrome_path()
    if not all(tools.values()):
        raise ValueError("Incomplete spatial toolchain")
    return {name: Path(path) for name, path in tools.items()}


def _version(path: Path, flag: str) -> str:
    version = subprocess.run(
        [str(path), flag], capture_output=True, text=True, check=True, timeout=5,
    ).stdout.strip()
    if not version:
        raise ValueError("Missing renderer version")
    return version


def _x264_version(ffmpeg: Path) -> str:
    # ffmpeg -version reports libavcodec but not the linked x264 build.
    # Request a global header to get its build string without encoding frames.
    result = subprocess.run(
        [str(ffmpeg), "-nostdin", "-hide_banner", "-f", "lavfi", "-i", "color=s=16x16",
         "-frames:v", "0", "-c:v", "libx264", "-flags", "+global_header", "-f", "null", "-"],
        capture_output=True, text=True, check=True, timeout=5,
    )
    for line in result.stderr.splitlines():
        # Discard the process-specific log address and encoder settings.
        build, separator, _ = line.partition("264 - core ")[2].partition(" - ")
        if build and separator:
            return build
    raise ValueError("Missing x264 build identity")


def _font_paths(project_dir):
    if platform == "darwin":
        # Chromium uses CoreText even when no Fontconfig CLI is installed.
        paths = set(_coretext_fonts())
    elif platform.startswith("linux"):
        # Allow cold Fontconfig startup beyond the interactive preview budget.
        paths = _font_dependencies([], deadline=perf_counter() + 5.0)
    else:
        raise ValueError("Unknown system font provider")
    if not paths:
        raise ValueError("Empty system font inventory")
    for root in (bundled_font_dir(), user_font_dir(), project_font_dir(project_dir)):
        if root and root.is_dir():
            paths.add(root)
            for path in root.rglob("*"):
                paths.add(path)
                if len(paths) > MAX_FILES:
                    raise ValueError("Font inventory too large")
    return paths


def renderer_fingerprint(project_dir: Path, *, preset: bool = False) -> str | None:
    """Sample once per export and recheck before publishing cached work.

    Inventory stamps include resolved path, inode, size, mtime and ctime.
    The clip key additionally hashes the contents of referenced media.
    """
    try:
        cpu = _cpu_allocation()
        if not cpu:
            return None
        import av
        if preset:
            # Presets use FFmpeg for pixels and PyAV for clip verification.
            tools = {name: Path(shutil.which(name) or "") for name in ("ffmpeg", "ffprobe")}
            if not all(path.is_file() for path in tools.values()):
                return None
            numpy_version = None
        else:
            import numpy
            numpy_version = numpy.__version__
            tools = _tool_paths()
        # Wrapper executables can stay unchanged across runtime upgrades.
        with ThreadPoolExecutor(max_workers=3) as pool:
            chrome = None if preset else pool.submit(_version, tools["chrome"], "--version")
            ffmpeg = pool.submit(_version, tools["ffmpeg"], "-version")
            x264 = pool.submit(_x264_version, tools["ffmpeg"])
            files = _font_paths(project_dir)
            versions = {"chrome": chrome.result() if chrome else None, "ffmpeg": ffmpeg.result(), "x264": x264.result()}
        files.update(p for p in Path(__file__).parent.iterdir() if p.suffix in {".py", ".mjs"})
        return canonical_digest({
            "cpu": cpu,
            "platform": tuple(os.uname()),
            "python": sys.version,
            "media": (av.__version__, av.library_versions, numpy_version),
            # Preset keys already include the exact per-scene FFmpeg command.
            "encoder": "preset" if preset else [*_h264_video_args(False, "x264"), "-bf", "0"],
            "tools": {name: file_stamp(path) for name, path in tools.items()},
            "versions": versions,
            "files": [file_stamp(path) for path in sorted(files)],
            "env": {key: value for key, value in os.environ.items()
                    if key.startswith(("FONTCONFIG_", "FC_", "LC_", "DYLD_", "LD_", "XDG_"))
                    or key in {"LANG", "HOME", "FREETYPE_PROPERTIES", "NODE_OPTIONS",
                               "MOVIESTAR_CHROME_NO_SANDBOX"}},
        })
    except (ImportError, AttributeError, OSError, ValueError, subprocess.SubprocessError):
        return None
