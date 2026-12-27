"""Project-free Cloud asset transcripts and read-only Cloud find CLI."""
from __future__ import annotations

import hashlib
import io
import json
from urllib.error import HTTPError

import pytest
from click.testing import CliRunner

from moviestar import cloud, cloud_asset_transcripts
from moviestar.cli import cli

ASSET = "00000000-0000-4000-8000-000000000021"
SRT_ASSET = "00000000-0000-4000-8000-000000000022"
VER = "00000000-0000-4000-8000-000000000201"
TEXT = "\ufeffWEBVTT\r\n\r\n00:00:00.200 --> 00:00:03.000\r\nDana Reyes presents the downtown transit budget.\r\n"
RAW = TEXT.encode("utf-8")
SHA = hashlib.sha256(RAW).hexdigest()


def _transcript_meta(
    version_id: str = VER,
    *,
    source_asset: str | None = None,
    size_bytes: int = len(RAW),
    sha256: str = SHA,
    fmt: str = "vtt",
    storage_mode: str = "inline",
) -> dict:
    meta = {
        "id": version_id,
        "version": 1,
        "source_kind": "supplied",
        "source_transcript_asset_id": source_asset,
        "format": fmt,
        "storage_mode": storage_mode,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "cue_count": 1,
        "source_duration_ms": 60000,
        "time_space": "source",
        "timing_provenance": {"kind": "cue_interpolated", "word_timing_verified": False},
        "created_at": "2026-12-26T00:00:00Z",
    }
    if source_asset is not None:
        meta["source_transcript_asset_available"] = True
    return meta


