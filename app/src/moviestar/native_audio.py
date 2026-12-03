"""Bounded canonical audio preparation; pictures remain native source playback."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from moviestar.audio_surface import resolve_audio_mix
from moviestar.ffmpeg import (_audio_from_filter_parts, build_mix_audio_window_command,
    AUDIO_MIX_SAMPLE_RATE, AUDIO_MIX_CHANNEL_LAYOUT, AUDIO_MIX_SAMPLE_FORMAT)


MAX_AUDIBLE_TRACKS = 2


def compile_audio(snapshot, timeline, start, end, fail):
    def probe_audio(path):
        # Source metadata is already resolved. Load command-owned probing only
        # when an independent track actually needs it.
        from moviestar.cli import _audio_probe_file
        return _audio_probe_file(path)
    root=Path(snapshot['root']);spec=snapshot['spec']
    try:
        mix=resolve_audio_mix(spec['audio_mix'],result_duration=timeline.duration_s,
            base_dir=root,probe_audio=probe_audio,timeline=timeline)
    except ValueError as exc:
        fail(str(exc))
    selected=[]
    for track in mix['tracks']:
        left=max(start,track['placed_range']['from']['seconds'])
        right=min(end,track['placed_range']['to']['seconds'])
        if right<=left:continue
        if track['loop']:fail('audio looping is not implemented in native review')
        if track['ducking']:fail('audio ducking is not implemented in native review')
        source=track['source_range']['from']['seconds']+left-track['placed_range']['from']['seconds']
        selected.append({'id':track['id'],'kind':track['kind'],'gain_db':track['gain_db'],'muted':track['muted'],
            'fade_in':track['fade_in'],'fade_out':track['fade_out'],
            'placed_range':{'from':track['placed_range']['from']['seconds'],'to':track['placed_range']['to']['seconds']},
            'result_range':{'from':left,'to':right},'source_range':{'from':source,'to':source+right-left}})
    if sum(not t['muted'] for t in selected)>MAX_AUDIBLE_TRACKS:
        fail('native review supports at most two independent audible tracks in the selected window')
    metadata={s['id']:s for s in snapshot['project']['sources']}
    paths={s['id']:(root/s['path']).resolve() for s in spec['sources']}
    operated={source['id']for source in spec['sources']if source.get('operations')}
    pieces=[]
    for span in timeline.spans_overlapping(start,end):
        left,right=max(start,span.start_s),min(end,span.end_s)
        route=span.audio
        audible=not mix['source_audio']['muted'] and bool(metadata.get(route.source_id,{}).get('audio_codec'))
        if audible and route.source_id in operated:
            fail('routed source operations are not implemented in native review')
        if audible and (len(route.slices)!=1 or not 1<=route.speed<=1.5):
            fail('routed source audio requires one non-held clock from 1 to 1.5 times speed')
        at=route.slices[0][0]+(left-span.start_s)*route.speed if len(route.slices)==1 and 1<=route.speed<=1.5 else 0
        if audible and route.slices[0][1]+1e-6<at+(right-left)*route.speed:
            fail('routed source audio does not cover the review window')
        path=paths.get(route.source_id) if audible else None
        if audible and (path is None or not path.is_file()):fail('unavailable routed audio source')
        pacing={}
        if audible and abs(route.speed-1)>1e-8:
            if span.end_s-span.start_s>10:
                fail('retimed source audio requires a resolved span of at most ten seconds')
            # Export retimes the resolved span before selecting a result window.
            # Start at the same origin to preserve atempo phase and tail samples.
            pacing={'decode_start':route.slices[0][0], 'decode_duration':route.slices[0][1]-route.slices[0][0],
                'span_duration':span.end_s-span.start_s,'trim_start':left-span.start_s}
        pieces.append({**pacing,'source_id':route.source_id,'path':str(path) if path else None,
            'source_start':at,**({'speed':route.speed} if audible and abs(route.speed-1)>1e-8 else {}),
            'duration':right-left,'result_from':left})
    job={'kind':'audio_job','mix':mix,'source_pieces':pieces,'duration':end-start,
        'result_duration':timeline.duration_s,'window_start':start}
    identity=sha256(json.dumps(job,sort_keys=True).encode()).hexdigest()[:24]
    plane={'job':identity,'duration':end-start,'sample_rate':AUDIO_MIX_SAMPLE_RATE,'channels':2,
        'result_duration':timeline.duration_s,'source_audio':mix['source_audio'],'tracks':selected,
        'source_ranges':[{k:v for k,v in p.items() if k!='path'} for p in pieces]}
    return plane,(identity,job)


def prepare_audio(job,directory):
    """Prepare a <=10s result window (<=15s source for 1.5x), using export audio."""
    directory=Path(directory);directory.mkdir()
    base=directory/'routed.wav';output=directory/'mix.wav'
    args=['ffmpeg','-v','error','-y','-nostdin','-filter_complex_threads','1']
    slices=[]
    retimed=any(abs(p.get('speed',1)-1)>1e-8 for p in job['source_pieces'])
    if retimed and len(job['source_pieces'])!=1:
        raise ValueError('Retimed native audio requires one resolved span')
    for piece in job['source_pieces']:
        at=piece.get('decode_start',piece['source_start'])
        duration=piece.get('decode_duration',piece['duration'])
        if piece['path']:
            args+=['-ss',str(at),'-t',str(duration),'-i',piece['path']]
        else:
            args+=['-f','lavfi','-t',str(duration),'-i','anullsrc=r=48000:cl=stereo']
        slices.append((at,at+duration))
    normalize=f'aresample={AUDIO_MIX_SAMPLE_RATE},aformat=sample_fmts={AUDIO_MIX_SAMPLE_FORMAT}:channel_layouts={AUDIO_MIX_CHANNEL_LAYOUT}'
    piece=job['source_pieces'][0]
    parts,label=_audio_from_filter_parts(start_index=0,audio_from_input=('',slices),
        audio_speed=piece.get('speed',1) if retimed else 1,audio_format=normalize)
    if retimed:
        # Export retimes the entire bounded span before window selection. Using
        # its filter graph and origin preserves atempo phase and finite tails.
        parts.append(f"{label}apad,atrim=duration={piece['span_duration']},"
            f"atrim=start={piece['trim_start']}:duration={piece['duration']},asetpts=PTS-STARTPTS[window]")
        label='[window]'
    args+=['-filter_complex',';'.join(parts),'-map',label,'-vn','-c:a','pcm_f32le',
        '-ar','48000','-ac','2','-t',str(job['duration']),'-map_metadata','-1',str(base)]
    try:
        subprocess.run(args,check=True,capture_output=True,timeout=20)
        # Default export audio is passthrough-equivalent, without the edited
        # mix limiter. Keep its samples/peaks and avoid a second FFmpeg process.
        from moviestar.audio_surface import default_audio_mix
        if not job['mix']['tracks'] and job['mix']['source_audio']==default_audio_mix()['source_audio']:
            base.replace(output)
            return output
        command=build_mix_audio_window_command(str(base),str(output),job['mix'],job['result_duration'],
            source_audio_available=any(p['path'] for p in job['source_pieces']),
            window_start=job['window_start'],window_duration=job['duration'])
        subprocess.run(command,check=True,capture_output=True,timeout=20)
    except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as exc:
        raise ValueError('Native audio preparation failed; use --mode rendered.') from exc
    finally:
        base.unlink(missing_ok=True)
    return output
