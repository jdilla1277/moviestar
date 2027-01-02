"""FFmpeg / ffprobe subprocess helpers.

All FFmpeg interaction goes through subprocess. The full argv is returned
to callers so they can surface it in verbose JSON output (tradeoff #2 —
agents can copy the command and reproduce manually).
"""

from __future__ import annotations

import bisect
from array import array
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from moviestar.render_profiles import REVIEW_VIDEO_FILTER, review_video_args


class FFmpegNotFoundError(RuntimeError):
    """Raised when ffmpeg/ffprobe is not on PATH."""


class FFmpegCapabilityError(RuntimeError):
    """Raised when installed FFmpeg lacks a required build capability."""

    def __init__(self, code: str, message: str, hint: str) -> None:
        super().__init__(message)
        self.code = code
        self.hint = hint


def check_ffmpeg_available() -> None:
    """Raise FFmpegNotFoundError if ffprobe is not on PATH."""
    if shutil.which("ffprobe") is None:
        raise FFmpegNotFoundError(
            "ffprobe not found on PATH. Install FFmpeg: brew install ffmpeg"
        )
    if shutil.which("ffmpeg") is None:
        raise FFmpegNotFoundError(
            "ffmpeg not found on PATH. Install FFmpeg: brew install ffmpeg"
        )


def build_ffmpeg_filters_command() -> list[str]:
    """Return the argv used to list the filters compiled into FFmpeg."""
    return ["ffmpeg", "-hide_banner", "-filters"]


def build_ffmpeg_encoders_command() -> list[str]:
    """Return the argv used to list the encoders compiled into FFmpeg."""
    return ["ffmpeg", "-hide_banner", "-encoders"]


def probe_video_encoders() -> set[str]:
    """Read the advertised encoders once, without decoding or encoding media."""
    try:
        result = subprocess.run(
            build_ffmpeg_encoders_command(), capture_output=True, text=True,
            timeout=15,
        )
        if result.returncode != 0:
            raise RuntimeError(_failure_message("ffmpeg", result))
        return _parse_ffmpeg_encoder_names(result.stdout)
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        raise FFmpegCapabilityError(
            "ffmpeg_capability_probe_failed",
            f"Could not list FFmpeg video encoders: {exc}",
            "Check that 'ffmpeg -hide_banner -encoders' succeeds, then run "
            "'moviestar doctor'. No encoder was selected.",
        ) from exc


def select_video_encoder(
    requested: str, encoders: set[str] | list[str], *, platform: str | None = None,
) -> str:
    """Pure selection from advertised capabilities; never initialize hardware."""
    platform = sys.platform if platform is None else platform
    if requested not in {"auto", "x264", "videotoolbox"}:
        raise ValueError(f"Unknown video encoder: {requested}")
    if requested in {"auto", "x264"} and "libx264" in encoders:
        return "x264"
    if requested == "x264":
        raise missing_capability_error("libx264")
    if platform == "darwin" and "h264_videotoolbox" in encoders:
        return "videotoolbox"
    if requested == "videotoolbox":
        if platform != "darwin":
            code = "ffmpeg_videotoolbox_unsupported_platform"
            message = "VideoToolbox video encoding requires macOS."
        else:
            code = "ffmpeg_missing_videotoolbox_encoder"
            message = "FFmpeg does not advertise the h264_videotoolbox encoder."
    else:
        code = "ffmpeg_no_supported_h264_encoder"
        message = "FFmpeg has no supported H.264 encoder on this platform."
    raise FFmpegCapabilityError(
        code, message,
        "Install FFmpeg with libx264, or h264_videotoolbox on macOS. "
        "Run 'moviestar doctor' to inspect capabilities; an explicit encoder "
        "choice is never substituted.",
    )


def resolve_video_encoder(requested: str, *, reencode: bool = True) -> str | None:
    """Resolve one invocation after its actual render mode is known."""
    if not reencode:
        if requested != "auto":
            raise FFmpegCapabilityError(
                "video_encoder_requires_reencode",
                "An explicit video encoder cannot be used with stream-copy.",
                "Drop --fast (clip/export), add --precise (watch), or use "
                "--video-encoder auto to retain stream-copy.",
            )
        return None
    return select_video_encoder(requested, probe_video_encoders())


# Issue #358: the single catalog behind 'moviestar doctor' and the
# author-time/render preflights. Each entry maps one FFmpeg build
# capability to a stable code, the Moviestar features it gates, and a
# platform-specific remediation. Codes are part of the agent contract —
# never rename one that has shipped.
FFMPEG_FEATURE_REQUIREMENTS: tuple[dict, ...] = (
    {
        "capability": "drawtext",
        "kind": "filter",
        "code": "ffmpeg_missing_drawtext_filter",
        "message": (
            "FFmpeg is missing the 'drawtext' filter required for "
            "legacy burned-in text (spatial text is painted by Chrome)."
        ),
        "blocks": [
            "legacy preset overlay/title burn-in on composition export, screenshot, "
            "watch, and inspect",
            "legacy caption burn-in (not Chrome-painted spatial captions)",
            "social-platform screenshot reference masks",
            "storyboard timecode labels (the sheet renders unlabeled "
            "with a warning)",
        ],
        "hint": (
            "Select an FFmpeg build compiled with libfreetype/libharfbuzz "
            "and confirm 'ffmpeg -filters' lists 'drawtext'. Reinstalling "
            "the same Homebrew formula does not guarantee filter support. "
            "Chrome-painted spatial text does not require drawtext."
        ),
    },
    {
        "capability": "ass",
        "kind": "filter",
        "code": "ffmpeg_missing_ass_filter",
        "message": (
            "FFmpeg is missing the 'ass' filter required for legacy spoken-word "
            "caption burn-in (not Chrome-painted spatial highlighting)."
        ),
        "blocks": [
            "legacy captions generate --highlight spoken-word (burned-in "
            "spoken-word highlighting)",
            "legacy overlays carrying a highlight block",
        ],
        "hint": (
            "Select an FFmpeg build compiled with libass and confirm "
            "'ffmpeg -filters' lists 'ass'. Reinstalling the same Homebrew "
            "formula does not guarantee filter support. Chrome-painted "
            "spatial spoken-word highlighting does not require libass."
        ),
    },
    {
        "capability": "alphamerge",
        "kind": "filter",
        "code": "ffmpeg_missing_alphamerge_filter",
        "message": (
            "FFmpeg is missing the 'alphamerge' filter required for "
            "shaped picture-in-picture insets."
        ),
        "blocks": [
            "circle and rounded slot shapes on export, screenshot, "
            "watch, and inspect",
        ],
        "hint": (
            "Install a full FFmpeg build (macOS/Homebrew: brew "
            "reinstall ffmpeg) and confirm 'ffmpeg -filters' lists "
            "'alphamerge'."
        ),
    },
    {
        "capability": "geq",
        "kind": "filter",
        "code": "ffmpeg_missing_geq_filter",
        "message": (
            "FFmpeg is missing the 'geq' filter required to draw slot "
            "shape masks."
        ),
        "blocks": [
            "circle and rounded slot shapes (mask generation)",
        ],
        "hint": (
            "Install a full FFmpeg build (macOS/Homebrew: brew "
            "reinstall ffmpeg) and confirm 'ffmpeg -filters' lists "
            "'geq'."
        ),
    },
    {
        "capability": "libx264",
        "kind": "encoder",
        "code": "ffmpeg_missing_libx264_encoder",
        "message": (
            "FFmpeg is missing the 'libx264' encoder required for "
            "explicit x264 video output."
        ),
        "blocks": [
            "explicit x264 export, clip, batch, and watch video re-encoding",
        ],
        "hint": (
            "Install an FFmpeg build with libx264 enabled (macOS/"
            "Homebrew: brew reinstall ffmpeg) and confirm "
            "'ffmpeg -encoders' lists 'libx264'."
        ),
    },
    {
        "capability": "h264_videotoolbox",
        "kind": "encoder",
        "code": "ffmpeg_missing_videotoolbox_encoder",
        "message": "FFmpeg is missing the macOS VideoToolbox H.264 encoder.",
        "blocks": ["explicit VideoToolbox export, clip, batch, and watch re-encoding"],
        "hint": "On macOS, install FFmpeg with h264_videotoolbox support. "
                "Other platforms can use libx264. Run 'moviestar doctor'.",
    },
    {
        "capability": "aac",
        "kind": "encoder",
        "code": "ffmpeg_missing_aac_encoder",
        "message": (
            "FFmpeg is missing the 'aac' encoder required for "
            "re-encoded audio output."
        ),
        "blocks": [
            "export audio encoding and audio mixing",
        ],
        "hint": (
            "Install an FFmpeg build with the native aac encoder "
            "(macOS/Homebrew: brew reinstall ffmpeg) and confirm "
            "'ffmpeg -encoders' lists 'aac'."
        ),
    },
)

_DOCTOR_POINTER = (
    " Run 'moviestar doctor' for a full environment capability report."
)


AUDIO_MIX_SAMPLE_RATE = 48_000
AUDIO_MIX_CHANNEL_LAYOUT = "stereo"
AUDIO_MIX_SAMPLE_FORMAT = "fltp"
AUDIO_MIX_LIMITER_CEILING_DBFS = -0.5
AUDIO_MIX_LIMITER_LIMIT = 10 ** (AUDIO_MIX_LIMITER_CEILING_DBFS / 20.0)
AUDIO_MIX_LIMITER_ATTACK_MS = 5.0
AUDIO_MIX_LIMITER_RELEASE_MS = 50.0


def _audio_number(value: float) -> str:
    """Format filter values deterministically without noisy trailing zeroes."""
    return f"{float(value):.6f}".rstrip("0").rstrip(".") or "0"


def _audio_volume_filter(
    *,
    gain_db: float,
    fade_in: float,
    fade_out: float,
    layer_duration: float,
    layer_offset: float,
) -> str:
    """Build gain + edge fades against a layer's full result-time range."""
    gain = f"volume='{_audio_number(10 ** (float(gain_db) / 20.0))}':eval=frame"
    if not fade_in and not fade_out:
        return gain
    # afade applies the linear curve per sample in C, without a per-sample
    # expression interpreter across an hour-long export. Shift only the
    # envelope clock so a bounded window keeps its full layer position.
    parts = [gain]
    if layer_offset:
        parts.append(f"asetpts=PTS+{_audio_number(layer_offset)}/TB")
    if fade_in:
        parts.append(f"afade=t=in:st=0:d={_audio_number(fade_in)}:curve=tri")
    if fade_out:
        # Scene clipping (or tolerated timecode rounding) can leave a layer
        # shorter than its authored fade. Preserve (duration - t) / fade_out:
        # shorten afade's nonnegative range and scale its initial amplitude.
        # Merely clamping st to zero would change the authored envelope.
        if fade_out > layer_duration:
            parts.append(f"volume='{_audio_number(layer_duration/fade_out)}':eval=frame")
        fade_duration = min(fade_out, layer_duration)
        parts.append(f"afade=t=out:st={_audio_number(layer_duration-fade_duration)}:d={_audio_number(fade_duration)}:curve=tri")
    if layer_offset:
        parts.append("asetpts=PTS-STARTPTS")
    return ','.join(parts)


def _build_mix_layer_graph(
    audio_mix: dict,
    result_duration: float,
    *,
    source_audio_available: bool,
    window_start: float = 0.0,
    window_duration: float | None = None,
    bounded_inputs: bool = False,
) -> dict:
    """Build the shared per-layer half of the audio mix filtergraph.

    Every consumer of the resolved mix shares this graph: the render
    post-pass sums the finalized layer signals into the mastered mix,
    and the loudness report taps one finalized layer per measurement
    pass. Keeping a single builder is what guarantees measurements use
    the exact routing (gain, fades, looping, placement, ducking) that
    watch/export render.

    The base video is graph input 0 (``[0:a]``); callers supply its
    path in their argv. Returns a dict:
      ``track_inputs``   external file paths in graph input order
      ``filter_parts``   filtergraph up through each layer's finalized
                         ``mix_labels`` output (post gain/fades/ducking,
                         pre final sum and limiter)
      ``layer_order``    layer ids in graph order ("source" first when routed)
      ``mix_labels``     layer id -> finalized signal label
      ``skipped_tracks`` [{"id", "reason"}] for tracks with no signal in
                         this window ("muted" or "outside_window")
      ``coverage``       layer id -> (from_s, to_s) result-time span the
                         layer is audible within the window
      ``window``         (window_start, window_duration) after defaulting
    """
    if result_duration <= 0:
        raise ValueError("mix_audio: result_duration must be greater than zero")
    if window_start < 0 or window_start >= result_duration:
        raise ValueError("mix_audio: window_start must be within the result")
    if window_duration is None:
        window_duration = result_duration - window_start
    if window_duration <= 0 or window_start + window_duration > result_duration + 0.001:
        raise ValueError("mix_audio: window must be within the result duration")

    window_end = window_start + window_duration
    track_inputs: list[str] = []
    track_windows: list[dict] = []
    filter_parts: list[str] = []
    raw_labels: dict[str, str] = {}
    active_tracks: dict[str, dict] = {}
    skipped_tracks: list[dict[str, str]] = []
    coverage: dict[str, tuple[float, float]] = {}

    sample_format = (
        f"aformat=sample_fmts={AUDIO_MIX_SAMPLE_FORMAT}:"
        f"channel_layouts={AUDIO_MIX_CHANNEL_LAYOUT}"
    )
    normalize = f"aresample={AUDIO_MIX_SAMPLE_RATE},{sample_format}"
    # sidechaincompress forwards input EOF even when its internal FIFO still
    # holds samples. Shared/nested sidechains can therefore lose their tail
    # when raw branches deliver differently sized frames. Align the raw layer
    # blocks before any splits/ducking; p=0 preserves the exact final sample
    # count instead of padding the authored window.
    layer_blocks = "asetnsamples=n=1024:p=0"
    source = audio_mix.get("source_audio") or {}
    if source_audio_available and not source.get("muted", False):
        source_volume = _audio_volume_filter(
            gain_db=float(source.get("gain_db", 0.0)),
            fade_in=float(source.get("fade_in", 0.0)),
            fade_out=float(source.get("fade_out", 0.0)),
            layer_duration=result_duration,
            layer_offset=window_start,
        )
        # This input is already on the rendered movie's clock. Rebasing its
        # first decoded frame advances a genuinely delayed source (including
        # AAC/edit-list offsets), then apad conceals the lost ending. Fill or
        # trim to movie time zero before applying the authored window instead.
        filter_parts.append(
            f"[0:a]aresample={AUDIO_MIX_SAMPLE_RATE}:async=1:first_pts=0,"
            f"{sample_format},atrim=duration={_audio_number(window_duration)},"
            f"{source_volume},apad,"
            f"atrim=duration={_audio_number(window_duration)},{layer_blocks}[layer_0_raw]"
        )
        raw_labels["source"] = "layer_0_raw"
        coverage["source"] = (window_start, window_end)

    for track in audio_mix.get("tracks", []):
        if track.get("muted", False):
            skipped_tracks.append({"id": track["id"], "reason": "muted"})
            continue
        placed = track["placed_range"]
        placed_from = float(placed["from"]["seconds"])
        placed_to = float(placed["to"]["seconds"])
        overlap_from = max(window_start, placed_from)
        overlap_to = min(window_end, placed_to)
        if overlap_to <= overlap_from + 0.0000001:
            skipped_tracks.append({"id": track["id"], "reason": "outside_window"})
            continue

        track_inputs.append(track["path"])
        input_index = len(track_inputs)
        source_range = track["source_range"]
        source_from = float(source_range["from"]["seconds"])
        source_to = float(source_range["to"]["seconds"])
        selected_duration = float(source_range["duration"]["seconds"])
        placed_duration = float(placed["duration"]["seconds"])
        placed_offset = overlap_from - placed_from
        overlap_duration = overlap_to - overlap_from
        local_delay_ms = round((overlap_from - window_start) * 1000)
        label = f"layer_{len(raw_labels)}_raw"

        chain = (
            f"[{input_index}:a]{normalize},"
            f"atrim=start={_audio_number(source_from)}:end={_audio_number(source_to)},"
            "asetpts=PTS-STARTPTS"
        )
        if track.get("loop", False):
            loop_samples = max(1, round(selected_duration * AUDIO_MIX_SAMPLE_RATE))
            chain += f",aloop=loop=-1:size={loop_samples}"
        # adelay can emit leading silence before its input timestamps are
        # known. Restore a zero-based clock before atrim, or those frames
        # can be discarded and later external audio pulled to the opening.
        if bounded_inputs:
            if track.get('loop', False):
                raise ValueError('bounded audio inputs do not support looping')
            seek_start = source_from + placed_offset
            local_trim_start = 0.0
            decode_duration = overlap_duration
            if track.get('media', {}).get('sample_rate') != AUDIO_MIX_SAMPLE_RATE:
                # Resampling after an arbitrary input seek changes phase (e.g.
                # a half 44.1k sample at a millisecond trim). Decode from an
                # integer second with bounded filter lead/tail, then select
                # the authored interval on the canonical 48k sample grid.
                seek_start = max(0.0, math.floor(seek_start)-1)
                local_trim_start = source_from+placed_offset-seek_start
                decode_duration += local_trim_start+0.05
            track_windows.append({'start': seek_start, 'duration': decode_duration})
            # Input seeks bound decoding; select the exact normalized interval
            # before the shared placement and gain/fade expressions below.
            # Accurate codec seeks can leave a fractional first timestamp.
            # Anchor to the selected input clock before resampling, preserving
            # the same phase as decoding the full external file from zero.
            chain = (f'[{input_index}:a]aresample={AUDIO_MIX_SAMPLE_RATE}:'
                     f'async=1:first_pts=0,{sample_format}')
        else:
            local_trim_start = placed_offset
        chain += (
            f",atrim=start={_audio_number(local_trim_start)}:"
            f"end={_audio_number(local_trim_start + overlap_duration)},"
            "asetpts=PTS-STARTPTS,"
            + _audio_volume_filter(
                gain_db=float(track.get("gain_db", 0.0)),
                fade_in=float(track.get("fade_in", 0.0)),
                fade_out=float(track.get("fade_out", 0.0)),
                layer_duration=placed_duration,
                layer_offset=placed_offset,
            )
            + f",adelay={local_delay_ms}:all=1,"
            f"aresample={AUDIO_MIX_SAMPLE_RATE}:async=1:first_pts=0,apad,"
            f"atrim=duration={_audio_number(window_duration)},{layer_blocks}[{label}]"
        )
        filter_parts.append(chain)
        raw_labels[track["id"]] = label
        active_tracks[track["id"]] = track
        coverage[track["id"]] = (overlap_from, overlap_to)

    layer_order = list(raw_labels)
    safe_name: dict[str, str] = {}
    used_safe_names: set[str] = set()
    for index, layer_id in enumerate(layer_order):
        candidate = re.sub(r"[^A-Za-z0-9_]", "_", layer_id) or f"layer_{index}"
        if candidate in used_safe_names:
            candidate = f"{candidate}_{index}"
        safe_name[layer_id] = candidate
        used_safe_names.add(candidate)
    sidechain_consumers: dict[str, list[str]] = {layer_id: [] for layer_id in layer_order}
    for target_id, track in active_tracks.items():
        for sidechain_id in (track.get("ducking") or {}).get("under", []):
            if sidechain_id in raw_labels:
                sidechain_consumers[sidechain_id].append(target_id)

    final_outputs: dict[str, dict[str, str]] = {}
    building: set[str] = set()

    def finish_layer(layer_id: str) -> None:
        if layer_id in final_outputs:
            return
        if layer_id in building:
            raise ValueError("mix_audio: ducking cycle reached the renderer")
        building.add(layer_id)
        unshared = raw_labels[layer_id]
        track = active_tracks.get(layer_id)
        ducking = (track or {}).get("ducking")
        active_sidechains = [
            sidechain_id
            for sidechain_id in (ducking or {}).get("under", [])
            if sidechain_id in raw_labels
        ]
        if active_sidechains:
            for sidechain_id in active_sidechains:
                finish_layer(sidechain_id)
            sidechain_labels = [
                final_outputs[sidechain_id][layer_id]
                for sidechain_id in active_sidechains
            ]
            if len(sidechain_labels) == 1:
                sidechain_label = sidechain_labels[0]
            else:
                sidechain_label = f"{safe_name[layer_id]}_sidechain"
                filter_parts.append(
                    f"{''.join(f'[{label}]' for label in sidechain_labels)}"
                    f"amix=inputs={len(sidechain_labels)}:duration=longest:normalize=0"
                    f"[{sidechain_label}]"
                )
            resolved = ducking["resolved"]
            threshold = 10 ** (float(resolved["threshold_db"]) / 20.0)
            ducked_label = f"{safe_name[layer_id]}_ducked"
            filter_parts.append(
                f"[{unshared}][{sidechain_label}]sidechaincompress="
                f"threshold={_audio_number(threshold)}:"
                f"ratio={_audio_number(resolved['ratio'])}:"
                f"attack={_audio_number(resolved['attack_ms'])}:"
                f"release={_audio_number(resolved['release_ms'])}"
                f"[{ducked_label}]"
            )
            unshared = ducked_label

        outputs = {"mix": f"{safe_name[layer_id]}_mix"}
        for target_id in sidechain_consumers[layer_id]:
            outputs[target_id] = (
                f"{safe_name[layer_id]}_for_{safe_name[target_id]}"
            )
        output_labels = list(outputs.values())
        if len(output_labels) == 1:
            filter_parts.append(f"[{unshared}]anull[{output_labels[0]}]")
        else:
            filter_parts.append(
                f"[{unshared}]asplit={len(output_labels)}"
                f"{''.join(f'[{label}]' for label in output_labels)}"
            )
        final_outputs[layer_id] = outputs
        building.remove(layer_id)

    for layer_id in layer_order:
        finish_layer(layer_id)

    return {
        "track_inputs": track_inputs,
        "track_windows": track_windows,
        "filter_parts": filter_parts,
        "layer_order": layer_order,
        "mix_labels": {
            layer_id: final_outputs[layer_id]["mix"] for layer_id in layer_order
        },
        "skipped_tracks": skipped_tracks,
        "coverage": coverage,
        "window": (window_start, window_duration),
    }


def _finish_mix_graph(graph: dict) -> tuple[list[str], str]:
    """The canonical sum/limiter for export and bounded native audio."""
    if not graph['mix_labels']:
        return [f"anullsrc=r={AUDIO_MIX_SAMPLE_RATE}:cl=stereo,atrim=duration={_audio_number(graph['window'][1])}[amix_limited]"], 'amix_limited'
    filter_parts = list(graph["filter_parts"])
    mix_labels = [
        graph["mix_labels"][layer_id] for layer_id in graph["layer_order"]
    ]
    if len(mix_labels) == 1:
        mixed_label = mix_labels[0]
    else:
        mixed_label = "amix_out"
        filter_parts.append(
            f"{''.join(f'[{label}]' for label in mix_labels)}"
            f"amix=inputs={len(mix_labels)}:duration=longest:normalize=0"
            f"[{mixed_label}]"
        )
    limited_label = "amix_limited"
    filter_parts.append(
        f"[{mixed_label}]alimiter="
        f"limit={_audio_number(AUDIO_MIX_LIMITER_LIMIT)}:"
        f"attack={_audio_number(AUDIO_MIX_LIMITER_ATTACK_MS)}:"
        f"release={_audio_number(AUDIO_MIX_LIMITER_RELEASE_MS)}:"
        f"level=false:latency=true[{limited_label}]"
    )
    return filter_parts, limited_label


