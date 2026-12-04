"""Isolated snapshot renderer owned by the foreground local preview session."""

import json
from pathlib import Path
import subprocess
import sys

import click


def render(request_file):
    from moviestar.project import set_explicit_workspace_root
    from moviestar.spatial_session import BrowserSession
    from moviestar import spatial_session, spatial_video, spatial_stream

    request_file = Path(request_file)
    request = json.loads(request_file.read_text())
    folder = request_file.parent
    set_explicit_workspace_root(request["root"])
    # The supervisor owns the entire render group, including browser children.
    # No PID registry or process discovery is needed to clean up cancellation.
    class WorkerBrowserSession(BrowserSession):
        def __init__(self):
            super().__init__(own_process_group=False)

    spatial_video.BrowserSession = spatial_session.BrowserSession = WorkerBrowserSession
    class WorkerFrameEncoder(spatial_stream.FrameEncoder):
        def __init__(self, command):
            super().__init__(command, own_process_group=False)
    spatial_stream.FrameEncoder = WorkerFrameEncoder
    profile = request['profile']
    scenes = request['spec'].get('composition', [])
    structured = (request['spec'].get('spatial') or {}).get('scenes', {})
    logical = request.get('logical_canvas', {})
    # Presets retain their existing renderer; never upscale the authored raster.
    direct = (bool(scenes) and all(scene.get('id') in structured for scene in scenes)
              and all(profile[axis] <= logical.get(axis, 0) for axis in ('width', 'height')))
    original = folder / "render.mp4"
    from moviestar.cli import cli
    with click.Context(cli, info_name="preview"):
        spatial_video.spatial_video_command(
            project=request["project"], spec=request["spec"], command="watch", output=str(original),
            from_s=request["range"]["from"], to_s=request["range"]["to"],
            video_encoder="x264", quiet=True,
            **({'render_size': (profile['width'], profile['height']), 'review': True} if direct else {}))
    staged = folder / "review.mp4"
    video_args = (["-c:v", "copy"] if direct else
                  ["-vf", f"scale={profile['width']}:{profile['height']}",
                   "-c:v", "libx264", "-preset", "fast", "-crf", "23", "-pix_fmt", "yuv420p"])
    # Keep the established audio encode and fast-start publication in both paths.
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(original),
                    "-map", "0:v:0", "-map", "0:a:0?", *video_args,
                    "-c:a", "aac", "-ar", "48000", "-movflags", "+faststart", str(staged)], check=True)
    staged.replace(folder / "preview.mp4")


if __name__ == "__main__":
    render(sys.argv[1])
