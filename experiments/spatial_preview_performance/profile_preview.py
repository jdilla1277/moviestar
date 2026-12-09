"""Profile the real completed-preview worker, optionally replacing composition.

This experiment does not alter installed commands. It records generation and
samples owned-worker resources; viewer/navigation/agent-edit latency is separate.
"""
from collections import defaultdict
from functools import wraps
from hashlib import sha256
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import threading


def worker(request_file, variant, *, browser_probe=False):
    import av
    import moviestar.cli as cli
    import moviestar.spatial_render as render
    from moviestar.spatial_session import BrowserSession
    from moviestar.preview_worker import render as run_preview
    from compositors import ffmpeg_reference, fused_ffmpeg, in_process, vectorized
    metrics = defaultdict(lambda: {"calls":0,"inclusive_ms":0,"exclusive_ms":0})
    counts = defaultdict(int)
    probe = None
    stack = []
    def timed(name,function):
        @wraps(function)
        def wrapped(*args,**kwargs):
            entry = [time.perf_counter(),0]
            stack.append(entry)
            try:
                return function(*args,**kwargs)
            finally:
                elapsed = (time.perf_counter()-entry[0])*1000
                stack.pop()
                row = metrics[name]
                row["calls"] += 1
                row["inclusive_ms"] += elapsed
                row["exclusive_ms"] += elapsed-entry[1]
                if stack:
                    stack[-1][1] += elapsed
        return wrapped
    chosen = {"baseline":ffmpeg_reference,"production":render._compose,"fused_ffmpeg":fused_ffmpeg,
              "in_process":in_process,"vectorized":vectorized}[variant]
    if variant != 'production':
        os.environ['MOVIESTAR_SPATIAL_FULL_CANVAS_MASKS'] = '1'
    def compose(temporary,canvas,planes,videos,output,*,paint_cache=None):
        counts["compose_png_bytes_before_sum"] += sum(path.stat().st_size for path in temporary.glob("*.png"))
        if output is None and variant != 'production':
            # The frozen experiments consume files. Keep them usable for
            # diagnostics, explicitly including their PNG adapter overhead.
            from fractions import Fraction
            from moviestar.spatial_composite import _read_png
            adapted = {}
            for identity, item in videos.items():
                path = item['decoded']
                if isinstance(path, av.VideoFrame):
                    picture = av.VideoFrame.from_ndarray(path.to_ndarray(format='rgb24'),format='rgb24')
                    picture.pts, picture.time_base = 0, Fraction(1,25)
                    encoder = av.CodecContext.create('png','w')
                    encoder.width, encoder.height, encoder.pix_fmt = picture.width,picture.height,'rgb24'
                    encoder.time_base, encoder.thread_count = Fraction(1,25),1
                    path = temporary/f'experiment-{identity}.png'
                    path.write_bytes(b''.join(bytes(p) for p in [*encoder.encode(picture),*encoder.encode(None)]))
                adapted[identity] = {**item,'decoded':path}
            staged = temporary/'experiment-output.png'
            chosen(temporary,canvas,planes,adapted,staged)
            result = _read_png(staged).reformat(format='rgb24')
        elif variant == 'production' and paint_cache is not None:
            result = chosen(temporary,canvas,planes,videos,output,paint_cache=paint_cache)
        else:
            # Frozen functions and older production wheels use five arguments.
            result = chosen(temporary,canvas,planes,videos,output)
        if paint_cache is not None:
            counts['decoded_paint_peak_retained_bytes'] = max(
                counts['decoded_paint_peak_retained_bytes'], paint_cache.decoded_bytes)
        counts["compose_png_bytes_after_sum"] += sum(path.stat().st_size for path in temporary.glob("*.png"))
        return result
    render._compose = timed("composition",compose)
    render._prepare_assets = timed("asset_preparation",render._prepare_assets)
    render._decode = timed("decode",render._decode)
    render._displayed_frame_pts = timed("source_pts_selection",render._displayed_frame_pts)
    try:
        from moviestar.spatial_media import MediaSession
    except ImportError:
        pass  # The same profiler can measure a pre-reuse installed wheel.
    else:
        MediaSession.decode = timed("session_decode", MediaSession.decode)
        if hasattr(MediaSession, 'pixels'):
            MediaSession.pixels = timed('source_pixels', MediaSession.pixels)
    render._publish = timed("publish_frame",render._publish)
    browser_run = BrowserSession.run
    def browser_request(self,request):
        if probe is not None:
            from browser_probe import paint_key_reasons
            cache = getattr(self, '_paint_cache', None)
            if cache is not None:
                for reason in paint_key_reasons(cache, request):
                    counts['paint_key.' + reason] += 1
        before = self._counter
        result = browser_run(self,request)
        if self._counter == before:
            counts["browser_paint_reuses"] += 1
        else:
            counts["browser_requests"] += 1
            captured_planes = sum(
                1 for plane in result.get("video_planes", [])
                if "raster_clip" not in plane
                or (plane["raster_clip"][2] > plane["raster_clip"][0]
                    and plane["raster_clip"][3] > plane["raster_clip"][1])
            )
            counts["browser_png_captures"] += (1 + captured_planes
                + bool(request.get("layout_output_path")) + bool(request.get("reference_path")))
        paint = getattr(self, '_paint_cache', None)
        if paint is not None:
            counts['browser_paint_peak_retained_bytes'] = max(
                counts['browser_paint_peak_retained_bytes'], paint.retained_bytes)
        return result
    BrowserSession.run = timed("browser_request",browser_request)
    cli.render_layout_video = timed("scene_encode",cli.render_layout_video)
    cli.render_segments = timed("assembly_encode",cli.render_segments)
    popen = subprocess.Popen
    def launch(*args,**kwargs):
        command = args[0] if args else kwargs.get("args",[])
        if command:
            counts["process."+Path(command[0]).name] += 1
        return popen(*args,**kwargs)
    subprocess.Popen = launch
    av_open = av.open
    def open_media(*args,**kwargs):
        path = str(args[0]) if args else str(kwargs.get("file",""))
        counts["av_open.png" if path.lower().endswith(".png") else "av_open.media"] += 1
        return av_open(*args,**kwargs)
    av.open = open_media
    start = time.perf_counter()
    try:
        if browser_probe:
            from browser_probe import BrowserProbe
            probe = BrowserProbe(Path(request_file).parent)
            probe.install()
        run_preview(request_file)
    finally:
        if probe is not None and hasattr(probe, 'manifest'):
            probe.close()
        report = {"variant":variant,"worker_after_import_ms":(time.perf_counter()-start)*1000,
                  "stages":dict(metrics),"counts":dict(counts),"notes":[
                      "Inclusive stages are nested; do not sum them.",
                      "Worker time excludes interpreter/import startup; parent generation_ms includes it.",
                      "Node process count excludes Chrome descendants launched by Node.",
                      "PNG byte sums observe files before/after composition, not total physical I/O or peak disk.",
                      "Parent report samples owned-process-group RSS and request-folder disk use."]}
        if probe is not None and hasattr(probe, 'manifest'):
            report['browser_probe'] = probe.report()
            report['notes'] += [
                'Browser probe request time contains CDP, repaint and capture decode/write times; do not sum nested timers.',
                'Layout evaluation includes DOM creation, fonts/images, geometry and initial animation-frame wait.',
                'Screenshot time includes browser capture/PNG encoding and CDP transport; it is not isolated GPU/paint CPU.',
                'Repaint time includes forced layout, animation-frame wait and CDP transport.',
                'Browser stages are bounded aggregates; no per-frame samples, payloads or captions are recorded.',
                'Paint-key rejection flags may overlap; eligible does not guarantee a hit (first frame, visual changes, budget).',
                'Probe setup, extra cache-key computation and report I/O add overhead. Compare alternating off/on runs.',
                'Report snapshots exclude their own final write; report_write measures earlier snapshot writes only.',
            ]
        (Path(request_file).parent/"profile.json").write_text(json.dumps(report,indent=2))


