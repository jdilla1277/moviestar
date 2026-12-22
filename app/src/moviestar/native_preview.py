"""Compile native review descriptors; paint captions without decoding footage."""

from time import perf_counter
_MODULE_STARTED = perf_counter()

from hashlib import sha256
from copy import deepcopy
import json
from math import nextafter
from pathlib import Path

from moviestar.native_audio import MAX_AUDIBLE_TRACKS, MAX_PREPARATION_SECONDS, MAX_PREPARATION_SPANS
from moviestar.frame_grid import is_frame_aligned
from moviestar.timecodes import TIMING_EPSILON_S
from moviestar.resolved import resolve_project
from moviestar.spatial_layout import prepare_layout_frame
from moviestar.spatial_model import compile_spatial_frame
from moviestar.spatial_transition import active_transitions

_MODULE_IMPORTED = perf_counter()


def walk(nodes):
    for node in nodes:
        yield node
        yield from walk(node.get('children', []))


PROFILE = {"name": "native", "transport": "native-browser", "max_window_s": 10,
           "clip_end_tolerance_ms": 50, "clip_end": "approximate",
           "min_fps": 24, "max_fps": 60, "max_segments": 3, "min_videos_per_segment": 0, "max_videos_per_segment": 3,
           "max_videos_per_cut_segment": 3, "max_video_players": 6,
           "max_independent_audio_tracks": MAX_AUDIBLE_TRACKS,
           "audio_ducking_presets": ["speech"], "ducking_routed_sample_rates": [48000], "max_audio_preparation_s": MAX_PREPARATION_SECONDS,
           "max_audio_preparation_spans": MAX_PREPARATION_SPANS,
           "fallback_mode": "rendered"}


class NativePreviewUnsupported(ValueError):
    """The native profile cannot faithfully review this saved state."""


def fail(reason):
    raise NativePreviewUnsupported('Native preview unavailable: ' + reason
        + '. Stop this session and retry preview --mode rendered with the same range.')


