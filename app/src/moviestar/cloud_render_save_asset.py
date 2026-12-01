"""Save an exact verified Cloud output without a local transfer or another render."""
import json

import click
from moviestar import cloud as service
from moviestar.cloud_creation_state import creation_request,CreationBusy,CreationStateError
from moviestar.cloud_renders import ids,checked
from moviestar.cloud_assets import _asset


def unconfirmed(key,recovery):
    click.echo(json.dumps({'error':{'code':'save_unconfirmed','message':'The save outcome is unknown. Retry this exact project, artifact and key to recover the same asset; do not download/reupload or render again.',
                                  'details':{},'retryable':True},'idempotency_key':key,'recovery_command':recovery},indent=2))
    raise click.exceptions.Exit(1)


def register_render_asset_save(artifacts):
    @artifacts.command('save-as-asset')
    @click.argument('project_id')
    @click.argument('artifact_id')
    @click.option('--idempotency-key',help='Retained before sending if omitted. Reuse to recover the same asset; a new key deliberately saves another copy.')
    def save_as_asset(project_id,artifact_id,idempotency_key):
        """Save a verified preview/final as a private reusable account asset.

        Copies and validates exact bytes server-side using ordinary asset quota.
        No local media file, new render, public sharing or edit is created. Preview
        remains preview quality. Captions, layouts and the audio mix are baked
        into this flattened video; the original revision retains editable layers.

        Repeat the same command/key after an uncertain reply. Even a confirmed
        request keeps its key by default; specify a new key only for another copy.
        Reopen using cloud assets get; attach using cloud projects add-asset.
        """
        from moviestar.cloud_renders import fail
        project_id,artifact_id=ids(project_id,artifact_id)
        if idempotency_key is not None and not service._KEY.fullmatch(idempotency_key):
            fail('invalid_request','Use a retry key of 1–128 ASCII letters, digits, underscores or hyphens.')
        endpoint,credential=service._connection('cloud artifacts save-as-asset')
        url=endpoint+f'/projects/{project_id}/artifacts/{artifact_id}/save-as-asset'
        try:
            with creation_request(url,credential,'{}',idempotency_key) as pending:
                pending.save()
                recovery=f'moviestar cloud artifacts save-as-asset {project_id} {artifact_id} --idempotency-key {pending.key}'
                status,body=service._request(url,credential,payload={},key=pending.key)
                if status==0 or status>=500:
                    unconfirmed(pending.key,recovery)
                if status!=200:
                    fields={'idempotency_key':pending.key}
                    if isinstance(body.get('error'),dict) and body['error'].get('code')=='idempotency_conflict':
                        fields['hint']='Recover the original project/artifact/key. Use a new key only to deliberately save another copy.'
                    else:
                        fields['recovery_command']=recovery
                    checked(status,body,**fields)
                    unconfirmed(pending.key,recovery)
                asset=_asset(body.get('asset'))
                if (body.get('status')!='saved' or body.get('idempotency_key')!=pending.key or type(body.get('replayed')) is not bool
                        or asset is None or not isinstance(asset.get('provenance'),dict)
                        or asset['provenance']['project_id']!=project_id or asset['provenance']['artifact_id']!=artifact_id):
                    unconfirmed(pending.key,recovery)
                click.echo(json.dumps({'status':'saved','asset':asset,'idempotency_key':pending.key,'replayed':body['replayed']},indent=2))
        except (CreationBusy,CreationStateError):
            fail('request_state_unavailable','Preserve the existing retry key and repair local request state before retrying.')