@pytest.fixture
def remote(monkeypatch, tmp_path):
    monkeypatch.setenv("MOVIESTAR_ACCOUNT_STATE", str(tmp_path / "config/account.json"))
    monkeypatch.setattr(
        cloud,
        "_connection",
        lambda _: ("https://service.invalid/api/v1/account/cloud", "mvs_" + "a" * 43),
    )
    calls: list[tuple[str, dict]] = []
    state = {
        "import_body": {
            "contract_version": "asset-transcripts-v1",
            "status": "imported",
            "association": {"asset_id": ASSET, "transcript_version_id": VER},
            "transcript": _transcript_meta(),
            "idempotency_key": "kept-key",
            "replayed": False,
            "saved_edit_changed": False,
            "asr_seconds_consumed": 0,
            "download_path": f"/api/v1/assets/{ASSET}/transcripts/{VER}/download",
        },
        "show_body": {
            "contract_version": "asset-transcripts-v1",
            "association": {"asset_id": ASSET, "transcript_version_id": VER},
            "transcript": _transcript_meta(),
            "text": TEXT,
            "text_omitted_reason": None,
            "download_path": f"/api/v1/assets/{ASSET}/transcripts/{VER}/download",
        },
        "find_body": {
            "contract_version": "asset-find-v1",
            "asset_id": ASSET,
            "query": "downtown transit budget",
            "exact": False,
            "time_basis": "source_time",
            "window": {"from_ms": None, "to_ms": None},
            "sources_requested": ["transcript", "ocr"],
            "transcript": {
                "status": "searched",
                "transcript_version_id": VER,
                "version": 1,
                "format": "vtt",
                "source_kind": "supplied",
                "timing_provenance": {"kind": "cue_interpolated", "word_timing_verified": False},
                "cue_count": 1,
                "searched_cue_count": 1,
                "matches": [
                    {
                        "score": 100,
                        "contiguous_match": True,
                        "from_ms": 200,
                        "to_ms": 3000,
                        "time_basis": "source_time",
                        "cue_text": "Dana Reyes presents the downtown transit budget.",
                    }
                ],
                "no_matches_above_threshold": False,
                "threshold": 70,
                "best_score": 100,
                "best_available_matches": [],
                "suggested_query": None,
            },
            "ocr": {"status": "not_analyzed", "matches": [], "note": "OCR not analyzed."},
            "hint": "Pass source_time bounds to screenshot/inspect/watch.",
        },
    }

    def request(url, credential, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/capabilities"):
            return 200, {
                "contract_version": "m33.3-personal-projects-1",
                "project_access": "owner_only",
                "operations": ["projects:read"],
                "asset_transcripts": {
                    "contract_version": "asset-transcripts-v1",
                    "available": True,
                    "imports_enabled": True,
                    "asset_binding_enabled": True,
                },
                "asset_find": {
                    "contract_version": "asset-find-v1",
                    "available": True,
                    "metered": False,
                },
            }
        if url.endswith("/find"):
            return 200, state["find_body"]
        if url.endswith("/transcripts") and kwargs.get("payload") is not None:
            body = dict(state["import_body"])
            if kwargs.get("key"):
                body["idempotency_key"] = kwargs["key"]
            return 201, body
        if f"/transcripts/{VER}" in url:
            return 200, state["show_body"]
        if "/transcripts?" in url:
            return 200, {
                "contract_version": "asset-transcripts-v1",
                "asset_id": ASSET,
                "items": [_transcript_meta()],
                "next_cursor": "MQ",
            }
        return 404, {"error": {"code": "not_found", "message": "not found"}}

    monkeypatch.setattr(cloud, "_request", request)
    vtt_file = tmp_path / "captions.vtt"
    vtt_file.write_bytes(RAW)
    return calls, state, vtt_file, request


def invoke_tx(*args):
    return CliRunner().invoke(cli, ["cloud", "assets", "transcripts", *args])


def invoke_find(*args):
    return CliRunner().invoke(cli, ["cloud", "find", *args])


def test_inline_import_retains_bom_and_snapshot_before_post_and_recovers_after_503(remote, tmp_path, monkeypatch):
    calls, state, vtt_file, request = remote

    def drop_once(url, credential, **kwargs):
        if kwargs.get("payload") is not None:
            snapshots = list((tmp_path / "config").rglob("*.asset-transcript.json"))
            assert len(snapshots) == 1
            assert json.loads(snapshots[0].read_text())["text"] == TEXT
            calls.append((url, kwargs))
            return 503, {"error": {"code": "cloud_unavailable", "message": "try again"}}
        return request(url, credential, **kwargs)

    monkeypatch.setattr(cloud, "_request", drop_once)
    first = invoke_tx("import", ASSET, "--captions", str(vtt_file))
    assert first.exit_code == 1
    first_body = json.loads(first.output)
    assert first_body["import_outcome"] == "unknown"
    saved_key = first_body["idempotency_key"]
    assert saved_key

    monkeypatch.setattr(cloud, "_request", request)
    state["import_body"]["replayed"] = True
    second = invoke_tx("import", ASSET, "--captions", str(vtt_file))
    assert second.exit_code == 0, second.output
    assert json.loads(second.output)["replayed"] is True
    assert calls[-1][0] == f"https://service.invalid/api/v1/assets/{ASSET}/transcripts"
    assert calls[-1][1]["key"] == saved_key
    assert calls[-1][1]["payload"] == {"format": "vtt", "text": TEXT}


def test_asset_binding_import_and_input_validation(remote, tmp_path):
    calls, state, vtt_file, _ = remote
    state["import_body"]["transcript"] = _transcript_meta(
        source_asset=SRT_ASSET, fmt="srt", storage_mode="r2", size_bytes=3_000_000
    )

    res = invoke_tx("import", ASSET, "--transcript-asset-id", SRT_ASSET, "--idempotency-key", "bind-1")
    assert res.exit_code == 0, res.output
    assert calls[-1][1]["payload"] == {"transcript_asset_id": SRT_ASSET}
    assert calls[-1][1]["key"] == "bind-1"

    # Reject neither, both, oversized (>1 MiB), invalid UTF-8, or plain TXT before contacting service
    calls.clear()
    assert invoke_tx("import", ASSET).exit_code == 1
    assert invoke_tx("import", ASSET, "--captions", str(vtt_file), "--transcript-asset-id", SRT_ASSET).exit_code == 1

    oversized = tmp_path / "huge.srt"
    oversized.write_bytes(b"a" * (1_048_576 + 1))
    big_res = invoke_tx("import", ASSET, "--captions", str(oversized))
    assert big_res.exit_code == 1
    assert json.loads(big_res.output)["error"]["code"] == "request_too_large"

    latin1 = tmp_path / "latin1.srt"
    latin1.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\ncaf\xe9\n")
    assert invoke_tx("import", ASSET, "--captions", str(latin1)).exit_code == 1

    txt = tmp_path / "notes.txt"
    txt.write_text("plain text")
    assert invoke_tx("import", ASSET, "--captions", str(txt)).exit_code == 1
    assert calls == []


def test_list_and_show_inline_and_large_stream_download(remote, tmp_path, monkeypatch):
    calls, state, _, _ = remote

    listed = invoke_tx("list", ASSET, "--limit", "5", "--cursor", "Mg")
    assert listed.exit_code == 0, listed.output
    assert json.loads(listed.output)["next_cursor"] == "MQ"
    assert calls[-1][0].endswith(f"/api/v1/assets/{ASSET}/transcripts?limit=5&cursor=Mg")

    # Inline show verifies SHA-256 and preserves BOM
    shown = invoke_tx("show", ASSET, VER)
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.output)["text"] == TEXT
    assert calls[-1][1]["max_response_bytes"] == cloud_asset_transcripts.MAX_JSON_READ_BYTES

    # >2 MiB transcript omits text inline and streams + verifies exact bytes with --out
    big_bytes = b"1\n00:00:01,000 --> 00:00:02,000\n" + (b"x" * 2_200_000) + b"\n"
    big_sha = hashlib.sha256(big_bytes).hexdigest()
    state["show_body"] = {
        "contract_version": "asset-transcripts-v1",
        "association": {"asset_id": ASSET, "transcript_version_id": VER},
        "transcript": _transcript_meta(
            source_asset=SRT_ASSET, fmt="srt", storage_mode="r2", size_bytes=len(big_bytes), sha256=big_sha
        ),
        "text": None,
        "text_omitted_reason": "exceeds_inline_response_limit",
        "download_path": f"/api/v1/assets/{ASSET}/transcripts/{VER}/download",
    }

    omitted = invoke_tx("show", ASSET, VER)
    assert omitted.exit_code == 0, omitted.output
    assert json.loads(omitted.output)["text"] is None

    class FakeResponse:
        status = 200
        headers = {
            "Content-Length": str(len(big_bytes)),
            "X-Moviestar-Transcript-SHA256": big_sha,
        }

        def __init__(self, payload: bytes):
            self._buf = io.BytesIO(payload)

        def read(self, n=-1):
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, req, timeout=120):
            assert req.full_url == f"https://service.invalid/api/v1/assets/{ASSET}/transcripts/{VER}/download"
            return FakeResponse(big_bytes)

    monkeypatch.setattr(cloud_asset_transcripts, "build_opener", lambda *a: FakeOpener())
    out_file = tmp_path / "downloaded.srt"
    dl = invoke_tx("show", ASSET, VER, "--out", str(out_file))
    assert dl.exit_code == 0, dl.output
    assert json.loads(dl.output)["sha256"] == big_sha
    assert out_file.read_bytes() == big_bytes

    # Refuses to overwrite existing --out file
    again = invoke_tx("show", ASSET, VER, "--out", str(out_file))
    assert again.exit_code == 1
    assert json.loads(again.output)["error"]["code"] == "destination_exists"


