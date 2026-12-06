"""Audio-only execution shared by local inspection and staged worker adapters.

The first profile admits one source and one fixed-time non-looping track.
Process the complete authored audio before cropping, preserving limiter state.
No picture render, persistence, queue, account authority or network lives here.
"""
from __future__ import annotations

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
from moviestar.audio_surface import default_audio_mix, resolve_audio_mix
from moviestar.ffmpeg import (
    AUDIO_MIX_SAMPLE_RATE, AUDIO_MIX_LIMITER_CEILING_DBFS, _append_audio_from_inputs, _audio_from_filter_parts,
    _build_mix_layer_graph, _finish_mix_graph, run_ffprobe,
    run_layer_loudness_probe, run_loudness_probe,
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
    _run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(source), "-vn", "-af",
          f"atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS",
          "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2", "-rf64", "auto", str(destination)])


def _metrics(values):
    result = {key: value if value is not None and math.isfinite(value) else None
              for key, value in ((k, values.get(k)) for k in ("integrated_lufs", "true_peak_dbtp", "lra_lu"))}
    result["unavailable_metrics"] = {key: "not_measurable_in_requested_window"
                                     for key, value in result.items() if value is None}
    return result


def inspect_audio(project, spec, root, start, end, output, *, dry_run=False):
    """Return a real report/WAV, or a no-write metadata-only execution plan.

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
    if len(sources) != 1 or spec.get("composition") is not None:
        raise ValueError("unsupported_audio_profile: use one source without a composition")
    timeline = resolve_project(project, spec)
    if any(span.audio.speed != 1 or span.held for span in timeline.spans):
        raise ValueError("unsupported_audio_profile: paced audio is not admitted")
    duration = timeline.duration_s
    if (type(start) not in (int, float) or type(end) not in (int, float)
            or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end <= duration):
        raise ValueError("Use an increasing result-time window within the finished video")
    first, last = round(start * RATE), round(end * RATE)
    if first == last:
        raise ValueError("Inspection window must contain at least one audio sample")
    mix = resolve_audio_mix(spec["audio_mix"], result_duration=duration,
                            base_dir=root, probe_audio=_audio_probe, timeline=timeline)
    if len(mix["tracks"]) > 1 or any(t.get("scene") or t["loop"] or t["ducking"] for t in mix["tracks"]):
        raise ValueError("unsupported_audio_profile: admit one fixed-time track without loop or ducking")
    source = sources[0]
    source_path = (root / source["path"]).resolve()
    # Reprobe actual bytes; codec metadata alone never means audible speech.
    source_probe = run_ffprobe(str(source_path))
    available = any(s["codec_type"] == "audio" for s in source_probe["streams"])
    slices = [item for span in timeline.spans for item in span.audio.slices]
    if available and (not slices or abs(sum(b-a for a,b in slices)-duration) > 1/RATE):
        raise ValueError("unsupported_audio_profile: source route does not cover the result")
    inputs = [("source", source["id"], source_path)] + [
        ("audio_track", t["id"], Path(t["path"])) for t in mix["tracks"]]
    state = dict(spec_sha256=digest_json(spec), input_manifest_sha256=None)
    window = dict(time_space="composition_result", requested_from_ms=start*1000,
                  requested_to_ms=end*1000, from_ms=first*1000/RATE,
                  to_ms=last*1000/RATE, from_sample=first, to_sample=last)
    context = dict(strategy="full_audio_then_crop", processing_bounds_ms=[0, duration*1000],
                   note="Full authored audio preserves effect state; processing cost scales with the complete result, not just this excerpt.")
    if dry_run:
        return dict(status="would_process", state=state, profile=PROFILE, window=window,
            processing_context=context, measurements=None, estimated_cost=None,
            effects=dict(saved_revisions=0, video_renders=0, local_executions=0))
    before = _manifest(inputs)
    measured_runtime = inspection_runtime()
    state["input_manifest_sha256"] = digest_json(before)
    with tempfile.TemporaryDirectory(prefix=".moviestar-audio-", dir=output.parent) as temp:
        temp = Path(temp)
        base, full, selected = temp/"routed.wav", temp/"mix.wav", temp/"section.wav"
        command = ["ffmpeg", "-v", "error", "-y", "-nostdin", "-filter_complex_threads", "1"]
        if available:
            route = (str(source_path), slices)
            _append_audio_from_inputs(command, 0, route)
            parts, label = _audio_from_filter_parts(start_index=0, audio_from_input=route,
                audio_format="aformat=sample_fmts=fltp:channel_layouts=stereo")
            command += ["-filter_complex", ";".join(parts), "-map", label]
        else:
            command += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", str(duration)]
        command += ["-vn", "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2", "-rf64", "auto", str(base)]
        _run(command)
        edited = spec["audio_mix"] != default_audio_mix()
        limiter = False
        if edited:
            graph = _build_mix_layer_graph(mix, duration, source_audio_available=available)
            parts, label = _finish_mix_graph(graph)
            limiter = bool(graph["mix_labels"])
            command = ["ffmpeg", "-v", "error", "-y", "-nostdin", "-filter_complex_threads", "1", "-i", str(base)]
            for path in graph["track_inputs"]:
                command += ["-i", path]
            command += ["-filter_complex", ";".join(parts), "-map", f"[{label}]", "-vn",
                        "-c:a", "pcm_f32le", "-ar", str(RATE), "-ac", "2", "-rf64", "auto", str(full)]
            _run(command)
        else:
            full = base
        _crop_pcm(full, selected, first, last)
        # Layer probes expect an already-windowed source input. window_start
        # controls the global fade phase and external-track placement, not a
        # seek of input 0. Keep raw routed source separate from the final mix.
        source_window = selected if full == base else Path(temp) / "routed-section.wav"
        if source_window != selected:
            _crop_pcm(base, source_window, first, last)
        audio = next(s for s in run_ffprobe(str(selected))["streams"] if s["codec_type"] == "audio")
        if (audio["codec_name"] != "pcm_f32le" or int(audio["sample_rate"]) != RATE
                or audio["channels"] != 2 or int(audio["duration_ts"]) != last-first):
            raise RuntimeError("Audio inspection sample verification failed")
        layers = []
        routed_ranges = []
        offset = 0
        for a,b in slices:
            left, right = max(start, offset), min(end, offset+b-a)
            if right > left:
                routed_ranges.append([round((a+left-offset)*1000), round((a+right-offset)*1000)])
            offset += b-a
        layer_plans = [("source", mix["source_audio"], routed_ranges, [start,end])]
        for track in mix["tracks"]:
            placed_start = track["placed_range"]["from"]["seconds"]
            left = max(start, placed_start)
            right = min(end, track["placed_range"]["to"]["seconds"])
            source_start = track["source_range"]["from"]["seconds"]
            ranges = [[round((source_start+left-placed_start)*1000),
                       round((source_start+right-placed_start)*1000)]] if right > left else []
            layer_plans.append((track["id"], track, ranges, [left,right]))
        for identity, controls, source_ranges, coverage in layer_plans:
            reason = ("no_audio_stream" if identity == "source" and not available else
                      "muted" if controls["muted"] else "outside_window" if coverage[1] <= coverage[0] else None)
            entry = dict(id=identity, gain_db=controls["gain_db"], muted=controls["muted"],
                         kind="source_audio" if identity == "source" else controls["kind"],
                         fade_in=controls["fade_in"], fade_out=controls["fade_out"],
                         result_range_ms=[round(coverage[0]*1000),round(coverage[1]*1000)] if coverage[1]>coverage[0] else [],
                         coverage_fraction=max(0,coverage[1]-coverage[0])/(end-start),
                         source_ranges_ms=source_ranges if coverage[1]>coverage[0] else [],
                         stage="post_layer_processing_pre_sum", loudness=None)
            if reason:
                entry["excluded_reason"] = reason
            else:
                values, _ = run_layer_loudness_probe(str(source_window), mix, duration,
                    source_audio_available=available, layer_id=identity, window_start=start, window_duration=end-start)
                entry["loudness"] = _metrics(values)
            layers.append(entry)
        values, _ = run_loudness_probe(str(selected))
        artifact = dict(format="wav", codec="pcm_f32le", sample_rate=RATE, channels=2,
                        sample_count=last-first, duration_ms=(last-first)*1000/RATE,
                        size_bytes=selected.stat().st_size, sha256=digest_file(selected))
        report = dict(measurement_status="measured", **state, window=window, profile=PROFILE,
            inputs=before, processing_context=context, layers=layers,
            source_audio_availability="stream_reported" if available else "no_audio_stream",
            final_mix=dict(stage="post_limiter_pcm_pre_mastering" if limiter else "routed_pcm_pre_mastering",
                limiter_applied=limiter, limiter_ceiling_dbfs=AUDIO_MIX_LIMITER_CEILING_DBFS if limiter else None,
                loudness=_metrics(values), final_encoded_acceptance=None,
                note="Section PCM before final mastering and AAC encoding; this is not whole-program LUFS or delivered encoded-peak acceptance."),
            artifact=artifact, execution=measured_runtime,
            cost=dict(actual_cost=None, processing_ms=None,
                      note="Observed local processing time, not a Cloud charge. Each local invocation executes anew."))
        if _manifest(inputs) != before:
            raise RuntimeError("Audio inspection inputs changed during execution")
        if inspection_runtime() != measured_runtime:
            raise RuntimeError("Audio inspection runtime changed during execution")
        # Same-filesystem exclusive hard link makes publication atomic and never
        # overwrites an existing output, even if it appears during execution.
        os.link(selected, output)
    report["cost"]["processing_ms"] = round((time.monotonic()-began)*1000)
    return dict(status="succeeded", state=state, out=str(output), report=report,
                effects=dict(saved_revisions=0, video_renders=0, local_executions=1))