def owned_process_rows(root):
    rows = subprocess.check_output(['ps','-axo','pid=,ppid=,pgid=,rss='],text=True,timeout=2).splitlines()
    values = [tuple(map(int,row.split())) for row in rows if len(row.split())==4]
    owned = {root} | {pid for pid,parent,group,rss in values if group==root}
    while True:
        descendants = {pid for pid,parent,group,rss in values if parent in owned}
        if descendants <= owned:
            break
        owned |= descendants
    return [row for row in values if row[0] in owned]


class Resources:
    """Sample the owned worker tree, including separately grouped encoders."""

    def __init__(self, group, folder):
        self.group, self.folder = group, folder
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.sample, daemon=True)
        self.rss_kib = self.disk_bytes = self.samples = 0

    def start(self):
        self.thread.start()

    def sample(self):
        next_disk = 0
        while not self.stop.is_set():
            try:
                values = owned_process_rows(self.group)
                self.rss_kib = max(self.rss_kib,sum(rss for pid,parent,group,rss in values))
                self.samples += 1
                if time.monotonic() >= next_disk:
                    size = 0
                    for path in self.folder.rglob('*'):
                        try:
                            if path.is_file():
                                size += path.stat().st_size
                        except FileNotFoundError:
                            pass
                    self.disk_bytes = max(self.disk_bytes,size)
                    next_disk = time.monotonic()+1
            except (OSError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
                pass
            self.stop.wait(.1)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)

    def report(self):
        return {'sampled_peak_group_rss_mib':self.rss_kib/1024,
                'sampled_peak_request_disk_bytes':self.disk_bytes,'rss_samples':self.samples,
                'rss_interval_s':.1,'disk_interval_s':1,
                'scope':'Owned worker process tree RSS sum, including descendant groups (shared pages may count twice); request-folder disk only. Sampled maxima, not continuous peaks.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project",type=Path)
    parser.add_argument("--out",type=Path)
    parser.add_argument("--from",dest="from_s",type=float,default=0)
    parser.add_argument("--to",dest="to_s",type=float,default=5)
    parser.add_argument("--variant",choices=["baseline","production","fused_ffmpeg","in_process","vectorized"],default="production")
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--browser-probe",action="store_true",
                        help="Opt-in browser substage timing and paint-key rejection counters; no installed files changed")
    args = parser.parse_args()
    if args.worker:
        worker(args.worker,args.variant,browser_probe=args.browser_probe)
        return
    if args.project is None or args.out is None:
        parser.error("--project and --out are required")
    from moviestar.local_preview import read_snapshot
    root,output = args.project.resolve(),args.out.resolve()
    output.mkdir(parents=True,exist_ok=False)
    request = read_snapshot(root,args.from_s,args.to_s)
    request_file = output/"request.json"
    request_file.write_text(json.dumps(request))
    temporary = output/"tmp"
    temporary.mkdir()
    source_commit = subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()
    code_hashes = {name:sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                  for name in ["profile_preview.py","compositors.py","browser_probe.py"]}
    before = sha256((root/"moviestar/spec.json").read_bytes()).hexdigest()
    load_before = os.getloadavg()
    start = time.perf_counter()
    with (output/"worker.log").open("wb") as log:
        process = subprocess.Popen([sys.executable,str(Path(__file__).resolve()),"--worker",str(request_file),
            "--variant",args.variant, *(["--browser-probe"] if args.browser_probe else [])],
            cwd=root,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,
            env={**os.environ,"TMPDIR":str(temporary)})
        monitor = Resources(process.pid, output)
        monitor.start()
        try:
            code = process.wait(timeout=600)
        except subprocess.TimeoutExpired:
            code = 124
        finally:
            try:
                os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                if process.poll() is None:
                    process.kill()
            process.wait(timeout=2)
            monitor.close()
    elapsed = (time.perf_counter()-start)*1000
    report = json.loads((output/"profile.json").read_text()) if (output/"profile.json").exists() else {}
    import av
    import moviestar
    import numpy
    installed = Path(moviestar.__file__).parent
    unchanged = before == sha256((root/"moviestar/spec.json").read_bytes()).hexdigest()
    report.update(resources=monitor.report(), generation_ms=elapsed,exit_code=code,
        state_id=request["state_id"],profile=request["profile"],range=request["range"],
        spec_sha256=before,spec_unchanged=unchanged,source_commit=source_commit,
        experiment_hashes=code_hashes,runtime_directory=str(installed),
        runtime_versions={'python':sys.version,'av':av.__version__,'numpy':numpy.__version__},
        runtime_hashes={path.name:sha256(path.read_bytes()).hexdigest()
                       for path in installed.iterdir() if path.suffix in {'.py','.mjs'}},
        load_before=load_before,load_after=os.getloadavg())
    (output/"profile.json").write_text(json.dumps(report,indent=2))
    if code:
        raise RuntimeError((output/"worker.log").read_text()[-3000:])
    if not unchanged:
        raise AssertionError("Preview generation changed the saved project")
    probe = json.loads(subprocess.check_output(["ffprobe","-v","error","-show_streams","-of","json",str(output/"preview.mp4")]))
    video = next(row for row in probe["streams"] if row["codec_type"]=="video")
    audio = next((row for row in probe["streams"] if row["codec_type"]=="audio"), {})
    from fractions import Fraction
    from math import ceil
    fps = Fraction(str(request["profile"]["fps"]))
    assert abs(float(Fraction(video["r_frame_rate"])-fps)) < 1e-6
    expected = ceil(round(args.to_s*fps,9))-ceil(round(args.from_s*fps,9))
    assert (video["width"],video["height"],int(video["nb_frames"]))==(request["profile"]["width"],request["profile"]["height"],expected)
    if audio:
        assert abs(float(audio["duration"])-(args.to_s-args.from_s))<.05
    report.update(
        video={key:video.get(key) for key in ["width","height","nb_frames","r_frame_rate","duration"]},
        audio={key:audio.get(key) for key in ["sample_rate","duration","channels","codec_name"]})
    (output/"profile.json").write_text(json.dumps(report,indent=2))
    print(json.dumps(report),flush=True)


if __name__=="__main__":
    main()