def build_mix_audio_window_command(
    source_audio_path: str, output_path: str, audio_mix: dict, result_duration: float,
    *, source_audio_available: bool, window_start: float, window_duration: float,
    output_trim_start: float = 0.0, output_duration: float | None = None,
) -> list[str]:
    """Lossless bounded audio only, using export's placement, gain and limiter."""
    if output_duration is None:
        output_duration = window_duration-output_trim_start
    if output_trim_start < 0 or output_duration <= 0 or output_trim_start+output_duration > window_duration+1e-7:
        raise ValueError('mix_audio: output trim must stay within the prepared window')
    graph = _build_mix_layer_graph(audio_mix, result_duration,
        source_audio_available=source_audio_available, window_start=window_start,
        window_duration=window_duration, bounded_inputs=True)
    cmd = ['ffmpeg', '-y', '-v', 'error', '-nostdin', '-filter_complex_threads', '1', '-i', source_audio_path]
    for path, window in zip(graph['track_inputs'], graph['track_windows']):
        cmd += ['-ss', _audio_number(window['start']), '-t', _audio_number(window['duration']), '-i', path]
    parts, label = _finish_mix_graph(graph)
    if output_trim_start or output_duration != window_duration:
        # Trim after both sidechain compression and mastering, preserving their
        # warmed state. Integer samples avoid rounding a block-aligned lead-in.
        first = round(output_trim_start*AUDIO_MIX_SAMPLE_RATE)
        last = first+round(output_duration*AUDIO_MIX_SAMPLE_RATE)
        parts.append(f'[{label}]atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS[review_window]')
        label = 'review_window'
    return cmd + ['-filter_complex', ';'.join(parts), '-map', f'[{label}]', '-vn',
        '-c:a', 'pcm_f32le', '-ar', str(AUDIO_MIX_SAMPLE_RATE), '-ac', '2',
        '-t', _audio_number(output_duration), '-map_metadata', '-1', output_path]


def build_mix_audio_command(
    base_video_path: str,
    output_path: str,
    audio_mix: dict,
    result_duration: float,
    *,
    source_audio_available: bool,
    window_start: float = 0.0,
    window_duration: float | None = None,
) -> list[str]:
    """Build the base-mix post-pass for one rendered video.

    ``audio_mix`` is the resolver's read shape. The base MP4 supplies the
    already-routed and retimed source layer; external inputs are placed on
    the finished result clock. A watch render passes its global window start
    and duration so track fades/loops keep the same timing as full export.

    Ducking dependencies form an acyclic graph (validated by the resolver).
    Finalized layer signals are split for the audible sum and downstream
    sidechains so nested ducking uses the actually audible upstream signal.
    """
    graph = _build_mix_layer_graph(
        audio_mix,
        result_duration,
        source_audio_available=source_audio_available,
        window_start=window_start,
        window_duration=window_duration,
    )

    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", base_video_path]
    for path in graph["track_inputs"]:
        cmd += ["-i", path]

    if not graph["mix_labels"]:
        return cmd + [
            "-map", "0:v:0", "-map_metadata", "0", "-c:v", "copy", "-an",
            output_path,
        ]

    filter_parts, limited_label = _finish_mix_graph(graph)
    cmd += [
        "-filter_complex", ";".join(filter_parts),
        "-map", "0:v:0",
        "-map", f"[{limited_label}]",
        "-map_metadata", "0",
        "-c:v", "copy",
        "-c:a", "aac",
        "-ar", str(AUDIO_MIX_SAMPLE_RATE),
        "-ac", "2",
        # Each audio layer is already padded/trimmed to the authored window.
        # Let the copied video drain independently: -shortest can stop muxing
        # before reordered H.264 packets at EOF have all been written (#257).
        output_path,
    ]
    return cmd


def mix_audio(
    base_video_path: str,
    output_path: str,
    audio_mix: dict,
    result_duration: float,
    *,
    source_audio_available: bool,
    window_start: float = 0.0,
    window_duration: float | None = None,
) -> list[str]:
    """Run :func:`build_mix_audio_command` and return its reproducible argv."""
    if not os.path.exists(base_video_path):
        raise FileNotFoundError(f"File not found: {base_video_path}")
    for track in audio_mix.get("tracks", []):
        if not os.path.exists(track["path"]):
            raise FileNotFoundError(f"File not found: {track['path']}")
    check_ffmpeg_available()
    cmd = build_mix_audio_command(
        base_video_path,
        output_path,
        audio_mix,
        result_duration,
        source_audio_available=source_audio_available,
        window_start=window_start,
        window_duration=window_duration,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return cmd


def build_layer_loudness_probe_command(
    base_video_path: str,
    audio_mix: dict,
    result_duration: float,
    *,
    source_audio_available: bool,
    layer_id: str,
    window_start: float = 0.0,
    window_duration: float | None = None,
    target_lufs: float = -14.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
    prune_unrelated: bool = True,
) -> list[str]:
    """Measure one routed layer of the resolved mix with loudnorm.

    Shares :func:`_build_mix_layer_graph` with the render post-pass, so the
    measured signal is exactly what :func:`build_mix_audio_command` sums —
    gain, fades, looping, placement, and signal-driven ducking applied; the
    final sum and limiter are not. Only the target and its active transitive
    ducking dependencies are processed. Retained sidechains consume their unused
    mix outputs at zero weight through one measurement sink. ``prune_unrelated=False`` retains the full
    reference graph for parity/performance diagnostics.
    """
    graph = _build_mix_layer_graph(
        audio_mix,
        result_duration,
        source_audio_available=source_audio_available,
        window_start=window_start,
        window_duration=window_duration,
    )
    if layer_id not in graph["mix_labels"]:
        skipped = {
            entry["id"]: entry["reason"] for entry in graph["skipped_tracks"]
        }
        if layer_id in skipped:
            raise ValueError(
                f"loudness probe: layer '{layer_id}' has no signal in this "
                f"window ({skipped[layer_id]})"
            )
        raise ValueError(f"loudness probe: unknown audio layer '{layer_id}'")

    if prune_unrelated:
        # Validate the complete graph above before pruning: malformed unrelated
        # routing must not become silently acceptable to a measurement caller.
        active = set(graph['mix_labels'])
        tracks = {track['id']: track for track in audio_mix.get('tracks', [])}
        needed = {layer_id}
        pending = [layer_id]
        while pending:
            current = pending.pop()
            for sidechain in (tracks.get(current, {}).get('ducking') or {}).get('under', []):
                if sidechain in active and sidechain not in needed:
                    needed.add(sidechain)
                    pending.append(sidechain)
        if needed != active:
            graph = _build_mix_layer_graph(
                {**audio_mix, 'tracks': [track for track in audio_mix.get('tracks', [])
                                       if track['id'] in needed]},
                result_duration,
                source_audio_available=source_audio_available and 'source' in needed,
                window_start=window_start,
                window_duration=window_duration,
            )

    filter_parts = list(graph["filter_parts"])
    signal = graph['mix_labels'][layer_id]
    others = [graph['mix_labels'][other] for other in graph['layer_order'] if other != layer_id]
    if others:
        # Multiple independent anullsink consumers can pull a shared sidechain
        # to EOF ahead of the measured branch on FFmpeg 8. Keep a single sink,
        # consuming unused mix outputs at zero weight on the target's clock.
        labels = [signal, *others]
        weights = ' '.join(['1', *('0' for _ in others)])
        filter_parts.append(
            ''.join(f'[{label}]' for label in labels)
            + f"amix=inputs={len(labels)}:duration=first:normalize=0:weights='{weights}'[measured_layer]"
        )
        signal = 'measured_layer'
    tap_label = "loudness_tap"
    filter_parts.append(
        f"[{signal}]"
        f"loudnorm=I={target_lufs}:TP={true_peak}:LRA={lra}:"
        f"print_format=json[{tap_label}]"
    )

    cmd = [
        "ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info",
        "-i", base_video_path,
    ]
    for path in graph["track_inputs"]:
        cmd += ["-i", path]
    cmd += [
        "-filter_complex", ";".join(filter_parts),
        "-map", f"[{tap_label}]",
        "-f", "null", "-",
    ]
    return cmd


def _finite_metric(metrics: dict, key: str) -> float | None:
    """Like _float_metric, but silence measures as None, not -inf/JSON poison."""
    value = _float_metric(metrics, key)
    if value is None or not math.isfinite(value):
        return None
    return value


def run_layer_loudness_probe(
    base_video_path: str,
    audio_mix: dict,
    result_duration: float,
    *,
    source_audio_available: bool,
    layer_id: str,
    window_start: float = 0.0,
    window_duration: float | None = None,
) -> tuple[dict, list[str]]:
    """Measure integrated/peak metrics for one routed layer of the mix.

    The source input must already be routed and cropped to the requested
    window. ``window_start`` preserves global fade phase and external-track
    placement; it does not seek the source input.
    """
    if not os.path.exists(base_video_path):
        raise FileNotFoundError(f"File not found: {base_video_path}")
    for track in audio_mix.get("tracks", []):
        if not os.path.exists(track["path"]):
            raise FileNotFoundError(f"File not found: {track['path']}")
    check_ffmpeg_available()
    cmd = build_layer_loudness_probe_command(
        base_video_path,
        audio_mix,
        result_duration,
        source_audio_available=source_audio_available,
        layer_id=layer_id,
        window_start=window_start,
        window_duration=window_duration,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    raw = _parse_loudnorm_json(result.stderr)
    metrics = {
        "integrated_lufs": _finite_metric(raw, "input_i"),
        "true_peak_dbtp": _finite_metric(raw, "input_tp"),
        "lra_lu": _finite_metric(raw, "input_lra"),
        "threshold_lufs": _finite_metric(raw, "input_thresh"),
    }
    return metrics, cmd


def _parse_ffmpeg_filter_names(filters_output: str) -> set[str]:
    """Extract filter names from ``ffmpeg -filters`` stdout."""
    names: set[str] = set()
    for line in filters_output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and re.fullmatch(r"[A-Z.]{2,3}", parts[0]):
            names.add(parts[1])
    return names


_filter_names_cache: set[str] | None = None


def clear_ffmpeg_capability_cache() -> None:
    """Forget the per-process ``ffmpeg -filters`` listing."""
    global _filter_names_cache
    _filter_names_cache = None


def ffmpeg_filter_available(filter_name: str) -> bool:
    """Return True when ``ffmpeg -filters`` lists ``filter_name``.

    The listing is cached per process: a CLI invocation may probe
    several filters (author-time preflights plus render preflights)
    and the compiled-in filter set cannot change mid-process.
    """
    global _filter_names_cache
    check_ffmpeg_available()
    if _filter_names_cache is None:
        cmd = build_ffmpeg_filters_command()
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(_failure_message("ffmpeg", result))
        _filter_names_cache = _parse_ffmpeg_filter_names(result.stdout)
    return filter_name in _filter_names_cache


def _parse_ffmpeg_encoder_names(encoders_output: str) -> set[str]:
    """Extract encoder names from ``ffmpeg -encoders`` stdout."""
    names: set[str] = set()
    for line in encoders_output.splitlines():
        parts = line.split()
        if (
            len(parts) >= 2
            and parts[1] != "="
            and re.fullmatch(r"[VAS][F.][S.][X.][B.][D.]", parts[0])
        ):
            names.add(parts[1])
    return names


def _ffmpeg_tool_version(tool: str) -> str | None:
    """Best-effort version string from ``<tool> -version``."""
    try:
        result = subprocess.run([tool, "-version"], capture_output=True, text=True)
    except OSError:
        return None
    if result.returncode != 0:
        return None
    match = re.match(rf"{tool} version (\S+)", result.stdout)
    return match.group(1) if match else None


def ffmpeg_capability_report() -> dict:
    """One-shot environment probe behind 'moviestar doctor' (issue #358).

    Reports ffmpeg/ffprobe availability, path, and version plus the
    compiled-in filter and encoder listings. Never raises: a missing
    binary leaves the listings ``None`` and a failed listing probe is
    recorded in ``probe_errors``.
    """
    report: dict = {
        "ffmpeg": {"available": False, "path": None, "version": None},
        "ffprobe": {"available": False, "path": None, "version": None},
        "filters": None,
        "encoders": None,
        "probe_errors": [],
    }
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if path is None:
            continue
        report[tool] = {
            "available": True,
            "path": path,
            "version": _ffmpeg_tool_version(tool),
        }
    if not report["ffmpeg"]["available"]:
        return report
    for key, cmd, parser in (
        ("filters", build_ffmpeg_filters_command(), _parse_ffmpeg_filter_names),
        (
            "encoders",
            build_ffmpeg_encoders_command(),
            _parse_ffmpeg_encoder_names,
        ),
    ):
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            report["probe_errors"].append(
                {"probe": key, "error": _failure_message("ffmpeg", result)}
            )
            continue
        report[key] = sorted(parser(result.stdout))
    return report


def _overlay_plans_require_ass_filter(overlay_plans: list[dict] | None) -> bool:
    return any(plan.get("highlight") for plan in overlay_plans or [])


def missing_capability_error(capability: str) -> FFmpegCapabilityError:
    """Build the stable-coded error for one cataloged capability."""
    requirement = next(
        req
        for req in FFMPEG_FEATURE_REQUIREMENTS
        if req["capability"] == capability
    )
    return FFmpegCapabilityError(
        requirement["code"],
        requirement["message"],
        requirement["hint"] + _DOCTOR_POINTER,
    )


def check_ffmpeg_ass_filter_available() -> None:
    """Preflight libass support required for spoken-word highlighted captions."""
    if ffmpeg_filter_available("ass"):
        return
    raise missing_capability_error("ass")


def check_ffmpeg_drawtext_filter_available() -> None:
    """Preflight drawtext support required for burned-in text."""
    if ffmpeg_filter_available("drawtext"):
        return
    raise missing_capability_error("drawtext")


def preflight_overlay_render_capabilities(
    overlay_plans: list[dict] | None,
) -> None:
    """Fail early when overlay plans need FFmpeg capabilities this build lacks."""
    if _overlay_plans_require_ass_filter(overlay_plans):
        check_ffmpeg_ass_filter_available()


def check_ffmpeg_shape_filters_available() -> None:
    """Preflight the filters slot-shape masks require."""
    for filter_name in ("alphamerge", "geq"):
        if not ffmpeg_filter_available(filter_name):
            raise missing_capability_error(filter_name)


def preflight_shape_render_capabilities(layout_slots: list[dict]) -> None:
    """Fail early when shaped slots need FFmpeg capabilities this build
    lacks — before the render, not forty seconds in."""
    if any(_slot_is_shaped(slot) for slot in layout_slots):
        check_ffmpeg_shape_filters_available()


def _has_bitmap_glyph_error(stderr: str) -> bool:
    """Some FFmpeg versions log this error but still exit successfully."""
    diagnostic = stderr.lower()
    return "1bpp" in diagnostic and "not supported" in diagnostic


def _failure_message(
    tool: str,
    result: subprocess.CompletedProcess,
    *,
    overlay_plans: list[dict] | None = None,
) -> str:
    """Compose a non-empty failure message for ffmpeg/ffprobe.

    Falls back to the exit code when stderr is empty so the message
    never ends in a dangling colon. Issue #26: every error in the
    codebase teaches; this one used to render as ``ffmpeg failed: ``
    when stderr was captured but empty.
    """
    stderr = result.stderr.strip()
    detail = stderr if stderr else f"exit code {result.returncode}"
    message = f"{tool} failed: {detail}"
    # A bitmap-only face can still fail after no_bitmap requests outlines.
    # Do not attribute unrelated generic filter errors to font rasterization.
    if tool == "ffmpeg" and _has_bitmap_glyph_error(stderr):
        fonts = list(dict.fromkeys(
            f"{plan['font']['family']} at {plan['font_size']}px "
            f"({plan['font']['path']})"
            for plan in overlay_plans or [] if not plan.get("highlight")
        ))
        if fonts:
            context = "; ".join(fonts[:10])
            if len(fonts) > 10:
                context += f"; and {len(fonts) - 10} other font/size combinations"
            message += (
                f" Requested text fonts: {context}. FFmpeg cannot render these "
                "monochrome bitmap glyphs. Select a font "
                "with usable outlines, for example --css 'font-family: Inter', "
                "and render again. No replacement font was selected automatically."
            )
    return message


def build_ffprobe_command(video_path: str) -> list[str]:
    """Return the argv we use for metadata probes. Exposed so the CLI can log it.

    ``-v error`` (not ``-v quiet``) so that ffprobe still emits its
    error messages to stderr on failure — "moov atom not found",
    "Invalid data found", etc. ``quiet`` would suppress those, leaving
    the wrapper to fall back to "exit code N" with no useful detail.
    Suppressing stderr would mask ffprobe's useful diagnostic and leave the
    wrapper with only an exit code.
    """
    return [
        "ffprobe", "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        video_path,
    ]


_DURATION_PACKET_LIMIT = 1_000_000
_DURATION_PROBE_TIMEOUT = 60


def _finite_number(value: object) -> float | None:
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def _recover_packet_duration(video_path: str, fmt: dict) -> None:
    """Recover the seek-relative endpoint without decoding or assuming CFR.

    A full demux is necessary for unindexed recorder WebM. Bound it by both
    wall time and packet count, spool compact output to disk (not RAM), and
    reject truncated scans rather than passing off a partial duration as exact.
    """
    cmd = [
        "ffprobe", "-v", "error", "-read_intervals",
        f"%+#{_DURATION_PACKET_LIMIT + 1}", "-show_packets",
        "-show_entries", "packet=codec_type,stream_index,pts_time,duration_time",
        "-of", "compact=p=0", video_path,
    ]
    recovery_hint = (
        "Could not recover media duration. Remux the source into a seekable "
        "file with duration metadata, then retry; the original is unchanged."
    )
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as packets:
        try:
            result = subprocess.run(
                cmd, stdout=packets, stderr=subprocess.PIPE, text=True,
                timeout=_DURATION_PROBE_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"{recovery_hint} Packet scan timed out.") from exc
        if result.returncode != 0 or result.stderr.strip():
            raise RuntimeError(
                f"{recovery_hint} {_failure_message('ffprobe', result)}"
            )
        packets.seek(0)
        earliest = math.inf
        latest_by_stream: dict[str, float] = {}
        end_by_stream: dict[str, float] = {}
        last_timed_pts: dict[str, float] = {}
        count = 0
        for line in packets:
            # Compact packet side-data can occupy separate/empty lines.
            fields = dict(
                item.split("=", 1) for item in line.strip().split("|")
                if "=" in item
            )
            if "codec_type" not in fields:
                continue
            count += 1
            if count > _DURATION_PACKET_LIMIT:
                raise RuntimeError(f"{recovery_hint} Packet scan limit exceeded.")
            if fields["codec_type"] not in {"audio", "video"}:
                continue
            pts = _finite_number(fields.get("pts_time"))
            if pts is None:
                raise RuntimeError(
                    f"{recovery_hint} Missing packet presentation time."
                )
            stream = fields["stream_index"]
            earliest = min(earliest, pts)
            latest_by_stream[stream] = max(
                latest_by_stream.get(stream, -math.inf), pts,
            )
            duration = _finite_number(fields.get("duration_time"))
            if duration is not None and duration > 0:
                last_timed_pts[stream] = max(
                    last_timed_pts.get(stream, -math.inf), pts,
                )
                end_by_stream[stream] = max(
                    end_by_stream.get(stream, -math.inf), pts + duration,
                )
        if not latest_by_stream or any(
            last_timed_pts.get(stream, -math.inf) < pts
            for stream, pts in latest_by_stream.items()
        ):
            raise RuntimeError(f"{recovery_hint} Missing final packet duration.")
        origin = _finite_number(fmt.get("start_time"))
        if origin is None:
            origin = earliest
        endpoint = max(end_by_stream.values())
        duration = endpoint - origin
        if not math.isfinite(duration) or duration <= 0:
            raise RuntimeError(f"{recovery_hint} Invalid packet extent.")
        fmt["duration"] = str(duration)
        fmt["duration_probe"] = {
            "method": "packet_endpoints", "origin_seconds": origin,
            "end_seconds": endpoint, "packet_count": count,
        }


def run_ffprobe(video_path: str) -> dict:
    """Run ffprobe and return the parsed JSON response.

    Raises:
        FileNotFoundError: if the video path does not exist.
        FFmpegNotFoundError: if ffprobe is not installed.
        RuntimeError: if ffprobe returns a non-zero exit code.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")

    check_ffmpeg_available()

    cmd = build_ffprobe_command(video_path)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffprobe", result))
    data = json.loads(result.stdout)
    fmt = data.setdefault("format", {})
    duration = _finite_number(fmt.get("duration"))
    recorder_container = bool(
        {"matroska", "webm"} & set(fmt.get("format_name", "").split(","))
    )
    if recorder_container and (duration is None or duration <= 0) and any(
        stream.get("codec_type") in {"audio", "video"}
        for stream in data.get("streams", [])
    ):
        _recover_packet_duration(video_path, fmt)
    return data


def build_last_video_packet_timestamp_command(
    video_path: str,
    at_s: float,
) -> list[str]:
    """Build the bounded packet probe used for VFR lead-in backfill."""
    timestamp = _audio_number(at_s)
    return [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-read_intervals", f"{timestamp}%{timestamp}",
        "-show_packets",
        "-show_entries", "packet=pts,pts_time:stream=time_base",
        "-of", "json",
        video_path,
    ]


def probe_last_video_packet_timestamp(
    video_path: str,
    at_s: float,
) -> float | None:
    """Return the last video packet PTS at or before ``at_s``.

    ffprobe seeks backward to the preceding keyframe for the bounded
    interval, so this avoids scanning the source from the beginning. A
    missing prior packet is valid at the start of a stream and returns None.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")
    if at_s < 0:
        raise ValueError("packet timestamp probe requires at_s >= 0")
    if at_s == 0:
        return 0.0

    check_ffmpeg_available()
    cmd = build_last_video_packet_timestamp_command(video_path, at_s)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffprobe", result))
    data = json.loads(result.stdout)
    try:
        time_base = Fraction(data['streams'][0]['time_base'])
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        time_base = None
    timestamps: list[float] = []
    for packet in data.get("packets", []):
        try:
            # pts_time is printed to microseconds: e.g. 2/30 becomes
            # .066667. That changes the phase of a frame-aligned source seek.
            timestamp = (float(int(packet['pts']) * time_base) if time_base is not None
                         else float(packet['pts_time']))
        except (KeyError, TypeError, ValueError):
            continue
        if timestamp <= at_s + 1e-9:
            timestamps.append(timestamp)
    return max(timestamps) if timestamps else None


def build_audio_energy_probe_command(
    media_path: str,
    *,
    silence_threshold_db: float = -35.0,
    min_silence_duration: float = 2.0,
) -> list[str]:
    """Build a lightweight sustained-audio probe for transcript QA.

    ``silencedetect`` emits silence boundaries to stderr. The caller inverts
    those boundaries into occupied spans, so pauses shorter than two seconds
    stay inside the same span instead of becoming noisy transcript-hole
    candidates.
    """
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
        "-i",
        media_path,
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        (
            f"silencedetect=noise={silence_threshold_db:g}dB:"
            f"d={min_silence_duration}"
        ),
        "-f",
        "null",
        "-",
    ]


_SILENCE_EVENT_RE = re.compile(
    r"silence_(start|end):\s*(-?(?:\d+(?:\.\d*)?|\.\d+))"
)


def _parse_audio_energy_spans(
    stderr: str, duration_seconds: float
) -> list[tuple[float, float]]:
    """Invert FFmpeg ``silencedetect`` events into non-silent spans."""
    duration = max(0.0, float(duration_seconds))
    if duration == 0:
        return []

    spans: list[tuple[float, float]] = []
    occupied_start = 0.0
    in_silence = False
    for match in _SILENCE_EVENT_RE.finditer(stderr):
        event, raw_seconds = match.groups()
        seconds = min(duration, max(0.0, float(raw_seconds)))
        if event == "start":
            if not in_silence and seconds > occupied_start:
                spans.append((occupied_start, seconds))
            in_silence = True
        else:
            occupied_start = max(occupied_start, seconds)
            in_silence = False

    if not in_silence and occupied_start < duration:
        spans.append((occupied_start, duration))
    return spans


def build_stereo_phase_probe_command(media_path: str) -> list[str]:
    """One pass measuring mid (L+R), side (L-R), left, and right loudness.

    When mid is much quieter than side, the channels are out of phase and
    a mono mixdown cancels what they carry — usually speech.
    """
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
        "-i",
        media_path,
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        (
            "pan=4c|c0=0.5*c0+0.5*c1|c1=0.5*c0-0.5*c1|c2=c0|c3=c1,"
            "astats=measure_perchannel=RMS_level:measure_overall=none"
        ),
        "-f",
        "null",
        "-",
    ]


