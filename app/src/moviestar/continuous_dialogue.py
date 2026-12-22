"""Explicit composition-wide dialogue using the existing source-cut resolver.

A pin stores source edit intent, not a replacement timeline or extra audio layer.
The public engine still resolves every surviving interval and command journal.
"""
from __future__ import annotations
import copy
import re
from moviestar.spec import SpecValidationError,empty_spec,validate_spec,resolve_source,slice_audio_from_anchor


def source_edit_catalog(spec):
    from moviestar.logical_clips import digest
    out={}
    def add(source):
        if isinstance(source,dict) and {'id','path','operations'}<=set(source):out[digest(source)]=copy.deepcopy(source)
    def state(s):
        for source in s.get('sources') or []:add(source)
        route=s.get('composition_dialogue')
        if isinstance(route,dict):add(route.get('source_snapshot'))
    state(spec)
    for revision in spec.get('revisions',[]):state(revision.get('changed',{}))
    return out


def available_source_edit_states(spec):
    """Mark current source edits independently of any retained dialogue pin."""
    from moviestar.logical_clips import digest
    current = {digest(source) for source in spec['sources']}
    return [
        dict(source_id=source['id'], source_edit_state_id=pin, is_current=pin in current)
        for pin, source in source_edit_catalog(spec).items()
    ]


def validate_dialogue(spec):
    route=spec.get('composition_dialogue')
    if route is None:return
    from moviestar.logical_clips import digest
    keys={'version','source_id','source_edit_state_id','source_snapshot','anchor_ms','retained_source_spans_ms','anchor_binding','anchor_clip_id','anchor_origin_clip_id'}
    if not isinstance(route,dict) or set(route)!=keys or type(route['version'])is not int or route['version']!=1:
        raise SpecValidationError('composition_dialogue: use the version 1 pinned dialogue record')
    if spec.get('composition_authored_as')!='concat' or not spec.get('composition') or any(len(s.get('slots',[]))!=1 or s.get('layout',{}).get('preset')!='single' for s in spec['composition']) or (spec.get('spatial') or {}).get('scenes') or (spec.get('motion') or {}).get('scenes'):
        raise SpecValidationError('composition_dialogue: this version supports single-picture clip compositions; clear the pin before authoring layouts/motion')
    sid=route['source_id'];source=next((s for s in spec['sources'] if s['id']==sid),None)
    snap=route['source_snapshot']
    if (source is None or spec.get('composition_audio_from')!=sid or not isinstance(snap,dict)
            or snap.get('id')!=sid or digest(snap)!=route['source_edit_state_id']):
        raise SpecValidationError('composition_dialogue: source snapshot pin or source binding does not match')
    # Cloud validates exact asset bindings before staging. Its frozen snapshot
    # stays portable while trusted execution maps the current source to a file.
    if snap.get('path')!=source['path'] and not (str(snap.get('path','')).startswith('asset:') and not source['path'].startswith('asset:')):
        raise SpecValidationError('composition_dialogue: source snapshot asset/path binding changed')
    check=empty_spec([{'id':sid,'path':snap.get('path')}]);check['sources']=[copy.deepcopy(snap)];validate_spec(check)
    if type(route['anchor_ms'])is not int or route['anchor_ms']<0:
        raise SpecValidationError('composition_dialogue: anchor_ms must be a nonnegative source-time integer')
    spans=route['retained_source_spans_ms']
    if not isinstance(spans,list) or not spans:raise SpecValidationError('composition_dialogue: source snapshot needs retained spans')
    end=-1
    for span in spans:
        if not isinstance(span,list) or len(span)!=2 or any(type(v)is not int for v in span) or not 0<=span[0]<span[1] or span[0]<end:
            raise SpecValidationError('composition_dialogue: invalid retained source snapshot spans')
        end=span[1]
    if not any(a<=route['anchor_ms']<b for a,b in spans):raise SpecValidationError('composition_dialogue: anchor is absent from the source snapshot; no snapping')
    from moviestar.logical_clips import clip_summary
    duration=sum(c['duration_ms'] for c in clip_summary(spec))
    covered=sum(b-a for a,b in slice_audio_from_anchor([(a/1000,b/1000) for a,b in spans],route['anchor_ms']/1000,duration/1000))
    if abs(covered*1000-duration)>.001:raise SpecValidationError('composition_dialogue: insufficient pinned coverage for this composition; no looping or padding')
    if not isinstance(route['anchor_origin_clip_id'],str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,127}',route['anchor_origin_clip_id']):
        raise SpecValidationError('composition_dialogue: invalid anchor origin clip')
    if route['anchor_binding']=='source_snapshot':
        if route['anchor_clip_id'] is not None:raise SpecValidationError('composition_dialogue: preserved dialogue has no live picture anchor')
    elif route['anchor_binding']=='clip':
        if not any(s.get('clip_id')==route['anchor_clip_id'] for s in spec.get('composition') or []):
            raise SpecValidationError('composition_dialogue: missing anchor clip; explicitly preserve, reanchor or use per_clip')
    else:raise SpecValidationError('composition_dialogue: unsupported anchor binding')