def asset_identity(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def compile_snapshot(snapshot):
    spec, project = snapshot['spec'], snapshot['project']
    timeline = resolve_project(project, spec)
    start, end = snapshot['range']['from'], snapshot['range']['to']
    fps = timeline.output_fps
    if not 0 < end-start <= 10 or not 24 <= fps <= 60:
        fail('use an at-most-ten-second window at 24–60 fps')
    if not (0 <= start < end and end <= timeline.duration_s + TIMING_EPSILON_S):
        fail('the review window must stay inside the result timeline')
    if any(not is_frame_aligned(value, fps) for value in [start, end]):
        fail('native review requires frame-aligned review boundaries')
    spans = timeline.spans_overlapping(start, end)
    if not 1 <= len(spans) <= PROFILE['max_segments']:
        fail('native review supports at most three spatial spans')
    if len({span.scene_index for span in spans}) != len(spans):
        fail('pacing boundaries inside a scene are not implemented')
    if spec.get('captions'):
        from moviestar.cli import _refresh_caption_tracks, _caption_staleness
        from moviestar.project import get_project_dir
        from moviestar.spatial_model import expand_spatial_scene
        structured = (spec.get('spatial') or {}).get('scenes', {})
        tracks = set()
        for span in spans:
            if span.scene_id not in structured:
                tracks.update(recipe['track'] for recipe in spec['captions'])
            else:
                expanded = expand_spatial_scene(spec, span.scene_id)
                tracks.update((node.get('content') or {}).get('track', 'captions')
                    for node in walk(expanded['children']) if node.get('type') == 'caption'
                    and not (node.get('content') or {}).get('empty'))
        spec = deepcopy(spec)
        # Shared CLI refresh now rejects bad inputs. Adapt its exit to a
        # descriptor error without leaking another envelope into worker stdout.
        from contextlib import redirect_stdout
        from io import StringIO
        diagnostic = StringIO()
        try:
            with redirect_stdout(diagnostic):
                _refresh_caption_tracks(project, spec, tracks=tracks,
                    project_dir=get_project_dir(Path(snapshot['root'])))
        except SystemExit:
            try:
                reason = json.loads(diagnostic.getvalue()).get('error', 'caption refresh failed')
            except (ValueError, AttributeError):
                reason = 'caption refresh failed'
            fail(f'stale_caption_track: {reason}')
        for recipe in spec['captions']:
            if recipe['track'] in tracks and not recipe.get('frozen') and _caption_staleness(project, spec, recipe):
                fail(f"stale_caption_track {recipe['track']}: live cues could not be refreshed")
        snapshot = {**snapshot, 'spec': spec}
    from moviestar.audio_surface import audio_mix_has_layer_edits
    # Cut audio must not depend on a just-started incoming media pipeline.
    # Keep one bounded canonical PCM window audible across all picture spans,
    # including default source-only edits; the existing prepared-audio output
    # clock owns startup and handoff while source pictures remain native.
    paced_spans = [span for span in spans if any(slot.held or abs((slot.speed or 0)-1)>1e-8 for slot in span.slots)]
    if paced_spans:
        if len(spans) != 1:
            fail('speed review currently requires one spatial span without cuts')
        if len(spans[0].slots)!=1:
            fail('speed review currently requires one reference footage slot')
        if any(slot.held or not 1 <= (slot.speed or 0) <= 1.5 for slot in spans[0].slots):
            fail('speed review requires non-held source clocks from 1 to 1.5 times speed (slow motion remains unsupported)')
    prepared_audio = bool(paced_spans) or len(spans) > 1 or audio_mix_has_layer_edits(spec['audio_mix'])
    # A still scene can keep a routed soundtrack without a visible carrier.
    # Prepare the canonical window mix when that source is audible.
    metadata = {source['id']: source for source in project['sources']}
    durations = {key: source['duration']['seconds'] for key, source in metadata.items()}
    has_scene_clock = has_three_pictures = False
    for span in spans:
        if span.scene_id not in (spec.get('spatial') or {}).get('scenes', {}):
            continue
        frame = compile_spatial_frame(spec, timeline, max(start, span.start_s), source_durations=durations)
        picture_count = sum(n.get('type') == 'video' for n in walk(frame.get('children', [])))
        if not picture_count:
            has_scene_clock = True
        if picture_count == 3:
            has_three_pictures = prepared_audio = True
    if has_scene_clock and any(metadata.get(span.audio.source_id, {}).get('audio_codec') for span in spans):
        prepared_audio = True
        routed = {span.audio.source_id for span in spans}
        if any(source.get('operations') for source in spec['sources'] if source['id'] in routed):
            fail('routed source operations are not implemented in native review')
    validate_source_route = (len(spans)>1 or has_three_pictures) and not has_scene_clock and not audio_mix_has_layer_edits(spec['audio_mix'])
    packets, assets = [], {}
    for span in spans:
        left, right = max(start, span.start_s), min(end, span.end_s)
        if any(not is_frame_aligned(value, fps) for value in (left, right)):
            fail('native cuts require frame-aligned scene boundaries')
        child, registered = _compile_span(snapshot, timeline, left, right, span, prepared_audio=prepared_audio, validate_source_route=validate_source_route)
        packets.append({'offset': left-start, 'packet': child})
        assets.update(registered)
    if sum(media['kind'] == 'video' for segment in packets for media in segment['packet']['media']) > PROFILE['max_video_players']:
        fail('native cut review supports at most six video players across scenes')
    if len(packets) == 1:
        packet = packets[0]['packet']
    else:
        packet = {'state_id': snapshot['state_id'], 'canvas': packets[0]['packet']['canvas'],
            'fps': fps, 'range': snapshot['range'], 'segments': packets,
            'media': [media for segment in packets for media in segment['packet']['media']]}
    if prepared_audio:
        from moviestar.native_audio import compile_audio
        plane, (identity, job) = compile_audio(snapshot, timeline, start, end, fail)
        packet['audio_plane'] = plane
        assets[identity] = job
    return packet, assets


def _compile_span(snapshot, timeline, start, end, span, *, prepared_audio=False, validate_source_route=False):
    spec, project, root = snapshot['spec'], snapshot['project'], Path(snapshot['root'])
    fps = timeline.output_fps
    rate = span.slots[0].speed if span.slots else 1
    if rate is not None and abs(rate-1)>1e-8 and fps*rate>60+1e-6:
        fail('speed review requires a source presentation cadence of at most 60 frames per second')
    if rate is None:
        fail('held media requires an ordinary unit-speed source clock')
    if abs(rate-1)>1e-8 and span.scene_id not in (spec.get('spatial') or {}).get('scenes', {}):
        fail('speed review currently requires a spatial scene')
    scene = spec['composition'][span.scene_index]
    # Inside a single span, scene/edge transition windows can intersect the
    # review only at its ends. Check the half-open interval, including the
    # unsampled tail after the last frame; unrelated transitions are harmless.
    if active_transitions(spec, timeline, start) or active_transitions(spec, timeline, nextafter(end, start)):
        fail('the review window must not overlap transitions')
    preset = None
    if span.scene_id not in (spec.get('spatial') or {}).get('scenes', {}):
        if not scene['slots']:
            fail('native preset review requires video slots')
        from moviestar.native_preset import prepare_preset
        preset = prepare_preset(spec, project, timeline, span, start, end, fail)
    metadata = {source['id']: source for source in project['sources']}
    durations = {key: source['duration']['seconds'] for key, source in metadata.items()}
    source_paths = {source['id']: (root / source['path']).resolve() for source in spec['sources']}
    image_paths = {key: (root / value['path']).resolve()
                   for key, value in spec.get('spatial', {}).get('assets', {}).items()}
    assets, media, samples = {}, [], []
    initial = shape = None
    source_start = video_path = None
    clocks = {}
    for index in range(round((end-start)*fps)):
        at = start+index/fps
        frame = preset(at) if preset else compile_spatial_frame(spec, timeline, at, source_durations=durations)
        if frame.get('kind') in {'transition', 'preset'}:
            fail('this native profile requires a spatial scene without transitions')
        prepared = prepare_layout_frame(frame, timeline.canvas, project_root=root)
        bad = next((item for item in prepared['diagnostics'] if item.get('severity') != 'warning'), None)
        if bad:
            fail('the canonical frame has unresolved diagnostics: '+bad.get('code','')+' '+bad.get('message',''))
        expanded = {tuple(node['occurrence_path']): node for node in walk(frame['children'])}
        videos = [node for node in expanded.values() if node.get('type') == 'video']
        if abs(rate-1)>1e-8 and len(videos)!=1:
            fail('speed review currently requires exactly one visible video')
        if len(videos) > PROFILE['max_videos_per_segment']:
            fail('at most three videos may be visible throughout this review window')
        if any(not (v.get('media') or {}).get('visible') for v in videos):
            fail('every video must remain visible with an ordinary unit-speed source clock')
        if index == 0 and not videos:
            source_start = 0
        if index == 0 and videos:
            for video in videos:
                asset = video['media']['asset_id']
                if any(s.get('operations') for s in spec['sources'] if s['id'] == asset):
                    fail('source operations are not implemented in this native profile')
                native_fps = metadata[asset].get('fps')
                if not isinstance(native_fps, (int, float)) or abs(native_fps-fps) > 1e-6:
                    fail('every indexed source rate must match the preview rate')
                if source_paths[asset].suffix.lower() != '.mp4':
                    fail('use native-compatible MP4 sources')
                clock = video['media']['source_time_s']
                if clock < 0 or clock+(end-start)*rate > durations[asset]+1e-6:
                    fail('the review window exceeds a video source duration')
                clocks[tuple(video['occurrence_path'])] = clock
            if not prepared_audio or validate_source_route or abs(rate-1)>1e-8:
                audio = span.audio
                if (len(audio.slices) != 1 or abs(audio.speed-rate) > 1e-8
                        or not metadata.get(audio.source_id, {}).get('audio_codec')):
                    fail('audio must follow one visible video with embedded audio')
                audio_start, audio_end = audio.slices[0]
                selected = [v for v in videos if v['media']['asset_id'] == audio.source_id
                            and abs(v['media']['source_time_s']-(audio_start+(start-span.start_s)*rate)) < 1e-6]
                carriers = [span.slot(s['slot']) for s in scene['slots'] if s['source'] == audio.source_id]
                if (not selected or not any(s is not None and not s.held and abs(s.speed-rate) < 1e-8
                        and abs(s.source_from_s-audio_start) < 1e-6 for s in carriers)
                        or audio_end+1e-6 < audio_start+(end-span.start_s)*rate):
                    fail('audio and video must share an ordinary unit-speed source clock')
                if not prepared_audio:
                    video_path = selected[0]['occurrence_path']
                    source_start = selected[0]['media']['source_time_s']
            if prepared_audio:
                clock_video = videos[0]
                if len(videos) == 3:
                    audible = [v for v in videos if metadata[v['media']['asset_id']].get('audio_codec')]
                    if not audible:
                        fail('three-picture review needs a visible video with embedded audio for the output clock')
                    clock_video = selected[0] if validate_source_route else audible[0]
                video_path = clock_video['occurrence_path']
                source_start = clock_video['media']['source_time_s']
        if ({tuple(v['occurrence_path']) for v in videos} != set(clocks) or any(
                abs(v['media']['source_time_s']-(clocks[tuple(v['occurrence_path'])]+index/fps*rate)) > 1e-5 for v in videos)):
            fail('all videos require stable paths and ordinary unit-speed source clocks')
        current_shape = [(node['path'], node['kind'], node['style']) for node in walk(prepared['nodes'])]
        if shape is not None and current_shape != shape:
            fail('topology/style changes inside a window are not implemented')
        if index == 0:
            shape, initial = current_shape, prepared
            for node in walk(prepared['nodes']):
                kind = node['kind']
                if kind not in {'component', 'shape', 'text', 'caption', 'video', 'image'}:
                    fail(f'unsupported element {kind}')
                if kind in {'video', 'image', 'text', 'caption'} and node['children']:
                    fail('media/text children are not implemented in this native profile')
                if kind not in {'video', 'image'}:
                    continue
                style = node['style']
                if style.get('object-fit', 'fill') not in {'fill', 'contain', 'cover', 'none', 'scale-down'}:
                    fail('use an explicit object-fit value for native media')
                if style.get('position', 'relative') not in {'relative', 'absolute'}:
                    fail('native media requires a relative/absolute containing block')
                original = expanded[tuple(node['path'])]
                asset = original.get('content', {}).get('asset_id')
                path = (source_paths if kind == 'video' else image_paths).get(asset)
                if path is None or not path.is_file():
                    fail('unavailable media asset')
                identity = asset_identity(path)
                key = sha256(json.dumps([str(path), identity]).encode()).hexdigest()[:24]
                assets[key] = {'path': path, 'identity': identity, 'kind': kind}
                media.append({'path': node['path'], 'kind': kind, 'asset': key,
                              'object_fit': 'fill' if 'media_motion' in node else style.get('object-fit', 'fill'),
                              'object_position': '50% 50%' if 'media_motion' in node else original.get('native_object_position', style.get('object-position', '50% 50%')),
                              **({'has_audio': bool(metadata[asset].get('audio_codec')),
                                  'source_start': clocks[tuple(node['path'])],
                                  'source_end': clocks[tuple(node['path'])]+(end-start)*rate,
                                  **({'playback_rate':rate} if abs(rate-1)>1e-8 else {})} if kind == 'video' else {})})
        if len(videos) == 3 or (prepared_audio and len(videos) == 1):
            # Preserve the final canonical sample itself. Extrapolating from
            # its rounded first clock can land just before the final MP4 PTS.
            for item in media:
                if item['kind'] == 'video':
                    item['source_last'] = expanded[tuple(item['path'])]['media']['source_time_s']
        def dynamic(nodes):
            return [{'path': node['path'], 'content': node['content'],
                     'motion': node.get('motion'), 'media_motion': node.get('media_motion'), 'caption': node.get('caption'),
                     'children': dynamic(node['children'])} for node in nodes]
        samples.append({'nodes': dynamic(prepared['nodes'])})
    packet = {'state_id': snapshot['state_id'], 'canvas': initial['canvas'], 'fps': fps,
            'range': {'from': start, 'to': end}, 'source_start': source_start, 'source_end': source_start+(end-start)*rate,
            'video_path': video_path, 'initial': initial, 'media': media, 'samples': samples}
    if abs(rate-1)>1e-8:
        packet['playback_rate'] = rate
    if video_path is None:
        packet['clock'] = 'scene'
    if prepared_audio:
        packet['prepared_audio'] = True
    if preset:
        from moviestar.native_captions import compile_plane
        plane, job = compile_plane(spec, timeline, start, end, fail)
        if plane:
            packet['caption_plane'] = plane
            assets[job[0]] = job[1]
    return packet, assets


def build(request_file, *, startup=None):
    """Worker entry: descriptor and private asset registry stay in its owned folder."""
    from moviestar.preview_timing import PreparationTiming
    read_started = perf_counter()
    request_file = Path(request_file)
    request = json.loads(request_file.read_text())
    timing = PreparationTiming(request['preparation_timing']) if 'preparation_timing' in request else None
    if timing is not None:
        if startup is not None:
            timing.add('worker_startup',timing.document['worker_started_perf'],startup[0])
            timing.add('module_imports',*startup)
        timing.add('request_read',read_started,perf_counter())
    completed=False
    try:
        _build(request_file,request,timing)
        completed=True
    finally:
        if timing is not None:
            timing.document.update(completed=completed,worker_finished_perf=perf_counter())
            try:
                (request_file.parent/'timing.json').write_text(json.dumps(timing.document))
            except OSError:
                pass  # Supervisor reports missing diagnostics without failing playback.


def _build(request_file,request,timing):
    from moviestar.spatial_dependencies import require_spatial_dependencies
    require_spatial_dependencies()
    from moviestar.preview_timing import phase
    with phase(timing,'descriptor_compile'):
        packet, assets = compile_snapshot(request)
    packet.update(request_id=request['request_id'], requested_at=request['requested_at'],
                  input_identity=request['input_identity'])
    folder = request_file.parent
    if packet.get('audio_plane'):
        from moviestar.native_audio import prepare_audio
        plane = packet['audio_plane']; job_id = plane.pop('job')
        with phase(timing,'audio_prepare'):
            path = prepare_audio(assets.pop(job_id), folder/('audio-'+job_id))
        identity = asset_identity(path)
        key = sha256(json.dumps([str(path), identity]).encode()).hexdigest()[:24]
        assets[key] = {'path': path, 'identity': identity, 'kind': 'audio'}
        plane['asset'] = key
    from moviestar.native_caption_reuse import prepare_jobs
    packets = [s['packet'] for s in packet['segments']] if 'segments' in packet else [packet]
    from moviestar.native_packet_reuse import prepare_indexes
    decoded_packets=[child for child in packets if sum(m['kind']=='video' for m in child['media'])==3]
    # A paused HTML video can skip the second frame when first revealed
    # after a title. Use the prepared PCM clock to choose each picture, as
    # for three-picture cuts. Other codecs retain their native player.
    handoffs = []
    if packet.get('audio_plane'):
        handoffs = [child for prior, child in zip(packets, packets[1:])
                    if prior.get('clock') == 'scene'
                    and sum(m['kind'] == 'video' for m in child['media']) == 1]
    reuse = None
    if decoded_packets or handoffs:
        with phase(timing, 'packet_index'):
            reuse = prepare_indexes(decoded_packets, assets, folder,
                                    request.get('packet_candidates', []), optional_singles=handoffs)
    if reuse is not None:
        try:
            (folder/'packet-reuse.json').write_text(json.dumps(reuse))
        except OSError:
            pass
    jobs,contexts={},{}
    for child in packets:
        plane=child.get('caption_plane')
        if plane:
            job_id=plane['job']
            if job_id not in jobs:jobs[job_id]=assets.pop(job_id)
            contexts.setdefault(job_id,[]).append(child)
    paths,records,reuse=prepare_jobs(jobs,contexts,folder,request.get('caption_candidates',{}),timing)
    painted={}
    for job_id,outputs in paths.items():
        painted[job_id]=[]
        for path,rect in outputs:
            identity=asset_identity(path)
            key=sha256(json.dumps([str(path),identity]).encode()).hexdigest()[:24]
            assets[key]={'path':path,'identity':identity,'kind':'image'}
            painted[job_id].append((key,rect))
    for child in packets:
        plane=child.get('caption_plane')
        if plane:
            job_id=plane.pop('job')
            for state,(key,rect) in zip(plane['states'],painted[job_id]):
                state['asset']=key;state['rect']=rect
    try:
        (folder/'caption-reuse.json').write_text(json.dumps({'records':records,'stats':reuse}))
    except OSError:
        pass  # Candidate metadata is disposable; keep the canonical preview.
    with phase(timing,'descriptor_publish'):
        (folder/'assets.json').write_text(json.dumps({key: {**value, 'path': str(value['path'])}
            for key, value in assets.items()}))
        staged = folder/'packet.tmp'
        staged.write_text(json.dumps(packet, separators=(',', ':')))
        staged.replace(folder/'preview.json')


if __name__ == '__main__':
    import sys
    try:
        build(sys.argv[1],startup=(_MODULE_STARTED,_MODULE_IMPORTED))
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