_AUDIO_LAYOUT_RE = re.compile(r"Audio: [^\n]*?\d+ Hz, ([^,\n]+)")
_RMS_LEVEL_RE = re.compile(r"RMS level dB: (-?inf|-?\d+(?:\.\d+)?)")


def _parse_stereo_phase(stderr: str) -> dict | None:
    """Correlation of the first two channels from mid/side power.

    For equal-power channels, (M^2 - S^2) / (M^2 + S^2) is the Pearson
    correlation of left and right: +1 in phase, 0 unrelated, -1 inverted.
    """
    layout = _AUDIO_LAYOUT_RE.search(stderr)
    # FFmpeg 7+ prints "mono"; 6.x prints "1 channels" for WAVs without a
    # channel layout.
    if layout is None or layout.group(1).strip() in ("mono", "1 channels"):
        return None
    levels = _RMS_LEVEL_RE.findall(stderr)
    if len(levels) < 4:
        return None
    mid_db, side_db, left_db, right_db = (
        float("-inf") if level.endswith("inf") else float(level)
        for level in levels[:4]
    )
    # A silent channel (or a mono source upmixed by pan) cannot cancel
    # the other one, so there is no phase question to answer.
    if float("-inf") in (left_db, right_db):
        return None
    mid_power, side_power = (
        0.0 if db == float("-inf") else 10 ** (db / 10) for db in (mid_db, side_db)
    )
    return {
        "correlation": round((mid_power - side_power) / (mid_power + side_power), 3),
        "left_rms_db": round(left_db, 2),
        "right_rms_db": round(right_db, 2),
    }


def run_stereo_phase_probe(media_path: str) -> dict | None:
    """Stereo phase of a file's first audio stream, or None for mono,
    silent, or unreadable audio. Raises FileNotFoundError if missing."""
    if not os.path.exists(media_path):
        raise FileNotFoundError(f"File not found: {media_path}")
    check_ffmpeg_available()
    result = subprocess.run(
        build_stereo_phase_probe_command(media_path),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return _parse_stereo_phase(result.stderr)


def run_audio_energy_probe(
    media_path: str,
    duration_seconds: float,
    *,
    silence_threshold_db: float = -35.0,
    min_silence_duration: float = 2.0,
) -> list[tuple[float, float]]:
    """Return sustained non-silent spans for transcript coverage checks."""
    if not os.path.exists(media_path):
        raise FileNotFoundError(f"File not found: {media_path}")
    check_ffmpeg_available()
    cmd = build_audio_energy_probe_command(
        media_path,
        silence_threshold_db=silence_threshold_db,
        min_silence_duration=min_silence_duration,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return _parse_audio_energy_spans(result.stderr, duration_seconds)


def build_audio_window_command(
    media_path: str, start_time: float, duration: float, output_path: str
) -> list[str]:
    """Return the argv that cuts one audio window to 16 kHz PCM WAV.

    Channels are kept so the stereo-phase check still sees both sides.
    """
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{start_time:.3f}", "-t", f"{duration:.3f}",
        "-i", media_path,
        "-map", "0:a:0", "-vn", "-ar", "16000", "-c:a", "pcm_s16le",
        output_path,
    ]


def extract_audio_window(
    media_path: str, start_time: float, duration: float, output_path: str
) -> None:
    """Cut ``duration`` seconds of audio from ``start_time`` into a WAV,
    so ranged transcription decodes only the window (issue #29)."""
    if not os.path.exists(media_path):
        raise FileNotFoundError(f"File not found: {media_path}")
    check_ffmpeg_available()
    result = subprocess.run(
        build_audio_window_command(media_path, start_time, duration, output_path),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))


def build_loudness_probe_command(
    media_path: str,
    start_time: float | None = None,
    duration: float | None = None,
    target_lufs: float = -14.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
) -> list[str]:
    """Return the argv used to measure audio loudness with loudnorm."""
    cmd: list[str] = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info"]
    if start_time is not None:
        cmd += ["-ss", str(start_time)]
    # Bound decoded input before loudnorm's lookahead. An output -t stops
    # encoding later, after the filter has already measured future audio.
    if duration is not None:
        cmd += ["-t", str(duration)]
    cmd += ["-i", media_path]
    cmd += [
        "-vn",
        "-af",
        (
            f"loudnorm=I={target_lufs}:TP={true_peak}:LRA={lra}:"
            "print_format=json"
        ),
        "-f",
        "null",
        "-",
    ]
    return cmd


def _parse_loudnorm_json(stderr: str) -> dict:
    """Extract the loudnorm JSON object FFmpeg writes to stderr."""
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("ffmpeg loudnorm output did not include JSON metrics")
    try:
        return json.loads(stderr[start:end + 1])
    except json.JSONDecodeError as exc:
        raise RuntimeError("ffmpeg loudnorm output was not valid JSON") from exc


def _float_metric(metrics: dict, key: str) -> float | None:
    value = metrics.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def run_loudness_probe(
    media_path: str,
    start_time: float | None = None,
    duration: float | None = None,
    target_lufs: float = -14.0,
    true_peak: float = -1.5,
    lra: float = 11.0,
) -> tuple[dict, list[str]]:
    """Measure audio loudness; unavailable/non-finite metrics are None."""
    if not os.path.exists(media_path):
        raise FileNotFoundError(f"File not found: {media_path}")

    check_ffmpeg_available()

    cmd = build_loudness_probe_command(
        media_path,
        start_time=start_time,
        duration=duration,
        target_lufs=target_lufs,
        true_peak=true_peak,
        lra=lra,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))

    raw = _parse_loudnorm_json(result.stderr)
    metrics = {
        "integrated_lufs": _finite_metric(raw, "input_i"),
        "true_peak_dbtp": _finite_metric(raw, "input_tp"),
        "lra_lu": _finite_metric(raw, "input_lra"),
        "threshold_lufs": _finite_metric(raw, "input_thresh"),
        "target_offset_lu": _finite_metric(raw, "target_offset"),
        "normalization_target": {
            "integrated_lufs": target_lufs,
            "true_peak_dbtp": true_peak,
            "lra_lu": lra,
        },
    }
    return metrics, cmd


# loudnorm reports -70 LUFS for silence; treat anything at that floor
# as unmeasurable rather than planning a +56 dB "correction".
LOUDNESS_PROBE_FLOOR_LUFS = -69.9

# The default AAC bitrate measurably shifts integrated loudness on noisy
# content (+0.8 LU observed on the issue #352 pink-noise fixture), which
# would eat most of the documented ±1 LU tolerance. 192k keeps the
# round-trip under 0.1 LU.
LOUDNESS_POSTPASS_AUDIO_BITRATE = "192k"

LOUDNESS_MODES = ("linear", "dynamic")
LOUDNESS_DYNAMIC_OVERSAMPLE_FACTOR = 4
# Keep the pre-AAC oversampled limiter slightly under the requested true-peak
# ceiling so AAC MDCT reconstruction rarely overshoots.
LOUDNESS_DYNAMIC_LIMITER_MARGIN_DB = 0.2
LOUDNESS_DYNAMIC_LIMITER_ATTACK_MS = 5.0
LOUDNESS_DYNAMIC_LIMITER_RELEASE_MS = 50.0
LOUDNESS_DYNAMIC_MIN_GAIN_DB = -65.0
LOUDNESS_DYNAMIC_MAX_GAIN_DB = 65.0
LOUDNESS_DYNAMIC_MIN_BOOST_HEADROOM_DB = 36.0
LOUDNESS_DYNAMIC_MAX_LIMITER_DRIVE_DB = 24.0
LOUDNESS_DYNAMIC_REFINE_THRESHOLD_LU = 0.35
LOUDNESS_DYNAMIC_MAX_REFINE_PASSES = 2
LOUDNESS_DYNAMIC_POST_TRIM_MARGIN_DB = 0.2
LOUDNESS_DYNAMIC_MAX_POST_TRIM_DB = 3.0
LOUDNESS_DYNAMIC_MAX_POST_TRIM_PASSES = 2


def _dynamic_limiter_ceiling_db(true_peak_limit: float) -> float:
    return round(max(-20.0, min(0.0, true_peak_limit - LOUDNESS_DYNAMIC_LIMITER_MARGIN_DB)), 3)


def _db_to_linear(db: float) -> float:
    return min(1.0, max(0.0625, 10.0 ** (db / 20.0)))


def build_dynamic_mastering_filter(
    gain_db: float,
    true_peak_limit: float = -1.5,
    *,
    post_trim_db: float = 0.0,
    sample_rate: int | None = None,
    oversample_factor: int = LOUDNESS_DYNAMIC_OVERSAMPLE_FACTOR,
    sync_pts: bool = True,
) -> str:
    """Return the FFmpeg audio filter graph for opt-in dynamic mastering.

    Applies constant drive gain into a 4x-oversampled lookahead true-peak
    limiter with latency compensation (`latency=true`) and automatic smooth
    release (`asc=true`). Constant pre-limiter gain preserves speech-to-music
    chapter balance without the quiet-section pumping of 2-pass `loudnorm`.
    An optional post-limiter linear trim handles residual AAC MDCT overshoot
    without adding limiter harmonics.
    """
    if sample_rate is None:
        sample_rate = EXPORT_AUDIO_SAMPLE_RATE
    oversample_rate = sample_rate * oversample_factor
    ceiling_db = _dynamic_limiter_ceiling_db(true_peak_limit)
    limit_linear = round(_db_to_linear(ceiling_db), 6)
    parts = [
        f"volume={_audio_number(gain_db)}dB",
        f"aresample={oversample_rate}",
        (
            "alimiter="
            f"limit={_audio_number(limit_linear)}:"
            f"attack={_audio_number(LOUDNESS_DYNAMIC_LIMITER_ATTACK_MS)}:"
            f"release={_audio_number(LOUDNESS_DYNAMIC_LIMITER_RELEASE_MS)}:"
            "level=false:asc=true:latency=true"
        ),
    ]
    if post_trim_db < 0.0:
        parts.append(f"volume={_audio_number(post_trim_db)}dB")
    if sync_pts:
        parts.append(f"aresample={sample_rate}:async=1:first_pts=0")
    else:
        parts.append(f"aresample={sample_rate}")
        parts.append("aformat=sample_fmts=fltp:channel_layouts=stereo")
    return ",".join(parts)


def plan_loudness_normalization(
    target_lufs: float,
    measured_i: float | None,
    measured_tp: float | None,
    true_peak_limit: float = -1.5,
) -> dict:
    """Plan the linear gain that lands a rendered mix on ``target_lufs``.

    Integrated loudness scales exactly with linear gain, so the exact
    correction is ``target - measured``, capped so the scaled true peak
    stays at or under ``true_peak_limit`` before encoding. AAC can overshoot
    this prediction; the final probe, not the gain cap, establishes delivered
    peak compliance. Single-pass loudnorm was
    retired here because its dynamic mode missed targets by up to 8.7 LU
    and overshot the true-peak ceiling (issue #352); a measured linear
    gain is deterministic and makes "target unachievable" computable.
    """
    if (
        measured_i is None
        or not math.isfinite(measured_i)
        or measured_i <= LOUDNESS_PROBE_FLOOR_LUFS
    ):
        return {
            "mode": "linear",
            "gain_db": None,
            "post_trim_db": 0.0,
            "limiter_ceiling_dbtp": None,
            "oversample_rate": None,
            "passes": 0,
            "limited_by_true_peak": False,
            "predicted_lufs": None,
            "reason": "input_unmeasurable",
        }
    gain = target_lufs - measured_i
    limited = False
    if measured_tp is not None and math.isfinite(measured_tp):
        headroom = true_peak_limit - measured_tp
        if gain > headroom:
            gain = headroom
            limited = True
    gain = round(gain, 2)
    return {
        "mode": "linear",
        "gain_db": gain,
        "post_trim_db": 0.0,
        "limiter_ceiling_dbtp": None,
        "oversample_rate": None,
        "passes": 1,
        "limited_by_true_peak": limited,
        "predicted_lufs": round(measured_i + gain, 2),
        "reason": None,
    }


def build_loudness_normalize_command(
    input_path: str,
    output_path: str,
    gain_db: float,
    *,
    mode: str = "linear",
    true_peak_limit: float = -1.5,
    post_trim_db: float = 0.0,
    output_format: str = "mp4",
) -> list[str]:
    """Return the argv for the loudness post-pass (video stream copied for mp4)."""
    if mode not in LOUDNESS_MODES:
        raise ValueError(f"Unsupported loudness mode: {mode!r}")
    if output_format not in ("mp4", "wav"):
        raise ValueError(f"Unsupported loudness output format: {output_format!r}")

    sync_pts = output_format == "mp4"
    if mode == "dynamic":
        af = build_dynamic_mastering_filter(
            gain_db,
            true_peak_limit=true_peak_limit,
            post_trim_db=post_trim_db,
            sample_rate=EXPORT_AUDIO_SAMPLE_RATE,
            sync_pts=sync_pts,
        )
    elif sync_pts:
        af = (
            f"volume={_audio_number(gain_db)}dB,"
            # Keep decoded audio on the movie clock through the AAC post-pass;
            # otherwise a positive origin can lose priming/ending coverage.
            f"aresample={EXPORT_AUDIO_SAMPLE_RATE}:async=1:first_pts=0"
        )
    else:
        af = (
            f"volume={_audio_number(gain_db)}dB,"
            f"aresample={EXPORT_AUDIO_SAMPLE_RATE},"
            "aformat=sample_fmts=fltp:channel_layouts=stereo"
        )

    if output_format == "wav":
        return [
            "ffmpeg", "-y", "-loglevel", "error", "-nostdin",
            "-i", input_path,
            "-vn",
            "-af", af,
            "-c:a", "pcm_f32le",
            "-ar", str(EXPORT_AUDIO_SAMPLE_RATE),
            "-ac", "2",
            "-rf64", "auto",
            output_path,
        ]
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", input_path,
        "-map", "0:v:0?",
        "-map", "0:a:0",
        "-c:v", "copy",
        "-af", af,
        "-c:a", "aac",
        "-b:a", LOUDNESS_POSTPASS_AUDIO_BITRATE,
        output_path,
    ]


def _dynamic_gain_bounds(
    pre_tp: float | None, true_peak_limit: float
) -> tuple[float, float]:
    max_gain = LOUDNESS_DYNAMIC_MIN_BOOST_HEADROOM_DB
    if pre_tp is not None and math.isfinite(pre_tp):
        clean_headroom = true_peak_limit - pre_tp
        max_gain = max(
            LOUDNESS_DYNAMIC_MIN_BOOST_HEADROOM_DB,
            clean_headroom + LOUDNESS_DYNAMIC_MAX_LIMITER_DRIVE_DB,
        )
    max_gain = round(min(LOUDNESS_DYNAMIC_MAX_GAIN_DB, max_gain), 2)
    return LOUDNESS_DYNAMIC_MIN_GAIN_DB, max_gain


def _clamp_dynamic_gain(
    gain_db: float,
    *,
    min_gain: float = LOUDNESS_DYNAMIC_MIN_GAIN_DB,
    max_gain: float = LOUDNESS_DYNAMIC_MAX_GAIN_DB,
) -> tuple[float, bool]:
    clamped = round(max(min_gain, min(max_gain, gain_db)), 2)
    return clamped, clamped != round(gain_db, 2)


