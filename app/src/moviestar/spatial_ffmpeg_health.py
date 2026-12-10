"""Bounded, source-free encode/assembly qualification; no spatial extras needed."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from moviestar.ffmpeg import (
    FFmpegCapabilityError, _audio_number, _concat_file_line,
    build_concat_stream_copy_command, build_render_layout_video_command,
    build_render_segments_command,
)

_TIMEOUT = 15


def _run(command, **kwargs):
    result = subprocess.run(command, capture_output=True, timeout=_TIMEOUT, **kwargs)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors='replace')[-4096:])
    return result


def _measure(path, expected):
    command = ['ffprobe', '-v', 'error', '-select_streams', 'v:0',
               '-show_frames', '-show_streams', '-show_entries',
               'frame=best_effort_timestamp_time:stream=duration', '-of', 'json', str(path)]
    data = json.loads(_run(command).stdout)
    frames = data.get('frames', [])
    timestamps = [float(f['best_effort_timestamp_time']) for f in frames]
    duration = float(data['streams'][0]['duration'])
    valid = (len(frames) == expected and abs(duration-expected/30) < 1e-4
             and all(abs(t-i/30) < 1e-4 for i, t in enumerate(timestamps)))
    return {'probe_command': command, 'expected_frames': expected,
            'actual_frames': len(frames), 'expected_duration_s': expected/30,
            'actual_duration_s': duration, 'timestamps_match': valid}


def probe_spatial_encoding(encoder, *, directory=None):
    """Exercise the production RGB input, scene encoder and CFR assembly.

    Each subprocess has a 15-second deadline. The 160x90, three-second input
    is fixed at 90 frames (~4 MB); no user source, Chrome or optional module is
    needed. Read decoded timestamps/counts instead of trusting advertised support.
    An explicit directory is reserved for retaining diagnostic evidence in tests.
    """
    if directory is None:
        report = {'status': 'failed', 'encoder': encoder, 'stages': []}
        try:
            with tempfile.TemporaryDirectory(prefix='moviestar-ffmpeg-check-') as folder:
                report = probe_spatial_encoding(encoder, directory=folder)
        except OSError as exc:
            report['status'] = 'failed'
            # Preserve a primary encode/probe error if cleanup also failed.
            report.setdefault('error', f'Could not use temporary storage for the frame check: {exc}')
            report['temporary_storage_error'] = str(exc)
        return report
    folder = Path(directory)
    scene, scene_one = folder/'scene.mp4', folder/'scene_one.mp4'
    assembled, stream_copied = folder/'assembled.mp4', folder/'stream_copied.mp4'
    concat_list = folder/'concat.txt'
    report = {'status': 'failed', 'encoder': encoder, 'stages': []}
    try:
        commands = [
            ('scene_encode', build_render_layout_video_command([], str(scene), (160, 90),
                3, output_fps=30, video_encoder=encoder, frame_stream=True,
                stream_copy_compatible=True), scene, 90),
            ('assembly', build_render_segments_command([(str(scene), 0, 3)]*2,
                str(assembled), precise=True, video_encoder=encoder,
                segment_has_audio=[False, False], output_fps=30), assembled, 180),
            ('stream_copy_assembly', build_concat_stream_copy_command(
                [str(scene_one), str(scene)], [1/30, 3], str(stream_copied),
                concat_list_path=str(concat_list)), stream_copied, 91),
        ]
        for name, command, output, count in commands:
            stage = {'name': name, 'command': command}
            report['stages'].append(stage)
            if name == 'stream_copy_assembly':
                # Pair a 1-frame clip with the 90-frame clip so missing concat
                # demuxer support or ignored `-bf 0` edit-list offsets fail closed
                # before launching Chrome.
                one_frame_cmd = build_render_layout_video_command(
                    [], str(scene_one), (160, 90), 1/30, output_fps=30,
                    video_encoder=encoder, frame_stream=True, stream_copy_compatible=True,
                )
                _run(one_frame_cmd, input=bytes([42])*160*90*3)
                concat_list.write_text(
                    f'{_concat_file_line(os.path.abspath(str(scene_one)))}\n'
                    f'duration {_audio_number(1/30)}\n'
                    f'{_concat_file_line(os.path.abspath(str(scene)))}\n'
                    f'duration {_audio_number(3)}\n',
                    encoding='utf-8',
                )
            # Vary submitted pictures; neither input cadence nor timestamps
            # depend on wall-clock speed or on any source's timestamps.
            pixels = b''.join(bytes([i % 256])*160*90*3 for i in range(90)) if name == 'scene_encode' else None
            _run(command, input=pixels)
            stage.update(_measure(output, count))
            if not stage['timestamps_match']:
                raise RuntimeError(f'{name}: expected {count} decoded frames at 30 fps; '
                                   f"got {stage['actual_frames']} over {stage['actual_duration_s']:.6f}s")
        report['status'] = 'passed'
    except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError, IndexError) as exc:
        report['error'] = str(exc)
    return report


def check_spatial_encoding(encoder):
    report = probe_spatial_encoding(encoder)
    if report['status'] != 'passed':
        raise FFmpegCapabilityError('ffmpeg_spatial_frame_check_failed',
            'FFmpeg failed the spatial frame-count/timing check: '+report.get('error', 'unknown failure'),
            "Run 'moviestar doctor' to inspect the encode/assembly evidence. "
            'Ensure temporary storage is writable and has free space. Use a build and encoder '
            'that pass the behavioral check; no version cutoff is assumed.')
    return report
