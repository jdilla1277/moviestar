"""Measure separate local CLI processes on a new project made from supplied media."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from moviestar.captions import parse_srt
from moviestar.frame_grid import frame_ceiling
from moviestar.project import load_project
from moviestar.spec import empty_spec, save_spec
from moviestar.timecodes import format_timecode, parse_timecode

LAYOUTS = ("portrait", "speaker", "interview", "recap")


def tc(seconds):
    return format_timecode(seconds)["text"]


def layers(layout, index, start, end, static_captions):
    portrait = layout == "portrait"
    mode = {"portrait": "primary", "speaker": "primary",
            "interview": ("split", "primary", "guest")[index % 3],
            "recap": ("primary", "split", "guest", "inset")[index % 4]}[layout]
    children = []
    for camera in ("primary", "guest"):
        if mode not in (camera, "split", "inset"):
            continue
        box = dict(position="absolute", left=0, top=0, width="100%", height="100%")
        if mode == "split":
            box.update(width="50%", left=0 if camera == "primary" else "50%")
        if mode == "inset" and camera == "guest":
            box.update(width="30%", height="30%", left="67%", top="5%", z_index=1)
        children.append(dict(id=camera, type="video", layout=box, style=dict(object_fit="cover"),
                             content=dict(asset_id=camera, source=dict(start=start, end=end))))
    if layout == "recap":
        children.append(dict(id="title", type="text", content=dict(text=f"CHAPTER  {index+1:02}"),
                             layout=dict(position="absolute", left=64, top=50, padding=14, z_index=2),
                             style=dict(font_size=34, color="#ffffff", background_color="#15314b")))
    caption = dict(id="words", type="caption", content=dict(track="captions"),
                   layout=dict(position="absolute", left="6%", right="6%", bottom="10%",
                               padding=16, z_index=3),
                   style=dict(font_size=44 if portrait else 40, line_height=1.25,
                              color="#ffffff", background_color="#102030"))
    if portrait and not static_captions:
        caption["motion"] = dict(translate_y=[dict(at=0, value=48), dict(at=.35, value=0)])
    children.append(caption)
    return children


def compose(spec, cues, layout, start, count, seconds, *, static_captions=False):
    portrait = layout == "portrait"
    spec["composition_canvas"] = dict(preset=None, width=1080 if portrait else 1920,
                                      height=1920 if portrait else 1080,
                                      aspect_ratio="9:16" if portrait else "16:9")
    spec["composition"] = []
    scenes = {}
    spec["spatial"] = dict(scenes=scenes, definitions={})
    for i in range(count):
        name = f"shot-{i+1:03}"
        a = start + i * seconds
        b = a + seconds
        slot = dict(slot="main", source="primary", source_from=tc(a), source_to=tc(b))
        spec["composition"].append(dict(id=name, name=name, layout=dict(preset="single"),
                                        slots=[slot], audio_from="primary"))
        scenes[name] = dict(layout=dict(children=layers(layout, i, a, b, static_captions)))
    stop = start + count * seconds
    if layout in ("interview", "recap"):
        # Keep both microphones running across picture edits.
        spec["audio_mix"]["tracks"] = [dict(
            id="second-mic", kind="voiceover", path=spec["sources"][1]["path"],
            at=tc(0), source_from=tc(start), source_to=tc(stop),
            gain_db=0, muted=False, loop=False, fade_in=0, fade_out=0, ducking=None)]
    spec["overlays"] = [
        dict(id=f"line-{i}", kind="caption", track="captions", text=" ".join(cue["text"].split()),
             position=dict(preset="bottom"), style=dict(preset="plain"),
             **{"from": tc(max(start, cue["from_s"]) - start),
                "to": tc(min(stop, cue["to_s"]) - start)})
        for i, cue in enumerate(cues) if cue["to_s"] > start and cue["from_s"] < stop
    ]


def revise(spec, seconds):
    edited = deepcopy(spec)
    middle = len(spec["composition"]) * seconds / 2
    for cue in sorted(edited["overlays"], key=lambda item: abs(parse_timecode(item["from"]) - middle)):
        start, end = parse_timecode(cue["from"]), parse_timecode(cue["to"])
        index = int(start // seconds)
        if end <= (index + 1) * seconds and end - start >= .25:
            words = cue["text"].split()
            if not words:
                continue
            words[0] = "Edit" if words[0] != "Edit" else "New"
            cue["text"] = " ".join(words)
            return edited, spec["composition"][index]["id"]
    raise ValueError("Need a visible cue within a single scene")


def check_receipt(receipt, count, rendered):
    if (receipt.get("status") != "enabled" or receipt.get("write_skipped_reason")
            or receipt.get("rendered") != len(rendered)
            or receipt.get("reused") != count - len(rendered)
            or receipt.get("rendered_scene_ids") != rendered):
        raise ValueError(f"Unexpected cache activity: {receipt}")


def check_revision(original, revised, reference):
    if revised != reference:
        raise ValueError("Revision differs from uncached reference")
    if original["video"] == revised["video"] or original["audio"] != revised["audio"]:
        raise ValueError("Expected changed picture and identical audio")


def cli(root, *args):
    process = subprocess.run([sys.executable, "-m", "moviestar.cli", *args], cwd=root,
                             capture_output=True, text=True)
    if process.returncode:
        raise RuntimeError(process.stdout[:1500] + process.stderr[-700:])
    return json.loads(process.stdout)


def prepare(args):
    root = args.out.resolve()
    cameras = [args.primary.resolve(strict=True)]
    if args.layout in ("interview", "recap"):
        cameras.append(args.guest.resolve(strict=True))
    root.mkdir(parents=True, exist_ok=False)
    names = ["primary", "guest"][:len(cameras)]
    cli(root, "load", *map(str, cameras), *[v for n in names for v in ("--as", n)],
        "--no-frames", "--no-transcribe")
    project = load_project(root)
    for camera in project["sources"]:
        if camera["duration"]["seconds"] < args.start + args.count * args.seconds or not camera.get("audio_codec"):
            raise ValueError("Each camera must cover the window and include microphone audio")
    spec = empty_spec([dict(id=n, path=str(p)) for n, p in zip(names, cameras, strict=True)])
    compose(spec, parse_srt(args.captions.read_text(encoding="utf-8-sig")),
            args.layout, args.start, args.count, args.seconds, static_captions=args.static_captions)
    edited, scene = revise(spec, args.seconds)
    save_spec(spec, cwd=root)
    plan = cli(root, "export", "--dry-run", "--quiet", "--out", "plan.mp4")
    if plan["scene_cache"]["status"] != "would_enable":
        raise ValueError(plan["scene_cache"])
    print(args.layout, plan["video_encoder"], plan["output_fps"], len(spec["overlays"]), scene, flush=True)
    return spec, edited, scene, plan


def digest(lines, frames):
    # Include time bases and per-packet timestamps, durations, sizes and content.
    hashes = [hashlib.sha256(), hashlib.sha256()]
    last = [None, None]
    count = 0
    for line in lines:
        if line.startswith("#tb "):
            hashes[int(line.split()[1].rstrip(":"))].update(line.encode())
        elif line and not line.startswith("#"):
            stream, _, pts, *_ = line.split(",")
            i = int(stream)
            if last[i] is not None and int(pts) <= last[i]:
                raise ValueError("Nonmonotonic timestamps")
            hashes[i].update(line.encode())
            last[i] = int(pts)
            count += i == 0
    if count != frames or last[1] is None:
        raise ValueError(f"Expected {frames} frames with audio, found {count}, last PTS {last}")
    return dict(video=hashes[0].hexdigest(), audio=hashes[1].hexdigest())


def fingerprint(path, frames):
    results = {}
    for mode, options in [("packets", ["-c", "copy"]),
                          ("decoded", ["-fps_mode", "passthrough", "-c:a", "pcm_f32le"])]:
        out = subprocess.check_output([
            "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
            "-map", "0:v:0", "-map", "0:a:0", *options, "-f", "framehash", "-",
        ], text=True)
        results[mode] = digest(out.splitlines(), frames)
    return results


def measure(args, spec, edited, scene, plan):
    root = args.out.resolve()
    frames = frame_ceiling(args.seconds * args.count, plan["output_fps"])
    runs = {}
    report = dict(layout=args.layout, scenes=args.count, seconds=args.seconds * args.count,
                  animated_captions=args.layout == "portrait" and not args.static_captions,
                  fps=plan["output_fps"], frames=frames, encoder=plan["video_encoder"],
                  revision_scene=scene, runs=runs, verified=False)

    def record():
        (root / "results.json").write_text(json.dumps(report, indent=2) + "\n")

    def export(name, expected):
        path = root / (name + ".mp4")
        print(f"Starting {name}", flush=True)
        start = time.monotonic()
        result = cli(root, "export", "--quiet", "--out", str(path),
                     *(["--no-scene-cache"] if expected is None else []))
        elapsed = time.monotonic() - start
        receipt = result.get("scene_cache")
        runs[name] = dict(seconds=elapsed, bytes=path.stat().st_size, scene_cache=receipt)
        print(f"{name}: {elapsed:.2f}s, {path.stat().st_size/1e6:.1f} MB", flush=True)
        record()
        if result["video_encoder"] != plan["video_encoder"]:
            raise ValueError("Encoder changed")
        if expected is not None:
            check_receipt(receipt or {}, args.count, expected)
        elif receipt is not None:
            raise ValueError("Reference unexpectedly used cache")
        hashes = fingerprint(path, frames)
        runs[name]["hashes"] = hashes
        record()
        path.unlink()
        return hashes

    baseline = export("uncached", None)
    if export("cold", list(spec["spatial"]["scenes"])) != baseline:
        raise ValueError("Cold export differs from reference")
    if export("unchanged", []) != baseline:
        raise ValueError("Warm export differs from reference")
    save_spec(edited, cwd=root)
    try:
        revised = export("revision", [scene])
        reference = export("revision_uncached", None)
        for mode in baseline:
            check_revision(baseline[mode], revised[mode], reference[mode])
    finally:
        save_spec(spec, cwd=root)
    report["cache_bytes"] = sum(p.stat().st_size for p in (root / "moviestar/.cache").rglob("*")
                                if p.is_file())
    report["cold_overhead_pct"] = 100 * (runs["cold"]["seconds"] / runs["uncached"]["seconds"] - 1)
    report["revision_speedup"] = runs["revision_uncached"]["seconds"] / runs["revision"]["seconds"]
    report["verified"] = True
    record()
    print(f"Verified {args.layout}, {report['revision_speedup']:.2f}x revision speedup", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--primary", required=True, type=Path)
    parser.add_argument("--guest", type=Path)
    parser.add_argument("--captions", required=True, type=Path)
    parser.add_argument("--layout", required=True, choices=LAYOUTS)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--static-captions", action="store_true",
                        help="Remove only the caption entrance motion in the portrait workload")
    args = parser.parse_args()
    if args.count < 2 or args.start < 0 or args.seconds < 1:
        parser.error("Supply at least two scenes, nonnegative start and positive scene duration")
    if args.layout in ("interview", "recap") and not args.guest:
        parser.error("Two-camera layouts require --guest")
    if args.static_captions and args.layout != "portrait":
        parser.error("Only the portrait layout has caption motion")
    workload = prepare(args)
    if not args.prepare_only:
        measure(args, *workload)


if __name__ == "__main__":
    main()