def normalize_loudness(
    media_path: str,
    target_lufs: float,
    true_peak_limit: float = -1.5,
    *,
    mode: str = "linear",
    output_format: str = "mp4",
) -> dict:
    """Measure and normalize/master a rendered artifact, in place.

    In ``linear`` mode (default), Pass 1 measures with ``loudnorm`` and applies
    exact constant gain capped by true-peak headroom, followed by a verify probe.

    In ``dynamic`` mode (opt-in), applies constant drive gain into a
    4x-oversampled lookahead true-peak ``alimiter`` (`latency=true`, `asc=true`)
    from the untouched original artifact, with up to two bounded LUFS refine
    passes and one bounded post-limiter linear trim if the finished encoded peak
    exceeds ``true_peak_limit``. Video packets are stream-copied verbatim once
    from the untouched source artifact.

    Returns ``{"pre", "plan", "apply_command", "measured"}`` where
    ``pre``/``measured`` are probe metric dicts and ``apply_command`` is
    the final applied post-pass argv (``None`` when unmeasurable).
    """
    if mode not in LOUDNESS_MODES:
        raise ValueError(f"Unsupported loudness mode: {mode!r}")
    if output_format not in ("mp4", "wav"):
        raise ValueError(f"Unsupported loudness output format: {output_format!r}")

    pre, _ = run_loudness_probe(
        media_path, target_lufs=target_lufs, true_peak=true_peak_limit
    )
    pre_i = pre["integrated_lufs"]
    output = Path(media_path)
    default_ext = ".wav" if output_format == "wav" else ".mp4"
    temp_path = str(
        output.with_name(
            f".{output.stem}.moviestar-loudness{output.suffix or default_ext}"
        )
    )

    if mode == "linear":
        plan = plan_loudness_normalization(
            target_lufs,
            pre_i,
            pre["true_peak_dbtp"],
            true_peak_limit=true_peak_limit,
        )
        apply_cmd = None
        if plan["gain_db"] is not None:
            apply_cmd = build_loudness_normalize_command(
                media_path,
                temp_path,
                plan["gain_db"],
                mode="linear",
                true_peak_limit=true_peak_limit,
                output_format=output_format,
            )
            try:
                result = subprocess.run(apply_cmd, capture_output=True, text=True)
                if result.returncode != 0:
                    raise RuntimeError(_failure_message("ffmpeg", result))
                os.replace(temp_path, media_path)
            finally:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
        measured, _ = run_loudness_probe(
            media_path, target_lufs=target_lufs, true_peak=true_peak_limit
        )
        return {
            "pre": pre,
            "plan": plan,
            "apply_command": apply_cmd,
            "measured": measured,
        }

    # Dynamic mastering mode
    ceiling_db = _dynamic_limiter_ceiling_db(true_peak_limit)
    oversample_rate = EXPORT_AUDIO_SAMPLE_RATE * LOUDNESS_DYNAMIC_OVERSAMPLE_FACTOR
    if (
        pre_i is None
        or not math.isfinite(pre_i)
        or pre_i <= LOUDNESS_PROBE_FLOOR_LUFS
    ):
        return {
            "pre": pre,
            "plan": {
                "mode": "dynamic",
                "gain_db": None,
                "post_trim_db": 0.0,
                "limiter_ceiling_dbtp": ceiling_db,
                "oversample_rate": oversample_rate,
                "passes": 0,
                "limited_by_true_peak": False,
                "predicted_lufs": None,
                "reason": "input_unmeasurable",
            },
            "apply_command": None,
            "measured": pre,
        }

    pre_tp = pre.get("true_peak_dbtp")
    min_gain, max_gain = _dynamic_gain_bounds(pre_tp, true_peak_limit)
    gain_db, gain_clamped = _clamp_dynamic_gain(
        target_lufs - pre_i, min_gain=min_gain, max_gain=max_gain
    )
    post_trim_db = 0.0
    passes = 0
    apply_cmd: list[str] | None = None
    measured = pre

    def _run_candidate(drive_gain: float, trim_db: float) -> tuple[list[str], dict]:
        cmd = build_loudness_normalize_command(
            media_path,
            temp_path,
            drive_gain,
            mode="dynamic",
            true_peak_limit=true_peak_limit,
            post_trim_db=trim_db,
            output_format=output_format,
        )
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(_failure_message("ffmpeg", proc))
        probe_metrics, _ = run_loudness_probe(
            temp_path, target_lufs=target_lufs, true_peak=true_peak_limit
        )
        return cmd, probe_metrics

    try:
        apply_cmd, measured = _run_candidate(gain_db, post_trim_db)
        passes += 1

        # Bounded LUFS refine from untouched source to recover limiter peak attenuation.
        for _ in range(LOUDNESS_DYNAMIC_MAX_REFINE_PASSES):
            measured_i = measured.get("integrated_lufs")
            if measured_i is None or not math.isfinite(measured_i):
                break
            err = target_lufs - measured_i
            if abs(err) <= LOUDNESS_DYNAMIC_REFINE_THRESHOLD_LU:
                break
            next_gain, next_clamped = _clamp_dynamic_gain(
                gain_db + err, min_gain=min_gain, max_gain=max_gain
            )
            gain_clamped = gain_clamped or next_clamped
            if abs(next_gain - gain_db) < 0.05:
                break
            prev_i = measured_i
            cand_cmd, cand_measured = _run_candidate(next_gain, post_trim_db)
            passes += 1
            cand_i = cand_measured.get("integrated_lufs")
            gain_db = next_gain
            apply_cmd = cand_cmd
            measured = cand_measured
            if (
                cand_i is not None
                and math.isfinite(cand_i)
                and abs(cand_i - prev_i) < 0.1
            ):
                break

        # Bounded post-limiter linear trim if finished peak overshoots ceiling.
        for _ in range(LOUDNESS_DYNAMIC_MAX_POST_TRIM_PASSES):
            measured_tp = measured.get("true_peak_dbtp")
            if (
                measured_tp is None
                or not math.isfinite(measured_tp)
                or Decimal(str(measured_tp)) <= Decimal(str(true_peak_limit))
            ):
                break
            excess = float(Decimal(str(measured_tp)) - Decimal(str(true_peak_limit)))
            next_trim = -round(
                min(
                    LOUDNESS_DYNAMIC_MAX_POST_TRIM_DB,
                    abs(post_trim_db) + excess + LOUDNESS_DYNAMIC_POST_TRIM_MARGIN_DB,
                ),
                2,
            )
            if abs(next_trim - post_trim_db) < 0.05:
                break
            post_trim_db = next_trim
            apply_cmd, measured = _run_candidate(gain_db, post_trim_db)
            passes += 1

        os.replace(temp_path, media_path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

    limiter_engaged = bool(
        post_trim_db < 0.0
        or (
            pre_tp is not None
            and math.isfinite(pre_tp)
            and pre_tp + gain_db > ceiling_db
        )
    )
    return {
        "pre": pre,
        "plan": {
            "mode": "dynamic",
            "gain_db": gain_db,
            "post_trim_db": post_trim_db,
            "limiter_ceiling_dbtp": ceiling_db,
            "oversample_rate": oversample_rate,
            "passes": passes,
            "gain_clamped": gain_clamped,
            "limiter_engaged": limiter_engaged,
            "limited_by_true_peak": False,
            "predicted_lufs": None,
            "reason": None,
        },
        "apply_command": apply_cmd,
        "measured": measured,
    }


def build_extract_frame_command(
    video_path: str,
    at_seconds: float,
    output_path: str,
    quality: int = 2,
    *,
    overlay_plans: list[dict] | None = None,
    overlay_canvas: tuple[int, int] | None = None,
    highlight_ass: tuple[str, str] | None = None,
    video_stream_index: int | None = None,
) -> list[str]:
    """Extract a frame, optionally burning plans selected at an exact instant.

    Overlay and ASS event times are local to the requested result instant;
    reset the decoded frame's PTS so fractional seeks also render at t=0.
    The source seek remains independent of that overlay clock. Automatic
    selection is left to FFmpeg; capture its mapping so empty-seek recovery
    can pin that exact input stream without reproducing version-specific rules.
    """
    # Overlay graphs already bind the input stream. Capture empty-seek
    # warnings for JPEG recovery without collecting source metadata at info.
    cmd = [
        "ffmpeg", "-y", "-loglevel",
        "level+warning" if overlay_plans else (
            "error" if video_stream_index is not None else "level+info"
        ),
        "-ss", str(at_seconds),
        "-i", video_path,
    ]
    if overlay_plans:
        if overlay_canvas is None:
            raise ValueError("Frame overlays require the source canvas dimensions")
        input_label = f"[0:{video_stream_index}]" if video_stream_index is not None else "[0:v]"
        parts = [f"{input_label}setpts=PTS-STARTPTS[vraw]"]
        parts.extend(build_overlay_filter_parts(
            overlay_plans, overlay_canvas, LAYOUT_FRAME_DECODE_DURATION,
            input_label="vraw", output_label="outv", static=True,
            highlight_ass=highlight_ass,
        ))
        cmd += ["-filter_complex", ";".join(parts), "-map", "[outv]"]
    elif video_stream_index is not None:
        cmd += ["-map", f"0:{video_stream_index}"]
    cmd += ["-frames:v", "1", "-q:v", str(quality), output_path]
    return cmd


class FrameNotProducedError(RuntimeError):
    """A successful encoder invocation did not deliver a usable frame."""


_FRAME_PROBE_PACKET_LIMIT = 10_000
_FRAME_PROBE_TIMEOUT = 30


def _selected_frame_stream(stderr: str) -> int:
    """Read the actual automatic video mapping from the initial extraction.

    The image output has a single output stream. If FFmpeg's trace cannot
    identify it unambiguously, fail closed instead of using another stream.
    """
    indexes = set(re.findall(
        r"^\[info\]\s+Stream #0:(\d+) -> #0:0\b", stderr, re.MULTILINE,
    ))
    if len(indexes) != 1:
        raise FrameNotProducedError("Could not identify the video stream selected for extraction.")
    return int(indexes.pop())


def _preceding_frame_seek(
    video_path: str, at_seconds: float, *, video_stream: str = "v:0",
) -> float:
    """Find a decoded presentation timestamp, not a nominal-FPS estimate.

    Only used after an empty seek. Start at the preceding keyframe and reject
    incomplete scans so a packet budget cannot masquerade as the last frame.
    ffprobe uses absolute PTS; FFmpeg input seeks use time relative to start.
    """
    try:
        metadata = run_ffprobe(video_path)
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        raise FrameNotProducedError(f"Could not read frame-recovery timing: {exc}") from exc
    fmt = metadata.get("format", {})
    try:
        origin = float(fmt["start_time"])
        duration = float(fmt["duration"])
    except (KeyError, TypeError, ValueError) as exc:
        raise FrameNotProducedError("Source timing is unavailable for frame recovery.") from exc
    if not all(math.isfinite(value) for value in (origin, duration, at_seconds)):
        raise FrameNotProducedError("Source timing is invalid for frame recovery.")
    if not 0 <= at_seconds < duration:
        raise FrameNotProducedError("The requested frame is outside the source duration.")
    target = origin + at_seconds
    command = [
        "ffprobe", "-v", "error", "-select_streams", video_stream,
        "-read_intervals", f"{_audio_number(target)}%+#{_FRAME_PROBE_PACKET_LIMIT + 1}",
        "-show_frames", "-count_packets", "-show_entries",
        "frame=best_effort_timestamp_time:stream=nb_read_packets", "-of", "json",
        video_path,
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=_FRAME_PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise FrameNotProducedError("Frame recovery exceeded its 30-second scan budget.") from exc
    if result.returncode != 0 or result.stderr.strip():
        raise FrameNotProducedError(_failure_message("ffprobe", result))
    try:
        data = json.loads(result.stdout)
        count = int(data["streams"][0]["nb_read_packets"])
        if not 0 < count <= _FRAME_PROBE_PACKET_LIMIT:
            raise FrameNotProducedError("Frame recovery exceeded its packet scan budget.")
        timestamps = [
            float(frame["best_effort_timestamp_time"]) for frame in data["frames"]
        ]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise FrameNotProducedError("No complete frame-timing evidence was available.") from exc
    if not timestamps or not all(math.isfinite(pts) for pts in timestamps):
        raise FrameNotProducedError("Decoded frame timing was incomplete or invalid.")
    eligible = [pts for pts in timestamps if origin <= pts <= target]
    if not eligible:
        raise FrameNotProducedError("No preceding displayed frame was found.")
    seek = max(eligible) - origin
    if seek >= at_seconds:
        raise FrameNotProducedError("The requested frame could not be produced.")
    return seek


@contextmanager
def _preserve_frame_output(output_path: str):
    """Keep an old proof out of empty-output detection; restore it on failure."""
    backup = None
    if os.path.isfile(output_path):
        fd, backup = tempfile.mkstemp(
            prefix=".moviestar-frame-", dir=os.path.dirname(os.path.abspath(output_path)),
        )
        os.close(fd)
        try:
            os.replace(output_path, backup)
        except OSError:
            os.remove(backup)
            raise
    succeeded = False
    try:
        if backup is not None:
            # FFmpeg normally preserves permissions when truncating an existing
            # output. Keep that property even though its old bytes are backed up.
            fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            os.chmod(output_path, os.stat(backup).st_mode & 0o777)
        yield
        succeeded = True
    finally:
        if not succeeded and os.path.isfile(output_path):
            os.remove(output_path)
        if backup is not None:
            if succeeded:
                os.remove(backup)
            else:
                os.replace(backup, output_path)


def extract_frame(
    video_path: str,
    at_seconds: float,
    output_path: str,
    quality: int = 2,
    *,
    overlay_plans: list[dict] | None = None,
    overlay_canvas: tuple[int, int] | None = None,
    highlight_ass: tuple[str, str] | None = None,
) -> list[str]:
    """Extract a single frame from video_path at at_seconds, writing to output_path.

    Returns the full ffmpeg argv that was run (for logging in CLI output).

    Raises:
        FileNotFoundError: if the source video does not exist.
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")

    check_ffmpeg_available()

    preflight_overlay_render_capabilities(overlay_plans)
    cmd = build_extract_frame_command(
        video_path, at_seconds, output_path, quality,
        overlay_plans=overlay_plans, overlay_canvas=overlay_canvas,
        highlight_ass=highlight_ass,
    )
    with _preserve_frame_output(output_path):
        for attempt in range(2):
            result = subprocess.run(cmd, capture_output=True, text=True)
            # Some FFmpeg builds fail MJPEG encoder initialization after an
            # empty seek instead of returning success without a file. Permit
            # only that first empty JPEG attempt to reach the existing bounded
            # presentation-time recovery; all other encoder errors still fail.
            empty_jpeg_seek = (
                attempt == 0 and result.returncode != 0
                and Path(output_path).suffix.lower() in (".jpg", ".jpeg")
                and not (os.path.isfile(output_path) and os.path.getsize(output_path) > 0)
                and re.search(
                    r"^\[(?:vf|fc)[^\]]*\](?: \[vo[^\]]*\])? "
                    r"\[warning\] No filtered frames for output stream\b",
                    result.stderr, re.MULTILINE,
                ) is not None
            )
            if (result.returncode != 0 and not empty_jpeg_seek) or _has_bitmap_glyph_error(result.stderr):
                # Captured info includes private input metadata; retain only
                # diagnostic levels in an error receipt, never the info trace.
                if "[info]" in result.stderr:
                    diagnostics = []
                    for line in result.stderr.splitlines():
                        level = re.search(r"\[(info|warning|error|fatal|panic)\]", line)
                        if level and level.group(1) != "info":
                            diagnostics.append(line)
                    result.stderr = "\n".join(diagnostics)
                raise RuntimeError(_failure_message("ffmpeg", result, overlay_plans=overlay_plans))
            if os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
                return cmd
            if attempt == 0:
                # Overlay graphs explicitly bind [0:v]; otherwise preserve
                # the stream FFmpeg actually auto-selected on the first seek.
                stream_index = None if overlay_plans else _selected_frame_stream(result.stderr)
                selector = "v:0" if stream_index is None else str(stream_index)
                seek = _preceding_frame_seek(video_path, at_seconds, video_stream=selector)
                cmd = build_extract_frame_command(
                    video_path, seek, output_path, quality,
                    overlay_plans=overlay_plans, overlay_canvas=overlay_canvas,
                    highlight_ass=highlight_ass, video_stream_index=stream_index,
                )
        raise FrameNotProducedError(f"FFmpeg produced no frame at {at_seconds}s.")


def build_platform_preview_command(
    input_path: str,
    output_path: str,
    profile: dict,
    font_path: str,
    quality: int = 2,
) -> list[str]:
    """Build one image-to-image pass that draws platform UI regions.

    The mask is deliberately schematic: translucent red occlusion regions,
    solid borders, and labels.  It is a review aid, not a branded app replica.
    """
    canvas = profile["canvas"]
    font_size = max(12, round(min(canvas["width"], canvas["height"]) / 32))
    border = max(2, round(min(canvas["width"], canvas["height"]) / 270))
    pad = max(4, round(font_size / 4))
    escaped_font = _filtergraph_escape(font_path)
    filters: list[str] = []
    for region in profile["ui_regions"]:
        bounds = region["bounds"]
        box = (
            f"x={bounds['x']}:y={bounds['y']}:"
            f"w={bounds['width']}:h={bounds['height']}"
        )
        filters.append(f"drawbox={box}:color=red@0.18:t=fill")
        filters.append(f"drawbox={box}:color=red@0.9:t={border}")
        label = f"{profile['label']} - {region['label']}"
        estimated_label_width = round(len(label) * font_size * 0.55) + 2 * pad
        label_x = min(
            bounds["x"] + pad,
            max(pad, canvas["width"] - estimated_label_width - pad),
        )
        filters.append(
            f"drawtext=fontfile={escaped_font}:text='{label}':"
            f"x={label_x}:y={bounds['y'] + pad}:"
            f"fontsize={font_size}:fontcolor=white:box=1:"
            "boxcolor=red@0.75:boxborderw=4"
        )
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", input_path,
        "-frames:v", "1",
        "-vf", ",".join(filters),
        "-q:v", str(quality),
        output_path,
    ]


def render_platform_preview(
    input_path: str,
    output_path: str,
    profile: dict,
    font_path: str,
    quality: int = 2,
) -> list[str]:
    """Draw a platform reference mask over an existing frame."""
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"File not found: {input_path}")
    check_ffmpeg_available()
    check_ffmpeg_drawtext_filter_available()
    cmd = build_platform_preview_command(
        input_path, output_path, profile, font_path, quality
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return cmd


def build_target_grid_frame_command(
    video_path: str,
    at_seconds: float,
    output_path: str,
    width: int,
    height: int,
    font_path: str,
    quality: int = 2,
) -> list[str]:
    """Argv for one source frame overlaid with a labeled coordinate grid.

    Grid lines land every 10% of the frame; labels are source-pixel
    coordinates so an agent can read --box / --point values straight
    off the image. A 1px black grid under the white one keeps the
    lines visible on both light and dark content.
    """
    step_x = width / 10.0
    step_y = height / 10.0
    font_size = max(12, round(min(width, height) / 30))
    filters = [
        f"drawgrid=x=1:y=1:w={step_x:.4f}:h={step_y:.4f}:t=1:color=black@0.5",
        f"drawgrid=w={step_x:.4f}:h={step_y:.4f}:t=1:color=white@0.7",
    ]
    escaped_font = _filtergraph_escape(font_path)
    label = (
        f"drawtext=fontfile={escaped_font}:fontsize={font_size}"
        ":fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=3"
    )
    for i in range(1, 10):
        x_px = round(i * step_x)
        filters.append(f"{label}:text={x_px}:x={x_px + 4}:y=4")
    for i in range(1, 10):
        y_px = round(i * step_y)
        filters.append(f"{label}:text={y_px}:x=4:y={y_px + 4}")
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", str(at_seconds),
        "-i", video_path,
        "-frames:v", "1",
        "-q:v", str(quality),
        "-vf", ",".join(filters),
        output_path,
    ]


def render_target_grid_frame(
    video_path: str,
    at_seconds: float,
    output_path: str,
    width: int,
    height: int,
    font_path: str,
    quality: int = 2,
) -> list[str]:
    """Extract one frame with a labeled coordinate grid burned in.

    Returns the full ffmpeg argv that was run (for logging in CLI output).

    Raises:
        FileNotFoundError: if the source video does not exist.
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")

    check_ffmpeg_available()

    cmd = build_target_grid_frame_command(
        video_path, at_seconds, output_path, width, height, font_path, quality
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return cmd


def build_selection_frame_command(
    video_path: str,
    at_seconds: float,
    output_path: str,
    boxes: list[dict],
    quality: int = 2,
) -> list[str]:
    """Argv for one source frame with selection/crop rectangles drawn on.

    Each box is ``{"rect": {x,y,w,h}, "color": str, "thickness": int}``
    in source pixels. Used by camera preview so the agent sees its own
    box and Moviestar's final crop on the same frame.
    """
    filters = []
    for box in boxes:
        rect = box["rect"]
        filters.append(
            f"drawbox=x={round(rect['x'])}:y={round(rect['y'])}"
            f":w={max(1, round(rect['w']))}:h={max(1, round(rect['h']))}"
            f":color={box.get('color', 'lime')}"
            f":t={box.get('thickness', 3)}"
        )
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", str(at_seconds),
        "-i", video_path,
        "-frames:v", "1",
        "-q:v", str(quality),
        "-vf", ",".join(filters),
        output_path,
    ]


def render_selection_frame(
    video_path: str,
    at_seconds: float,
    output_path: str,
    boxes: list[dict],
    quality: int = 2,
) -> list[str]:
    """Extract one frame with selection/crop rectangles burned in.

    Returns the full ffmpeg argv that was run (for logging in CLI output).

    Raises:
        FileNotFoundError: if the source video does not exist.
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")

    check_ffmpeg_available()

    cmd = build_selection_frame_command(
        video_path, at_seconds, output_path, boxes, quality
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return cmd


def measure_region_stability(
    video_path: str,
    at_a: float,
    at_b: float,
    crop: dict,
    scale_width: int = 320,
) -> float | None:
    """SSIM between one source region at two times (1.0 = unchanged).

    Used by camera preview to detect the selected content changing
    mid-hold (a menu closing, a page scrolling). Best-effort: returns
    None when ffmpeg fails or emits no score, and the caller skips the
    check rather than failing the command. Compare exactly the first decoded
    frame at each seek, with both timestamps reset for frame synchronization.
    """
    if not os.path.exists(video_path):
        return None
    # An output limit does not bound filter evaluation: FFmpeg can feed later
    # frames to SSIM, whose summary averages every comparison. Bound each input
    # before SSIM and align their single frames even at fractional/EOF seeks.
    frame_filter = (
        "trim=end_frame=1,setpts=PTS-STARTPTS,"
        f"crop={round(crop['w'])}:{round(crop['h'])}:"
        f"{round(crop['x'])}:{round(crop['y'])},"
        f"scale={scale_width}:-2,setsar=1"
    )
    cmd = [
        "ffmpeg", "-loglevel", "info",
        "-ss", str(at_a), "-i", video_path,
        "-ss", str(at_b), "-i", video_path,
        "-filter_complex",
        f"[0:v]{frame_filter}[a];[1:v]{frame_filter}[b];[a][b]ssim",
        "-an", "-frames:v", "1", "-f", "null", "-",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
    except OSError:
        return None
    if result.returncode != 0:
        return None
    # Strongly inverted content can have a valid negative SSIM score.
    match = re.search(r"All:(-?[0-9.]+)", result.stderr)
    if match is None:
        return None
    return float(match.group(1))


def build_extract_frames_command(
    video_path: str,
    interval: float,
    output_pattern: str,
    scale_width: int = 320,
    quality: int = 5,
    start_time: float | None = None,
    duration: float | None = None,
    *,
    source_timestamps: bool = False,
    sample_indices: list[int] | None = None,
) -> list[str]:
    """Return the argv used to extract frames at a fixed interval.

    Uses -threads 1 on the encoder because mjpeg thread init fails when
    the filter produces fewer frames than the thread pool can seed.

    Optional start_time / duration scope extraction to a range:
      -ss <start_time>   placed before -i for fast seek
      -t <duration>      placed after -i

    source_timestamps enables inspect's held-frame sampling and input-PTS
    trace. It preserves keyframe preroll and bounds output by scheduled count.
    """
    if sample_indices is not None:
        if (not source_timestamps or duration is None or not sample_indices
                or any(type(i) is not int or i < 0 for i in sample_indices)
                or sample_indices != sorted(set(sample_indices))
                or sample_indices[-1] >= math.ceil(round(duration / interval, 9))):
            raise ValueError("Invalid prepared-frame sample indices")
    cmd: list[str] = ["ffmpeg", "-y", "-loglevel", "info" if source_timestamps else "error"]
    if source_timestamps:
        cmd += ["-hide_banner", "-nostats", "-copyts", "-start_at_zero"]
    if start_time is not None:
        if source_timestamps:
            # Keep keyframe preroll: a VFR frame before the requested start
            # may still be on screen at the first requested sample.
            cmd += ["-noaccurate_seek"]
        cmd += ["-ss", str(start_time)]
    cmd += ["-i", video_path]
    if duration is not None:
        if source_timestamps:
            # -t is quantized to the output frame time base; an unaligned
            # endpoint can otherwise drop the final in-range grid sample.
            count = math.ceil(round(duration / interval, 9))
            cmd += ["-t", str(count * interval), "-frames:v", str(count if sample_indices is None else len(sample_indices))]
        else:
            cmd += ["-t", str(duration)]
    vf = f"fps=1/{interval},scale={scale_width}:-1"
    if source_timestamps:
        # Round incoming timestamps upward onto the output grid. A sample
        # therefore uses the last source frame at/before that instant, rather
        # than advancing by half an interval (fps's default nearest rounding).
        # Record input PTS before fps replaces it with its synthetic grid.
        vf = (
            f"showinfo@source=checksum=0,setpts=ceil(PTS-{start_time or 0}/TB),"
            f"showinfo@sample=checksum=0,fps=1/{interval}:start_time=0:"
            f"round=up:eof_action=pass,showinfo@output=checksum=0,scale={scale_width}:-1"
        )
        if sample_indices is not None:
            selection = "+".join(f"eq(n,{i})" for i in sample_indices)
            vf = vf.replace("showinfo@output", f"select='{selection}',showinfo@output")
        cmd += ["-map", "0:v:0", "-fps_mode", "passthrough"]
    cmd += [
        "-vf", vf,
        "-q:v", str(quality),
        "-threads", "1",
        "-strict", "unofficial",
        output_pattern,
    ]
    return cmd


def extract_frames(
    video_path: str,
    interval: float,
    output_dir: Path,
    source_id: str,
    scale_width: int = 320,
    quality: int = 5,
    start_time: float | None = None,
    duration: float | None = None,
) -> tuple[list[Path], list[str]]:
    """Extract frames at fixed interval. Returns (sorted paths, ffmpeg argv).

    Output file naming: {source_id}_{sequence:04d}.jpg (ffmpeg uses 1-based
    sequences internally, we sort the result).

    Optional start_time/duration scope extraction limits the inspected range.
    When set, frame N (1-indexed) corresponds to source time
    `start_time + (N-1) * interval`.

    Raises:
        FileNotFoundError: if the source video does not exist.
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")

    check_ffmpeg_available()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    pattern = str(output_dir / f"{source_id}_%04d.jpg")
    cmd = build_extract_frames_command(
        video_path,
        interval,
        pattern,
        scale_width,
        quality,
        start_time=start_time,
        duration=duration,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))

    paths = sorted(output_dir.glob(f"{source_id}_*.jpg"))
    return paths, cmd


def _inspection_timestamps(trace, label: str) -> tuple[array, Fraction]:
    """Read one clock into compact native PTS records, without retaining logs."""
    trace.seek(0)
    pts = array("q")
    bases = set()
    try:
        for line in trace:
            if f"[showinfo@{label} " not in line:
                continue
            base = re.search(r"config in time_base:\s*(\d+/\d+)", line)
            if base:
                bases.add(base.group(1))
            frame = re.search(r"\bn:\s*(\d+)\s+pts:\s*(\S+)\s+pts_time:", line)
            if frame:
                n, value = int(frame[1]), int(frame[2])
                if n != len(pts) or (pts and value < pts[-1]):
                    raise ValueError("Invalid presentation order")
                pts.append(value)
        if len(bases) != 1 or not pts:
            raise ValueError("Missing timestamp clock")
        time_base = Fraction(bases.pop())
        if time_base <= 0:
            raise ValueError("Invalid time base")
    except (ValueError, ZeroDivisionError, OverflowError) as exc:
        raise RuntimeError("Could not establish source timestamps for inspection frames") from exc
    return pts, time_base


def extract_inspection_frames(
    video_path: str,
    interval: float,
    output_dir: Path,
    source_id: str,
    scale_width: int,
    start_time: float,
    duration: float,
    *,
    sample_indices: list[int] | None = None,
    decode_seek_time: float | None = None,
) -> tuple[list[Path], list[float], list[str]]:
    """Sample held source frames and retain millisecond source presentation times.

    One seek/decode serves the whole window. Traces record source PTS
    (relative to container start), rebased input PTS and actual fps output PTS.
    This avoids reconstructing timestamps from either a quantized seek offset
    or the requested decimal interval.
    Optional sample_indices selects a bounded subset of that same output grid,
    before JPEG encoding; timestamps are still observed after selection.
    decode_seek_time can fast-seek input before a selected global-grid sample
    without rebasing that grid. Retained keyframe preroll still supplies held
    frames. Cloud skim uses one bounded seek per selected image.
    No nominal frame rate or output-sequence position is treated as source PTS.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")
    check_ffmpeg_available()
    cmd = build_extract_frames_command(
        video_path, interval, str(output_dir / f"{source_id}_%06d.jpg"),
        scale_width, start_time=start_time, duration=duration,
        source_timestamps=True, sample_indices=sample_indices,
    )
    if decode_seek_time is not None:
        if (start_time != 0 or sample_indices is None or not math.isfinite(decode_seek_time)
                or not 0 <= decode_seek_time <= sample_indices[0] * interval):
            raise ValueError("Invalid prepared-frame decode seek")
        cmd[cmd.index("-ss") + 1] = str(decode_seek_time)
    output_dir.mkdir(parents=True, exist_ok=True)
    # Load can cover hours, while inspect covers a small window. Spool verbose
    # FFmpeg traces to a temporary file rather than keeping every log line and
    # a Fraction object per decoded input frame in memory. Only compact native
    # PTS records and selected output times survive parsing.
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace") as trace:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=trace, text=True)
        if result.stderr:  # Also supports injected subprocess results in tests.
            trace.write(result.stderr)
        if result.returncode != 0:
            trace.seek(0, os.SEEK_END)
            trace.seek(max(0, trace.tell() - 65536))
            failed = subprocess.CompletedProcess(cmd, result.returncode, result.stdout, trace.read())
            raise RuntimeError(_failure_message("ffmpeg", failed))
        # Shared load directories can contain IDs such as camera_close or
        # camera_2 alongside camera. Only this source's numeric sequence is
        # an output of this decode; foreign frames must not acquire its PTS.
        pattern = re.compile(re.escape(source_id) + r"_([0-9]+)\.jpg")
        paths = sorted(
            (path for path in output_dir.iterdir()
             if path.is_file() and pattern.fullmatch(path.name)),
            key=lambda path: int(path.stem[len(source_id) + 1:]),
        )
        # Audio-only container tails may have no video images in the window.
        if not paths:
            return [], [], cmd
        source_pts, source_base = _inspection_timestamps(trace, "source")
        decoded_pts, decoded_base = _inspection_timestamps(trace, "sample")
        output_pts, output_base = _inspection_timestamps(trace, "output")
        if len(source_pts) != len(decoded_pts) or len(output_pts) < len(paths):
            raise RuntimeError("Could not establish source timestamps for inspection frames")
        times = []
        for pts in output_pts[:len(paths)]:
            tick = pts * output_base / decoded_base
            selected = max(0, bisect.bisect_right(decoded_pts, tick) - 1)
            times.append(round(float(source_pts[selected] * source_base), 3))
        return paths, times, cmd


def build_storyboard_frame_command(
    video_path: str,
    at_seconds: float,
    output_path: str,
    scale_width: int = 384,
    quality: int = 2,
    label: str | None = None,
    font_path: str | None = None,
) -> list[str]:
    """Argv for one storyboard tile: fast-seek extract, scale, and an
    optional burned-in timecode label.

    The label renders with ``expansion=none`` so timecode colons are
    literal text, not drawtext option separators. Bottom-left with a
    translucent box so it reads as chrome, not content. Labels need
    both ``label`` and ``font_path``; either missing skips drawtext.
    """
    vf = f"scale={scale_width}:-1"
    if label is not None and font_path is not None:
        fontsize = max(12, scale_width // 16)
        vf += (
            f",drawtext=fontfile={_filtergraph_escape(font_path)}"
            f":text={_filtergraph_escape(label)}"
            ":expansion=none"
            f":fontsize={fontsize}"
            ":fontcolor=white"
            ":box=1:boxcolor=black@0.55:boxborderw=6"
            ":x=10:y=h-th-10"
        )
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", str(at_seconds),
        "-i", video_path,
        "-frames:v", "1",
        "-vf", vf,
        "-q:v", str(quality),
        output_path,
    ]


def extract_storyboard_frame(
    video_path: str,
    at_seconds: float,
    output_path: str,
    scale_width: int = 384,
    quality: int = 2,
    label: str | None = None,
    font_path: str | None = None,
) -> list[str]:
    """Extract one labeled storyboard tile. Returns the ffmpeg argv.

    Raises:
        FileNotFoundError: if the source video does not exist.
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg fails, or succeeds without producing a
            frame (a seek past the last video frame exits 0 with an
            empty output).
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")

    check_ffmpeg_available()

    cmd = build_storyboard_frame_command(
        video_path,
        at_seconds,
        output_path,
        scale_width=scale_width,
        quality=quality,
        label=label,
        font_path=font_path,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    if not os.path.exists(output_path) or os.path.getsize(output_path) == 0:
        raise RuntimeError(
            f"ffmpeg produced no frame at {at_seconds}s — the timecode "
            "may be past the last video frame in the stream"
        )
    return cmd


def build_storyboard_padding_tile_command(
    width: int,
    height: int,
    output_path: str,
    quality: int = 2,
    label: str | None = None,
    font_path: str | None = None,
) -> list[str]:
    """Argv for a filler tile occupying grid cells past the last frame.

    Dark gray with a centered label distinguishes padding from real black
    content. Gray + '(end)' cannot be mistaken for a decoded frame.
    """
    cmd: list[str] = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi",
        # Legacy color sources can round odd dimensions down. Restore the
        # exact tile size before encoding so the mosaic graph never resets.
        "-i", f"color=c=0x262626:size={width}x{height},scale={width}:{height}",
        "-frames:v", "1",
        # Match the video tiles' full-range JPEG pixel format. lavfi
        # color is limited-range yuv420p; a mid-sequence pixel-format
        # change makes ffmpeg reinit the filter graph and the tile
        # mosaic restarts with only the padding tile in it.
        "-pix_fmt", "yuvj420p",
    ]
    if label is not None and font_path is not None:
        fontsize = max(12, width // 16)
        cmd += [
            "-vf",
            f"drawtext=fontfile={_filtergraph_escape(font_path)}"
            f":text={_filtergraph_escape(label)}"
            ":expansion=none"
            f":fontsize={fontsize}"
            ":fontcolor=0x8a8a8a"
            ":x=(w-tw)/2:y=(h-th)/2",
        ]
    cmd += ["-q:v", str(quality), "-strict", "unofficial", output_path]
    return cmd


def render_storyboard_padding_tile(
    width: int,
    height: int,
    output_path: str,
    quality: int = 2,
    label: str | None = None,
    font_path: str | None = None,
) -> list[str]:
    """Render one filler tile. Returns the ffmpeg argv.

    Raises:
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
    """
    check_ffmpeg_available()

    cmd = build_storyboard_padding_tile_command(
        width, height, output_path, quality, label=label, font_path=font_path
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return cmd


def build_storyboard_tile_command(
    frame_pattern: str,
    columns: int,
    rows: int,
    output_path: str,
    quality: int = 2,
) -> list[str]:
    """Argv that tiles numbered frame files into one composite image.

    Unused grid cells (partial last row) pad with black — the tile
    filter's default. -threads 1 for the same mjpeg thread-init
    reason as build_extract_frames_command.
    """
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-framerate", "1",
        "-i", frame_pattern,
        "-frames:v", "1",
        "-vf", f"tile={columns}x{rows}",
        "-q:v", str(quality),
        "-threads", "1",
        "-strict", "unofficial",
        output_path,
    ]


def compose_storyboard_tiles(
    frame_pattern: str,
    columns: int,
    rows: int,
    output_path: str,
    quality: int = 2,
) -> list[str]:
    """Tile extracted frames into the composite. Returns the ffmpeg argv.

    Raises:
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
    """
    check_ffmpeg_available()

    cmd = build_storyboard_tile_command(
        frame_pattern, columns, rows, output_path, quality
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return cmd


def _h264_video_args(preview: bool, video_encoder: str = "x264", review: bool = False) -> list[str]:
    """Encoder-specific quality controls for preview and full-quality renders.

    Pins yuv420p: filters such as xfade and alpha masks negotiate 4:4:4
    formats, and x264 would otherwise encode High 4:4:4 Predictive, which
    QuickTime, iOS, and many browsers cannot play.
    """
    if review:
        if preview:
            raise ValueError("Review and preview profiles cannot be combined.")
        return review_video_args(video_encoder)
    if video_encoder == "videotoolbox":
        # Independent bitrate targets, not an approximation of x264 CRF.
        return [
            "-c:v", "h264_videotoolbox", "-b:v", "2M" if preview else "12M",
            "-profile:v", "high", "-pix_fmt", "yuv420p",
        ]
    if video_encoder != "x264":
        raise ValueError(f"Expected a resolved video encoder, got {video_encoder!r}")
    if preview:
        quality = ["-preset", "ultrafast", "-crf", "28"]
    else:
        quality = ["-preset", "fast", "-crf", "18"]
    return ["-c:v", "libx264", *quality, "-pix_fmt", "yuv420p"]


# yuv420p needs even dimensions. Source-sized renders can be odd (H.264
# 4:4:4 and other codecs allow it), so pad right/bottom by at most one
# pixel rather than crop away content. A no-op on even frames.
_EVEN_DIMENSIONS_FILTER = "pad=ceil(iw/2)*2:ceil(ih/2)*2"


def _pad_graph_output_to_even(filter_parts: list[str]) -> None:
    """Route the graph's ``[outv]`` through the even-dimensions pad."""
    producers = [i for i, part in enumerate(filter_parts) if "[outv]" in part]
    assert len(producers) == 1, producers
    index = producers[0]
    filter_parts[index] = filter_parts[index].replace("[outv]", "[vodd]")
    filter_parts.append(f"[vodd]{_EVEN_DIMENSIONS_FILTER}[outv]")


def build_extract_clip_command(
    video_path: str,
    start_time: float,
    duration: float,
    output_path: str,
    precise: bool = False,
    preview: bool = False,
    video_encoder: str = "x264",
    review: bool = False,
) -> list[str]:
    """Return the argv used to extract a video segment.

    Three modes (callers pick at most one):

    - **Stream copy** (default — both flags False): ``-c copy``. Fast
      but snaps to nearest keyframe; actual duration may differ by up
      to a few seconds.
    - **Precise** (``precise=True``): re-encodes with the resolved
      video encoder + aac. Frame-accurate boundaries.
    - **Preview** (``preview=True``): re-encodes at 480p with the
      resolved encoder's preview profile.

    If both flags are True, ``preview`` wins (it already implies a
    re-encode, so the precise boundary semantic comes for free). The
    CLI surfaces this as an error before reaching here.
    """
    cmd: list[str] = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", str(start_time),
        "-i", video_path,
        "-t", str(duration),
    ]
    if review:
        if preview:
            raise ValueError("Review and preview profiles cannot be combined.")
        cmd += ["-vf", REVIEW_VIDEO_FILTER, *review_video_args(video_encoder), "-c:a", "aac"]
    elif preview:
        cmd += ["-vf", "scale=-2:480", *_h264_video_args(True, video_encoder), "-c:a", "aac"]
    elif precise:
        cmd += [
            "-vf", _EVEN_DIMENSIONS_FILTER, *_h264_video_args(False, video_encoder),
            "-c:a", "aac",
        ]
    else:
        cmd += ["-c", "copy"]
    cmd.append(output_path)
    return cmd


EXPORT_AUDIO_SAMPLE_RATE = 48000


def extract_clip(
    video_path: str,
    start_time: float,
    duration: float,
    output_path: str,
    precise: bool = False,
    preview: bool = False,
    video_encoder: str = "x264",
    review: bool = False,
) -> list[str]:
    """Extract a video segment. Returns the ffmpeg argv that was run.

    See ``build_extract_clip_command`` for stream-copy / precise /
    preview semantics.

    Raises:
        FileNotFoundError: if the source video does not exist.
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
    """
    if not os.path.exists(video_path):
        raise FileNotFoundError(f"File not found: {video_path}")

    check_ffmpeg_available()

    cmd = build_extract_clip_command(
        video_path, start_time, duration, output_path,
        precise=precise, preview=preview, video_encoder=video_encoder, review=review,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(_failure_message("ffmpeg", result))
    return cmd


def _canvas_filter(
    width: int,
    height: int,
    framing: dict | None,
) -> str:
    """Return a video filter chain that maps one segment into a canvas."""
    mode = (framing or {}).get("mode", "fill")
    anchor = (framing or {}).get("anchor", "center")
    if mode == "fit":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
        )

    x_anchor = (framing or {}).get("x")
    y_anchor = (framing or {}).get("y")
    if x_anchor is not None:
        x = f"(iw-{width})*{_format_filter_number(float(x_anchor))}"
    else:
        x = {
            "left": "0",
            "right": f"iw-{width}",
        }.get(anchor, f"(iw-{width})/2")
    if y_anchor is not None:
        y = f"(ih-{height})*{_format_filter_number(float(y_anchor))}"
    else:
        y = {
            "top": "0",
            "bottom": f"ih-{height}",
        }.get(anchor, f"(ih-{height})/2")
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height}:{x}:{y},setsar=1"
    )


