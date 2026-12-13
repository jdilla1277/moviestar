"""Audio-only execution shared by local inspection and staged worker adapters.

Admits single-source timelines (including single-source scene compositions)
with multiple overlapping/repeated tracks, looping, fades, ducking, and
optional post-effects solo audition. Processes the complete authored audio
before cropping, preserving compressor/ducking history, loop phase, and
limiter state. No picture render, persistence, queue, account authority or
network lives here.
"""
from __future__ import annotations

import copy
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

from moviestar import __version__
from moviestar.audio_surface import (
    AUDIO_MASTERING_DEFAULT_MODE,
    AUDIO_MASTERING_DEFAULT_TRUE_PEAK_DBTP,
    AUDIO_MASTERING_MODES,
    AUDIO_MASTERING_TARGET_MAX_LUFS,
    AUDIO_MASTERING_TARGET_MIN_LUFS,
    AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP,
    AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP,
    audio_mix_has_layer_edits,
    resolve_audio_mix,
)
from moviestar.ffmpeg import (
    AUDIO_MIX_SAMPLE_RATE, AUDIO_MIX_LIMITER_CEILING_DBFS, _append_audio_from_inputs, _audio_from_filter_parts,
    _build_mix_layer_graph, _finish_mix_graph, normalize_loudness, run_ffprobe,
    run_loudness_probe,
)
from moviestar.resolved import resolve_project
from moviestar.spec import validate_spec


PROFILE = "audio-inspection-pcm-v1"
RATE = AUDIO_MIX_SAMPLE_RATE


def digest_file(path):
    sha = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(part)
    return sha.hexdigest()


def digest_json(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _audio_probe(path):
    probe = run_ffprobe(str(path))
    audio = next((s for s in probe["streams"] if s["codec_type"] == "audio"), None)
    if audio is None:
        raise ValueError("Audio dependency has no audio stream")
    return dict(duration_seconds=float(probe.get("format", {}).get("duration") or audio.get("duration", 0)),
                codec=audio["codec_name"], sample_rate=int(audio["sample_rate"]), channels=audio["channels"])


def _manifest(inputs):
    cache, result = {}, []
    for role, identity, path in inputs:
        if path not in cache:
            cache[path] = (digest_file(path), path.stat().st_size)
        sha, size = cache[path]
        result.append(dict(role=role, id=identity, sha256=sha, size_bytes=size))
    return result


def inspection_runtime():
    root = Path(__file__).parent
    engine = digest_json({str(p.relative_to(root)): digest_file(p)
                          for p in sorted(root.rglob("*")) if p.suffix in (".py", ".json")})
    tools = {}
    for name in ("ffmpeg", "ffprobe"):
        binary = shutil.which(name)
        if binary is None:
            raise ValueError(f"{name} is not installed")
        tools[name] = dict(binary_sha256=digest_file(binary),
            version_sha256=hashlib.sha256(subprocess.check_output([binary, "-version"])).hexdigest())
    facts = dict(package_version=__version__, engine_sources_sha256=engine,
                 python=platform.python_version(), python_binary_sha256=digest_file(sys.executable),
                 platform=platform.platform(), architecture=platform.machine(), tools=tools, profile=PROFILE)
    return dict(**facts, runtime_sha256=digest_json(facts))


def _run(command):
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True)
    if result.returncode:
        raise RuntimeError("Audio inspection processing failed")


def _crop_pcm(source, destination, first, last):
    """Select exact samples and rebase the window input to time zero."""
    _run(["ffmpeg", "-v", "error", "-y", "-nostdin", "-i", str(source), "-vn", "-af",
          f"atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS",
          "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2", "-rf64", "auto", str(destination)])


def _silent_pcm(destination, sample_count):
    """Create exact-sample silent stereo 48 kHz float PCM for excluded solo layers."""
    _run(["ffmpeg", "-v", "error", "-y", "-nostdin", "-f", "lavfi",
          "-i", f"anullsrc=r={RATE}:cl=stereo", "-vn", "-af",
          f"atrim=start_sample=0:end_sample={sample_count},asetpts=PTS-STARTPTS",
          "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2", "-rf64", "auto", str(destination)])


