"""Local concat transport and independent saved-document confirmation."""
import json

from moviestar.logical_clips import prepare_clips, clip_summary, digest
from moviestar.spec import (REVISION_FIELDS, append_revision, validate_spec, save_spec,
                            load_spec, SpecValidationError)


def verify_saved(expected):
    try:
        observed=load_spec()
    except (OSError,ValueError) as error:
        return dict(saved_instructions='pending',rendered_media='not_checked',
                    reason='Read-back unavailable: '+str(error))
    issues=[] if digest(expected)==digest(observed) else [key for key in sorted((expected or {}).keys()|(observed or {}).keys()) if key not in (expected or {}) or key not in (observed or {}) or digest(expected[key])!=digest(observed[key])]
    if digest(expected)!=digest(observed) and not issues:issues=['spec.json']
    return dict(saved_instructions='failed' if issues else 'passed',rendered_media='not_checked',
                expected_document_sha256=digest(expected),observed_document_sha256=digest(observed),
                mismatched_fields=issues)


def run(project,spec,operation,dry_run):
    candidate=prepare_clips(spec,project,operation)
    # Same complete audio/timeline guard as legacy concat, before any success
    # envelope or write. Serialized read-back cannot validate edit intent.
    from moviestar.cli import _validate_audio_timeline_mutation, _attach_overlay_timeline_mutation
    _validate_audio_timeline_mutation('concat',project,spec,candidate)
    changed=[key for key in REVISION_FIELDS if spec.get(key)!=candidate.get(key)]
    projected=append_revision(spec,candidate,'concat')
    validate_spec(projected)
    current=clip_summary(spec);after=clip_summary(candidate)
    review_points=set()
    if operation['type']=='join':
        previous={c['clip_id']:c for c in current}
        total=after[-1]['result_range_ms'][1] if after else 0
        for clip in after:
            if previous.get(clip['clip_id'])==clip:continue
            cursor=clip['result_range_ms'][0]
            review_points.add(cursor)
            for start,end in clip['source_spans_ms']:
                cursor+=end-start
                review_points.add(cursor)
        review_points={at for at in review_points if 0<at<total}
    result=dict(command='concat',status='validated' if dry_run else 'unchanged',changes=bool(changed),
                dry_run=dry_run,writes_spec=False,changed_fields=changed,
                current_undo_remaining=len(spec.get('revisions',[])),
                undo_remaining_if_committed=len(projected.get('revisions',[])),
                clips=after,plan=dict(before=current,after=after),
                preserved_fields=[key for key in REVISION_FIELDS if key not in changed],
                audio_routing=dict(mode='continuous' if spec.get('composition_audio_from') else 'per_clip',
                                   source_id=spec.get('composition_audio_from'),mix_controls_changed=False),
                warnings=['Clip order can change picture/dialogue alignment. Inspect joins in the exact exported output.'] if spec.get('composition_audio_from') else [])
    _attach_overlay_timeline_mutation(result,project=project,old_spec=spec,new_spec=candidate,
        code='concat_result_clock_changed_overlays_stale',change_label='concat')
    if not dry_run:
        expected=save_spec(candidate,command='concat') if changed else load_spec()
        result.update(status='committed' if changed else 'unchanged',writes_spec=bool(changed),
                      save=dict(status='committed' if changed else 'unchanged',document_sha256=digest(expected)),
                      verification=verify_saved(expected))
    if dry_run:
        existing={c['clip_id'] for c in current}
        requested={entry.get('clip_id') for entry in operation.get('clips',[])}
        result['provisional_clip_ids']=[c['clip_id'] for c in after if c['clip_id'] not in existing and c['clip_id'] not in requested]
        result['next_actions']=[dict(action='save',command='moviestar concat --adopt-clip-ids' if operation['type']=='adopt_clip_ids' else 'moviestar concat --file OPERATION_JSON',creates_media=False,reason='Save the same operation before inspecting its result. Generated dry-run IDs are unreserved; use IDs from the save response or status.')]
        result['hint']='Dry run only; no file was changed. Generated candidate IDs are provisional. Status/export still describe the existing saved edit, not this candidate.'
    else:
        result['next_actions']=[dict(command='moviestar status',creates_media=False,reason='Reopen the saved clip IDs, order and ranges.')]
        if result['verification']['saved_instructions']=='passed':
            result['next_actions'].append(dict(action='reuse_matching_output',command_template='moviestar review show --report REVIEW_JSON',requires='existing report/output matches this saved document',automatic=False,reason='Reuse a matching output before rendering again. Historical/stale reports are not evidence of this state.'))
            result['next_actions'].append(dict(command='moviestar export --preview --review-report',requires='no matching output and current spec matches this saved document',automatic=False,reason='Optional render; no media was requested here.'))
            if review_points:
                result['next_actions'].append(dict(action='inspect_changed_joins',document_sha256=result['save']['document_sha256'],at_ms=sorted(review_points),clock='composition_result',command_template='moviestar screenshot --file EXACT_OUTPUT --at SECONDS',requires='verified exact output of this saved document',automatic=False,reason='Check changed joins/cut seams in picture and playback/audio; screenshots alone do not verify sound or lip sync.'))
        for action in result['next_actions']:
            action['document_sha256']=result['save']['document_sha256']
        result['hint']='Save and verification are separate. If verification is pending/failed, inspect spec.json before making another change; do not automatically repeat or undo the write.'
    return result
