#!/usr/bin/env python3
"""Canned logical-clip surface; no engine, persistence, auth, bytes or media."""
import copy
import json
from pathlib import Path
import re

import click

HERE = Path(__file__).parent
FIXTURES = json.loads((HERE / 'fixtures.json').read_text())
ZERO = dict(state_writes=0, command_entries=0, render_jobs=0, usage_events=0)
LIMIT = 'Fixed logical-state projections only. No spec serialization, engine validation, persistence, auth, retry storage, Activity or media is exercised. Each process is independent.'

@click.group(help='MOCK ONLY: review proposed clip identities/dialogue choices. No installed commands or live endpoints are changed. Use explicit --fixture snapshots; apply never saves anything.')
@click.option('--surface', type=click.Choice(['local', 'api', 'mcp']), default='local', show_default=True)
@click.pass_context
def cli(ctx, surface):
    ctx.obj = {'surface': surface}

def emit(ctx, command, response, status=200, request=None, key=None):
    # This normalized state excerpt is a review aid, not a replacement for any
    # full local spec or Cloud revision/dependency envelope.
    surface = ctx.obj['surface']
    transport = {'surface': surface}
    if surface == 'local':
        transport['command'] = {'show':'moviestar spec / status (logical clips projection)', 'validate':'moviestar concat --file OPERATION_JSON --dry-run', 'apply':'moviestar concat --file OPERATION_JSON', 'undo':'moviestar undo','verify':'proposed saved-result verification read'}[command]
        if request and request['operation']['type']=='undo':transport['command']='moviestar undo'+(' --dry-run' if command=='validate' else '')
        if request and request['operation']['type']=='adopt_clip_ids':transport['command']='moviestar concat --adopt-clip-ids'+(' --dry-run' if command=='validate' else '')
        transport['note'] = 'OPERATION_JSON is the operation portion only; Cloud wrapper/key fields are not local file fields. --file and the projection are proposed; this script alone is runnable. Local writes use the engine journal, not Cloud revision storage.'
    elif surface == 'api':
        transport.update(method='GET' if command == 'show' else 'POST', path='/api/v1/account/cloud/projects/PROJECT/'+('edit' if command=='show' else 'edit/validate' if command=='validate' else 'edit/mutations'))
    else:
        transport['tool'] = 'moviestar_get_edit' if command=='show' else 'moviestar_validate_edit' if command=='validate' else 'moviestar_apply_edit'
    if command=='verify':transport={'surface':surface,'note':'Mock-only comparison of an explicit read-back fixture. Future implementation composes existing exact reads; no new live endpoint/tool is registered.'}
    if request is not None:transport['proposed_request'] = request
    if key is not None and surface != 'local':transport['idempotency_key'] = key
    click.echo(json.dumps(dict(mock=True, fixture_limit=LIMIT, response_model='normalized logical-state excerpt, not a complete production envelope', transport=transport, http_status=status, response=response),indent=2))
    if status >= 400:raise click.exceptions.Exit(1)

def failure(ctx, command, code, message, status=422, details=None, request=None):
    emit(ctx,command,dict(error=dict(code=code,message=message,details=details or {},retryable=False),request_id='fixture-identity-review',effects=ZERO),status,request)

@cli.command(help='Read a canned snapshot. This never upgrades a legacy spec or changes the selected fixture.')
@click.option('--fixture', type=click.Choice(list(FIXTURES['states'])), default='joined', show_default=True)
@click.pass_context
def show(ctx, fixture):
    emit(ctx,'show',dict(state=FIXTURES['states'][fixture],effects=ZERO))

def read_case(ctx, command, path):
    try:request=json.loads(path.read_text())
    except (OSError,ValueError):failure(ctx,command,'invalid_request','Read a valid JSON request file.',400)
    case=next((c for c in FIXTURES['cases'].values() if c['request']==request),None)
    if case is None:failure(ctx,command,'mock_request_not_modelled','This canned review does not implement arbitrary requests. Choose a documented fixture; no production validity is inferred.',422,dict(production_validation=False),request)
    if 'error' in case:
        emit(ctx,command,dict(error=case['error'],request_id='fixture-identity-review',effects=ZERO),422,request)
    return request,case

