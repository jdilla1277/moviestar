"""Contract tests for a proposed interface, not audio/runtime qualification."""
import importlib.util
import json
from pathlib import Path

import pytest
from click.testing import CliRunner


def invoke(*args, code=0):
    path = Path(__file__).with_name("surface.py")
    spec = importlib.util.spec_from_file_location("audio_inspection_mock", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = CliRunner().invoke(module.cli, args)
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


def test_validate_does_not_save_or_process_and_names_both_clocks():
    value = invoke("validate")
    assert value["mock"] is True
    assert not any(value["effects"].values())
    assert value["response"]["status"] == "would_apply"
    track = value["response"]["candidate"]["track"]
    assert track["result_range_ms"] == [10000, 16000]
    assert track["source_range_ms"] == [2000, 8000]
    assert value["response"]["loudness_status"] == "not_measured"


def test_save_reopen_and_undo_have_exact_snapshots_without_pointer_rewind():
    added = invoke("apply")["response"]
    opened = invoke("show", "--snapshot", "added")["response"]
    assert added["revision"] == opened["revision"]
    undone = invoke("undo")["response"]
    baseline = invoke("show", "--snapshot", "baseline", "--current-snapshot", "undone")["response"]
    assert undone["revision"]["mix"] == baseline["revision"]["mix"]
    assert undone["revision"]["revision_id"] != baseline["revision"]["revision_id"]
    assert baseline["current_revision"] != baseline["revision"]["revision_id"]


def test_remote_inspect_only_submits_and_retained_read_never_submits():
    submitted = invoke("inspect", "--from", "12", "--to", "14")
    assert submitted["response"]["job"]["state"] == "queued"
    assert "report" not in submitted["response"]
    assert submitted["effects"]["processing_jobs"] == 1
    read = invoke("inspect-show", "--state", "succeeded")
    assert read["effects"]["processing_jobs"] == 0
    assert read["response"]["job"]["id"] == submitted["response"]["job"]["id"]
    assert read["response"]["report"]["window"]["time_space"] == "composition_result"


def test_local_and_remote_report_agree_and_disclose_measurement_stage():
    local = invoke("--surface", "local", "inspect", "--from", "12", "--to", "14")
    remote = invoke("inspect-show", "--state", "succeeded")
    assert local["response"]["report"] == remote["response"]["report"]
    report = local["response"]["report"]
    assert report["layers"][1]["source_range_ms"] == [4000, 6000]
    assert report["final_mix"]["stage"] == "post_limiter_pcm_pre_mastering"
    assert report["final_mix"]["final_encoded_acceptance"] is None
    assert report["layers"][0]["stage"] == "post_layer_processing_pre_sum"
    assert report["processing_context"]["qualification"] == "pending_runtime"
    assert report["cost"]["actual_cost"] is None
    assert not any(local["effects"][key] for key in ("saved_revisions", "video_renders"))


def test_retry_recovers_original_job_without_new_work():
    original = invoke("inspect", "--from", "12", "--to", "14")
    retried = invoke("--scenario", "retry", "inspect", "--from", "12", "--to", "14")
    assert original["response"]["job"]["id"] == retried["response"]["job"]["id"]
    assert retried["response"]["replayed"] is True
    assert not any(retried["effects"].values())


def test_raw_asset_is_not_substituted_for_saved_mix_and_stale_save_fails():
    for scenario, command, expected in [
        ("revoked", "inspect", "not_found"),
        ("stale", "apply", "revision_conflict"),
        ("unsupported", "inspect", "unsupported_audio_profile"),
    ]:
        args = ["--scenario", scenario, command]
        if command == "inspect":
            args += ["--from", "12", "--to", "14"]
        value = invoke(*args, code=1)
        assert value["response"]["error"]["code"] == expected
        assert not any(value["effects"].values())


def test_scenarios_do_not_fabricate_success_on_writes_or_reopening():
    for command in ("show", "validate", "apply", "undo", "inspect-show"):
        value = invoke("--scenario", "revoked", command, code=1)
        assert value["response"]["error"]["code"] == "not_found"
    for command in ("validate", "apply"):
        value = invoke("--scenario", "unsupported", command, code=1)
        assert value["response"]["error"]["code"] == "unsupported_audio_profile"


def test_exact_read_and_dry_run_teach_nonmutating_transport():
    value = invoke("show", "--snapshot", "baseline")
    assert value["response"]["current_revision"] == value["response"]["revision"]["revision_id"]
    assert value["transport"]["path"].endswith("/revisions/" + value["response"]["revision"]["revision_id"])
    assert "--revision" in value["transport"]["cli"]
    for surface in ("local", "remote"):
        dry = invoke("--surface", surface, "inspect", "--from", "12", "--to", "14", "--dry-run")
        assert "--dry-run" in dry["transport"].get("command", dry["transport"].get("cli", ""))
        if surface == "remote":
            assert dry["transport"]["path"].endswith("/validate")
            assert "idempotency_key" not in dry["transport"]


def test_copyable_request_files_match_transport_fixtures():
    directory = Path(__file__).with_name("requests")
    for action, filename in (("validate", "add.json"), ("undo", "undo.json")):
        value = invoke(action)
        assert value["transport"]["body"] == json.loads((directory / filename).read_text())
        assert "--request" in value["transport"]["cli"]


def test_failed_and_pending_jobs_do_not_report_measured_audio():
    for state in ("running", "failed"):
        value = invoke("inspect-show", "--state", state)
        assert value["response"]["job"]["state"] == state
        assert "report" not in value["response"]
        assert not any(value["effects"].values())


def test_nonfixture_window_fails_explicitly():
    value = invoke("inspect", "--from", "1", "--to", "3", code=1)
    assert value["response"]["error"]["code"] == "mock_fixture_only"
    assert not any(value["effects"].values())


def test_inspection_dry_run_never_processes_or_fabricates_measurements():
    for surface in ("local", "remote"):
        value = invoke("--surface", surface, "inspect", "--from", "12", "--to", "14", "--dry-run")
        assert value["response"]["status"] == "would_process"
        assert value["response"]["measurements"] is None
        assert "report" not in value["response"]
        assert not any(value["effects"].values())


@pytest.mark.parametrize("command,args", [
    ("show", []), ("validate", []), ("apply", []), ("undo", []),
    ("inspect", ["--from", "12", "--to", "14"]),
    ("inspect", ["--from", "12", "--to", "14", "--dry-run"]),
])
def test_local_envelopes_use_current_fingerprint_without_cloud_lifecycle(command, args):
    value = invoke("--surface", "local", command, *args)
    forbidden = {"revision_id", "current_revision", "revision", "expected_base_revision",
                 "replayed", "job", "idempotency_key", "method", "body"}
    def keys(node):
        if isinstance(node, dict):
            return set(node).union(*(keys(v) for v in node.values()))
        if isinstance(node, list):
            return set().union(*(keys(v) for v in node))
        return set()
    # A track's local media path is valid; transport.path/HTTP are Cloud-only.
    assert not keys(value) & forbidden
    assert "path" not in value["transport"]
    if command in ("show", "apply", "undo"):
        assert len(value["response"]["state"]["spec_sha256"]) == 64
    if command in ("apply", "undo"):
        assert value["effects"]["local_spec_writes"] == 1
        assert value["effects"]["saved_revisions"] == 0


@pytest.mark.parametrize("command,args", [
    ("apply", []), ("inspect", ["--from", "12", "--to", "14"]),
])
@pytest.mark.parametrize("scenario", ["retry", "stale", "revoked"])
def test_local_cloud_scenarios_do_not_promise_retained_replay(command, args, scenario):
    value = invoke("--surface", "local", "--scenario", scenario, command, *args, code=1)
    assert value["response"]["error"]["code"] == "unsupported_local_scenario"
    assert not any(value["effects"].values())


@pytest.mark.parametrize("args", [
    ["inspect-show", "--state", "running"],
    ["inspect-show", "--state", "succeeded"],
    ["show", "--snapshot", "baseline", "--current-snapshot", "undone"],
    ["apply", "--idempotency-key", "retained-add"],
])
def test_local_cloud_job_history_and_key_combinations_are_explicit_errors(args):
    value = invoke("--surface", "local", *args, code=1)
    assert value["response"]["error"]["code"] == "cloud_only_fixture"
    assert not any(value["effects"].values())


def test_local_inspection_is_an_execution_each_time_and_remote_still_replays():
    for _ in range(2):
        local = invoke("--surface", "local", "inspect", "--from", "12", "--to", "14")
        assert local["effects"]["local_executions"] == 1
        assert local["effects"]["processing_jobs"] == 0
    remote = invoke("--scenario", "retry", "apply")["response"]
    assert remote["replayed"] is True
    assert remote["revision"]["revision_id"] != remote["current_revision"]