def test_cloud_find_forwards_local_parity_flags_and_validates_bounds(remote):
    calls, state, _, _ = remote

    res = invoke_find(
        ASSET,
        "downtown transit budget",
        "--exact",
        "--from",
        "0:00:00.200",
        "--to",
        "1:00",
        "--limit",
        "10",
        "--context",
        "2",
        "--include-low-score",
        "--transcript-version-id",
        VER,
        "--source",
        "transcript",
    )
    assert res.exit_code == 0, res.output
    body = json.loads(res.output)
    assert body["contract_version"] == "asset-find-v1"
    assert body["transcript"]["matches"][0]["from_ms"] == 200
    assert calls[-1][0] == f"https://service.invalid/api/v1/assets/{ASSET}/find"
    assert calls[-1][1]["payload"] == {
        "query": "downtown transit budget",
        "exact": True,
        "limit": 10,
        "context_cues": 2,
        "include_low_score": True,
        "from_ms": 200,
        "to_ms": 60000,
        "transcript_version_id": VER,
        "sources": ["transcript"],
    }

    # --context-cues alias also works
    res_alias = invoke_find(ASSET, "budget", "--context-cues", "1")
    assert res_alias.exit_code == 0, res_alias.output
    assert calls[-1][1]["payload"]["context_cues"] == 1

    # Invalid window (--to <= --from), overflow timecodes, or empty query rejected locally before HTTP
    calls.clear()
    assert invoke_find(ASSET, "   ").exit_code == 1
    assert invoke_find(ASSET, "budget", "--from", "10", "--to", "5").exit_code == 1
    assert invoke_find(ASSET, "budget", "--transcript-version-id", "not-a-uuid").exit_code == 1
    for flag in ("--from", "--to"):
        overflow = invoke_find(ASSET, "budget", flag, "1e308")
        assert overflow.exit_code == 1
        assert json.loads(overflow.output)["error"]["code"] == "invalid_request"
    assert calls == []

    # Honest no_transcript exits 0 with structured envelope
    state["find_body"] = {
        **state["find_body"],
        "transcript": {"status": "no_transcript", "transcript_version_id": None, "matches": []},
    }
    no_tx = invoke_find(ASSET, "budget")
    assert no_tx.exit_code == 0, no_tx.output
    assert json.loads(no_tx.output)["transcript"]["status"] == "no_transcript"