def _format_filter_number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _camera_ease_expression(progress: str, ease: str) -> str:
    if ease == "linear":
        return progress
    if ease == "in":
        return f"({progress})*({progress})"
    if ease == "out":
        return f"1-(1-({progress}))*(1-({progress}))"
    if ease == "in-out":
        return f"({progress})*({progress})*(3-2*({progress}))"
    if ease == "cut":
        return "1"
    raise ValueError(f"render_layout: unknown camera ease {ease!r}")


def _camera_field_expression(
    animation: dict,
    field: str,
    *,
    frame_counter: str,
    output_fps: float,
) -> str:
    """Piecewise crop-field expression evaluated once per output frame."""
    offset = _format_filter_number(float(animation["result_local_from"]))
    fps = _format_filter_number(float(output_fps))
    local_time = f"{frame_counter}/{fps}+{offset}"
    moves = animation.get("moves", [])

    def branch(index: int, current: float) -> str:
        if index >= len(moves):
            return _format_filter_number(current)
        move = moves[index]
        start = float(move["from"])
        end = float(move["to"])
        start_text = _format_filter_number(start)
        end_text = _format_filter_number(end)
        start_value = float(move["from_crop"][field])
        end_value = float(move["to_crop"][field])
        after = branch(index + 1, end_value)
        before = _format_filter_number(current)
        if end <= start + 1e-9 or move.get("ease") == "cut":
            return f"if(lt({local_time},{start_text}),{before},{after})"
        duration = _format_filter_number(end - start)
        progress = f"(({local_time})-{start_text})/{duration}"
        eased = _camera_ease_expression(progress, move.get("ease", "in-out"))
        delta = _format_filter_number(end_value - start_value)
        interpolated = (
            f"{_format_filter_number(start_value)}+({delta})*({eased})"
        )
        return (
            f"if(lt({local_time},{start_text}),{before},"
            f"if(lt({local_time},{end_text}),{interpolated},{after}))"
        )

    return branch(0, float(animation["default_crop"][field]))


def _filter_expression(expression: str) -> str:
    """Escape an arithmetic expression embedded in one filter option."""
    return expression.replace(",", r"\,")


def _animated_camera_filter(
    animation: dict,
    region: dict,
    framing: dict | None,
    output_fps: float,
) -> str:
    """Compose source crop animation and existing slot framing.

    ``perspective`` maps the resolved source rectangle to a stable intermediate
    frame while evaluating its four corners for every output frame.  The
    following dynamic scale plus fit/pad or fill/crop stage restores the crop's
    aspect ratio and produces the exact fixed-size slot region.
    """
    on = {
        field: _camera_field_expression(
            animation, field, frame_counter="on", output_fps=output_fps
        )
        for field in ("x", "y", "w", "h")
    }
    n = {
        field: _camera_field_expression(
            animation, field, frame_counter="n", output_fps=output_fps
        )
        for field in ("w", "h")
    }
    corners = {
        "x0": on["x"],
        "y0": on["y"],
        "x1": f"({on['x']})+({on['w']})",
        "y1": on["y"],
        "x2": on["x"],
        "y2": f"({on['y']})+({on['h']})",
        "x3": f"({on['x']})+({on['w']})",
        "y3": f"({on['y']})+({on['h']})",
    }
    perspective = "perspective=" + ":".join(
        f"{key}={_filter_expression(value)}" for key, value in corners.items()
    ) + ":interpolation=cubic:sense=source:eval=frame"

    width = int(region["width"])
    height = int(region["height"])
    aspect = f"(({n['w']})/({n['h']}))"
    mode = (framing or {}).get("mode", "fill")
    if mode == "fit":
        scaled_w = f"max(2,trunc(min({width},{height}*{aspect})/2)*2)"
        scaled_h = f"max(2,trunc(min({height},{width}/{aspect})/2)*2)"
        framing_filter = (
            f"scale=w={_filter_expression(scaled_w)}:"
            f"h={_filter_expression(scaled_h)}:eval=frame,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:eval=frame,setsar=1"
        )
    else:
        scaled_w = f"max(2,trunc(max({width},{height}*{aspect})/2)*2)"
        scaled_h = f"max(2,trunc(max({height},{width}/{aspect})/2)*2)"
        anchor = (framing or {}).get("anchor", "center")
        x_anchor = (framing or {}).get("x")
        y_anchor = (framing or {}).get("y")
        if x_anchor is not None:
            crop_x = f"(iw-{width})*{_format_filter_number(float(x_anchor))}"
        else:
            crop_x = {
                "left": "0",
                "right": f"iw-{width}",
            }.get(anchor, f"(iw-{width})/2")
        if y_anchor is not None:
            crop_y = f"(ih-{height})*{_format_filter_number(float(y_anchor))}"
        else:
            crop_y = {
                "top": "0",
                "bottom": f"ih-{height}",
            }.get(anchor, f"(ih-{height})/2")
        framing_filter = (
            f"scale=w={_filter_expression(scaled_w)}:"
            f"h={_filter_expression(scaled_h)}:eval=frame,"
            f"crop={width}:{height}:{crop_x}:{crop_y},setsar=1"
        )
    return f"{perspective},{framing_filter}"


def _validate_layout_slots(
    layout_slots: list[dict],
    canvas: tuple[int, int],
    duration: float,
) -> None:
    if not layout_slots:
        raise ValueError("render_layout: empty layout_slots list")
    canvas_width, canvas_height = canvas
    if canvas_width <= 0 or canvas_height <= 0:
        raise ValueError("render_layout: canvas dimensions must be positive")
    if duration <= 0:
        raise ValueError("render_layout: duration must be positive")
    for i, slot in enumerate(layout_slots):
        for key in ("path", "source_from", "source_to", "region"):
            if key not in slot:
                raise ValueError(f"render_layout: slot {i} missing {key!r}")
        held = bool(slot.get("held"))
        invalid_range = (
            slot["source_from"] < 0
            or slot["source_from"] > slot["source_to"]
            or (not held and slot["source_from"] == slot["source_to"])
        )
        if invalid_range:
            raise ValueError(f"render_layout: invalid source range for slot {i}")
        video_seek_from = slot.get("video_seek_from", slot["source_from"])
        if video_seek_from < 0 or video_seek_from > slot["source_from"]:
            raise ValueError(
                f"render_layout: invalid video seek for slot {i}"
            )
        region = slot["region"]
        for key in ("x", "y", "width", "height"):
            if key not in region:
                raise ValueError(f"render_layout: slot {i} region missing {key!r}")
            if key in ("width", "height") and int(region[key]) <= 0:
                raise ValueError(f"render_layout: slot {i} region {key} must be positive")
        shape = slot.get("shape")
        if shape is not None:
            kind = shape.get("kind")
            if kind not in ("circle", "rounded", "rect"):
                raise ValueError(
                    f"render_layout: slot {i} unknown shape kind {kind!r}"
                )
            if kind != "rect" and not shape.get("content_mask"):
                raise ValueError(
                    f"render_layout: slot {i} shape {kind!r} requires "
                    "content_mask"
                )
            border = shape.get("border")
            if border is not None:
                width = border.get("width")
                if not isinstance(width, int) or width < 1:
                    raise ValueError(
                        f"render_layout: slot {i} border width must be a "
                        "whole number of pixels >= 1"
                    )
                if not border.get("color"):
                    raise ValueError(
                        f"render_layout: slot {i} border requires a color"
                    )
                if kind != "rect" and not border.get("disc_mask"):
                    raise ValueError(
                        f"render_layout: slot {i} border requires a "
                        "disc_mask"
                    )


def _slot_is_shaped(slot: dict) -> bool:
    shape = slot.get("shape")
    return shape is not None and shape.get("kind") in ("circle", "rounded")


def _append_layout_video_inputs(cmd: list[str], layout_slots: list[dict]) -> None:
    for slot in layout_slots:
        seek_from = slot.get("video_seek_from", slot["source_from"])
        cmd += ["-ss", str(seek_from), "-i", slot["path"]]


def _append_shape_mask_inputs(
    cmd: list[str], layout_slots: list[dict], duration: float
) -> None:
    """Append one looped still-image input per shaped slot.

    Masks always append AFTER every slot and audio input so existing
    stream numbering — including the audio ``start_index`` — never
    shifts when a slot gains a shape. The loop is bounded to the clip
    duration (plus headroom for framesync's trailing repeat): an
    unbounded ``-loop 1`` stream can keep a filter graph pulling
    frames forever in graphs that combine masks with animated-camera
    chains, spinning instead of reaching EOF.
    """
    bound = _audio_number(duration + 1.0)
    for slot in layout_slots:
        if _slot_is_shaped(slot):
            mask_input = ["-loop", "1", "-t", bound, "-i"]
            cmd += [*mask_input, slot["shape"]["content_mask"]]
            border = slot["shape"].get("border")
            if border is not None:
                cmd += [*mask_input, border["disc_mask"]]


# Keep the compositor and looped-mask inputs alive long enough for a
# single decoded frame. Source decoding itself is intentionally unbounded:
# the nearest usable VFR frame may be seconds away from the requested time.
LAYOUT_FRAME_DECODE_DURATION = 0.1


def _layout_filter_parts(
    layout_slots: list[dict],
    canvas: tuple[int, int],
    duration: float,
    *,
    output_label: str = "outv",
    output_fps: float | None = None,
    frame_decode: bool = False,
    mask_start_index: int | None = None,
    sample_offset: float | None = None,
) -> list[str]:
    canvas_width, canvas_height = canvas
    rate = f":r={output_fps}" if output_fps is not None else ""
    parts: list[str] = [
        f"color=c=black:s={canvas_width}x{canvas_height}:d={duration}{rate}[base]"
    ]
    overlay_base = "base"
    next_mask_index = mask_start_index
    for i, slot in enumerate(layout_slots):
        region = slot["region"]
        slot_label = f"slotv{i}"
        fps_filter = f",fps={output_fps}" if output_fps is not None else ""
        if slot.get("held"):
            frame_duration = 1.0 / (output_fps or 30.0)
            timing = (
                f"trim=start=0:end={frame_duration},setpts=PTS-STARTPTS,"
                f"tpad=stop_mode=clone:stop_duration={duration},"
                f"trim=end={duration}{fps_filter}"
            )
        else:
            seek_from = slot.get("video_seek_from", slot["source_from"])
            source_offset = slot["source_from"] - seek_from
            source_duration = slot["source_to"] - seek_from
            speed = float(slot.get("speed", 1.0))
            if frame_decode:
                # A VFR seek can land in a long packet void. The scene
                # planner seeks back to the last displayed frame when one
                # exists; for a leading void, FFmpeg returns the first frame
                # after the seek. Do not discard either with the 0.1s
                # compositor window — rebase whichever frame arrives first.
                timing = f"trim=start=0,setpts=(PTS-STARTPTS)/{speed}"
            elif sample_offset is not None:
                # A mixed composition supplies the phase of the first global
                # output sample within this preset clip. Keep source PTS (and
                # VFR gaps) relative to that exact origin before CFR sampling;
                # rounding up selects the frame displayed at each sample.
                origin = source_offset + sample_offset * speed
                timing = (
                    f"trim=start=0:end={source_duration},settb=1/1000000000,"
                    # Bias by one source clock tick before retiming so rescaling
                    # cannot put an aligned frame in the future at any speed.
                    f"setpts=(PTS-{origin}/TB-1)/{speed},"
                    f"fps={output_fps}:start_time=0:round=up,"
                    f"tpad=stop_mode=clone:stop_duration={duration},"
                    f"trim=end={duration}"
                )
            elif output_fps is not None:
                # VFR sources (screen recordings emit no frames while
                # the screen is static) can start a slot mid-void or
                # run out of frames before the slot ends. Fill the CFR
                # grid BEFORE the rebase — `setpts=PTS-STARTPTS` on a
                # sparse stream would silently collapse a frameless
                # lead-in — and clone-pad the tail to the full clip
                # duration so `overlay=shortest=1` cannot truncate it.
                # When issue #365's packet probe seeks before source_from,
                # start the grid at that authored offset: fps retains the
                # earlier packet and uses it to backfill a VFR lead-in.
                fill_fps = output_fps / speed
                timing = (
                    f"trim=start=0:end={source_duration},"
                    f"fps={fill_fps}:start_time={_audio_number(source_offset)},"
                    f"setpts=(PTS-STARTPTS)/{speed},"
                    f"fps={output_fps},"
                    f"tpad=stop_mode=clone:stop_duration={duration},"
                    f"trim=end={duration}"
                )
            else:
                timing = (
                    f"trim=start=0:end={source_duration},"
                    f"setpts=(PTS-STARTPTS)/{speed}{fps_filter}"
                )
        camera_crop = slot.get("camera_crop")
        camera_animation = slot.get("camera_animation")
        if camera_animation is not None and sample_offset is not None:
            camera_animation = {
                **camera_animation,
                "result_local_from": camera_animation["result_local_from"] + sample_offset,
            }
        crop_filter = ""
        if camera_crop is not None:
            crop_filter = (
                f"crop={round(camera_crop['w'])}:{round(camera_crop['h'])}:"
                f"{round(camera_crop['x'])}:{round(camera_crop['y'])},"
            )
        if camera_animation is not None:
            if output_fps is None:
                raise ValueError(
                    "render_layout: animated camera requires output_fps"
                )
            content_filter = _animated_camera_filter(
                camera_animation,
                region,
                slot.get("framing"),
                output_fps,
            )
        else:
            content_filter = (
                f"{crop_filter}"
                f"{_canvas_filter(int(region['width']), int(region['height']), slot.get('framing'))}"
            )
        shape = slot.get("shape") or {}
        border = shape.get("border")
        if _slot_is_shaped(slot):
            # The mask becomes the slot's alpha: content converts to
            # rgba, alphamerge takes luma from the looped mask input.
            # The final overlay converts back for the yuv encode.
            if next_mask_index is None:
                raise ValueError(
                    "render_layout: shaped slots require mask_start_index"
                )
            content_label = f"shaped{i}" if border is not None else slot_label
            parts.append(
                f"[{i}:v]{timing},"
                f"{content_filter},format=rgba"
                f"[slotc{i}]"
            )
            parts.append(f"[{next_mask_index}:v]format=gray[maskv{i}]")
            parts.append(f"[slotc{i}][maskv{i}]alphamerge[{content_label}]")
            next_mask_index += 1
            if border is not None:
                # The border is a color disc UNDER the content, on a
                # frame padded by the border width — an annulus over
                # the content would leave a coverage seam where two
                # antialiased edges meet at the same radius.
                from moviestar.overlays import ffmpeg_color

                border_width = int(border["width"])
                outer_w = int(region["width"]) + 2 * border_width
                outer_h = int(region["height"]) + 2 * border_width
                parts.append(
                    f"color=c={ffmpeg_color(border['color'])}:"
                    f"s={outer_w}x{outer_h}:d={duration}{rate},"
                    f"format=rgba[bcol{i}]"
                )
                parts.append(
                    f"[{next_mask_index}:v]format=gray[dmaskv{i}]"
                )
                parts.append(f"[bcol{i}][dmaskv{i}]alphamerge[disc{i}]")
                parts.append(
                    f"[disc{i}][{content_label}]"
                    f"overlay={border_width}:{border_width}[{slot_label}]"
                )
                next_mask_index += 1
        elif border is not None:
            # A sharp rectangle needs no alpha masks. Put the scaled
            # content over a larger solid-color rectangle so the edge
            # sits outside the authored region, matching shaped borders.
            from moviestar.overlays import ffmpeg_color

            border_width = int(border["width"])
            outer_w = int(region["width"]) + 2 * border_width
            outer_h = int(region["height"]) + 2 * border_width
            parts.append(
                f"[{i}:v]{timing},"
                f"{content_filter}"
                f"[rectc{i}]"
            )
            parts.append(
                f"color=c={ffmpeg_color(border['color'])}:"
                f"s={outer_w}x{outer_h}:d={duration}{rate},"
                f"format=rgba[bcol{i}]"
            )
            parts.append(
                f"[bcol{i}][rectc{i}]"
                f"overlay={border_width}:{border_width}[{slot_label}]"
            )
        else:
            chain = (
                f"[{i}:v]{timing},"
                f"{content_filter}"
                f"[{slot_label}]"
            )
            parts.append(chain)
        overlay_label = output_label if i == len(layout_slots) - 1 else f"lay{i}"
        motion = slot.get("motion")
        # A bordered bubble is larger than its content region; its
        # origin shifts back by the border width so the content lands
        # exactly where an unbordered slot would.
        border_shift = int(border["width"]) if border is not None else 0
        if motion is None:
            overlay_x = str(int(region["x"]) - border_shift)
            overlay_y = str(int(region["y"]) - border_shift)
        else:
            if motion.get("preset") != "bounce":
                raise ValueError(
                    f"render_layout: unknown slot motion {motion.get('preset')!r}"
                )
            offset = _format_filter_number(
                float(motion.get("result_time_offset", 0.0)) + (sample_offset or 0.0)
            )

            def bounce_expression(axis: str) -> str:
                velocity = _format_filter_number(float(motion["velocity"][axis]))
                bound = int(motion["bounds"][axis])
                phase = int(motion["origin"][axis]) + bound
                expression = (
                    f"abs(mod({velocity}*(t+{offset})+{phase},{2 * bound})"
                    f"-{bound})"
                )
                if border_shift:
                    expression = f"{expression}-{border_shift}"
                return f"'{expression}'"

            overlay_x = bounce_expression("x")
            overlay_y = bounce_expression("y")
        parts.append(
            f"[{overlay_base}][{slot_label}]"
            f"overlay=x={overlay_x}:y={overlay_y}:shortest=1"
            f"[{overlay_label}]"
        )
        overlay_base = overlay_label
    return parts


