"""Canned CLI contract only: no media, engine, network or persistence."""
import copy
import json

import click


PROJECT = "00000000-0000-4000-8000-000000000010"
R0, R1, R2 = [f"00000000-0000-4000-8000-{n:012d}" for n in (101, 102, 103)]
ASSET = "00000000-0000-4000-8000-000000000020"
REFERENCE = "00000000-0000-4000-8000-000000000021"
JOB = "00000000-0000-4000-8000-000000000030"
TRACK = dict(id="narration", kind="voiceover", asset_id=ASSET,
             reference_id=REFERENCE, at_ms=10000, source_from_ms=2000,
             source_to_ms=8000, gain_db=-6, muted=False,
             fade_in_ms=250, fade_out_ms=250)
OPERATION = dict(type="audio_track_add", track=TRACK)


def revision(snapshot):
    added = snapshot == "added"
    return dict(revision_id={"baseline": R0, "added": R1, "undone": R2}[snapshot],
                spec_sha256=("b" if added else "a") * 64,
                excerpt=True, mix=dict(source_audio=dict(gain_db=0, muted=False),
                                       tracks=[TRACK] if added else []),
                undo_remaining=1 if added else 0)


def effects():
    return dict(saved_revisions=0, activity_events=0, processing_jobs=0,
                local_executions=0, video_renders=0, usage_reservations=0)


def emit(obj, response, *, action, simulated=None, transport=None):
    click.echo(json.dumps(dict(mock=True, fixture_only=True,
        note="Independent canned response; no edits, files, measurements or jobs were created.",
        surface=obj["surface"], action=action, response=response,
        effects=simulated or effects(), transport=transport or {}), indent=2))


def fail(obj, action, code, message):
    emit(obj, dict(error=dict(code=code, message=message, retryable=False)), action=action)
    raise click.exceptions.Exit(1)


def guard(obj, action):
    if obj["scenario"] == "revoked":
        fail(obj,action,"not_found","Saved revision, job or required input is no longer accessible; do not substitute raw-source audio.")
    if obj["scenario"] == "unsupported" and action in ("validate", "apply", "inspect"):
        fail(obj,action,"unsupported_audio_profile","The mix or required effect context is not qualified. Preserve the edit; use an explicitly supported profile. No effects were dropped.")


def request(operation=OPERATION, base=R0):
    return dict(contract_version="cloud-editing-v1", expected_base_revision=base,
                operation=copy.deepcopy(operation))


def edit_transport(obj, action, body=None, key=None):
    if obj["surface"] == "local":
        return dict(command={"show": "moviestar audio dump --out mix.json",
            "validate": "moviestar audio set candidate-mix.json --dry-run",
            "apply": "moviestar audio add narration.wav --as narration --kind voiceover --at 10 --from 2 --to 8 --gain-db -6 --fade-in .25 --fade-out .25",
            "undo": "moviestar undo --audio"}[action],
            note="Local uses a file path; Cloud uses an authorized asset/reference. Existing local commands are reused.")
    read = action == "show"
    return dict(method="GET" if read else "POST",
        path=f"/projects/{PROJECT}/edit" + ("" if read else "/validate" if action == "validate" else "/mutations"),
        body=body, idempotency_key=key,
        cli=f"moviestar cloud edits {'show' if read else 'validate' if action == 'validate' else 'apply'} {PROJECT}" + ("" if read else f" --request {'undo' if action == 'undo' else 'add'}.json"))


def report():
    def metrics(lufs, peak):
        return dict(integrated_lufs=lufs, true_peak_dbtp=peak, lra_lu=None,
                    unavailable_metrics=dict(lra_lu="not_established_in_short_window_fixture"))
    return dict(measurement_status="illustrative_fixture_not_measured",
        spec_sha256="b" * 64, input_manifest_sha256="c" * 64,
        execution=dict(engine_version=None, runtime_sha256=None,
            note="A real successful execution must report its actual qualified identity."),
        profile="audio-inspection-pcm-v1", window=dict(time_space="composition_result", from_ms=12000, to_ms=14000),
        processing_context=dict(policy="full_mix_equivalence_required",
            processing_bounds_ms=None, qualification="pending_runtime",
            note="Whole-mix history, loop/seek phase and limiter lookahead must match a full-mix slice. Never silently reset effects."),
        layers=[dict(id="source", gain_db=0, muted=False,
            result_range_ms=[12000,14000], source_range_ms=[12000,14000],
            stage="post_layer_processing_pre_sum", loudness=metrics(-22,-10)),
            dict(id="narration", gain_db=-6, muted=False,
            result_range_ms=[12000,14000], source_range_ms=[4000,6000],
            stage="post_layer_processing_pre_sum", loudness=metrics(-20,-8))],
        final_mix=dict(stage="post_limiter_pcm_pre_mastering", loudness=metrics(-18,-6),
            final_encoded_acceptance=None,
            note="This WAV is not delivered AAC and does not establish loudness-target or encoded-peak compliance."),
        artifact=dict(format="wav", codec="pcm_f32le", sample_rate=48000, channels=2,
            duration_ms=2000, sha256="d" * 64, download_available=False),
        cost=dict(actual_cost=None, processing_ms=None, unknown_reason="mock_has_no_execution",
            note="Unknown in this mock. Production reports actual work; polling/downloads do not execute again."))