def test_cloud_capabilities_projects_asset_transcripts_and_asset_find(remote):
    res = CliRunner().invoke(cli, ["cloud", "capabilities"])
    assert res.exit_code == 0, res.output
    caps = json.loads(res.output)
    assert caps["asset_transcripts"]["contract_version"] == "asset-transcripts-v1"
    assert caps["asset_find"]["contract_version"] == "asset-find-v1"


def test_download_http_error_does_not_leave_partial_file(remote, tmp_path, monkeypatch):
    _, state, _, _ = remote
    big_bytes = b"x" * 2_200_000
    state["show_body"] = {
        "contract_version": "asset-transcripts-v1",
        "association": {"asset_id": ASSET, "transcript_version_id": VER},
        "transcript": _transcript_meta(
            source_asset=SRT_ASSET,
            fmt="srt",
            storage_mode="r2",
            size_bytes=len(big_bytes),
            sha256=hashlib.sha256(big_bytes).hexdigest(),
        ),
        "text": None,
        "text_omitted_reason": "exceeds_inline_response_limit",
        "download_path": f"/api/v1/assets/{ASSET}/transcripts/{VER}/download",
    }

    class FailingOpener:
        def open(self, req, timeout=120):
            raise HTTPError(
                req.full_url,
                404,
                "Not Found",
                {},
                io.BytesIO(json.dumps({"error": {"code": "not_found", "message": "gone"}}).encode()),
            )

    monkeypatch.setattr(cloud_asset_transcripts, "build_opener", lambda *a: FailingOpener())
    out_file = tmp_path / "never-created.srt"
    res = invoke_tx("show", ASSET, VER, "--out", str(out_file))
    assert res.exit_code == 1
    assert json.loads(res.output)["error"]["code"] == "not_found"
    assert not out_file.exists()


def _fake_http_response(payload: bytes, status: int = 200):
    class _Resp:
        def __init__(self):
            self.status = status
            self._buf = io.BytesIO(payload)

        def read(self, n=-1):
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return _Resp()


def _capabilities_bytes() -> bytes:
    return json.dumps(
        {
            "contract_version": "m33.3-personal-projects-1",
            "project_access": "owner_only",
            "operations": ["projects:read"],
            "asset_transcripts": {
                "contract_version": "asset-transcripts-v1",
                "available": True,
                "imports_enabled": True,
                "asset_binding_enabled": True,
            },
            "asset_find": {
                "contract_version": "asset-find-v1",
                "available": True,
                "metered": False,
            },
        }
    ).encode("utf-8")