def _filtergraph_escape(value: str) -> str:
    """Escape a literal value for use inside ``-filter_complex``.

    Values pass through two parsers: the filter's own option parser
    (which eats ``\\``, ``'``, and ``:``) and the filtergraph parser
    (which additionally eats ``[]``, ``,``, and ``;``). Escape both
    levels, innermost first. Verified against ffmpeg 8 with drawtext
    ``expansion=none``; apostrophes, colons, percents, and backslashes
    all render literally.
    """
    level1 = "".join("\\" + ch if ch in "\\':" else ch for ch in value)
    return "".join("\\" + ch if ch in "\\'[],;" else ch for ch in level1)


# ---- Spoken-word highlight rendering (ASS/libass lane) ----
#
# drawtext draws one string in one color, so per-word highlighting
# renders through the `ass` filter instead: one Dialogue event per
# token window, with the active word wrapped in an inline color
# override. libass lays out identical text identically across events,
# so only the word color changes frame to frame.

_ASS_ALIGNMENT = {
    "bottom-left": 1,
    "bottom-center": 2,
    "bottom-right": 3,
    "left": 4,
    "center": 5,
    "right": 6,
    "top-left": 7,
    "top-center": 8,
    "top-right": 9,
}


def _ass_color(css_color: str, alpha: float = 1.0, *, where: str = "color") -> str:
    """CSS-ish color -> ASS &HAABBGGRR& (alpha 00 = opaque)."""
    from .overlays import ffmpeg_color

    try:
        return _ass_ffmpeg_color(ffmpeg_color(css_color, alpha))
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from exc


def _ass_ffmpeg_color(color: str) -> str:
    """Convert an already opacity-composed drawtext color to ASS."""
    value, alpha = color.lower().rsplit("@", 1)
    if value.startswith("0x"):
        value = value[2:]
    else:
        from .color_names import NAMED_COLORS
        value = NAMED_COLORS.get(value, value)
    if not re.fullmatch(r"[0-9a-f]{6}", value):
        raise ValueError(
            f"Color {color!r} is not supported for spoken-word "
            f"highlighted captions; use a hex color like #ffe94a."
        )
    r, g, b = value[0:2], value[2:4], value[4:6]
    ass_alpha = round((1.0 - min(max(float(alpha), 0.0), 1.0)) * 255)
    return f"&H{ass_alpha:02X}{b.upper()}{g.upper()}{r.upper()}"


def _ass_timestamp(seconds: float) -> str:
    """Seconds -> ASS h:mm:ss.cc timestamp (centisecond precision)."""
    total_cs = max(0, int(round(seconds * 100)))
    h, rem = divmod(total_cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    """Escape libass override-block braces in literal text."""
    return text.replace("{", "\\{").replace("}", "\\}")


def _ass_style_name(overlay_id: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in overlay_id)


def _ass_event_text(
    plan: dict, active_word: int | None, base_color: str, highlight_color: str
) -> str:
    """One Dialogue event's text: wrapped lines joined with \\N, the
    active word (by global index across lines) recolored inline."""
    word_index = 0
    out_lines = []
    for line in plan["lines"]:
        rendered = []
        for word in line.split():
            escaped = _ass_escape(word)
            if word_index == active_word:
                # ASS inline RGB overrides ignore the style color's AA byte.
                # Apply alpha separately and restore it for the following words.
                rendered.append(
                    f"{{\\1c&H{highlight_color[4:]}&\\1a&H{highlight_color[2:4]}&}}{escaped}"
                    f"{{\\1c&H{base_color[4:]}&\\1a&H{base_color[2:4]}&}}"
                )
            else:
                rendered.append(escaped)
            word_index += 1
        out_lines.append(" ".join(rendered))
    return "\\N".join(out_lines)


def highlight_events(plan: dict) -> list[dict]:
    """Canonical ASS event windows, including centisecond rounding and gaps.

    Export and native caption painting consume the same events. Times remain
    ASS timestamps so callers cannot accidentally use unquantized word times.
    """
    events = []
    def emit(start, end, active):
        if end - start <= 0.0005:
            return
        first, last = _ass_timestamp(start), _ass_timestamp(end)
        if first == last:
            last = _ass_timestamp(start + 0.01)
        events.append({'from': first, 'to': last, 'word_index': active})
    cursor = plan['enable_from']
    for token in sorted(plan['highlight']['tokens'], key=lambda t: t['from_local']):
        token_from = max(token['from_local'], cursor)
        if token_from > cursor:
            emit(cursor, token_from, None)
        emit(token_from, token['to_local'], token['word_index'])
        cursor = max(cursor, token['to_local'])
    if cursor < plan['enable_to']:
        emit(cursor, plan['enable_to'], None)
    return events


def build_highlight_ass(
    overlay_plans: list[dict], canvas: tuple[int, int]
) -> str:
    """ASS document rendering the highlight-lane plans on a canvas.

    One Style per plan; per plan, one Dialogue event per token window
    (active word recolored) plus gap events (no active word) so the
    caption never blinks between words. Layer preserves render order.
    """
    width, height = canvas
    styles: list[str] = []
    events: list[str] = []
    for layer, plan in enumerate(overlay_plans):
        highlight = plan["highlight"]
        resolved = plan["resolved_style"]
        opacity = plan["opacity"]
        base_color = _ass_color(
            resolved.get("color", "#ffffff"), opacity,
            where=f"{plan['id']}.style.resolved.color",
        )
        highlight_color = _ass_color(
            highlight["color"], opacity, where=f"{plan['id']}.highlight.color",
        )
        stroke = plan.get("stroke")
        outline = stroke["width"] if stroke else 0
        outline_color = (
            _ass_color(
                resolved.get("stroke_color", "#000000"), opacity,
                where=f"{plan['id']}.style.resolved.stroke_color",
            )
            if stroke
            else _ass_color("#000000", 0.0)
        )
        shadow_px = 0
        back_color = outline_color
        if plan.get("shadow"):
            shadow_px = max(
                abs(plan["shadow"].get("x", 0)), abs(plan["shadow"].get("y", 0))
            )
            # With BorderStyle=1 libass uses BackColour as shadow color.
            back_color = _ass_ffmpeg_color(plan["shadow"]["color"])
        bold = -1 if plan["font"]["weight"] == "bold" else 0
        style_name = _ass_style_name(plan["id"])
        ass_family = plan["font"].get("ass_family") or plan["font"]["family"]
        styles.append(
            f"Style: {style_name},{ass_family},"
            f"{plan['font_size']},{base_color},{base_color},"
            f"{outline_color},{back_color},{bold},0,0,0,100,100,0,0,1,"
            f"{outline},{shadow_px},5,0,0,0,1"
        )

        alignment = _ASS_ALIGNMENT.get(plan["anchor"], 5)
        ax, ay = plan["anchor_point"]
        prefix = (
            f"{{\\an{alignment}\\pos({round(ax, 2)},{round(ay, 2)})\\q2}}"
        )

        for event in highlight_events(plan):
            text = _ass_event_text(plan, event['word_index'], base_color, highlight_color)
            events.append(
                f"Dialogue: {layer},{event['from']},"
                f"{event['to']},{style_name},,0,0,0,,{prefix}{text}"
            )

    return "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {width}",
            f"PlayResY: {height}",
            "WrapStyle: 2",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, "
            "SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
            "MarginV, Encoding",
            *styles,
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
            "MarginV, Effect, Text",
            *events,
            "",
        ]
    )


def _drawtext_filter(
    plan: dict,
    line: str,
    x_expr: str,
    y_expr: str,
    enable: tuple[float, float] | None,
) -> str:
    """One drawtext filter for one wrapped line of an overlay plan.

    One filter per line keeps horizontal alignment glyph-accurate
    (``text_w`` is per-line); drawtext itself can't center multi-line
    text on the ffmpeg versions we support.
    """
    parts = [
        f"drawtext=fontfile={_filtergraph_escape(plan['font']['path'])}",
        f"text={_filtergraph_escape(line)}",
        "expansion=none",
        # Prefer outlines from the selected face over embedded bitmap strikes:
        # drawtext cannot render 1bpp strikes or apply its outline stroke to them.
        "ft_load_flags=no_bitmap",
        f"fontsize={plan['font_size']}",
        f"fontcolor={plan['font_color']}",
    ]
    if plan.get("stroke"):
        parts.append(f"borderw={plan['stroke']['width']}")
        parts.append(f"bordercolor={plan['stroke']['color']}")
    if plan.get("box"):
        parts.append("box=1")
        parts.append(f"boxcolor={plan['box']['color']}")
        if plan["box"]["borderw"]:
            parts.append(f"boxborderw={plan['box']['borderw']}")
    if plan.get("shadow"):
        parts.append(f"shadowx={plan['shadow']['x']}")
        parts.append(f"shadowy={plan['shadow']['y']}")
        parts.append(f"shadowcolor={plan['shadow']['color']}")
    parts.append(f"x={x_expr}")
    parts.append(f"y={y_expr}")
    if enable is not None:
        start, end = enable
        parts.append(f"enable=gte(t\\,{start})*lt(t\\,{end})")
    return ":".join(parts)


def build_overlay_filter_parts(
    overlay_plans: list[dict],
    canvas: tuple[int, int],
    duration: float,
    *,
    input_label: str,
    output_label: str,
    static: bool = False,
    highlight_ass: tuple[str, str] | None = None,
    label_prefix: str = "",
) -> list[str]:
    """Filter parts that burn overlay plans onto a composed stream.

    Plans arrive pre-sorted in render order (z_index, track, id) from
    :func:`moviestar.overlays.plan_overlays`; painter's-algorithm
    chaining makes later plans render on top.

    Three shapes per plan:
    - no rotation: drawtext directly on the running stream, timed with
      a half-open ``gte(t,from)*lt(t,to)`` enable window;
    - rotation: text drawn centered on a transparent full-canvas lane,
      rotated with ``rotw``/``roth`` expansion so corners never clip,
      then overlaid with its center at the anchor target;
    - spoken-word highlight: all highlight-lane plans render in one
      ``ass`` filter pass (``highlight_ass`` = (file path, fontsdir)),
      inserted at the first highlight plan's position so z-order holds.

    ``static=True`` drops enable windows for single-frame renders,
    where plans were already filtered to the frame's timestamp.
    """
    if not overlay_plans:
        return [] if input_label == output_label else [
            f"[{input_label}]null[{output_label}]"
        ]
    if any(p.get("highlight") for p in overlay_plans) and highlight_ass is None:
        raise ValueError(
            "render_overlays: spoken-word highlight plans require a "
            "highlight_ass (path, fontsdir) input"
        )
    width, height = canvas
    parts: list[str] = []
    current = input_label

    # One chain step per drawtext plan plus (at most) one ass step for
    # all highlight plans, placed at the first highlight plan's slot.
    steps: list[dict] = []
    ass_emitted = False
    for plan in overlay_plans:
        if plan.get("highlight"):
            if not ass_emitted:
                steps.append({"ass": True})
                ass_emitted = True
            continue
        steps.append({"plan": plan})

    for i, step in enumerate(steps):
        out = output_label if i == len(steps) - 1 else f"{label_prefix}txt{i}"
        if step.get("ass"):
            ass_path, fontsdir = highlight_ass
            parts.append(
                f"[{current}]ass=filename={_filtergraph_escape(ass_path)}"
                f":fontsdir={_filtergraph_escape(fontsdir)}[{out}]"
            )
            current = out
            continue
        plan = step["plan"]
        enable = None if static else (plan["enable_from"], plan["enable_to"])
        if plan["rotate_deg"]:
            radians = f"{plan['rotate_deg']}*PI/180"
            lane_chain = [
                f"color=c=black@0.0:s={width}x{height}:d={max(duration, 0.001)}",
                "format=rgba",
            ]
            block_h = plan["estimated_bounds"]["height"]
            for line_index, line in enumerate(plan["lines"]):
                # Lane text centers on the lane; the overlay step places it.
                y_centered = (
                    f"(h-{block_h})/2+{line_index * plan['line_height']}"
                )
                lane_chain.append(
                    _drawtext_filter(
                        plan, line, "(w-text_w)/2", y_centered, None
                    )
                )
            if plan["opacity"] < 1.0:
                lane_chain.append(f"colorchannelmixer=aa={plan['opacity']}")
            lane_chain.append(
                f"rotate={radians}:ow=rotw({radians}):oh=roth({radians})"
                f":c=none"
            )
            lane_label = f"{label_prefix}txtlane{i}"
            parts.append(",".join(lane_chain) + f"[{lane_label}]")
            cx, cy = plan["lane_center"]
            overlay_opts = [
                f"x={round(cx, 2)}-overlay_w/2",
                f"y={round(cy, 2)}-overlay_h/2",
            ]
            if enable is not None:
                overlay_opts.append(
                    f"enable=gte(t\\,{enable[0]})*lt(t\\,{enable[1]})"
                )
            parts.append(
                f"[{current}][{lane_label}]overlay="
                + ":".join(overlay_opts)
                + f"[{out}]"
            )
        else:
            chain = [
                _drawtext_filter(plan, line, x_expr, y_expr, enable)
                for line, (x_expr, y_expr) in zip(
                    plan["lines"], plan["line_exprs"]
                )
            ]
            parts.append(f"[{current}]" + ",".join(chain) + f"[{out}]")
        current = out
    return parts


def _append_audio_from_inputs(
    cmd: list[str],
    start_index: int,
    audio_from_input: tuple[str, list[tuple[float, float]]] | None,
) -> list[str]:
    if audio_from_input is None:
        return []
    af_path, af_slices = audio_from_input
    if not af_slices:
        raise ValueError("render_layout: audio_from_input requires at least one slice")
    labels: list[str] = []
    for j, (af_from, af_to) in enumerate(af_slices):
        if af_from < 0 or af_from >= af_to:
            raise ValueError(
                f"render_layout: invalid audio_from_input slice ({af_from}, {af_to})"
            )
        # Seeking to zero can discard the AAC priming packet and its first
        # playable samples. Only seek when there is actually time to skip.
        if af_from:
            af_from_text = _audio_number(af_from) if "e" in str(af_from).lower() else str(af_from)
            cmd += ["-ss", af_from_text]
        cmd += ["-i", af_path]
        labels.append(f"af{j}")
    return labels


def _audio_from_filter_parts(
    *,
    start_index: int,
    audio_from_input: tuple[str, list[tuple[float, float]]] | None,
    audio_speed: float = 1.0,
    audio_format: str | None = None,
    prefix: str = "af",
) -> tuple[list[str], str | None]:
    if audio_from_input is None:
        return [], None
    _af_path, af_slices = audio_from_input
    parts: list[str] = []
    labels: list[str] = []
    for j, (af_from, af_to) in enumerate(af_slices):
        duration = af_to - af_from
        label = f"{prefix}{j}"
        retime = ""
        if not math.isclose(audio_speed, 1.0):
            remaining = audio_speed
            factors: list[float] = []
            while remaining > 2.0 + 1e-9:
                factors.append(2.0)
                remaining /= 2.0
            while remaining < 0.5 - 1e-9:
                factors.append(0.5)
                remaining /= 0.5
            if not math.isclose(remaining, 1.0):
                factors.append(remaining)
            retime = "," + ",".join(f"atempo={factor}" for factor in factors)
        duration_text = _audio_number(duration) if "e" in str(duration).lower() else str(duration)
        parts.append(
            f"[{start_index + j}:a]aresample={AUDIO_MIX_SAMPLE_RATE}:async=1:first_pts=0,"
            + (audio_format + "," if audio_format else "")
            + f"apad,atrim=start=0:end={duration_text},"
            f"asetpts=PTS-STARTPTS{retime}[{label}]"
        )
        labels.append(f"[{label}]")
    if len(labels) == 1:
        return parts, labels[0]
    out_label = f"{prefix}out"
    parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[{out_label}]")
    return parts, f"[{out_label}]"


def build_render_layout_video_command(
    layout_slots: list[dict],
    output_path: str,
    canvas: tuple[int, int],
    duration: float,
    preview: bool = False,
    audio_from_input: tuple[str, list[tuple[float, float]]] | None = None,
    overlay_plans: list[dict] | None = None,
    highlight_ass: tuple[str, str] | None = None,
    audio_speed: float = 1.0,
    output_fps: float | None = None,
    video_encoder: str = "x264",
    frame_sequence: str | None = None,
    sample_offset: float | None = None,
    frame_stream: bool = False,
    review: bool = False,
    stream_copy_compatible: bool = False,
    preset_b_frames: bool = False,
) -> list[str]:
    """Render simultaneous layout slots composited onto one canvas.

    ``sample_offset`` phases preset samples within an authored window; callers
    supply a duration of whole frames while audio keeps its authored slices.
    """
    if sample_offset is not None:
        if (
            output_fps is None or output_fps <= 0 or not math.isfinite(sample_offset)
            or sample_offset < -1e-9 or sample_offset >= 1 / output_fps + 1e-9
            or frame_sequence is not None or frame_stream
        ):
            raise ValueError("render_layout: invalid preset sample_offset or output_fps")
    if frame_stream and frame_sequence is not None:
        raise ValueError('render_layout: choose a frame stream or PNG sequence')
    external_frames = frame_stream or frame_sequence is not None
    if not external_frames:
        _validate_layout_slots(layout_slots, canvas, duration)
    cmd: list[str] = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-progress", "pipe:2", "-nostats",
    ]
    if frame_stream:
        cmd += ['-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{canvas[0]}x{canvas[1]}',
                '-framerate', str(output_fps or 30), '-thread_queue_size', '1', '-i', 'pipe:0']
    elif frame_sequence is None:
        _append_layout_video_inputs(cmd, layout_slots)
    else:
        cmd += ['-framerate', str(output_fps or 30), '-start_number', '0', '-i', frame_sequence]
    video_inputs = len(layout_slots) if not external_frames else 1
    _append_audio_from_inputs(cmd, video_inputs, audio_from_input)
    audio_input_count = len(audio_from_input[1]) if audio_from_input else 0
    if not external_frames:
        _append_shape_mask_inputs(cmd, layout_slots, duration)

    # Overlays burn in at canvas resolution, before any preview
    # downscale, so preview and full renders show identical text.
    # Direct-raster spatial previews already arrive at even (width, 480) frames.
    needs_preview_scale = preview and not (
        external_frames and canvas[1] == 480 and canvas[0] >= 2 and canvas[0] % 2 == 0
    )
    composed_label = "vlaid" if overlay_plans else (
        "vraw" if needs_preview_scale else "outv"
    )
    if not external_frames:
        filter_parts = _layout_filter_parts(
            layout_slots, canvas, duration, output_label=composed_label,
            output_fps=output_fps, mask_start_index=video_inputs + audio_input_count,
            **({'sample_offset': sample_offset} if sample_offset is not None else {}),
        )
    else:
        filter_parts = [f'[0:v]trim=duration={duration},setpts=PTS-STARTPTS,setsar=1[{composed_label}]']
    if overlay_plans:
        filter_parts.extend(
            build_overlay_filter_parts(
                overlay_plans,
                canvas,
                duration,
                input_label=composed_label,
                output_label="vraw" if needs_preview_scale else "outv",
                highlight_ass=highlight_ass,
            )
        )
    audio_parts, audio_label = _audio_from_filter_parts(
        start_index=video_inputs,
        audio_from_input=audio_from_input,
        audio_speed=audio_speed,
    )
    filter_parts.extend(audio_parts)
    if needs_preview_scale:
        filter_parts.append("[vraw]scale=-2:480[outv]")

    cmd += ["-filter_complex", ";".join(filter_parts), "-map", "[outv]"]
    if audio_label is not None:
        cmd += ["-map", audio_label]
    # FFmpeg 7.0 can lose nominal rate across a complex graph and default
    # to 25 fps even when the input is declared as 30 fps. The caller's
    # authored cadence must also reach the output encoder explicitly.
    if external_frames or output_fps is not None:
        cmd += ["-r", str(output_fps or 30)]
    cmd += _h264_video_args(preview, video_encoder, review=review)
    if stream_copy_compatible:
        # Spatial streams and timelines with tiny clips retain zero
        # reorder delay. Eligible preset timelines opt in as a unit.
        cmd += ["-bf", "3" if preset_b_frames else "0"]
        if not external_frames and output_fps and audio_label is None:
            # A preset overlay graph can emit a trailing frame at the cut.
            # Direct concat cannot trim it. The preset planner admits only
            # frame-aligned clips and supplies an exact whole-frame duration.
            cmd += ["-frames:v", str(round(duration * output_fps))]
    if audio_label is not None:
        cmd += ["-c:a", "aac"]
    # The video filter limits the finite PNG sequence independently. An
    # output-level -t would also truncate an authored audio slice whenever
    # its duration exceeds the quantized video frame count / output_fps.
    cmd.append(output_path)
    return cmd