@click.group()
@click.option("--surface", type=click.Choice(["local", "remote"]), default="remote", show_default=True)
@click.option("--scenario", type=click.Choice(["normal", "retry", "stale", "revoked", "unsupported"]), default="normal")
@click.pass_context
def cli(ctx, surface, scenario):
    """Design mock for one placed track and audio-only result inspection.

    Every command is an independent canned fixture. Nothing is saved, queued,
    rendered, measured or played. Wrapper command names below drive fixtures;
    transport.command/cli and README show the proposed installed commands.
    Begin with show, validate, apply, inspect, inspect-show, then undo.
    """
    ctx.obj = dict(surface=surface, scenario=scenario)


@cli.command()
@click.option("--snapshot", type=click.Choice(["baseline", "added", "undone"]), default="added",
              help="Mock fixture selector, not a proposed product flag.")
@click.option("--current-snapshot", type=click.Choice(["baseline", "added", "undone"]),
              help="Mock current pointer; defaults to the selected snapshot. Use undone to model a historical read after undo.")
@click.pass_obj
def show(obj, snapshot, current_snapshot):
    """Read saved mix intent without media processing. No loudness is inferred.

    Exact historical reads do not move the current pointer. The local equivalent
    reads its current spec; immutable historical local revisions are not added.
    """
    guard(obj,"show")
    transport=edit_transport(obj,"show")
    if obj["surface"]=="remote":
        exact=revision(snapshot)["revision_id"]
        transport.update(path=f"/projects/{PROJECT}/revisions/{exact}",
            cli=f"moviestar cloud edits show {PROJECT} --revision {exact}")
    emit(obj, dict(status="opened", current_revision=revision(current_snapshot or snapshot)["revision_id"], revision=revision(snapshot),
        loudness_status="not_measured"), action="show", transport=transport)


@cli.command()
@click.pass_obj
def validate(obj):
    """Dry-run the fixture: place audio source 2–8s at finished-video 10–16s.

    Source range selects the audio file; placement uses the finished-video clock.
    Gain is -6 dB, fades .25s. This does not select the dialogue microphone.
    Validation creates no revision, processing job or usage reservation.
    """
    guard(obj,"validate")
    emit(obj, dict(status="would_apply", changes=True, changed_fields=["audio_mix"],
        normalized_request=request(), candidate=dict(track=dict(TRACK,
            result_range_ms=[10000,16000], source_range_ms=[2000,8000])),
        loudness_status="not_measured", hint="Apply the same candidate against the same base, then inspect the saved result."),
        action="validate", transport=edit_transport(obj,"validate",request()))


@cli.command()
@click.option("--idempotency-key", default="retained-add", help="Canned fixture key. Real remote CLI retains a generated key before sending.")
@click.pass_obj
def apply(obj, idempotency_key):
    """Save the placed-track fixture. Saving does not render or analyze audio.

    On a lost reply recover the exact body/base/key; never silently use latest.
    Local existing audio add/set save the shared spec and whole-command journal.
    """
    guard(obj,"apply")
    if obj["scenario"] == "stale":
        fail(obj,"apply","revision_conflict","Read current state; deliberately rebase a new edit. Recover uncertain writes with the original key/body/base.")
    replay = obj["scenario"] == "retry"
    simulated = effects()
    if not replay:
        simulated.update(saved_revisions=1, activity_events=1 if obj["surface"] == "remote" else 0)
    emit(obj,dict(status="committed", revision=revision("added"), current_revision=R2 if replay else R1,
        replayed=replay, hint="Inspect saved revision 102 at result 12–14s; narration must read source 4–6s."),
        action="apply",simulated=simulated,transport=edit_transport(obj,"apply",request(),idempotency_key))


