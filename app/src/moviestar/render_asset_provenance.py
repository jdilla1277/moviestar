"""Allowlisted provenance of an independently retained, flattened Cloud output."""
import re

_UUID=re.compile(r'^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$')
_SHA=re.compile(r'^[a-f0-9]{64}$')


def render_provenance(raw,asset):
    if not isinstance(raw,dict):
        return None
    ids=('project_id','revision_id','job_id','artifact_id','attempt_id')
    if (raw.get('type')!='render' or raw.get('kind') not in ('preview','final')
            or raw.get('flattened') is not True or raw.get('storage')!='independent_copy'
            or any(not isinstance(raw.get(k),str) or not _UUID.fullmatch(raw[k]) for k in ids)
            or not isinstance(raw.get('profile'),str) or not 1<=len(raw['profile'])<=128
            or not isinstance(raw.get('sha256'),str) or not _SHA.fullmatch(raw['sha256'])
            or type(raw.get('size_bytes')) is not int or not 1<=raw['size_bytes']<=1_000_000_000
            or raw['size_bytes']!=asset.get('size_bytes') or asset.get('metadata',{}).get('sha256')!=raw['sha256']
            or asset.get('kind')!='video' or asset.get('format')!='mp4' or asset.get('content_type')!='video/mp4'):
        return None
    media=raw.get('media')
    if (not isinstance(media,dict) or media.get('container')!='mp4' or media.get('video_codec')!='h264'
            or type(media.get('has_audio')) is not bool
            or any(type(media.get(k)) is not int or media[k]<=0 for k in ('width','height','duration_ms'))):
        return None
    return {**{k:raw[k] for k in ('type',*ids,'kind','profile','sha256','size_bytes','flattened','storage')},
            'media':{k:media[k] for k in ('container','video_codec','width','height','duration_ms','has_audio')}}