def build_render_layout_frame_command(
    layout_slots: list[dict],
    output_path: str,
    canvas: tuple[int, int],
    quality: int = 2,
    overlay_plans: list[dict] | None = None,
    highlight_ass: tuple[str, str] | None = None,
) -> list[str]:
    """Render one composited layout frame to an image file."""
    _validate_layout_slots(
        layout_slots, canvas, duration=LAYOUT_FRAME_DECODE_DURATION
    )
    cmd: list[str] = ["ffmpeg", "-y", "-loglevel", "error"]
    _append_layout_video_inputs(cmd, layout_slots)
    _append_shape_mask_inputs(
        cmd, layout_slots, LAYOUT_FRAME_DECODE_DURATION
    )
    if overlay_plans:
        filter_parts = _layout_filter_parts(
            layout_slots,
            canvas,
            LAYOUT_FRAME_DECODE_DURATION,
            output_label="vlaid",
            frame_decode=True,
            mask_start_index=len(layout_slots),
        )
        # Single frame: plans were filtered to the frame's timestamp
        # already, so enable windows are dropped (static=True).
        filter_parts.extend(
            build_overlay_filter_parts(
                overlay_plans,
                canvas,
                LAYOUT_FRAME_DECODE_DURATION,
                input_label="vlaid",
                output_label="outv",
                static=True,
                highlight_ass=highlight_ass,
            )
        )
    else:
        filter_parts = _layout_filter_parts(
            layout_slots,
            canvas,
            LAYOUT_FRAME_DECODE_DURATION,
            frame_decode=True,
            mask_start_index=len(layout_slots),
        )
    cmd += [
        "-filter_complex", ";".join(filter_parts),
        "-map", "[outv]",
        "-frames:v", "1",
        "-q:v", str(quality),
        output_path,
    ]
    return cmd


def build_render_layout_frames_command(
    layout_slots: list[dict],
    output_pattern: str,
    canvas: tuple[int, int],
    duration: float,
    interval: float,
    scale_width: int = 320,
    quality: int = 5,
    overlay_plans: list[dict] | None = None,
    highlight_ass: tuple[str, str] | None = None,
) -> list[str]:
    """Render a sequence of composited layout thumbnails."""
    if interval <= 0:
        raise ValueError("render_layout: interval must be positive")
    _validate_layout_slots(layout_slots, canvas, duration)
    cmd: list[str] = ["ffmpeg", "-y", "-loglevel", "error"]
    _append_layout_video_inputs(cmd, layout_slots)
    _append_shape_mask_inputs(cmd, layout_slots, duration)
    composed_label = "vlaid" if overlay_plans else "vraw"
    filter_parts = _layout_filter_parts(
        layout_slots, canvas, duration, output_label=composed_label,
        mask_start_index=len(layout_slots),
    )
    if overlay_plans:
        # Overlays apply at canvas resolution before thumbnail
        # downscale so text lands in thumbnails too.
        filter_parts.extend(
            build_overlay_filter_parts(
                overlay_plans,
                canvas,
                duration,
                input_label=composed_label,
                output_label="vraw",
                highlight_ass=highlight_ass,
            )
        )
    filter_parts.append(f"[vraw]fps=1/{interval},scale={scale_width}:-1[outv]")
    cmd += [
        "-filter_complex", ";".join(filter_parts),
        "-map", "[outv]",
        "-q:v", str(quality),
        "-threads", "1",
        "-strict", "unofficial",
        output_pattern,
    ]
    return cmd


def _timed_video_assembly_parts(
    durations: list[float], transitions: dict[int, dict], output_label: str,
) -> list[str]:
    """Place rendered scene groups on authored time before the final CFR pass.

    Encoded clips end on a frame grid; their rounded durations must never
    become the next scene's start. Blend contiguous dissolve groups locally,
    then temporally interleave those groups at their authored offsets. Dips
    already have their half-fades on the input lanes and remain hard cuts.
    """
    starts = [math.fsum(durations[:i]) for i in range(len(durations))]
    parts: list[str] = []
    groups: list[tuple[str, float]] = []
    current = "v0"
    group_start = 0.0
    for i in range(1, len(durations)):
        transition = transitions.get(i)
        if transition is not None and transition["type"] == "dissolve":
            duration = float(transition["duration"])
            offset = starts[i] - group_start - duration / 2
            next_label = f"vx{i}"
            parts.append(
                f"[{current}][v{i}]xfade=transition=fade:"
                f"duration={_audio_number(duration)}:"
                f"offset={_audio_number(offset)}[{next_label}]"
            )
            current = next_label
        else:
            groups.append((current, group_start))
            current, group_start = f"v{i}", starts[i]
    groups.append((current, group_start))
    if len(groups) == 1:
        parts.append(f"[{current}]null[{output_label}]")
        return parts
    labels = []
    for i, (label, start) in enumerate(groups):
        out = f"vtimed{i}"
        parts.append(
            f"[{label}]setpts=PTS-STARTPTS+{_audio_number(start)}/TB[{out}]"
        )
        labels.append(f"[{out}]")
    parts.append(
        f"{''.join(labels)}interleave=nb_inputs={len(groups)}:"
        f"duration=longest[{output_label}]"
    )
    return parts


def build_render_segments_command(
    segments: list[tuple[str, float, float]],
    output_path: str,
    precise: bool = False,
    preview: bool = False,
    segment_has_audio: list[bool] | None = None,
    segment_fps: list[float] | None = None,
    fill_missing_audio_with_silence: bool = False,
    segment_resolutions: list[tuple[int, int] | None] | None = None,
    audio_from_input: tuple[str, list[tuple[float, float]]] | None = None,
    audio_join_fade: float | None = None,
    output_canvas: tuple[int, int] | None = None,
    segment_framings: list[dict | None] | None = None,
    overlay_plans: list[dict] | None = None,
    overlay_canvas: tuple[int, int] | None = None,
    highlight_ass: tuple[str, str] | None = None,
    output_fps: float | None = None,
    video_segment_durations: list[float] | None = None,
    video_transitions: list[dict] | None = None,
    video_encoder: str = "x264",
    review: bool = False,
    video_sample_offsets: list[float] | None = None,
) -> list[str]:
    """Render multiple source-time ranges concatenated to one output.

    ``segments`` is a list of ``(source_path, src_from, src_to)`` tuples
    rendered in order. Multi-segment lists emit **one ``-i`` per segment,
    each preceded by its own ``-ss <src_from>``** so ffmpeg fast-seeks
    each input to its segment start instead of demuxing from t=0. On
    large source files this avoids decoding each file from its beginning.
    With an explicit output cadence, zero-time inputs omit the redundant
    seek so AAC's priming packet remains available to the decoder.

    The trade-off versus the input-dedup shape (one ``-i`` per
    unique source, multiple ``trim`` filters from t=0) is that we open
    each source file multiple times when a single source contributes
    multiple segments. Memory cost is negligible; the win is that each
    decoder only processes its own slice, not the entire source from t=0.

    Single-segment lists defer to :func:`build_extract_clip_command` so
    the trim-only argv shape is preserved (stream-copy stays cheap).
    Multi-segment lists always re-encode via filter_complex concat —
    ``-c copy`` is incompatible with filter graphs, and stream-copy
    across keyframe boundaries was already approximate.

    ``segment_has_audio`` is a parallel list indicating which segments
    have an audio stream. Defaults to "all have audio" if omitted. If
    *any* segment is audio-less, the output drops audio entirely unless
    ``fill_missing_audio_with_silence`` is true, in which case segments
    with audio keep it and audio-less segments receive generated silence.

    ``segment_fps`` is a parallel list of source frame rates. When supplied,
    each segment is filled onto that CFR grid before timestamps are rebased,
    preserving frameless VFR spans, then clone-padded to its authored duration.

    ``output_fps`` places clips at their authored timeline offsets and enforces
    one final cadence. Audio is assembled independently on the sample clock,
    so individual clips' frame rounding cannot accumulate or move audio joins.
    Supplying it disables the single-segment stream-copy shortcut.

    ``video_segment_durations`` and ``video_transitions`` render scene-owned
    visual transition handles without changing the authored result or audio
    timeline. Video clips may be longer than their matching ``segments`` entry;
    audio is still trimmed to the original segment duration. Each transition
    names the incoming clip index, Moviestar transition type, and duration.

    ``video_sample_offsets`` records how far each clip's first global output
    sample lies after its authored video origin (including dissolve preroll).
    Dip fades use this phase before timestamps are rebased for concatenation;
    audio and the number/order of sampled frames remain unchanged.

    ``audio_from_input``: when set, replaces per-segment
    audio with a single audio track sourced from one named source. The
    tuple is ``(path, [(src_from, src_to), ...])`` — one or more
    source-time slices of that source's edited result, summing to the
    composition duration. Extra ``-i`` inputs are appended after the
    video segments (input indices ``[n, n+k)``), atrim'd to their
    slices, joined with audio-only concat, and mapped as the
    output's only audio. ``segment_has_audio`` is ignored under this
    path — the named source's audio is authoritative. Single-segment
    video shortcut is also skipped (filter_complex required to mix a
    custom audio track).

    ``output_canvas`` / ``segment_framings``: when set, every
    segment is scaled into the requested output canvas before concat.
    ``fill`` scales to cover then crops according to the anchor; ``fit``
    scales to fit then pads. This intentionally skips the single-segment
    stream-copy shortcut because canvas rendering needs a filter graph.
    """
    if not segments:
        raise ValueError("render_segments: empty segments list")

    if segment_has_audio is None:
        segment_has_audio = [True] * len(segments)
    if len(segment_has_audio) != len(segments):
        raise ValueError(
            "render_segments: segment_has_audio length must match segments"
        )
    if segment_fps is not None:
        if len(segment_fps) != len(segments):
            raise ValueError(
                "render_segments: segment_fps length must match segments"
            )
        if any(fps <= 0 for fps in segment_fps):
            raise ValueError("render_segments: segment_fps values must be positive")
    if output_fps is not None and output_fps <= 0:
        raise ValueError("render_segments: output_fps must be positive")
    if (video_segment_durations is None) != (video_transitions is None):
        raise ValueError(
            "render_segments: video_segment_durations and video_transitions "
            "must be supplied together"
        )
    if video_sample_offsets is not None:
        if video_transitions is None or len(video_sample_offsets) != len(segments):
            raise ValueError(
                "render_segments: video_sample_offsets requires video transitions "
                "and one offset per segment"
            )
        if any(isinstance(offset, bool) or not isinstance(offset, (int, float))
               or not math.isfinite(offset) or offset < 0 for offset in video_sample_offsets):
            raise ValueError("render_segments: video_sample_offsets must be finite and non-negative")
    if video_segment_durations is not None:
        if len(video_segment_durations) != len(segments):
            raise ValueError(
                "render_segments: video_segment_durations length must match "
                "segments"
            )
        for i, (video_duration, segment) in enumerate(
            zip(video_segment_durations, segments)
        ):
            authored_duration = segment[2] - segment[1]
            if (
                isinstance(video_duration, bool)
                or not isinstance(video_duration, (int, float))
                or not math.isfinite(video_duration)
                or video_duration + 1e-9 < authored_duration
            ):
                raise ValueError(
                    "render_segments: video_segment_durations must be finite "
                    f"and no shorter than authored segment {i}"
                )
    transitions_by_index: dict[int, dict] = {}
    video_prerolls = [0.0] * len(segments)
    if video_transitions is not None:
        required_video_durations = [
            segment[2] - segment[1] for segment in segments
        ]
        for transition in video_transitions:
            if not isinstance(transition, dict):
                raise ValueError(
                    "render_segments: each video transition must be an object"
                )
            incoming_index = transition.get("incoming_index")
            if (
                not isinstance(incoming_index, int)
                or incoming_index <= 0
                or incoming_index >= len(segments)
                or incoming_index in transitions_by_index
            ):
                raise ValueError(
                    "render_segments: each transition incoming_index must be "
                    "a unique internal segment boundary"
                )
            transition_type = transition.get("type")
            if transition_type not in {"dissolve", "dip-black", "dip-white"}:
                raise ValueError(
                    "render_segments: unknown video transition type "
                    f"{transition_type!r}"
                )
            duration = transition.get("duration")
            if (
                isinstance(duration, bool)
                or not isinstance(duration, (int, float))
                or not math.isfinite(duration)
                or duration <= 0
            ):
                raise ValueError(
                    "render_segments: video transition duration must be positive"
                )
            adjacent_durations = [
                segments[incoming_index - 1][2]
                - segments[incoming_index - 1][1],
                segments[incoming_index][2] - segments[incoming_index][1],
            ]
            if duration > 2 * min(adjacent_durations) + 1e-9:
                raise ValueError(
                    "render_segments: video transition duration exceeds its "
                    "adjacent segment windows"
                )
            transitions_by_index[incoming_index] = transition
            if transition_type == "dissolve":
                half = float(duration) / 2
                required_video_durations[incoming_index - 1] += half
                required_video_durations[incoming_index] += half
                video_prerolls[incoming_index] += half
        assert video_segment_durations is not None
        for i, (actual, required) in enumerate(
            zip(video_segment_durations, required_video_durations)
        ):
            if actual + 1e-9 < required:
                raise ValueError(
                    "render_segments: video_segment_durations lacks the "
                    f"required dissolve handles for segment {i}"
                )
    if fill_missing_audio_with_silence and audio_from_input is not None:
        raise ValueError(
            "render_segments: fill_missing_audio_with_silence is incompatible "
            "with audio_from_input"
        )
    if audio_join_fade is not None:
        if audio_join_fade < 0:
            raise ValueError("render_segments: audio_join_fade cannot be negative")
        if audio_join_fade == 0:
            audio_join_fade = None
    if audio_join_fade is not None:
        shortest_segment = min(src_to - src_from for _path, src_from, src_to in segments)
        max_fade = shortest_segment / 2
        if audio_join_fade > max_fade:
            raise ValueError(
                "render_segments: audio_join_fade must be no longer than half "
                "the shortest segment duration"
            )
    if audio_join_fade is not None and audio_from_input is not None:
        raise ValueError(
            "render_segments: audio_join_fade is incompatible with audio_from_input"
        )

    if audio_from_input is not None:
        af_path, af_slices = audio_from_input
        if not af_slices:
            raise ValueError(
                "render_segments: audio_from_input requires at least one slice"
            )
        for af_from, af_to in af_slices:
            if af_from < 0 or af_from >= af_to:
                raise ValueError(
                    f"render_segments: invalid audio_from_input slice "
                    f"({af_from}, {af_to})"
                )
        # Named-source audio wins; ignore per-segment audio presence.
        use_audio = True
    else:
        use_audio = (
            any(segment_has_audio)
            if fill_missing_audio_with_silence
            else all(segment_has_audio)
        )

    if segment_resolutions is not None and len(segment_resolutions) != len(segments):
        raise ValueError(
            "render_segments: segment_resolutions length must match segments"
        )
    if output_canvas is None and segment_framings is not None:
        raise ValueError("render_segments: segment_framings requires output_canvas")
    if output_canvas is not None:
        canvas_width, canvas_height = output_canvas
        if canvas_width <= 0 or canvas_height <= 0:
            raise ValueError("render_segments: output_canvas dimensions must be positive")
        if segment_framings is None:
            segment_framings = [None] * len(segments)
        if len(segment_framings) != len(segments):
            raise ValueError(
                "render_segments: segment_framings length must match segments"
            )

    # ffmpeg's concat filter requires identical resolution + SAR across
    # inputs. Normalize every segment to the first segment's resolution
    # so multi-source compositions with mixed-size sources just work.
    # No-op when all segments share the same resolution.
    target_resolution: tuple[int, int] | None = None
    if output_canvas is None and segment_resolutions is not None:
        first = next((r for r in segment_resolutions if r is not None), None)
        if first is not None and any(
            r is not None and r != first for r in segment_resolutions
        ):
            target_resolution = first

    if overlay_plans and overlay_canvas is None:
        raise ValueError("render_segments: overlay_canvas is required with overlays")

    # Single-segment trim-only shortcut (stream-copy stays cheap). Skip
    # when audio_from_input is set because we need filter_complex to
    # mix the named-source audio in regardless of segment count. Skip
    # when output_canvas is set because scale/crop/pad needs a filter
    # graph even for one source range. Skip when overlays are present
    # because drawtext/ass burn-in also needs a filter graph.
    if (
        len(segments) == 1
        and audio_from_input is None
        and audio_join_fade is None
        and output_canvas is None
        and not overlay_plans
        and output_fps is None
        and video_transitions is None
    ):
        path, src_from, src_to = segments[0]
        return build_extract_clip_command(
            path, src_from, src_to - src_from, output_path,
            precise=precise, preview=preview, video_encoder=video_encoder, review=review,
        )

    # Multi-segment path. One -i per segment so each decoder fast-
    # seeks to its own slice instead of reading the file from t=0.
    # `-progress pipe:2` emits structured key=value progress blocks to
    # stderr (~1/sec) so render_segments can re-emit moviestar-shaped
    # progress lines for long renders (issue #133). `-nostats` strips
    # ffmpeg's default \r-style stats so the stderr stream is just
    # progress blocks + real errors — easy to demux.
    cmd: list[str] = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-progress", "pipe:2", "-nostats",
    ]
    for path, src_from, _src_to in segments:
        if src_from or output_fps is None:
            cmd += ["-ss", str(src_from)]
        cmd += ["-i", path]
    # Extra -i per audio_from slice — same fast-seek shape, just feeds
    # the audio side of the filter graph instead of the video side.
    _append_audio_from_inputs(cmd, len(segments), audio_from_input)

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    for i, (_path, src_from, src_to) in enumerate(segments):
        # Input-side `-ss <src_from>` already fast-seeked the decoder
        # to the segment start, and ffmpeg resets the post-seek
        # stream's timestamps to 0. So the trim filter operates in
        # POST-SEEK time: start=0 to end=<segment duration>. ffmpeg's
        # default accurate-seek mode handles keyframe alignment; the
        # trim filter is a belt-and-braces guard for any decoders that
        # ignore it.
        duration = src_to - src_from
        video_duration = (
            video_segment_durations[i]
            if video_segment_durations is not None
            else duration
        )
        if segment_fps is not None:
            # VFR sources can contain multi-second spans with no frames
            # (notably macOS screen recordings while the screen is static).
            # Fill those spans before rebasing timestamps; rebasing first
            # collapses a frameless lead-in and silently shortens the segment.
            # Clone-pad the tail so concat receives exactly the authored
            # duration even when the source has no late frames (issue #364).
            fps = segment_fps[i]
            video_chain = (
                f"[{i}:v]trim=start=0:end={video_duration},"
                f"fps={fps}:start_time=0,"
                f"setpts=PTS-STARTPTS,"
                f"tpad=stop_mode=clone:stop_duration={video_duration},"
                f"trim=end={video_duration}"
            )
        else:
            video_chain = (
                f"[{i}:v]trim=start=0:end={video_duration},"
                f"setpts=PTS-STARTPTS"
            )
        if video_transitions is not None or output_fps is not None:
            video_chain += ",settb=AVTB"
        if target_resolution is not None:
            w, h = target_resolution
            video_chain += f",scale={w}:{h},setsar=1"
        if output_canvas is not None:
            assert segment_framings is not None
            video_chain += "," + _canvas_filter(
                output_canvas[0],
                output_canvas[1],
                segment_framings[i],
            )
        incoming_transition = transitions_by_index.get(i)
        outgoing_transition = transitions_by_index.get(i + 1)
        # Clip PTS starts at zero, but its first global sample can be later
        # than the authored origin. Expose that elapsed phase to both fades,
        # then restore the sampled clip clock before concat/xfade.
        dip_phase = (video_sample_offsets[i] if video_sample_offsets is not None
                     and any(t and t['type'] in {'dip-black', 'dip-white'}
                             for t in (incoming_transition, outgoing_transition)) else 0)
        if dip_phase:
            video_chain += f",setpts=PTS+{_audio_number(dip_phase)}/TB"
        if incoming_transition is not None and incoming_transition["type"] in {
            "dip-black", "dip-white"
        }:
            half = float(incoming_transition["duration"]) / 2
            color = (
                "black"
                if incoming_transition["type"] == "dip-black"
                else "white"
            )
            video_chain += (
                f",fade=t=in:st=0:d={_audio_number(half)}:color={color}"
            )
        if outgoing_transition is not None and outgoing_transition["type"] in {
            "dip-black", "dip-white"
        }:
            half = float(outgoing_transition["duration"]) / 2
            color = (
                "black"
                if outgoing_transition["type"] == "dip-black"
                else "white"
            )
            fade_start = video_prerolls[i] + duration - half
            video_chain += (
                f",fade=t=out:st={_audio_number(fade_start)}:"
                f"d={_audio_number(half)}:color={color}"
            )
        if dip_phase:
            video_chain += f",setpts=PTS-{_audio_number(dip_phase)}/TB"
        filter_parts.append(f"{video_chain}[v{i}]")
        # Per-segment audio only when there is no override.
        if audio_from_input is None and use_audio:
            fade_duration = audio_join_fade if audio_join_fade is not None else None
            if segment_has_audio[i]:
                clock = (
                    f"aresample={AUDIO_MIX_SAMPLE_RATE}:async=1:first_pts=0,apad,"
                    if output_fps is not None else ""
                )
                audio_chain = f"[{i}:a]{clock}atrim=start=0:end={duration},asetpts=PTS-STARTPTS"
            else:
                audio_chain = f"anullsrc=r=48000:cl=stereo:d={duration},asetpts=PTS-STARTPTS"
            if fade_duration is not None:
                if i > 0:
                    audio_chain += f",afade=t=in:st=0:d={fade_duration}"
                if i < len(segments) - 1:
                    fade_start = max(0.0, duration - fade_duration)
                    audio_chain += f",afade=t=out:st={fade_start}:d={fade_duration}"
            filter_parts.append(f"{audio_chain}[a{i}]")
            concat_inputs.append(
                f"[v{i}]" if video_transitions is not None else f"[v{i}][a{i}]"
            )
        else:
            concat_inputs.append(f"[v{i}]")

    n = len(segments)
    # Build the audio-side filter chain when audio_from_input drives it.
    # Share the layout renderer's sample-clock normalization and zero-seek
    # handling so AAC priming cannot shorten a routed window or move its join.
    audio_parts, audio_label = _audio_from_filter_parts(
        start_index=n, audio_from_input=audio_from_input,
    )
    filter_parts.extend(audio_parts)
    audio_out_label = audio_label.strip("[]") if audio_label else None

    a_count = 1 if (use_audio and audio_from_input is None) else 0
    video_output_label = (
        "vraw" if (preview or review or overlay_plans or output_fps is not None) else "outv"
    )
    concat_outputs = (
        f"[{video_output_label}][outa]" if a_count else f"[{video_output_label}]"
    )
    if output_fps is not None and video_sample_offsets is None:
        # Preset clips own authored-time placement. Spatial clips already own
        # exact global samples and fractional fade phase; their frame-sequence
        # assembly below must not rebase those samples a second time.
        filter_parts.extend(_timed_video_assembly_parts(
            [end - start for _path, start, end in segments],
            transitions_by_index, video_output_label,
        ))
        if a_count:
            filter_parts.append(
                f"{''.join(f'[a{i}]' for i in range(n))}"
                f"concat=n={n}:v=0:a=1[outa]"
            )
    elif video_transitions is not None:
        current_video_label = "v0"
        authored_elapsed = segments[0][2] - segments[0][1]
        for i in range(1, n):
            next_label = f"vx{i}"
            transition = transitions_by_index.get(i)
            if transition is None or transition["type"] in {
                "dip-black", "dip-white"
            }:
                filter_parts.append(
                    f"[{current_video_label}][v{i}]"
                    f"concat=n=2:v=1:a=0[{next_label}]"
                )
            else:
                transition_duration = float(transition["duration"])
                offset = authored_elapsed - transition_duration / 2
                filter_parts.append(
                    f"[{current_video_label}][v{i}]xfade="
                    "transition=fade:"
                    f"duration={_audio_number(transition_duration)}:"
                    f"offset={_audio_number(offset)}[{next_label}]"
                )
            current_video_label = next_label
            authored_elapsed += segments[i][2] - segments[i][1]
        if current_video_label != video_output_label:
            # A one-frame clip has no timestamp delta for concat to infer its
            # duration. For sampled, transition-free video, preserve every
            # frame in order instead of letting the final fps filter collapse
            # equal boundary timestamps. Audio keeps its independent clock.
            cadence = (f"setpts=N/({output_fps}*TB)"
                       if not video_transitions and output_fps is not None else "null")
            filter_parts.append(
                f"[{current_video_label}]{cadence}[{video_output_label}]"
            )
        if a_count:
            filter_parts.append(
                f"{''.join(f'[a{i}]' for i in range(n))}"
                f"concat=n={n}:v=0:a=1[outa]"
            )
    elif preview:
        # Concat to a raw label first; overlays, if present, burn in
        # before the preview downscale so preview and full render place
        # text the same way.
        raw_outputs = (
            f"[{video_output_label}][outa]" if a_count else f"[{video_output_label}]"
        )
        filter_parts.append(
            f"{''.join(concat_inputs)}concat=n={n}:v=1:a={a_count}{raw_outputs}"
        )
    else:
        filter_parts.append(
            f"{''.join(concat_inputs)}concat=n={n}:v=1:a={a_count}{concat_outputs}"
        )

    if overlay_plans:
        assert overlay_canvas is not None
        overlay_out = "vov" if (preview or review or output_fps is not None) else "outv"
        filter_parts.extend(
            build_overlay_filter_parts(
                overlay_plans,
                overlay_canvas,
                sum(src_to - src_from for _path, src_from, src_to in segments),
                input_label=video_output_label,
                output_label=overlay_out,
                highlight_ass=highlight_ass,
            )
        )
        video_output_label = overlay_out
    if output_fps is not None:
        fps_out = "vfps" if (preview or review) else "outv"
        # trim=end=seconds rounds in the CFR timebase and can discard the
        # final partial frame. Interleave EOF can be the last frame's PTS,
        # rather than its end; combined with clip rounding it needs up to two
        # cloned tail frames. Bound that fill, then keep exactly the frames
        # starting inside the movie. Tolerate only floating-point frame noise.
        frame_count = math.ceil(
            math.fsum(end - start for _path, start, end in segments)
            * output_fps - 1e-6
        )
        filter_parts.append(
            f"[{video_output_label}]fps={output_fps},"
            f"tpad=stop_mode=clone:stop=2,"
            f"trim=end_frame={frame_count}"
            f"[{fps_out}]"
        )
        video_output_label = fps_out
    if review:
        filter_parts.append(f"[{video_output_label}]{REVIEW_VIDEO_FILTER}[outv]")
    elif preview:
        filter_parts.append(f"[{video_output_label}]scale=-2:480[outv]")
    elif output_canvas is None:
        # Canvas renders are validated even; source-sized ones may not be.
        _pad_graph_output_to_even(filter_parts)

    mapped_audio_label: str | None
    if audio_from_input is not None:
        mapped_audio_label = audio_out_label
    elif use_audio:
        mapped_audio_label = "outa"
    else:
        mapped_audio_label = None
    cmd += ["-filter_complex", ";".join(filter_parts)]
    cmd += ["-map", "[outv]"]
    if mapped_audio_label is not None:
        cmd += ["-map", f"[{mapped_audio_label}]"]
    # Multi-segment always re-encodes. precise=True and the stream-copy
    # fallback both land here; the caller's intent of "fast" can't be
    # honored across a filter graph, so the envelope layer is responsible
    # for surfacing the override in the response.
    cmd += _h264_video_args(preview, video_encoder, review=review)
    if use_audio:
        cmd += ["-c:a", "aac"]
    cmd.append(output_path)
    return cmd


