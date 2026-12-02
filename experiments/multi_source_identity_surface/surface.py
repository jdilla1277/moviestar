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
        transport['command'] = {'show':'moviestar spec / status (logical clips projection)', 'validate':'moviestar concat --file OPERATION_JSON --dry-run', 'apply':'moviestar concat --file OPERATION_JSON', 'undo':'moviestar undo'}[command]
        if request and request['operation']['type']=='undo':transport['command']='moviestar undo'+(' --dry-run' if command=='validate' else '')
        if request and request['operation']['type']=='adopt_clip_ids':transport['command']='moviestar concat --adopt-clip-ids'+(' --dry-run' if command=='validate' else '')
        transport['note'] = 'OPERATION_JSON is the operation portion only; Cloud wrapper/key fields are not local file fields. --file and the projection are proposed; this script alone is runnable. Local writes use the engine journal, not Cloud revision storage.'
    elif surface == 'api':
        transport.update(method='GET' if command == 'show' else 'POST', path='/api/v1/account/cloud/projects/PROJECT/'+('edit' if command=='show' else 'edit/validate' if command=='validate' else 'edit/mutations'))
    else:
        transport['tool'] = 'moviestar_get_edit' if command=='show' else 'moviestar_validate_edit' if command=='validate' else 'moviestar_apply_edit'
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

def result(case, commit=False):
    before=FIXTURES['states'][case['base']];after=FIXTURES['states'][case['target']]
    changes=before!=after
    undo=case['request']['operation']['type']=='undo'
    if not commit:
        projected=copy.deepcopy(after);projected.pop('state_id',None)
        return dict(status='validated',changes=changes,current_state_id=before['state_id'],current_undo_remaining=before['undo_remaining'],projected_state=projected,hint='Review the candidate and warnings. To inspect its fixed accepted snapshot: show --fixture '+case['target']+'. No writes or reserved state ID exist.',undo_remaining_if_committed=after['undo_remaining'],warnings=case['warnings'],effects=ZERO)
    return dict(hint='Inspect the fixed snapshot with show --fixture '+case['target']+'. Independent invocations never persist; named undo requests illustrate complete restoration.',status='committed' if changes else 'unchanged',changes=changes,state=after,original_state_id=after['state_id'],current_state_id=after['state_id'],warnings=case['warnings'],effects=dict(state_writes=int(changes),command_entries=int(changes and not undo),render_jobs=0,usage_events=0),journal_action='pop_one_command' if undo else 'append_one_command' if changes else 'none')

@cli.command()
@click.option('--request', 'path', type=click.Path(path_type=Path), required=True)
@click.pass_context
def validate(ctx,path):
    """Preview a known candidate and warnings. Zero writes.

    A clip_id reference retains its saved spans; selection explicitly uses
    source_result milliseconds (the source's edited clock), resolved to original
    source spans. result_range_ms is the composition clock, not that source clock.
    Continuous dialogue starts at result time0. Moving its clip keeps audio;
    changing its start requires keep/reanchor/per_clip. Removal requires a new
    anchor or per_clip. Reanchor needs dialogue.anchor_clip_id.

    Example: --request experiments/multi_source_identity_surface/requests/reorder.json
    Each command is canned; unknown input is a mock limit, not engine validation.
    """
    request,case=read_case(ctx,'validate',path);emit(ctx,'validate',result(case),request=request)

@cli.command()
@click.option('--request','path',type=click.Path(path_type=Path),required=True)
@click.option('--idempotency-key',help='Required for API/MCP; local needs no retry key. MOCK never stores receipts. If supplied: 1–128 ASCII letters, digits, underscore or hyphen.')
@click.pass_context
def apply(ctx,path,idempotency_key):
    """Print a canned accepted outcome, never a real save.

    A clip_id reference keeps its snapshot; selection uses source_result ms,
    resolved into original-source spans. Continuous dialogue starts at result time0.
    Moving its clip preserves audio; changing its start needs keep/reanchor/per_clip;
    removal needs reanchor with dialogue.anchor_clip_id, or per_clip.

    Example: --request experiments/multi_source_identity_surface/requests/reorder.json
    The next process still needs an explicit show --fixture snapshot. No durable
    keys/receipts are stored. Named undo requests restore the complete command.
    Local needs no Cloud key; API/MCP require a retained key for the design.
    """
    if (ctx.obj['surface'] != 'local' and idempotency_key is None) or (idempotency_key is not None and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',idempotency_key)):failure(ctx,'apply','invalid_request','Use a retained key of 1–128 ASCII letters, digits, underscore or hyphen.',400)
    request,case=read_case(ctx,'apply',path)
    emit(ctx,'undo' if request['operation']['type']=='undo' else 'apply',result(case,True),request=request,key=idempotency_key)

if __name__=='__main__':cli()