def summary(before, after):
    def audio(state):return {k:v for k,v in state['dialogue'].items() if k!='retained_source_spans_ms'}
    # Position is evidence only for an identity-only legacy transition, never a
    # durable edit target or an inference that adjacent spans form one clip.
    strip_id=lambda c:{k:v for k,v in c.items() if k!='clip_id'}
    positional=(any(c['clip_id'] is None for c in before['clips']+after['clips'])
                and [strip_id(c) for c in before['clips']]==[strip_id(c) for c in after['clips']])
    def entries(clips):
        return {(('position',i) if positional or c['clip_id'] is None else ('clip',c['clip_id'])):(i,c)
                for i,c in enumerate(clips)}
    def ref(entry,side):
        if entry is None:return None
        i,c=entry
        return dict(clip_id=c['clip_id']) if c['clip_id'] is not None else dict(legacy_segment_index=i,scope=side)
    previous,current=entries(before['clips']),entries(after['clips'])
    changed=[]
    for key in dict.fromkeys([*previous,*current]):
        old_entry,new_entry=previous.get(key),current.get(key)
        old=None if old_entry is None else old_entry[1]
        new=None if new_entry is None else new_entry[1]
        if old==new:continue
        if old is None or new is None:fields=dict(appearance=dict(before=old,after=new))
        else:fields={k:dict(before=old.get(k),after=new.get(k)) for k in sorted(old.keys()|new.keys()) if old.get(k)!=new.get(k)}
        changed.append(dict(clip_id=(new or old)['clip_id'],before_ref=ref(old_entry,'before'),after_ref=ref(new_entry,'after'),fields=fields))
    return dict(clip_order=[c['clip_id'] for c in after['clips']],duration_ms=after['duration_ms'],changed_clips=changed,dialogue=dict(before=audio(before),after=audio(after)))


def differences(expected, observed, path=''):
    """Compare ONLY canned read-back metadata; no engine or real save here."""
    if type(expected) is not type(observed):
        return [dict(field=path,expected=expected,observed=observed)]
    if isinstance(expected,dict):
        issues=[]
        for key in sorted(expected.keys()|observed.keys()):
            field=path+'/'+key
            if key not in expected or key not in observed:issues.append(dict(field=field,expected=expected.get(key),observed=observed.get(key)))
            else:issues.extend(differences(expected[key],observed[key],field))
        return issues
    if expected!=observed:return [dict(field=path,expected=expected,observed=observed)]
    return []


def verification_for(case, observed):
    expected=FIXTURES['states'][case['target']]
    if observed is None:
        return dict(saved_instructions='pending',rendered_media='not_checked',reason='read_back_unavailable',issues=[],evidence=dict(kind='no_read_back',expected_state_id=expected['state_id'],observed_state_id=None,production_read_back=False))
    issues=differences(expected,observed)
    return dict(saved_instructions='failed' if issues else 'passed',rendered_media='not_checked',issues=issues,evidence=dict(kind='canned_independent_read',expected_state_id=expected['state_id'],observed_state_id=observed['state_id'],production_read_back=False),scope='All modelled saved fields were compared, including identities, source spans/edit pins, audio, coverage and receipt state identity. No media was inspected.')