_PROGRESS_KV_LINE = re.compile(r"^[a-z_]+=.+$")


def _format_render_elapsed(seconds: float) -> str:
    """Compact wall-clock formatter for the in-render progress line.
    Mirrors :func:`moviestar.cli._format_elapsed` minus its sub-second
    rendering (renders take seconds-to-minutes, not microseconds).
    """
    if seconds < 60:
        return f"{seconds:.0f}s"
    m, s = divmod(int(seconds), 60)
    return f"{m}m {s:02d}s"


def _format_position(seconds: float) -> str:
    """HH:MM:SS for in-render progress; matches ffmpeg's `out_time`
    field shape so the agent recognizes it."""
    if seconds < 0:
        seconds = 0.0
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def _filter_complex_script_option() -> str:
    """Select the file-backed filtergraph flag supported by this FFmpeg."""
    help_text = subprocess.run(
        ["ffmpeg", "-hide_banner", "-h", "full"],
        capture_output=True, text=True, timeout=10,
    )
    if "-filter_complex_script" in help_text.stdout + help_text.stderr:
        return "-filter_complex_script"
    return "-/filter_complex"


@contextmanager
def _command_with_filter_script(command: list[str]):
    """Keep a large, private filtergraph off the process argument list."""
    try:
        graph_index = command.index("-filter_complex") + 1
    except ValueError:
        yield command
        return

    graph = command[graph_index]
    if len(graph.encode("utf-8")) <= 64 * 1024:
        yield command
        return

    with tempfile.TemporaryDirectory(prefix="moviestar-filter-") as directory:
        script = Path(directory) / "graph.txt"
        script.write_text(graph, encoding="utf-8")
        script.chmod(0o600)
        execution_command = command.copy()
        execution_command[graph_index - 1] = _filter_complex_script_option()
        execution_command[graph_index] = str(script)
        yield execution_command


def _concat_file_line(path: str) -> str:
    text = str(path)
    if "\n" in text or "\r" in text:
        raise ValueError("concat_stream_copy: path cannot contain newline characters")
    escaped = text.replace("'", "'\\''")
    return f"file '{escaped}'"


def build_concat_stream_copy_command(
    video_paths: list[str],
    segment_durations: list[float],
    output_path: str,
    *,
    concat_list_path: str | None = None,
    scene_audio_inputs: list[tuple[str, list[tuple[float, float]]] | None] | None = None,
    scene_audio_speeds: list[float] | None = None,
    audio_join_fade: float | None = None,
) -> list[str]:
    """Stream-copy CFR video-only scene clips while assembling routed audio directly.

    Uses FFmpeg's concat demuxer (or direct ``-i`` for a single scene) so video
    is never re-encoded, while routed scene audio slices, silence fills, speed
    changes, and join fades are assembled once directly from source inputs.
    """
    if not video_paths:
        raise ValueError("concat_stream_copy: empty video_paths list")
    if len(segment_durations) != len(video_paths):
        raise ValueError(
            "concat_stream_copy: segment_durations length must match video_paths"
        )
    for i, duration in enumerate(segment_durations):
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not math.isfinite(duration)
            or duration <= 0
        ):
            raise ValueError(
                f"concat_stream_copy: segment_durations[{i}] must be positive and finite"
            )
    for path in video_paths:
        _concat_file_line(path)
    if len(video_paths) > 1:
        if not concat_list_path or "\n" in concat_list_path or "\r" in concat_list_path:
            raise ValueError(
                "concat_stream_copy: concat_list_path is required for multi-scene concat"
            )
    if scene_audio_inputs is None:
        scene_audio_inputs = [None] * len(video_paths)
    if len(scene_audio_inputs) != len(video_paths):
        raise ValueError(
            "concat_stream_copy: scene_audio_inputs length must match video_paths"
        )
    if scene_audio_speeds is None:
        scene_audio_speeds = [1.0] * len(video_paths)
    if len(scene_audio_speeds) != len(video_paths):
        raise ValueError(
            "concat_stream_copy: scene_audio_speeds length must match video_paths"
        )
    for i, speed in enumerate(scene_audio_speeds):
        if (
            isinstance(speed, bool)
            or not isinstance(speed, (int, float))
            or not math.isfinite(speed)
            or speed <= 0
        ):
            raise ValueError(
                f"concat_stream_copy: scene_audio_speeds[{i}] must be positive and finite"
            )
    if audio_join_fade is not None:
        if (
            isinstance(audio_join_fade, bool)
            or not isinstance(audio_join_fade, (int, float))
            or not math.isfinite(audio_join_fade)
            or audio_join_fade < 0
        ):
            raise ValueError("concat_stream_copy: audio_join_fade cannot be negative")
        if audio_join_fade == 0:
            audio_join_fade = None
    if audio_join_fade is not None:
        shortest = min(segment_durations)
        if audio_join_fade > shortest / 2:
            raise ValueError(
                "concat_stream_copy: audio_join_fade must be no longer than half "
                "the shortest segment duration"
            )

    cmd: list[str] = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-progress", "pipe:2", "-nostats",
    ]
    if len(video_paths) == 1:
        cmd += ["-i", video_paths[0]]
    else:
        assert concat_list_path is not None
        cmd += ["-f", "concat", "-safe", "0", "-i", concat_list_path]

    use_audio = any(item is not None for item in scene_audio_inputs)
    if not use_audio:
        cmd += ["-map", "0:v:0", "-c:v", "copy", output_path]
        return cmd

    filter_parts: list[str] = []
    next_input = 1
    n = len(video_paths)
    for i, (duration, audio_input, audio_speed) in enumerate(
        zip(segment_durations, scene_audio_inputs, scene_audio_speeds)
    ):
        duration_text = _audio_number(duration)
        fade_chain = ""
        if audio_join_fade is not None:
            fade_text = _audio_number(audio_join_fade)
            if i > 0:
                fade_chain += f",afade=t=in:st=0:d={fade_text}"
            if i < n - 1:
                fade_start = _audio_number(max(0.0, duration - audio_join_fade))
                fade_chain += f",afade=t=out:st={fade_start}:d={fade_text}"
        if audio_input is not None:
            _append_audio_from_inputs(cmd, next_input, audio_input)
            parts, scene_label = _audio_from_filter_parts(
                start_index=next_input,
                audio_from_input=audio_input,
                audio_speed=audio_speed,
                prefix=f"s{i}_af",
            )
            filter_parts.extend(parts)
            assert scene_label is not None
            filter_parts.append(
                f"{scene_label}apad,atrim=start=0:end={duration_text},"
                f"asetpts=PTS-STARTPTS{fade_chain}[a{i}]"
            )
            next_input += len(audio_input[1])
        else:
            filter_parts.append(
                f"anullsrc=r={AUDIO_MIX_SAMPLE_RATE}:cl=stereo:d={duration_text},"
                f"asetpts=PTS-STARTPTS{fade_chain}[a{i}]"
            )

    if n == 1:
        mapped_audio = "[a0]"
    else:
        filter_parts.append(
            f"{''.join(f'[a{i}]' for i in range(n))}concat=n={n}:v=0:a=1[outa]"
        )
        mapped_audio = "[outa]"

    cmd += [
        "-filter_complex", ";".join(filter_parts),
        "-map", "0:v:0",
        "-map", mapped_audio,
        "-c:v", "copy",
        "-c:a", "aac",
        output_path,
    ]
    return cmd


def _run_ffmpeg_with_progress(
    cmd: list[str],
    *,
    total_duration: float,
    progress_cb=None,
    overlay_plans: list[dict] | None = None,
) -> list[str]:
    with _command_with_filter_script(cmd) as execution_command:
        if "-progress" not in cmd:
            result = subprocess.run(
                execution_command, capture_output=True, text=True,
            )
            if result.returncode != 0 or _has_bitmap_glyph_error(result.stderr):
                raise RuntimeError(_failure_message("ffmpeg", result, overlay_plans=overlay_plans))
            return cmd

        if progress_cb is None:
            progress_cb = lambda line: sys.stderr.write(line + "\n")

        proc = subprocess.Popen(
            execution_command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

        start = time.time()
        last_emit = 0.0
        error_lines: list[str] = []
        assert proc.stderr is not None
        for raw_line in proc.stderr:
            line = raw_line.rstrip("\n")
            if _PROGRESS_KV_LINE.match(line):
                if line.startswith("out_time_us="):
                    try:
                        position = int(line.split("=", 1)[1]) / 1_000_000
                    except ValueError:
                        continue
                    elapsed = time.time() - start
                    if last_emit > 0 and (elapsed - last_emit) < 1.0:
                        continue
                    last_emit = elapsed
                    if total_duration > 0:
                        pct = min(100, int(position / total_duration * 100))
                        pct_text = f" ({pct}%)"
                    else:
                        pct_text = ""
                    progress_cb(
                        f"[elapsed {_format_render_elapsed(elapsed)}] "
                        f"rendered {_format_position(position)} / "
                        f"{_format_position(total_duration)}{pct_text}"
                    )
            else:
                error_lines.append(line)

        proc.wait()
        stderr_text = "\n".join(error_lines).strip()
        if proc.returncode != 0 or _has_bitmap_glyph_error(stderr_text):
            result = subprocess.CompletedProcess(cmd, proc.returncode, stderr=stderr_text)
            raise RuntimeError(_failure_message("ffmpeg", result, overlay_plans=overlay_plans))
    return cmd


def render_concat_stream_copy(
    video_paths: list[str],
    segment_durations: list[float],
    output_path: str,
    *,
    concat_list_path: str | None = None,
    video_durations: list[float] | None = None,
    scene_audio_inputs: list[tuple[str, list[tuple[float, float]]] | None] | None = None,
    scene_audio_speeds: list[float] | None = None,
    audio_join_fade: float | None = None,
    progress_cb=None,
) -> list[str]:
    """Stream-copy CFR video-only scene clips and assemble routed audio in one FFmpeg pass."""
    if not video_paths:
        raise ValueError("concat_stream_copy: empty video_paths list")
    if video_durations is not None:
        if len(video_durations) != len(video_paths):
            raise ValueError(
                "concat_stream_copy: video_durations length must match video_paths"
            )
        for i, vdur in enumerate(video_durations):
            if (
                isinstance(vdur, bool)
                or not isinstance(vdur, (int, float))
                or not math.isfinite(vdur)
                or vdur <= 0
            ):
                raise ValueError(
                    f"concat_stream_copy: video_durations[{i}] must be positive and finite"
                )
    for path in video_paths:
        if not os.path.exists(path):
            raise FileNotFoundError(f"File not found: {path}")
    if scene_audio_inputs is not None:
        for item in scene_audio_inputs:
            if item is not None and not os.path.exists(item[0]):
                raise FileNotFoundError(f"File not found: {item[0]}")

    check_ffmpeg_available()
    cmd = build_concat_stream_copy_command(
        video_paths,
        segment_durations,
        output_path,
        concat_list_path=concat_list_path,
        scene_audio_inputs=scene_audio_inputs,
        scene_audio_speeds=scene_audio_speeds,
        audio_join_fade=audio_join_fade,
    )
    if len(video_paths) > 1:
        assert concat_list_path is not None
        # FFmpeg resolves relative `file` entries against dirname(concat_list_path),
        # not cwd, so normalize every clip path to an absolute path before writing.
        # Writing explicit `duration` directives from exact frame_encode_duration
        # also prevents FFmpeg 5.x concat demuxer from using MP4's 1 ms-rounded
        # mvhd container duration (e.g. 34 ms instead of 1/30 s) on short clips.
        lines: list[str] = []
        for i, path in enumerate(video_paths):
            lines.append(_concat_file_line(os.path.abspath(path)))
            if video_durations is not None:
                lines.append(f"duration {_audio_number(video_durations[i])}")
        Path(concat_list_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return _run_ffmpeg_with_progress(
        cmd,
        total_duration=sum(segment_durations),
        progress_cb=progress_cb,
    )


def render_segments(
    segments: list[tuple[str, float, float]],
    output_path: str,
    precise: bool = False,
    preview: bool = False,
    segment_has_audio: list[bool] | None = None,
    segment_fps: list[float] | None = None,
    fill_missing_audio_with_silence: bool = False,
    segment_resolutions: list[tuple[int, int] | None] | None = None,
    audio_from_input: tuple[str, list[tuple[float, float]]] | None = None,
    audio_join_fade: float | None = None,
    output_canvas: tuple[int, int] | None = None,
    segment_framings: list[dict | None] | None = None,
    overlay_plans: list[dict] | None = None,
    overlay_canvas: tuple[int, int] | None = None,
    highlight_ass: tuple[str, str] | None = None,
    output_fps: float | None = None,
    video_segment_durations: list[float] | None = None,
    video_transitions: list[dict] | None = None,
    progress_cb=None,
    video_encoder: str = "x264",
    review: bool = False,
    video_sample_offsets: list[float] | None = None,
) -> list[str]:
    """Render multiple source-time ranges concatenated to one output.

    See :func:`build_render_segments_command` for the argv shape and
    the single-vs-multi-segment fallback.

    ``progress_cb`` (issue #133): optional ``Callable[[str], None]``
    invoked with one moviestar-shaped progress line per emitted
    update, e.g. ``"[elapsed 12s] rendered 0:00:23 / 0:01:05 (35%)"``.
    Default is ``sys.stderr.write`` (with a trailing newline) so a
    long export shows liveness instead of looking hung. The multi-
    segment path adds ``-progress pipe:2`` to the ffmpeg argv; the
    single-segment stream-copy shortcut (``build_extract_clip_command``)
    is sub-second and doesn't emit progress.

    Raises:
        FileNotFoundError: if any source file does not exist.
        FFmpegNotFoundError: if ffmpeg is not installed.
        RuntimeError: if ffmpeg returns a non-zero exit code.
        ValueError: if ``segments`` is empty.
    """
    if not segments:
        raise ValueError("render_segments: empty segments list")

    for path, _, _ in segments:
        if not os.path.exists(path):
            raise FileNotFoundError(f"File not found: {path}")
    if audio_from_input is not None:
        af_path, _ = audio_from_input
        if not os.path.exists(af_path):
            raise FileNotFoundError(f"File not found: {af_path}")

    check_ffmpeg_available()
    preflight_overlay_render_capabilities(overlay_plans)

    cmd = build_render_segments_command(
        segments, output_path,
        precise=precise, preview=preview, video_encoder=video_encoder, review=review,
        segment_has_audio=segment_has_audio,
        segment_fps=segment_fps,
        fill_missing_audio_with_silence=fill_missing_audio_with_silence,
        segment_resolutions=segment_resolutions,
        audio_from_input=audio_from_input,
        audio_join_fade=audio_join_fade,
        output_canvas=output_canvas,
        segment_framings=segment_framings,
        overlay_plans=overlay_plans,
        overlay_canvas=overlay_canvas,
        highlight_ass=highlight_ass,
        output_fps=output_fps,
        video_segment_durations=video_segment_durations,
        video_transitions=video_transitions,
        video_sample_offsets=video_sample_offsets,
    )

    return _run_ffmpeg_with_progress(
        cmd,
        total_duration=sum(src_to - src_from for _, src_from, src_to in segments),
        progress_cb=progress_cb,
        overlay_plans=overlay_plans,
    )


def render_layout_video(
    layout_slots: list[dict],
    output_path: str,
    canvas: tuple[int, int],
    duration: float,
    preview: bool = False,
    audio_from_input: tuple[str, list[tuple[float, float]]] | None = None,
    progress_cb=None,
    overlay_plans: list[dict] | None = None,
    highlight_ass: tuple[str, str] | None = None,
    audio_speed: float = 1.0,
    output_fps: float | None = None,
    video_encoder: str = "x264",
    frame_sequence: str | None = None,
    sample_offset: float | None = None,
    frame_source=None,
    review: bool = False,
    stream_copy_compatible: bool = False,
    preset_b_frames: bool = False,
) -> list[str]:
    """Render simultaneous layout slots composited onto one MP4."""
    for slot in ([] if frame_sequence is not None or frame_source is not None else layout_slots):
        if not os.path.exists(slot["path"]):
            raise FileNotFoundError(f"File not found: {slot['path']}")
    if audio_from_input is not None:
        af_path, _af_slices = audio_from_input
        if not os.path.exists(af_path):
            raise FileNotFoundError(f"File not found: {af_path}")

    check_ffmpeg_available()
    preflight_overlay_render_capabilities(overlay_plans)
    if frame_sequence is None and frame_source is None:
        preflight_shape_render_capabilities(layout_slots)
    cmd = build_render_layout_video_command(
        layout_slots,
        output_path,
        canvas,
        duration,
        preview=preview,
        video_encoder=video_encoder,
        audio_from_input=audio_from_input,
        overlay_plans=overlay_plans,
        highlight_ass=highlight_ass,
        audio_speed=audio_speed,
        output_fps=output_fps,
        **({'frame_sequence': frame_sequence} if frame_sequence is not None else {}),
        **({'sample_offset': sample_offset} if sample_offset is not None else {}),
        **({'frame_stream': True} if frame_source is not None else {}),
        **({'review': True} if review else {}),
        **({'stream_copy_compatible': True} if stream_copy_compatible else {}),
        **({'preset_b_frames': True} if preset_b_frames else {}),
    )
    if progress_cb is None:
        progress_cb = lambda line: sys.stderr.write(line + "\n")

    if frame_source is not None:
        from moviestar.spatial_stream import encode_frames
        encode_frames(cmd, frame_source, canvas, progress_cb=progress_cb)
        return cmd

    with _command_with_filter_script(cmd) as execution_command:
        proc = subprocess.Popen(
            execution_command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        start = time.time()
        last_emit = 0.0
        error_lines: list[str] = []
        assert proc.stderr is not None
        for raw_line in proc.stderr:
            line = raw_line.rstrip("\n")
            if _PROGRESS_KV_LINE.match(line):
                if line.startswith("out_time_us="):
                    try:
                        position = int(line.split("=", 1)[1]) / 1_000_000
                    except ValueError:
                        continue
                    elapsed = time.time() - start
                    if last_emit > 0 and (elapsed - last_emit) < 1.0:
                        continue
                    last_emit = elapsed
                    if duration > 0:
                        pct = min(100, int(position / duration * 100))
                        pct_text = f" ({pct}%)"
                    else:
                        pct_text = ""
                    progress_cb(
                        f"[elapsed {_format_render_elapsed(elapsed)}] "
                        f"rendered {_format_position(position)} / "
                        f"{_format_position(duration)}{pct_text}"
                    )
            else:
                error_lines.append(line)

        proc.wait()
        stderr_text = "\n".join(error_lines).strip()
        if proc.returncode != 0 or _has_bitmap_glyph_error(stderr_text):
            result = subprocess.CompletedProcess(cmd, proc.returncode, stderr=stderr_text)
            raise RuntimeError(_failure_message("ffmpeg", result, overlay_plans=overlay_plans))
    return cmd


def render_layout_frame(
    layout_slots: list[dict],
    output_path: str,
    canvas: tuple[int, int],
    quality: int = 2,
    overlay_plans: list[dict] | None = None,
    highlight_ass: tuple[str, str] | None = None,
) -> list[str]:
    """Render one composited layout frame to an image file."""
    for slot in layout_slots:
        if not os.path.exists(slot["path"]):
            raise FileNotFoundError(f"File not found: {slot['path']}")
    check_ffmpeg_available()
    preflight_overlay_render_capabilities(overlay_plans)
    preflight_shape_render_capabilities(layout_slots)
    cmd = build_render_layout_frame_command(
        layout_slots,
        output_path,
        canvas,
        quality=quality,
        overlay_plans=overlay_plans,
        highlight_ass=highlight_ass,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or _has_bitmap_glyph_error(result.stderr):
        raise RuntimeError(_failure_message("ffmpeg", result, overlay_plans=overlay_plans))
    return cmd


def render_layout_frames(
    layout_slots: list[dict],
    output_dir: Path,
    output_prefix: str,
    canvas: tuple[int, int],
    duration: float,
    interval: float,
    scale_width: int = 320,
    quality: int = 5,
    overlay_plans: list[dict] | None = None,
    highlight_ass: tuple[str, str] | None = None,
) -> tuple[list[Path], list[str]]:
    """Render composited layout thumbnails. Returns (sorted paths, argv)."""
    for slot in layout_slots:
        if not os.path.exists(slot["path"]):
            raise FileNotFoundError(f"File not found: {slot['path']}")
    check_ffmpeg_available()
    preflight_overlay_render_capabilities(overlay_plans)
    preflight_shape_render_capabilities(layout_slots)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(output_dir / f"{output_prefix}_%04d.jpg")
    cmd = build_render_layout_frames_command(
        layout_slots,
        pattern,
        canvas,
        duration,
        interval,
        scale_width=scale_width,
        quality=quality,
        overlay_plans=overlay_plans,
        highlight_ass=highlight_ass,
    )
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or _has_bitmap_glyph_error(result.stderr):
        raise RuntimeError(_failure_message("ffmpeg", result, overlay_plans=overlay_plans))
    paths = sorted(output_dir.glob(f"{output_prefix}_*.jpg"))
    return paths, cmd