def test_inline_import_serializes_non_ascii_captions_as_utf8_json(monkeypatch, tmp_path):
    monkeypatch.setenv("MOVIESTAR_ACCOUNT_STATE", str(tmp_path / "config/account.json"))
    monkeypatch.setattr(
        cloud,
        "_connection",
        lambda _: ("https://service.invalid/api/v1/account/cloud", "mvs_" + "a" * 43),
    )
    cyrillic_vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:05.000\n" + ("Привет мир " * 40_000) + "\n"
    cyrillic_raw = cyrillic_vtt.encode("utf-8")
    assert 700_000 < len(cyrillic_raw) < 1_048_576
    cyrillic_sha = hashlib.sha256(cyrillic_raw).hexdigest()
    vtt_file = tmp_path / "cyrillic.vtt"
    vtt_file.write_bytes(cyrillic_raw)

    captured_requests: list = []

    class FakeOpener:
        def open(self, req, timeout=15):
            captured_requests.append(req)
            if req.full_url.endswith("/capabilities"):
                return _fake_http_response(_capabilities_bytes())
            if req.full_url.endswith("/transcripts"):
                key = req.get_header("Idempotency-key")
                body = {
                    "contract_version": "asset-transcripts-v1",
                    "status": "imported",
                    "association": {"asset_id": ASSET, "transcript_version_id": VER},
                    "transcript": _transcript_meta(
                        size_bytes=len(cyrillic_raw), sha256=cyrillic_sha, fmt="vtt"
                    ),
                    "idempotency_key": key,
                    "replayed": False,
                    "saved_edit_changed": False,
                    "asr_seconds_consumed": 0,
                    "download_path": f"/api/v1/assets/{ASSET}/transcripts/{VER}/download",
                }
                return _fake_http_response(json.dumps(body).encode("utf-8"), status=201)
            raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(cloud, "build_opener", lambda *a: FakeOpener())
    res = invoke_tx("import", ASSET, "--captions", str(vtt_file))
    assert res.exit_code == 0, res.output

    post_req = captured_requests[-1]
    assert post_req.data is not None
    # Raw UTF-8 JSON stays ~800 KiB instead of inflating to >2.2 MiB with \\uXXXX escapes.
    assert len(post_req.data) < 1_000_000
    assert "Привет мир".encode("utf-8") in post_req.data
    assert json.loads(post_req.data.decode("utf-8")) == {"format": "vtt", "text": cyrillic_vtt}


def test_cloud_find_accepts_large_response_and_reports_overflow_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("MOVIESTAR_ACCOUNT_STATE", str(tmp_path / "config/account.json"))
    monkeypatch.setattr(
        cloud,
        "_connection",
        lambda _: ("https://service.invalid/api/v1/account/cloud", "mvs_" + "a" * 43),
    )

    cue_text = "x" * 1_050
    matches = [
        {
            "score": 100,
            "contiguous_match": True,
            "from_ms": i * 1000,
            "to_ms": i * 1000 + 900,
            "time_basis": "source_time",
            "cue_text": cue_text,
            "context_before": [{"from_ms": 0, "to_ms": 100, "text": cue_text} for _ in range(10)],
            "context_after": [{"from_ms": 0, "to_ms": 100, "text": cue_text} for _ in range(10)],
        }
        for i in range(50)
    ]
    large_find_bytes = json.dumps(
        {
            "contract_version": "asset-find-v1",
            "asset_id": ASSET,
            "query": "x",
            "exact": True,
            "time_basis": "source_time",
            "window": {"from_ms": None, "to_ms": None},
            "sources_requested": ["transcript", "ocr"],
            "transcript": {
                "status": "searched",
                "transcript_version_id": VER,
                "matches": matches,
            },
            "ocr": {"status": "not_analyzed", "matches": []},
        }
    ).encode("utf-8")
    assert 1_048_576 < len(large_find_bytes) < cloud_asset_transcripts.FIND_MAX_RESPONSE_BYTES

    class FakeOpener:
        def open(self, req, timeout=15):
            if req.full_url.endswith("/capabilities"):
                return _fake_http_response(_capabilities_bytes())
            if req.full_url.endswith("/find"):
                return _fake_http_response(large_find_bytes)
            raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(cloud, "build_opener", lambda *a: FakeOpener())
    ok = invoke_find(ASSET, "x", "--exact", "--limit", "50", "--context", "10")
    assert ok.exit_code == 0, ok.output
    assert len(json.loads(ok.output)["transcript"]["matches"]) == 50

    # Exceeding FIND_MAX_RESPONSE_BYTES reports an explicit budget error with remediation guidance.
    monkeypatch.setattr(cloud_asset_transcripts, "FIND_MAX_RESPONSE_BYTES", 1_048_576)
    too_big = invoke_find(ASSET, "x", "--exact", "--limit", "50", "--context", "10")
    assert too_big.exit_code == 1
    err = json.loads(too_big.output)["error"]
    assert err["code"] == "response_too_large"
    assert "--context" in err["message"] and "--limit" in err["message"]