def _metrics(values):
    result = {key: value if value is not None and math.isfinite(value) else None
              for key, value in ((k, values.get(k)) for k in ("integrated_lufs", "true_peak_dbtp", "lra_lu"))}
    result["unavailable_metrics"] = {key: "not_measurable_in_requested_window"
                                     for key, value in result.items() if value is None}
    return result


def _track_source_ranges_ms(track, left, right):
    """Return ordered [start_ms, end_ms] spans inside the track's audio file for [left, right]."""
    if right <= left:
        return []
    placed_start = float(track["placed_range"]["from"]["seconds"])
    source_from = float(track["source_range"]["from"]["seconds"])
    source_to = float(track["source_range"]["to"]["seconds"])
    start_off = left - placed_start
    end_off = right - placed_start
    if not track.get("loop", False):
        s_ms = round((source_from + start_off) * 1000)
        e_ms = round((source_from + end_off) * 1000)
        return [[s_ms, e_ms]] if e_ms > s_ms else []
    seg_len = source_to - source_from
    if seg_len <= 0:
        return []
    ranges = []
    pos = start_off
    eps = 1e-9
    while pos < end_off - eps:
        cycle_pos = pos % seg_len
        if cycle_pos >= seg_len - eps:
            cycle_pos = 0.0
        step = min(seg_len - cycle_pos, end_off - pos)
        s_ms = round((source_from + cycle_pos) * 1000)
        e_ms = round((source_from + cycle_pos + step) * 1000)
        if e_ms > s_ms:
            ranges.append([s_ms, e_ms])
        pos += step
    return ranges


def _mastering_method(mode: str) -> str:
    return (
        "oversampled_true_peak_limiter"
        if mode == "dynamic"
        else "measured_linear_gain"
    )