@cli.command()
@click.pass_obj
def undo(obj):
    """Undo the entire added-track command; preserve dialogue and older outputs.

    Cloud creates a new immutable revision; it does not rewind the pointer.
    Existing inspection artifacts remain tied to their original saved revision.
    """
    guard(obj,"undo")
    simulated=effects();simulated.update(saved_revisions=1,activity_events=int(obj["surface"]=="remote"))
    emit(obj,dict(status="committed",revision=revision("undone"),current_revision=R2),
        action="undo",simulated=simulated,
        transport=edit_transport(obj,"undo",request(dict(type="undo"),R1),"retained-undo"))


@cli.command()
@click.option("--from", "start", required=True, help="Finished-video seconds. Fixture accepts 12 only.")
@click.option("--to", "end", required=True, help="Exclusive end in finished-video seconds. Fixture accepts 14 only.")
@click.option("--dry-run", is_flag=True, help="Describe execution; no audio processing, metrics, revision or reservation.")
@click.pass_obj
def inspect(obj, start, end, dry_run):
    """Inspect and audition exact saved mix revision 102 over result 12–14s.

    Proposed local: audio inspect --from 12 --to 14 --out section.wav.
    Proposed remote: cloud audio inspect PROJECT --revision REV --from 12 --to 14.
    Remote returns a job; poll inspect-show for that same ID, then download.
    Local runs synchronously. Both measure layers and post-limiter PCM, not AAC.
    No video frames render; the source audio is still decoded/routed as needed.
    No normalization, solo, looping or ducking authoring is added in checkpoint 1.
    """
    if (start,end) != ("12","14"):
        fail(obj,"inspect","mock_fixture_only","Use fixture result window --from 12 --to 14. This mock is not a range validator.")
    guard(obj,"inspect")
    body=dict(revision_id=R1,from_ms=12000,to_ms=14000,profile="audio-inspection-pcm-v1")
    remote=obj["surface"]=="remote"
    transport=(dict(method="POST",path=f"/projects/{PROJECT}/audio-inspections",body=body,
        idempotency_key="retained-inspection",cli=f"moviestar cloud audio inspect {PROJECT} --revision {R1} --from 12 --to 14")
        if remote else dict(command="moviestar audio inspect --from 12 --to 14 --out section.wav"))
    if dry_run:
        if remote:
            transport["path"] += "/validate"
            transport["cli"] += " --dry-run"
            transport.pop("idempotency_key")
        else:
            transport["command"] += " --dry-run"
        emit(obj,dict(status="would_process",request=body,measurements=None,estimated_cost=None),action="inspect",transport=transport)
        return
    replay=obj["scenario"]=="retry"
    simulated=effects()
    if not replay:
        simulated.update(processing_jobs=int(remote),local_executions=int(not remote),usage_reservations=int(remote))
    response=dict(status="accepted" if remote else "succeeded",revision_id=R1,replayed=replay)
    if remote:
        response.update(job=dict(id=JOB,state="queued"),hint=f"Poll the same job: cloud audio inspect-show {PROJECT} {JOB}; download only after succeeded.")
    else:
        response.update(report=report(),output="section.wav")
    emit(obj,response,action="inspect",simulated=simulated,transport=transport)


@cli.command("inspect-show")
@click.option("--state", type=click.Choice(["queued","running","succeeded","failed"]),default="succeeded",
              help="Mock fixture selector; product reads actual durable state.")
@click.pass_obj
def inspect_show(obj,state):
    """Reopen the same retained job, without rerunning processing.

    Proposed: cloud audio inspect-show PROJECT JOB --out-dir ./inspection.
    A successful read exposes exact revision, input hashes, runtime/profile,
    report and private WAV artifact. Download verifies bytes and SHA-256.
    Pending/failed jobs have no measured report. Reading old results after undo
    does not make them evidence for the current mix. No URL or file exists here.
    """
    guard(obj,"inspect-show")
    response=dict(job=dict(id=JOB,state=state),revision_id=R1,current_revision=R2)
    if state=="succeeded":
        response.update(report=report(),download=dict(available=False,reason="mock_has_no_media"))
    elif state=="failed":
        response.update(failure_code="audio_processing_failed")
    emit(obj,response,action="inspect-show",transport=dict(method="GET",path=f"/projects/{PROJECT}/audio-inspections/{JOB}"))


if __name__ == "__main__":
    cli()