def recommendations(case, surface, verification):
    state=FIXTURES['states'][case['target']];sid=state['state_id']
    if verification['saved_instructions']!='passed':
        if surface=='local':read=dict(mock_command='python experiments/multi_source_identity_surface/surface.py show --fixture '+case['target'],requires='saved_local_snapshot_or_matching_current_spec',note='A superseded current file cannot prove this saved state.')
        elif surface=='api':read=dict(method='GET',path_template='/api/v1/account/cloud/projects/PROJECT/revisions/'+sid)
        else:read=dict(tool='moviestar_get_edit',arguments_template=dict(project_id='PROJECT',revision_id=sid))
        actions=[dict(action='read_exact_saved_state',state_id=sid,automatic=False,creates_media=False,invocation=read,reason='The save receipt still stands. Re-read the same state; do not submit a new save or roll back automatically.')]
        if verification['saved_instructions']=='failed':actions.append(dict(action='report_verification_mismatch',state_id=sid,automatic=False,creates_media=False,reason='Retain the receipt and field-level mismatches for investigation; do not loop writes or automatically roll back.'))
        return actions
    actions=[dict(action='find_exact_state_output',state_id=sid,automatic=False,creates_media=False,requires='bind_project_id',reason='Reuse an existing verified output of this state before requesting another render.')]
    if surface=='local':
        actions[0]['requires']='saved_local_output_or_review_report_matches_state'
        actions[0]['invocation']=dict(note='Check the saved local output/review report matches this state; never use a file just because it is newest.')
        render=dict(command_template='moviestar export --preview',requires='current_local_spec_matches_saved_state')
    elif surface=='api':
        actions[0]['invocation']=dict(method='GET',path_template='/api/v1/account/cloud/projects/PROJECT/artifacts?revision_id='+sid)
        render=dict(method='POST',path_template='/api/v1/account/cloud/projects/PROJECT/render-jobs',body=dict(revision_id=sid,kind='preview'),requires='qualified_multi_source_runtime_and_retained_key')
    else:
        actions[0]['invocation']=dict(tool='moviestar_list_render_artifacts',arguments_template=dict(project_id='PROJECT',revision_id=sid))
        render=dict(tool='moviestar_render_project',arguments_template=dict(project_id='PROJECT',revision_id=sid,kind='preview',idempotency_key='RETAINED_KEY'),requires='qualified_multi_source_runtime')
    actions.append(dict(action='render_exact_state_if_needed',state_id=sid,automatic=False,creates_media=True,requires='no_matching_verified_output_and_explicit_execution',invocation=render))
    for window in case.get('review_windows',[]):
        at=window['at_ms']
        if surface=='local':invoke=dict(command_template='moviestar screenshot --file EXACT_OUTPUT --at '+str(at/1000),requires='output_hash_and_saved_state_match')
        elif surface=='api':invoke=dict(method='POST',path_template='/api/v1/account/cloud/projects/PROJECT/artifacts/ARTIFACT/screenshots',body=dict(at_ms=at),requires='bind_artifact_of_this_exact_revision_and_retained_key')
        else:invoke=dict(tool='moviestar_screenshot_render_artifact',arguments_template=dict(project_id='PROJECT',artifact_id='EXACT_ARTIFACT',at_ms=at,idempotency_key='RETAINED_KEY'))
        actions.append(dict(action='inspect_rendered_frame',state_id=sid,clock='composition_result',at_ms=at,reason=window['reason'],requires='verified_artifact_of_this_state',automatic=False,creates_media=True,invocation=invoke))
        if surface=='local':play=dict(note='Play EXACT_OUTPUT at the suggested result window; no new clip is made automatically.')
        elif surface=='api':play=dict(method='POST',path_template='/api/v1/account/cloud/projects/PROJECT/artifacts/ARTIFACT/download',requires='bind_verified_artifact_of_this_state')
        else:play=dict(tool='moviestar_download_render_artifact',arguments_template=dict(project_id='PROJECT',artifact_id='EXACT_ARTIFACT'))
        actions.append(dict(action='play_result_window',state_id=sid,clock='composition_result',range_ms=[window['from_ms'],window['to_ms']],reason=window['reason'],requires='verified_artifact_of_this_state',automatic=False,creates_media=False,invocation=play,note='Existing delivery is the full exact artifact: seek/play this interval. No direct artifact-watch tool is claimed; source watch is not evidence of an unrendered composition. Listening requires a human or capable client.'))
    return actions


def result(case, commit=False, surface='local', details=False, readback='normal'):
    before=FIXTURES['states'][case['base']];after=FIXTURES['states'][case['target']]
    changes=before!=after;undo=case['request']['operation']['type']=='undo'
    if not commit:
        out=dict(status='validated',changes=changes,current_state_id=before['state_id'],current_undo_remaining=before['undo_remaining'],plan=summary(before,after),expectations=case['expectations'],undo_remaining_if_committed=after['undo_remaining'],warnings=case['warnings'],effects=ZERO,hint='Review this plan and invariants; actual save validates internally too. No candidate state ID is reserved, no image/render is created.',next_actions=[dict(action='save',automatic=False,creates_media=False,requires='same_intent_and_expected_base',invocation=dict(note='Use the proposed concat/apply surface after reviewing the plan.'))])
        if details:
            projected=copy.deepcopy(after);projected.pop('state_id',None)
            out.update(projected_state=projected,dialogue_change=dict(before=before['dialogue'],after=after['dialogue']))
        return out
    observed=None if readback=='pending' else FIXTURES['states']['reordered_wrong_dialogue'] if readback=='wrong-dialogue' else after
    check=verification_for(case,observed)
    out=dict(status='committed' if changes else 'unchanged',changes=changes,save=dict(status='committed' if changes else 'unchanged',state_id=after['state_id']),verification=check,expectations=case['expectations'],original_state_id=after['state_id'],current_state_id=None if observed is None else observed['state_id'],warnings=case['warnings'],effects=dict(state_writes=int(changes),command_entries=int(changes and not undo),render_jobs=0,usage_events=0),journal_action='pop_one_command' if undo else 'append_one_command' if changes else 'none',hint='Save and verification are separate. Suggestions do not run. Reuse the receipt if verification is pending/failed; never create another save to confirm the first.',next_actions=recommendations(case,surface,check))
    if details:out.update(state=observed,dialogue_change=dict(before=before['dialogue'],after=None if observed is None else observed['dialogue']))
    return out