def test_cloud_find_verifies_pinned_transcript_version_and_source_status(remote):
    _, state, _, _ = remote
    other_ver = "00000000-0000-4000-8000-000000000299"

    # Pinned version mismatch must fail instead of returning another version's timestamps.
    mismatch = invoke_find(ASSET, "budget", "--transcript-version-id", other_ver)
    assert mismatch.exit_code == 1
    assert json.loads(mismatch.output)["error"]["code"] == "invalid_response"

    # Matching pinned version succeeds (case-insensitive UUID match).
    matched = invoke_find(ASSET, "budget", "--transcript-version-id", VER.upper())
    assert matched.exit_code == 0, matched.output

    # Pinned version with no_transcript response must fail.
    state["find_body"] = {
        **state["find_body"],
        "transcript": {"status": "no_transcript", "transcript_version_id": None, "matches": []},
    }
    pinned_missing = invoke_find(ASSET, "budget", "--transcript-version-id", VER)
    assert pinned_missing.exit_code == 1
    assert json.loads(pinned_missing.output)["error"]["code"] == "invalid_response"

    # OCR-only search accepts transcript.status == "skipped" (with or without pin).
    state["find_body"] = {
        **state["find_body"],
        "transcript": {"status": "skipped", "transcript_version_id": None, "matches": []},
        "ocr": {"status": "not_analyzed", "matches": []},
    }
    assert invoke_find(ASSET, "budget", "--source", "ocr").exit_code == 0
    assert invoke_find(ASSET, "budget", "--source", "ocr", "--transcript-version-id", other_ver).exit_code == 0


def test_malformed_import_receipts_stay_on_recovery_path(remote, tmp_path):
    calls, state, vtt_file, _ = remote

    # Case 1: Inline import receipt omits source_transcript_asset_id.
    bad_inline_meta = _transcript_meta()
    del bad_inline_meta["source_transcript_asset_id"]
    state["import_body"]["transcript"] = bad_inline_meta

    first_inline = invoke_tx("import", ASSET, "--captions", str(vtt_file))
    assert first_inline.exit_code == 1
    inline_err = json.loads(first_inline.output)
    assert inline_err["error"]["code"] == "invalid_response"
    assert inline_err["import_outcome"] == "unknown"
    inline_key = inline_err["idempotency_key"]
    assert inline_key and inline_err["out"]

    # Retrying with a valid receipt reuses the exact pending idempotency key.
    state["import_body"]["transcript"] = _transcript_meta()
    state["import_body"]["replayed"] = True
    retry_inline = invoke_tx("import", ASSET, "--captions", str(vtt_file))
    assert retry_inline.exit_code == 0, retry_inline.output
    assert calls[-1][1]["key"] == inline_key

    # Case 2: Bind import receipt returns source_transcript_asset_id: None.
    state["import_body"]["replayed"] = False
    state["import_body"]["transcript"] = _transcript_meta(
        source_asset=None, fmt="srt", storage_mode="r2", size_bytes=3_000_000
    )
    first_bind = invoke_tx("import", ASSET, "--transcript-asset-id", SRT_ASSET)
    assert first_bind.exit_code == 1
    bind_err = json.loads(first_bind.output)
    assert bind_err["error"]["code"] == "invalid_response"
    assert bind_err["import_outcome"] == "unknown"
    bind_key = bind_err["idempotency_key"]
    assert bind_key

    # Retrying bind reuses the exact pending idempotency key.
    state["import_body"]["transcript"] = _transcript_meta(
        source_asset=SRT_ASSET, fmt="srt", storage_mode="r2", size_bytes=3_000_000
    )
    state["import_body"]["replayed"] = True
    retry_bind = invoke_tx("import", ASSET, "--transcript-asset-id", SRT_ASSET)
    assert retry_bind.exit_code == 0, retry_bind.output
    assert calls[-1][1]["key"] == bind_key


