# Reuse a rendered output as a private asset

Save an exact verified preview or final MP4 as footage without downloading it,
uploading it again, or rendering another job:

```sh
moviestar cloud artifacts save-as-asset "$PROJECT" "$ARTIFACT" \
  --idempotency-key "$SAVE_KEY"
# Read the returned asset.id through the ordinary asset surface.
moviestar cloud assets get "$ASSET"
moviestar cloud projects add-asset "$DESTINATION_PROJECT" "$ASSET" \
  --idempotency-key "$ATTACH_KEY"
```

This creates a private, independent copy in ordinary account asset storage.
It uses the same asset quota and validation as an uploaded original. It creates
no public/watch link, new render, render usage charge, revision, or undo entry.
Attaching is a separate explicit action; editing or rendering the destination
project uses the usual supported input and allowance rules.

The asset is **flattened video**: captions, layouts and the audio mix already
present in the output are baked into the bytes. Reopen the source project and
its saved revision for editable layers. A preview stays preview quality; saving
it as an asset does not turn it into a full-quality output. Provenance records
the exact source project, revision, render job, attempt, artifact, output kind
and profile, media properties, SHA-256 and byte size. The retained copy's entire
byte stream is hash-checked before the asset becomes ready.

The CLI saves an omitted retry key **before** sending. An uncertain response
returns `save_unconfirmed`, the retained key and a recovery command. Retry the
same project/artifact/key. Re-running the same command, even after a confirmed
save, recovers that asset by default. A new explicit key deliberately creates
another copy and uses another asset slot. A key cannot be reused for a different
project or artifact. Keep the local recovery files after an uncertain response.

Current account and exact render access are rechecked throughout copying and
publication. Unknown/unverified outputs cannot be saved; an unavailable or
changed source returns `artifact_unavailable`. Withdrawn render authority is
reported explicitly. With an active account credential, retrying the same
request after source loss fences an unfinished claimed copy before releasing
its reservation. Untouched pending reservations keep their normal expiry and
recovery path. Quota and lifecycle errors include `asset_limit`,
`storage_limit`, `file_too_large` and `payment_grace`; no replacement render is
needed. A failed media/hash check returns `asset_invalid`, fences the destination
against late copies, and releases the rejected asset's charge after cleanup.

Once ready, the independent asset survives source output/project deletion or
withdrawal. It can be removed through ordinary asset deletion; retrying its old
save key then returns `asset_deleted` and never restores it. Account deletion
uses existing asset cleanup rules. The asset remains private until a separate,
explicit sharing action is requested.

The hosted MCP equivalent is `moviestar_save_render_as_asset`, with required
`project_id`, `artifact_id` and `idempotency_key`. Generate and retain a key for
the user's explicit save request. Reopen using `moviestar_get_asset`; attach
using `moviestar_add_project_asset`. Web offers **Save as asset** beside each
available output and a link to the saved asset, with its quality and source
details preserved in the library.

API: `POST /api/v1/account/cloud/projects/{project}/artifacts/{artifact}/save-as-asset`,
`Content-Type: application/json`, `Idempotency-Key: <retained-key>`, body `{}`.
Use the connected account's existing supported authentication. The request
accepts no caller storage locations, source bytes or provenance. Success returns
`status: "saved"`, the ordinary ready `asset` including `provenance`,
`idempotency_key` and `replayed`. Storage locations and credentials are omitted.
The original filename is assigned from the output kind/artifact; use ordinary
asset rename to change its display name.

Local rendered files remain local: reuse them as ordinary local video inputs,
or explicitly upload them as account assets. This Cloud operation specifically
retains bytes that are already verified and stored by the connected service.
