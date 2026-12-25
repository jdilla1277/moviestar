"""Logical appearances over existing concat spans; no second timeline resolver."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from uuid import uuid4

from moviestar.spec import (SpecValidationError, set_composition, normalize_composition_storage,
                            parse_timecode_string)


def digest(value):
    return 'sha256:'+hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def _id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,127}',value):
        raise SpecValidationError('clip_id: use 1–128 ASCII letters, digits, underscore or hyphen, starting with a letter')
    return value


def supports_clip_projection(spec):
    """Only unpaced, single-picture concats have simple clip result ranges."""
    if (spec.get('spatial') or {}).get('scenes') or (spec.get('motion') or {}).get('scenes'):
        return False
    return all(
        'slots' not in scene or (
            spec.get('composition_authored_as') == 'concat'
            and scene.get('layout', {}).get('preset') == 'single'
            and len(scene['slots']) == 1
        )
        for scene in spec.get('composition') or []
    )


def _flat(record):
    if 'slots' not in record:return record
    if not record['slots']:
        raise SpecValidationError('Clip metadata requires a picture slot')
    slot=record['slots'][0]
    return dict(source=slot['source'],source_from=slot['source_from'],source_to=slot['source_to'],
                **({'framing':slot['framing']} if 'framing' in slot else {}))


def validate_clip_groups(records):
    """Optional metadata is backward compatible; reads never assign clip IDs."""
    seen=set();previous=None;signature=None
    for record in records:
        cid=record.get('clip_id');pin=record.get('source_edit_state_id')
        if 'clip_id' not in record and 'source_edit_state_id' not in record:
            previous=None
            continue
        _id(cid)
        if not isinstance(pin,str) or not re.fullmatch(r'sha256:[0-9a-f]{64}',pin):
            raise SpecValidationError('clip source snapshot: expected source_edit_state_id sha256 pin')
        flat=_flat(record)
        current=(flat['source'],pin)
        if cid!=previous:
            if cid in seen:raise SpecValidationError('clip spans must be contiguous; duplicate appearances need a new clip_id')
            seen.add(cid);signature=current
        elif current!=signature:
            raise SpecValidationError('clip spans must share one source snapshot')
        previous=cid


def _groups(spec):
    records=spec.get('composition') or []
    validate_clip_groups(records)
    groups=[]
    for record in records:
        cid=record.get('clip_id')
        if cid is not None and groups and groups[-1][0].get('clip_id')==cid:
            groups[-1].append(record)
        else:groups.append([record])
    return groups


def clip_summary(spec):
    """Read-only projection; null legacy IDs never collapse into a dictionary."""
    out=[];cursor=0
    for index,group in enumerate(_groups(spec)):
        spans=[]
        for record in group:
            flat=_flat(record)
            spans.append([round(parse_timecode_string(flat['source_from'],'source_from')*1000),
                          round(parse_timecode_string(flat['source_to'],'source_to')*1000)])
        duration=sum(b-a for a,b in spans)
        out.append(dict(clip_id=group[0].get('clip_id'),source_id=_flat(group[0])['source'],
                        source_edit_state_id=group[0].get('source_edit_state_id'),
                        source_spans_ms=spans,result_range_ms=[cursor,cursor+duration],duration_ms=duration,
                        **({'legacy_segment_index':index} if group[0].get('clip_id') is None else {})))
        cursor+=duration
    return out


def _new_id():return 'clip_'+uuid4().hex


def _reserved_identities(document):
    """Keep removed, undo-restorable and still-referenced owners unavailable."""
    reserved=set()
    def visit(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key in {'id','scene','scene_id','slot','slot_id'} and isinstance(item,str):
                    reserved.add(item)
                visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(document)
    return reserved


def _carry_reselection_owners(previous, selected):
    """Reuse owners within this appearance, never from another/removed clip.

    Keep unambiguous overlapping source spans. A one-to-one replacement retains
    its appearance owner; ambiguous multi-span changes get fresh identities.
    """
    available=list(previous)
    for record in selected:
        span=_flat(record)
        if len(previous)==len(selected)==1:
            matches=available
        else:
            start=parse_timecode_string(span['source_from'],'source_from')
            end=parse_timecode_string(span['source_to'],'source_to')
            matches=[old for old in available if _flat(old)['source']==span['source']
                     and parse_timecode_string(_flat(old)['source_from'],'source_from')<end
                     and parse_timecode_string(_flat(old)['source_to'],'source_to')>start]
        if len(matches)!=1:continue
        owner=matches[0];available.remove(owner)
        if owner.get('id'):record['id']=owner['id']
        old_slots={slot['slot']:slot for slot in owner.get('slots',[])}
        for slot in record.get('slots',[]):
            identity=old_slots.get(slot['slot'],{}).get('id')
            if identity:slot['id']=identity


def _assign_new_owners(candidate, previous):
    used=_reserved_identities(previous)|_reserved_identities(candidate)
    def fresh(kind):
        while True:
            value=kind+'_'+uuid4().hex
            if value not in used:
                used.add(value)
                return value
    for scene in candidate['composition']:
        if not scene.get('id'):scene['id']=fresh('scene')
        for slot in scene.get('slots',[]):
            if not slot.get('id'):slot['id']=fresh('slot')


def prepare_clips(spec,project,operation):
    """Prepare one concat/adoption draft using the existing source-time engine.

    Joins accept explicit dialogue decisions. Layouts and authored motion
    remain under scene editing so clip changes cannot discard them.
    """
    if not isinstance(operation,dict) or not isinstance(operation.get('type'),str) or operation['type'] not in {'join','adopt_clip_ids'}:
        raise SpecValidationError('Use a join operation or adopt_clip_ids; no Cloud request wrapper in the local file')
    if (spec.get('spatial') or {}).get('scenes'):
        raise SpecValidationError('This concat file cannot author spatial visuals; use composition model commands and keep the existing layout intact')
    if (spec.get('motion') or {}).get('scenes'):
        raise SpecValidationError('This clip operation cannot revise authored motion yet; keep the current edit or use scenes commands')
    if not supports_clip_projection(spec):
        raise SpecValidationError('This clip operation supports concat projects; use scenes commands for authored layouts')
    if 'dialogue' in operation and operation['dialogue'] is None:raise SpecValidationError('dialogue must be an explicit decision object, not null')
    dimensions={s['id']:(s['width'],s['height']) for s in project['sources'] if s.get('width') and s.get('height')}
    groups=_groups(spec);candidate=copy.deepcopy(spec)
    if operation['type']=='adopt_clip_ids':
        if set(operation)!={'type'}:raise SpecValidationError('adopt_clip_ids accepts only type')
        if not groups:
            raise SpecValidationError('There are no composition segments to adopt. Create a composition first.')
        candidate = normalize_composition_storage(candidate, dimensions)
        for group in _groups(candidate):
            if group[0].get('clip_id') is not None:continue
            cid=_new_id();pin=digest(dict(legacy_source_snapshot=[_flat(r) for r in group]))
            for r in group:r.update(clip_id=cid,source_edit_state_id=pin)
        # _groups contains references into candidate, not copies.
        return candidate
    if not {'type','clips'}<=set(operation)<= {'type','clips','dialogue'} or not isinstance(operation['clips'],list) or not operation['clips']:
        raise SpecValidationError('join requires a nonempty clips array and optional explicit dialogue decision')
    if any(g[0].get('clip_id') is None for g in groups):
        raise SpecValidationError('Adopt legacy clip IDs first: moviestar concat --adopt-clip-ids (undoable)')
    by_id={g[0]['clip_id']:g for g in groups}
    reserved=set(by_id)
    for revision in spec.get('revisions',[]):
        reserved.update(r['clip_id'] for r in (revision['changed'].get('composition') or []) if r.get('clip_id'))
    durations={s['id']:float(s['duration']['seconds']) for s in project['sources']}
    records=[];used=set();reselected={}
    for entry in operation['clips']:
        if not isinstance(entry,dict) or not entry or set(entry)-{'clip_id','selection','duplicate_of'}:
            raise SpecValidationError('Each clip accepts clip_id, selection or duplicate_of only')
        cid=_id(entry['clip_id']) if 'clip_id' in entry else _new_id()
        if cid in used:raise SpecValidationError('Repeated clip_id: use duplicate_of to make another appearance')
        used.add(cid)
        selection=entry.get('selection');duplicate=entry.get('duplicate_of')
        if 'selection' in entry and 'duplicate_of' in entry:raise SpecValidationError('Choose selection or duplicate_of, not both')
        if selection is None and duplicate is None:
            if set(entry)!={'clip_id'} or cid not in by_id:raise SpecValidationError('Unknown clip_id: read status for available appearances')
            members=copy.deepcopy(by_id[cid])
        elif duplicate is not None:
            if not isinstance(duplicate,str) or duplicate not in by_id or cid in reserved:raise SpecValidationError('duplicate_of needs an existing clip and a fresh clip_id')
            members=copy.deepcopy(by_id[duplicate])
            for r in members:
                r['clip_id']=cid;r.pop('id',None)
                for slot in r.get('slots',[]):slot.pop('id',None)
        else:
            if cid in reserved and cid not in by_id:raise SpecValidationError('Do not reuse an earlier clip_id for new footage')
            keys={'source_id','time_space','from_ms','to_ms'}
            if not isinstance(selection,dict) or not keys<=set(selection)<=keys|{'source_edit_state_id'} or selection['time_space']!='source_result':
                raise SpecValidationError('selection requires source_id, time_space:source_result, from_ms and to_ms')
            start,end=selection['from_ms'],selection['to_ms'];sid=selection['source_id']
            if type(start) is not int or type(end) is not int or not 0<=start<end:
                raise SpecValidationError('Selection bounds must be increasing nonnegative integer milliseconds')
            if not isinstance(sid,str) or sid not in durations:raise SpecValidationError('Unknown selection source_id')
            from moviestar.spec import resolve_source
            from moviestar.continuous_dialogue import source_edit_catalog
            source=next(s for s in spec['sources'] if s['id']==sid)
            if 'source_edit_state_id' in selection:
                pin=selection['source_edit_state_id']
                source=source_edit_catalog(spec).get(pin) if isinstance(pin,str) else None
                if source is None or source['id']!=sid:raise SpecValidationError('selection.source_edit_state_id: exact source edit snapshot unavailable')
            selection_spec=copy.deepcopy(spec)
            selection_spec['sources']=[copy.deepcopy(source) if s['id']==sid else s for s in selection_spec['sources']]
            if end>round(resolve_source(selection_spec,sid,durations[sid]).effective_duration*1000):
                raise SpecValidationError('Selection exceeds the source edited-result duration')
            if cid in by_id and any(_flat(r).get('framing')!=_flat(by_id[cid][0]).get('framing') for r in by_id[cid]):
                raise SpecValidationError('Reselecting a clip with different per-span framing is not supported; keep its snapshot or use scene authoring')
            framing=_flat(by_id[cid][0]).get('framing') if cid in by_id else None
            visual=copy.deepcopy(selection_spec);visual['composition_dialogue']=None;visual['composition_audio_from']=None
            built=set_composition(visual,[(sid,start/1000,end/1000)],durations,canvas=spec.get('composition_canvas'),framings=[framing] if framing else None)
            members=built['composition']
            pin=digest(source)
            for r in members:r.update(clip_id=cid,source_edit_state_id=pin)
            if cid in by_id and [dict(_flat(r),source_edit_state_id=r.get('source_edit_state_id')) for r in members]==[dict(_flat(r),source_edit_state_id=r.get('source_edit_state_id')) for r in by_id[cid]]:
                members=copy.deepcopy(by_id[cid])
            elif cid in by_id:
                reselected[cid]=by_id[cid]
        records.extend(members)
    # Convert only new flat spans, preserving existing scene/slot identities.
    canonical=[]
    for record in records:
        if 'slots' in record:canonical.append(record)
        else:
            part=copy.deepcopy(candidate);part['composition']=[record]
            canonical.extend(normalize_composition_storage(part,dimensions)['composition'])
    for i,r in enumerate(canonical):r['name']=f'segment_{i+1}'
    candidate['composition']=canonical;candidate['composition_authored_as']='concat'
    if candidate.get('composition_canvas') is None and canonical:
        sample=copy.deepcopy(spec);sample['composition']=[_flat(canonical[0])]
        candidate['composition_canvas']=normalize_composition_storage(sample,dimensions)['composition_canvas']
    by_clip={}
    for record in canonical:by_clip.setdefault(record['clip_id'],[]).append(record)
    for cid,previous in reselected.items():_carry_reselection_owners(previous,by_clip[cid])
    _assign_new_owners(candidate,spec)
    from moviestar.continuous_dialogue import apply_dialogue
    candidate=apply_dialogue(spec,candidate,project,operation.get('dialogue'))
    if spec.get('composition_audio_from') and not spec.get('composition_dialogue') and operation.get('dialogue') is None:
        from moviestar.resolved import resolve_project, ResolvedProjectError
        if spec['composition_audio_from'] not in {_flat(r)['source'] for r in canonical}:
            raise SpecValidationError('Removing this picture source changes legacy continuous dialogue. Use reanchor with an exact retained source edit and candidate anchor, or per_clip; keep the current route/order to preserve legacy routing.')
        def audio(state):
            result=[]
            try:
                spans=resolve_project(project,state).spans
            except ResolvedProjectError as error:
                raise SpecValidationError('Cannot preserve continuous dialogue: '+str(error)) from error
            for span in spans:
                for a,b in span.audio.slices:
                    if result and result[-1][0]==span.audio.source_id and result[-1][2]==a:
                        result[-1]=(span.audio.source_id,result[-1][1],b)
                    else:result.append((span.audio.source_id,a,b))
            return result
        if audio(spec)!=audio(candidate):
            raise SpecValidationError('This edit would change legacy continuous dialogue timing/coverage. Use reanchor with an exact retained source edit and candidate anchor, or per_clip; keep the current route/order to preserve legacy routing.')
    # Journal replay validation happens after central append_revision/save_spec.
    from moviestar.spec import _validate_spec_state
    _validate_spec_state(candidate)
    return candidate


def clip_change_plan(spec,candidate):
    """Small shared local/Cloud inspection plan; creates no media or commands."""
    from moviestar.spec import REVISION_FIELDS
    from moviestar.continuous_dialogue import dialogue_summary
    before=clip_summary(spec);after=clip_summary(candidate)
    previous={c['clip_id']:c for c in before}
    points=set();total=after[-1]['result_range_ms'][1] if after else 0
    for clip in after:
        if previous.get(clip['clip_id'])==clip:continue
        cursor=clip['result_range_ms'][0];points.add(cursor)
        for a,b in clip['source_spans_ms']:
            cursor+=b-a;points.add(cursor)
    old_dialogue=dialogue_summary(spec);new_dialogue=dialogue_summary(candidate)
    dialogue_changed=old_dialogue!=new_dialogue
    route=candidate.get('composition_dialogue')
    if route and dialogue_changed:
        from moviestar.spec import slice_audio_from_anchor
        slices=slice_audio_from_anchor([(a/1000,b/1000) for a,b in route['retained_source_spans_ms']],route['anchor_ms']/1000,total/1000)
        cursor=0
        for a,b in slices:cursor+=round((b-a)*1000);points.add(cursor)
    warnings=[]
    if candidate.get('composition_audio_from') and spec.get('composition')!=candidate.get('composition'):warnings.append('Continuous dialogue starts at result zero; review picture/dialogue alignment in the exact output.')
    if route and route.get('anchor_binding')=='source_snapshot' and dialogue_changed:warnings.append('Dialogue is detached from its picture anchor; its source remains an active media dependency.')
    if dialogue_changed:warnings.append('Dialogue routing changed. Read back the exact route and listen to the exact output before claiming verification.')
    return dict(before=before,after=after,warnings=warnings,review_at_ms=sorted(at for at in points if 0<at<total),dialogue_changed=dialogue_changed,
                clock='composition_result',
                preserved_fields=[key for key in REVISION_FIELDS if spec.get(key)==candidate.get(key)],
                audio_routing=dict(mode='continuous' if candidate.get('composition_audio_from') else 'per_clip',
                                   source_id=candidate.get('composition_audio_from'),mix_controls_changed=spec.get('audio_mix')!=candidate.get('audio_mix')),
                dialogue=dict(before=old_dialogue,after=new_dialogue),
                media='not_checked',generated_identities='provisional_until_saved')