@cli.command()
@click.option('--request', 'path', type=click.Path(path_type=Path), required=True)
@click.option('--details',is_flag=True,help='Show the full canned candidate; default is a lightweight plan, not images.')
@click.pass_context
def validate(ctx,path,details):
    """Preview a known candidate and warnings. Zero writes.

    A clip_id reference retains its saved spans; selection explicitly uses
    source_result milliseconds (the source's edited clock), resolved to original
    source spans. result_range_ms is the composition clock, not that source clock.
    Continuous dialogue starts at result time0. Moving its clip keeps audio;
    changing its start requires keep/reanchor/per_clip. Removal requires preserve (detach unchanged dialogue), a new anchor, or
    per_clip. Reanchor needs dialogue.anchor_clip_id AND an exact
    dialogue.source_edit_state_id; it never chooses latest.

    Default output is a small plan/invariants JSON; --details adds the candidate.
    No images or unsaved-frame render is created. Real save validates internally;
    a separate dry run is optional.

    Example: --request experiments/multi_source_identity_surface/requests/reorder.json
    Each command is canned; unknown input is a mock limit, not engine validation.
    """
    request,case=read_case(ctx,'validate',path);emit(ctx,'validate',result(case,surface=ctx.obj['surface'],details=details),request=request)

@cli.command()
@click.option('--request','path',type=click.Path(path_type=Path),required=True)
@click.option('--idempotency-key',help='Required for API/MCP; local needs no retry key. MOCK never stores receipts. If supplied: 1–128 ASCII letters, digits, underscore or hyphen.')
@click.option('--details',is_flag=True,help='Include the full canned read-back; default is receipt/checks/suggestions.')
@click.option('--verification','readback',type=click.Choice(['normal','pending','wrong-dialogue']),default='normal',help='Mock read-back outcome. wrong-dialogue is intentionally bound to the reorder example.')
@click.pass_context
def apply(ctx,path,idempotency_key,details,readback):
    """Print a canned accepted outcome, never a real save.

    A clip_id reference keeps its snapshot; selection uses source_result ms,
    resolved into original-source spans. Continuous dialogue starts at result time0.
    Moving its clip preserves audio; changing its start needs keep/reanchor/per_clip;
    removal needs preserve (detach the pinned dialogue), reanchor, or per_clip.
    Reanchor names dialogue.anchor_clip_id and dialogue.source_edit_state_id;
    it never chooses latest. New source edits alone do not move old pins.

    Example: --request experiments/multi_source_identity_surface/requests/reorder.json
    Default output is a compact receipt/read-back report and suggested commands.
    Suggestions never render or charge automatically. --details adds the observed
    fixture. --verification pending demonstrates saved-but-unverified, not unsaved.

    The next process still needs an explicit show --fixture snapshot. No durable
    keys/receipts are stored. Named undo requests restore the complete command.
    Local needs no Cloud key; API/MCP require a retained key for the design.
    """
    if (ctx.obj['surface'] != 'local' and idempotency_key is None) or (idempotency_key is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',idempotency_key)):failure(ctx,'apply','invalid_request','Use a retained key of 1–128 ASCII letters, digits, underscore or hyphen.',400)
    request,case=read_case(ctx,'apply',path)
    emit(ctx,'undo' if request['operation']['type']=='undo' else 'apply',result(case,True,surface=ctx.obj['surface'],details=details,readback=readback),request=request,key=idempotency_key)

@cli.command(help='MOCK ONLY: compare a named expectation with an independently selected saved-read fixture. Zero writes/media. A deliberately wrong observation fails nonzero. This does not read real disk/DB state or register a verification endpoint.')
@click.option('--case','name',type=click.Choice([n for n,c in FIXTURES['cases'].items()if c['target']]),required=True)
@click.option('--observed-fixture',type=click.Choice(list(FIXTURES['states'])),required=True)
@click.pass_context
def verify(ctx,name,observed_fixture):
    case=FIXTURES['cases'][name];observed=FIXTURES['states'][observed_fixture]
    check=verification_for(case,observed)
    emit(ctx,'verify',dict(expectations=case['expectations'],verification=check,effects=ZERO,next_actions=recommendations(case,ctx.obj['surface'],check)))
    if check['saved_instructions']=='failed':raise click.exceptions.Exit(1)


if __name__=='__main__':cli()