def _normalize_inspect_mastering(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("mastering must be an object")
    target = raw.get("target_lufs")
    if isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(target):
        raise ValueError("mastering.target_lufs must be a finite number")
    target = float(target)
    if target < AUDIO_MASTERING_TARGET_MIN_LUFS or target > AUDIO_MASTERING_TARGET_MAX_LUFS:
        raise ValueError(
            f"mastering.target_lufs must be between {AUDIO_MASTERING_TARGET_MIN_LUFS} "
            f"and {AUDIO_MASTERING_TARGET_MAX_LUFS} LUFS"
        )
    true_peak = raw.get("true_peak_dbtp", AUDIO_MASTERING_DEFAULT_TRUE_PEAK_DBTP)
    if true_peak is None:
        true_peak = AUDIO_MASTERING_DEFAULT_TRUE_PEAK_DBTP
    if isinstance(true_peak, bool) or not isinstance(true_peak, (int, float)) or not math.isfinite(true_peak):
        raise ValueError("mastering.true_peak_dbtp must be a finite number")
    true_peak = float(true_peak)
    if true_peak < AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP or true_peak > AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP:
        raise ValueError(
            f"mastering.true_peak_dbtp must be between {AUDIO_MASTERING_TRUE_PEAK_MIN_DBTP} "
            f"and {AUDIO_MASTERING_TRUE_PEAK_MAX_DBTP} dBTP"
        )
    mode = raw.get("mode", AUDIO_MASTERING_DEFAULT_MODE)
    if mode not in AUDIO_MASTERING_MODES:
        raise ValueError(
            f"mastering.mode must be one of: {', '.join(AUDIO_MASTERING_MODES)}"
        )
    return {
        "target_lufs": target,
        "true_peak_dbtp": true_peak,
        "mode": str(mode),
    }


def inspect_audio(
    project,
    spec,
    root,
    start,
    end,
    output,
    *,
    dry_run=False,
    solo=None,
    mastering=None,
    bypass_mastering=False,
):
    """Return a real report/WAV, or a no-write metadata-only execution plan.

    When ``solo`` is given (``"source"`` or an existing track ID), the published
    WAV contains that layer's isolated post-effects signal (post gain, fades,
    looping, and ducking from other layers, pre final sum/limiter), while the
    JSON report still reports all layers and the combined mix.

    When mastering is active (either saved in ``spec["audio_mix"]["mastering"]``
    or passed explicitly via ``mastering`` and not bypassed via
    ``bypass_mastering=True``), the shared mastering engine runs on the complete
    authored PCM mix before cropping to ``[start, end]``. The report preserves
    pre-mastering ``final_mix`` metrics and adds a ``mastering`` section with
    whole-program and section PCM measurements.

    Output publication is exclusive and occurs only after measurement and input
    revalidation. Parent workers own process deadlines/scratch/authority; this
    function never accepts remote paths, credentials, fetch URLs or job state.
    """
    began = time.monotonic()
    validate_spec(spec)
    root, output = Path(root).resolve(), Path(output).absolute()
    if output.suffix.lower() != ".wav":
        raise ValueError("Audio inspection output must use .wav")
    if output.exists() or output.is_symlink():
        raise ValueError("Audio inspection output already exists; choose a new --out path")
    sources = spec["sources"]
    if len(sources) != 1:
        raise ValueError("unsupported_audio_profile: use one source without multi-source composition")
    timeline = resolve_project(project, spec)
    source = sources[0]
    if any(span.audio.speed != 1 or span.held for span in timeline.spans):
        raise ValueError("unsupported_audio_profile: paced audio is not admitted")
    if any(span.audio.source_id not in (None, source["id"]) for span in timeline.spans):
        raise ValueError("unsupported_audio_profile: multi-source audio routing is not admitted")
    duration = timeline.duration_s
    if (type(start) not in (int, float) or type(end) not in (int, float)
            or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end <= duration):
        raise ValueError("Use an increasing result-time window within the finished video")
    first, last = round(start * RATE), round(end * RATE)
    if first == last:
        raise ValueError("Inspection window must contain at least one audio sample")
    mix = resolve_audio_mix(spec["audio_mix"], result_duration=duration,
                            base_dir=root, probe_audio=_audio_probe, timeline=timeline)
    valid_layers = ["source", *[t["id"] for t in mix["tracks"]]]
    if solo is not None:
        if not isinstance(solo, str) or solo not in valid_layers:
            raise ValueError(f"Unknown solo layer {solo!r}; choose one of: {', '.join(valid_layers)}")
    effective_mastering = None
    if not bypass_mastering:
        if mastering is not None:
            effective_mastering = _normalize_inspect_mastering(mastering)
        elif mix.get("mastering") is not None:
            effective_mastering = copy.deepcopy(mix["mastering"])
    source_path = (root / source["path"]).resolve()
    # Reprobe actual bytes; codec metadata alone never means audible speech.
    source_probe = run_ffprobe(str(source_path))
    available = any(s["codec_type"] == "audio" for s in source_probe["streams"])
    slices = [item for span in timeline.spans for item in span.audio.slices]
    if available and (not slices or abs(sum(b - a for a, b in slices) - duration) > 1 / RATE):
        raise ValueError("unsupported_audio_profile: source route does not cover the result")
    inputs = [("source", source["id"], source_path)] + [
        ("audio_track", t["id"], Path(t["path"])) for t in mix["tracks"]]
    state = dict(spec_sha256=digest_json(spec), input_manifest_sha256=None)
    window = dict(time_space="composition_result", requested_from_ms=start * 1000,
                  requested_to_ms=end * 1000, from_ms=first * 1000 / RATE,
                  to_ms=last * 1000 / RATE, from_sample=first, to_sample=last)
    context = dict(strategy="full_audio_then_crop", processing_bounds_ms=[0, duration * 1000],
                   note="Full authored audio preserves effect state; processing cost scales with the complete result, not just this excerpt.")
    if dry_run:
        plan_result = dict(status="would_process", state=state, profile=PROFILE, window=window,
            solo_layer=solo, processing_context=context, measurements=None, estimated_cost=None,
            effects=dict(saved_revisions=0, video_renders=0, local_executions=0))
        if effective_mastering is not None:
            plan_result["mastering"] = {
                **effective_mastering,
                "method": _mastering_method(effective_mastering["mode"]),
                "status": "would_apply",
            }
        return plan_result
    before = _manifest(inputs)
    measured_runtime = inspection_runtime()
    state["input_manifest_sha256"] = digest_json(before)

    win_start, win_end = first / RATE, last / RATE
    routed_ranges = []
    offset = 0.0
    for a, b in slices:
        left, right = max(win_start, offset), min(win_end, offset + b - a)
        if right > left:
            routed_ranges.append([round((a + left - offset) * 1000), round((a + right - offset) * 1000)])
        offset += b - a
    layer_plans = [("source", mix["source_audio"], routed_ranges, [win_start, win_end], None)]
    for track in mix["tracks"]:
        placed_start = float(track["placed_range"]["from"]["seconds"])
        placed_end = float(track["placed_range"]["to"]["seconds"])
        left = max(win_start, placed_start)
        right = min(win_end, placed_end)
        ranges = _track_source_ranges_ms(track, left, right)
        layer_plans.append((track["id"], track, ranges, [left, right], track.get("inactive_reason")))

    layer_reasons = {}
    for identity, controls, _source_ranges, coverage, inactive in layer_plans:
        reason = ("no_audio_stream" if identity == "source" and not available else
                  "muted" if controls["muted"] else
                  inactive if inactive else
                  "outside_window" if coverage[1] <= coverage[0] else None)
        layer_reasons[identity] = reason

    with tempfile.TemporaryDirectory(prefix=".moviestar-audio-", dir=output.parent) as temp:
        temp = Path(temp)
        base, selected_mix = temp / "routed.wav", temp / "section.wav"
        command = ["ffmpeg", "-v", "error", "-y", "-nostdin", "-filter_complex_threads", "1"]
        if available:
            route = (str(source_path), slices)
            _append_audio_from_inputs(command, 0, route)
            parts, label = _audio_from_filter_parts(start_index=0, audio_from_input=route,
                audio_format="aformat=sample_fmts=fltp:channel_layouts=stereo")
            command += ["-filter_complex", ";".join(parts), "-map", label]
        else:
            command += ["-f", "lavfi", "-i", f"anullsrc=r={RATE}:cl=stereo", "-t", str(duration)]
        command += ["-vn", "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2", "-rf64", "auto", str(base)]
        _run(command)

        edited = audio_mix_has_layer_edits(spec["audio_mix"])
        limiter = False
        layer_wavs: dict[str, Path] = {}
        full_mix = base
        if edited:
            graph = _build_mix_layer_graph(mix, duration, source_audio_available=available)
            limiter = bool(graph["mix_labels"])
            tapped_outputs: list[tuple[str, str, Path]] = []
            extra_split_parts: list[str] = []
            for idx, layer_id in enumerate(graph["layer_order"]):
                if layer_reasons.get(layer_id) is None and layer_id in graph["mix_labels"]:
                    orig_label = graph["mix_labels"][layer_id]
                    sum_label = f"{orig_label}_sum"
                    tap_label = f"{orig_label}_tap"
                    win_label = f"{orig_label}_win"
                    extra_split_parts.append(f"[{orig_label}]asplit=2[{sum_label}][{tap_label}]")
                    extra_split_parts.append(
                        f"[{tap_label}]atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS[{win_label}]"
                    )
                    graph["mix_labels"][layer_id] = sum_label
                    layer_wav = temp / f"layer_{idx}.wav"
                    tapped_outputs.append((layer_id, win_label, layer_wav))
            graph["filter_parts"] = list(graph["filter_parts"]) + extra_split_parts
            parts, mix_label = _finish_mix_graph(graph)
            if effective_mastering is not None:
                full_mix = temp / "full_mix.wav"
                parts = list(parts) + [
                    f"[{mix_label}]asplit=2[mix_full][mix_for_win]",
                    f"[mix_for_win]atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS[mix_win]",
                ]
            else:
                parts = list(parts) + [
                    f"[{mix_label}]atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS[mix_win]"
                ]
            command = ["ffmpeg", "-v", "error", "-y", "-nostdin", "-filter_complex_threads", "1", "-i", str(base)]
            for path in graph["track_inputs"]:
                command += ["-i", path]
            command += ["-filter_complex", ";".join(parts)]
            command += ["-map", "[mix_win]", "-vn", "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2",
                        "-rf64", "auto", str(selected_mix)]
            if effective_mastering is not None:
                command += ["-map", "[mix_full]", "-vn", "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2",
                            "-rf64", "auto", str(full_mix)]
            for layer_id, win_label, layer_wav in tapped_outputs:
                command += ["-map", f"[{win_label}]", "-vn", "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2",
                            "-rf64", "auto", str(layer_wav)]
                layer_wavs[layer_id] = layer_wav
            _run(command)
        else:
            _crop_pcm(base, selected_mix, first, last)
            if available and layer_reasons.get("source") is None:
                layer_wavs["source"] = selected_mix

        mastering_report = None
        selected_mastered = None
        if effective_mastering is not None:
            full_mastered = temp / "full_mastered.wav"
            shutil.copy2(full_mix, full_mastered)
            m_info = normalize_loudness(
                str(full_mastered),
                target_lufs=effective_mastering["target_lufs"],
                true_peak_limit=effective_mastering["true_peak_dbtp"],
                mode=effective_mastering["mode"],
                output_format="wav",
            )
            selected_mastered = temp / "section_mastered.wav"
            _crop_pcm(full_mastered, selected_mastered, first, last)
            section_mastered_values, _ = run_loudness_probe(
                str(selected_mastered),
                target_lufs=effective_mastering["target_lufs"],
                true_peak=effective_mastering["true_peak_dbtp"],
            )
            m_plan = m_info["plan"]
            whole_measured = _metrics(m_info["measured"])
            whole_i = whole_measured["integrated_lufs"]
            whole_tp = whole_measured["true_peak_dbtp"]
            target_lufs = effective_mastering["target_lufs"]
            tp_limit = effective_mastering["true_peak_dbtp"]
            pcm_delta = None if whole_i is None else round(whole_i - target_lufs, 2)
            pcm_target_met = pcm_delta is not None and abs(pcm_delta) <= 1.0
            pcm_tp_met = (
                None
                if whole_tp is None
                else Decimal(str(whole_tp)) <= Decimal(str(tp_limit)) + Decimal("0.1")
            )
            mastering_report = dict(
                target_lufs=target_lufs,
                true_peak_limit_dbtp=tp_limit,
                true_peak_tolerance_db=0.1,
                tolerance_lu=1.0,
                mode=effective_mastering["mode"],
                method=_mastering_method(effective_mastering["mode"]),
                stage="full_mix_pcm_post_mastering_pre_aac",
                applied_gain_db=m_plan["gain_db"],
                post_trim_db=m_plan.get("post_trim_db", 0.0),
                limiter_ceiling_dbtp=m_plan.get("limiter_ceiling_dbtp"),
                oversample_rate=m_plan.get("oversample_rate"),
                passes=m_plan.get("passes"),
                gain_limited_by_true_peak=bool(m_plan.get("limited_by_true_peak", False)),
                whole_program_pre_mastering=_metrics(m_info["pre"]),
                whole_program_measured_pcm=whole_measured,
                section_measured_pcm=_metrics(section_mastered_values),
                pcm_delta_lu=pcm_delta,
                pcm_target_met=pcm_target_met,
                pcm_true_peak_limit_met=pcm_tp_met,
                final_encoded_acceptance=None,
                note=(
                    "Whole-program and section PCM after mastering and before AAC encoding. "
                    "Delivered AAC loudness and true-peak acceptance (acceptance_met) are "
                    "verified on 'moviestar export'."
                ),
            )

        solo_excluded_reason = None
        if solo is None:
            published = selected_mastered if selected_mastered is not None else selected_mix
            selection = "mastered_mix" if selected_mastered is not None else "combined_mix"
        elif solo in layer_wavs:
            published = layer_wavs[solo]
            selection = "solo_layer"
        else:
            published = temp / "solo_silent.wav"
            _silent_pcm(published, last - first)
            solo_excluded_reason = layer_reasons.get(solo) or "outside_window"
            selection = "solo_layer"

        audio = next(s for s in run_ffprobe(str(published))["streams"] if s["codec_type"] == "audio")
        if (audio["codec_name"] != "pcm_f32le" or int(audio["sample_rate"]) != RATE
                or audio["channels"] != 2 or int(audio["duration_ts"]) != last - first):
            raise RuntimeError("Audio inspection sample verification failed")

        layers = []
        for identity, controls, source_ranges, coverage, _inactive in layer_plans:
            reason = layer_reasons[identity]
            entry = dict(id=identity, gain_db=controls["gain_db"], muted=controls["muted"],
                         kind="source_audio" if identity == "source" else controls["kind"],
                         fade_in=controls["fade_in"], fade_out=controls["fade_out"],
                         result_range_ms=[round(coverage[0] * 1000), round(coverage[1] * 1000)] if coverage[1] > coverage[0] else [],
                         coverage_fraction=max(0.0, coverage[1] - coverage[0]) / (win_end - win_start),
                         source_ranges_ms=source_ranges if coverage[1] > coverage[0] else [],
                         stage="post_layer_processing_pre_sum", loudness=None)
            if identity != "source":
                entry["loop"] = bool(controls.get("loop", False))
                entry["ducking"] = controls.get("ducking")
                if "scene" in controls:
                    entry["scene"] = controls["scene"]
            if reason:
                entry["excluded_reason"] = reason
            else:
                values, _ = run_loudness_probe(str(layer_wavs[identity]))
                entry["loudness"] = _metrics(values)
            layers.append(entry)

        values, _ = run_loudness_probe(str(selected_mix))
        artifact = dict(format="wav", codec="pcm_f32le", sample_rate=RATE, channels=2,
                        sample_count=last - first, duration_ms=(last - first) * 1000 / RATE,
                        size_bytes=published.stat().st_size, sha256=digest_file(published),
                        selection=selection)
        report = dict(measurement_status="measured", **state, window=window, profile=PROFILE,
            solo_layer=solo,
            inputs=before, processing_context=context, layers=layers,
            source_audio_availability="stream_reported" if available else "no_audio_stream",
            final_mix=dict(stage="post_limiter_pcm_pre_mastering" if limiter else "routed_pcm_pre_mastering",
                limiter_applied=limiter, limiter_ceiling_dbfs=AUDIO_MIX_LIMITER_CEILING_DBFS if limiter else None,
                loudness=_metrics(values), final_encoded_acceptance=None,
                note="Section PCM before final mastering and AAC encoding; this is not whole-program LUFS or delivered encoded-peak acceptance."),
            artifact=artifact, execution=measured_runtime,
            cost=dict(actual_cost=None, processing_ms=None,
                      note="Observed local processing time, not a Cloud charge. Each local invocation executes anew."))
        if mastering_report is not None:
            report["mastering"] = mastering_report
        if solo is not None:
            report["solo_stage"] = "post_layer_processing_pre_sum"
            if solo_excluded_reason is not None:
                report["solo_excluded_reason"] = solo_excluded_reason
        if _manifest(inputs) != before:
            raise RuntimeError("Audio inspection inputs changed during execution")
        if inspection_runtime() != measured_runtime:
            raise RuntimeError("Audio inspection runtime changed during execution")
        # Same-filesystem exclusive hard link makes publication atomic and never
        # overwrites an existing output, even if it appears during execution.
        os.link(published, output)
    report["cost"]["processing_ms"] = round((time.monotonic() - began) * 1000)
    return dict(status="succeeded", state=state, out=str(output), report=report,
                effects=dict(saved_revisions=0, video_renders=0, local_executions=1))