def test_cloud_request_keeps_lone_surrogates_on_structured_error_path_fresh_and_recover(monkeypatch, tmp_path):
    from moviestar import account, cloud_creation_state

    project_id = "00000000-0000-4000-8000-000000000010"
    monkeypatch.setattr(account, "_account_state_path", lambda: tmp_path / "account.json")
    monkeypatch.setattr(cloud_creation_state, "_account_state_path", lambda: tmp_path / "account.json")
    monkeypatch.setattr(
        cloud,
        "_connection",
        lambda _: ("https://service.invalid/api/v1/account/cloud", "mvs_" + "a" * 43),
    )

    # Verify mixed valid UTF-8 + lone surrogate escapes only the surrogate while preserving ordinary UTF-8.
    mixed_bytes = cloud._encode_json_payload({"label": "Привет \ud800 мир"})
    assert "Привет".encode("utf-8") in mixed_bytes
    assert b"\\ud800" in mixed_bytes
    assert json.loads(mixed_bytes.decode("utf-8")) == {"label": "Привет \ud800 мир"}

    edit_caps = json.dumps(
        {
            "contract_version": "m33.3-personal-projects-1",
            "project_access": "owner_only",
            "operations": ["projects:read"],
            "editing": {
                "contract_version": "cloud-editing-v1",
                "read_available": True,
                "validation_available": True,
                "writes_available": True,
                "state_scope": "saved_revisions",
            },
        }
    ).encode("utf-8")
    reject_body = json.dumps(
        {
            "error": {
                "code": "invalid_request",
                "message": "Invalid source_id.",
                "details": {},
                "retryable": False,
            }
        }
    ).encode("utf-8")

    posted: list[bytes] = []

    class FakeOpener:
        def open(self, req, timeout=15):
            if req.full_url.endswith("/capabilities"):
                return _fake_http_response(edit_caps)
            if req.full_url.endswith("/edit/mutations"):
                assert req.data is not None
                posted.append(req.data)
                return _fake_http_response(reject_body, status=400)
            raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(cloud, "build_opener", lambda *a: FakeOpener())

    surrogate_file = tmp_path / "trim-surrogate.json"
    surrogate_file.write_text(
        '{"contract_version":"cloud-editing-v1","expected_base_revision":null,'
        '"operation":{"type":"trim","source_id":"speaker\\ud800","time_space":"source_result","from_ms":1000,"to_ms":4000}}',
        encoding="utf-8",
    )

    # Fresh apply stays on the structured error path instead of raising UnicodeEncodeError.
    fresh = CliRunner().invoke(cli, ["cloud", "edits", "apply", project_id, "--request", str(surrogate_file)])
    assert fresh.exit_code == 1
    fresh_out = json.loads(fresh.output)
    assert fresh_out["error"]["code"] == "invalid_request"
    assert fresh_out["recovery"]["request_retained"] is True
    assert len(posted) == 1
    assert b"speaker\\ud800" in posted[0]

    # Recovering the already-pending surrogate request also stays on the structured error path.
    recovered = CliRunner().invoke(cli, ["cloud", "edits", "apply", project_id, "--recover"])
    assert recovered.exit_code == 1
    rec_out = json.loads(recovered.output)
    assert rec_out["error"]["code"] == "invalid_request"
    assert rec_out["recovery"]["idempotency_key"] == fresh_out["recovery"]["idempotency_key"]
    assert len(posted) == 2
    assert posted[1] == posted[0]