def pinned_audio(project,spec):
    """Return source ID, actual source path, pinned anchor and surviving spans."""
    route=spec.get('composition_dialogue')
    if route is None:return None
    validate_dialogue(spec)
    source=next((s for s in project['sources'] if s['id']==route['source_id']),None)
    if source is None:raise SpecValidationError('composition_dialogue: pinned source metadata unavailable')
    temp=empty_spec([route['source_snapshot']]);temp['sources']=[copy.deepcopy(route['source_snapshot'])]
    timeline=resolve_source(temp,route['source_id'],float(source['duration']['seconds']))
    segments=timeline.source_segments
    if [[round(a*1000),round(b*1000)] for a,b in segments]!=route['retained_source_spans_ms']:
        raise SpecValidationError('composition_dialogue: measured source and pinned snapshot spans disagree')
    return route['source_id'],source['path'],route['anchor_ms']/1000,segments


def apply_dialogue(before,candidate,project,choice):
    from moviestar.logical_clips import clip_summary,digest
    route=copy.deepcopy(before.get('composition_dialogue'))
    after={c['clip_id']:c for c in clip_summary(candidate)}
    prior={c['clip_id']:c for c in clip_summary(before)}
    if choice is not None:
        if not isinstance(choice,dict) or choice.get('decision') not in {'keep','preserve','reanchor','per_clip'}:
            raise SpecValidationError('dialogue.decision: use keep, preserve, reanchor or per_clip')
        expected={'decision','anchor_clip_id','source_edit_state_id'} if choice['decision']=='reanchor' else {'decision'}
        if set(choice)!=expected:raise SpecValidationError('dialogue: reanchor needs anchor_clip_id and exact source_edit_state_id; other decisions accept decision only')
        decision=choice['decision']
        if decision=='per_clip':
            candidate['composition_audio_from']=None
            if 'composition_dialogue' in before:candidate['composition_dialogue']=None
            else:candidate.pop('composition_dialogue',None)
            return candidate
        if decision=='reanchor':
            cid=choice['anchor_clip_id'];clip=after.get(cid) if isinstance(cid,str) else None
            if clip is None:raise SpecValidationError('dialogue.anchor_clip_id: select an existing candidate clip')
            pin=choice['source_edit_state_id'];snapshot=source_edit_catalog(before).get(pin) if isinstance(pin,str) else None
            if snapshot is None or snapshot['id']!=clip['source_id']:
                raise SpecValidationError('dialogue.source_edit_state_id: exact authorized source edit snapshot unavailable; inspect available source edit states')
            source=next(s for s in project['sources'] if s['id']==clip['source_id'])
            if not source.get('audio_codec'):raise SpecValidationError('dialogue: choose a source with a reported audio stream; unreported metadata is not inferred')
            temp=empty_spec([snapshot]);temp['sources']=[snapshot]
            spans=resolve_source(temp,source['id'],float(source['duration']['seconds'])).source_segments
            route=dict(version=1,source_id=source['id'],source_edit_state_id=digest(snapshot),source_snapshot=copy.deepcopy(snapshot),
                       anchor_ms=clip['source_spans_ms'][0][0],retained_source_spans_ms=[[round(a*1000),round(b*1000)] for a,b in spans],
                       anchor_binding='clip',anchor_clip_id=cid,anchor_origin_clip_id=cid)
        elif route is None:
            raise SpecValidationError('dialogue: no explicit saved pin exists; reanchor with an exact source edit snapshot first')
        elif decision=='preserve':route.update(anchor_binding='source_snapshot',anchor_clip_id=None)
        elif route['anchor_binding']=='clip' and route['anchor_clip_id'] not in after:
            raise SpecValidationError('dialogue: removing the anchor requires preserve, reanchor or per_clip, not keep')
    elif route is not None and route['anchor_binding']=='clip':
        cid=route['anchor_clip_id']
        if cid not in after:raise SpecValidationError('dialogue: removing the picture anchor requires preserve, reanchor or per_clip')
        old=prior[cid];new=after[cid]
        if (old['source_id'],old['source_spans_ms'][0][0],old['source_edit_state_id'])!=(new['source_id'],new['source_spans_ms'][0][0],new['source_edit_state_id']):
            raise SpecValidationError('dialogue: changed anchor selection requires keep, reanchor or per_clip')
    if route is None:return candidate  # Legacy implicit routes keep legacy behavior.
    candidate['composition_dialogue']=route;candidate['composition_audio_from']=route['source_id']
    _sid,_path,anchor,segments=pinned_audio(project,candidate)
    duration=sum(c['duration_ms'] for c in after.values())/1000
    covered=sum(b-a for a,b in slice_audio_from_anchor(segments,anchor,duration))
    if abs(covered-duration)>1e-6:raise SpecValidationError('dialogue: pinned audio has insufficient coverage; shorten the composition or explicitly reanchor. No looping or padding.')
    return candidate


def dialogue_summary(spec):
    route=spec.get('composition_dialogue')
    if route is None:return dict(mode='legacy_continuous' if spec.get('composition_audio_from') else 'per_clip',source_id=spec.get('composition_audio_from'))
    return {k:copy.deepcopy(v) for k,v in route.items() if k!='source_snapshot'}|{'mode':'continuous'}
