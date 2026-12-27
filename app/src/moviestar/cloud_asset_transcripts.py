"""Project-free Cloud asset transcripts and read-only Cloud find."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

import click

from moviestar import cloud as service
from moviestar.account import _CLIENT_MARKER, _NoRedirectHandler
from moviestar.cloud_creation_state import CreationBusy, CreationStateError, _write, creation_request
from moviestar.source_clock import MAX_SOURCE_MS
from moviestar.timecodes import parse_timecode

TRANSCRIPT_CONTRACT = "asset-transcripts-v1"
FIND_CONTRACT = "asset-find-v1"
INLINE_MAX_BYTES = 1_048_576
ASSET_BIND_MAX_BYTES = 33_554_432
INLINE_READ_MAX_BYTES = 2_097_152
MAX_CUES = 250_000
MAX_JSON_READ_BYTES = 5_242_880
FIND_MAX_RESPONSE_BYTES = 8_388_608

_UUID = re.compile(r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$", re.I)
_KEY = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_CURSOR = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


def _fail(code: str, message: str, **extra) -> None:
    click.echo(
        json.dumps(
            {
                "error": {
                    "code": code,
                    "message": message,
                    "details": {},
                    "retryable": code in ("import_unconfirmed", "cloud_unavailable"),
                },
                **extra,
            },
            indent=2,
        )
    )
    raise click.exceptions.Exit(1)


def _service_error(body: dict, **extra) -> None:
    error = body.get("error")
    if isinstance(error, dict) and isinstance(error.get("code"), str) and isinstance(error.get("message"), str):
        out = {**body, **extra} if extra else body
        click.echo(json.dumps(out, indent=2))
        raise click.exceptions.Exit(1)
    _fail("cloud_unavailable", "Service unavailable; retain the original request and key.", **extra)


def _asset_base(command: str, asset_id: str, capability_key: str, expected_contract: str) -> tuple[str, str, str]:
    if not _UUID.fullmatch(asset_id):
        _fail("invalid_request", "Use a ready Cloud video or audio asset UUID.")
    endpoint, credential = service._connection(command)
    status, capability = service._request(endpoint + "/capabilities", credential)
    if status != 200:
        _service_error(capability)
    section = capability.get(capability_key)
    if not isinstance(section, dict) or section.get("contract_version") != expected_contract:
        unavailable_code = (
            "transcript_imports_unavailable" if capability_key == "asset_transcripts" else "unsupported_operation"
        )
        _fail(
            unavailable_code,
            f"This service does not advertise {capability_key} support ({expected_contract}).",
        )
    origin = endpoint.removesuffix("/api/v1/account/cloud")
    return origin, f"{origin}/api/v1/assets/{asset_id.lower()}", credential


def _valid_timing_provenance(value: object, source_kind: str) -> bool:
    if not isinstance(value, dict):
        return False
    if source_kind == "asr":
        return value == {"kind": "word_verified", "word_timing_verified": True}
    return value in (
        {"kind": "cue_interpolated", "word_timing_verified": False},
        {"kind": "inline_with_cue_interpolation", "word_timing_verified": False},
    )


def _valid_metadata(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    source_kind = value.get("source_kind")
    if source_kind not in ("supplied", "asr"):
        return False
    if "source_transcript_asset_id" not in value:
        return False
    src_asset = value["source_transcript_asset_id"]
    if src_asset is not None and (not isinstance(src_asset, str) or not _UUID.fullmatch(src_asset)):
        return False
    if "source_transcript_asset_available" in value and type(value["source_transcript_asset_available"]) is not bool:
        return False
    return (
        isinstance(value.get("id"), str)
        and bool(_UUID.fullmatch(value["id"]))
        and type(value.get("version")) is int
        and value["version"] > 0
        and value.get("format") in ("srt", "vtt")
        and value.get("storage_mode") in ("inline", "r2")
        and isinstance(value.get("sha256"), str)
        and bool(_SHA256.fullmatch(value["sha256"]))
        and type(value.get("size_bytes")) is int
        and 0 < value["size_bytes"] <= ASSET_BIND_MAX_BYTES
        and type(value.get("cue_count")) is int
        and 0 < value["cue_count"] <= MAX_CUES
        and type(value.get("source_duration_ms")) is int
        and 0 < value["source_duration_ms"] <= MAX_SOURCE_MS
        and value.get("time_space") == "source"
        and _valid_timing_provenance(value.get("timing_provenance"), source_kind)
    )


def _exact_response(body: dict, asset_id: str, version_id: str | None = None) -> bool:
    association, transcript = body.get("association"), body.get("transcript")
    if (
        body.get("contract_version") != TRANSCRIPT_CONTRACT
        or not isinstance(association, dict)
        or not _valid_metadata(transcript)
    ):
        return False
    tid = transcript["id"].lower()
    expected_download = f"/api/v1/assets/{asset_id.lower()}/transcripts/{tid}/download"
    return (
        isinstance(association.get("asset_id"), str)
        and association["asset_id"].lower() == asset_id.lower()
        and isinstance(association.get("transcript_version_id"), str)
        and association["transcript_version_id"].lower() == tid
        and (version_id is None or tid == version_id.lower())
        and body.get("download_path") == expected_download
    )


def _download_transcript_bytes(
    origin: str,
    credential: str,
    download_path: str,
    expected_size: int,
    expected_sha256: str,
    destination: Path,
) -> str:
    request = Request(
        origin + download_path,
        headers={
            "Authorization": "Bearer " + credential,
            "x-moviestar-client": _CLIENT_MARKER,
        },
    )
    hasher = hashlib.sha256()
    written = 0
    response = build_opener(_NoRedirectHandler()).open(request, timeout=120)
    with response:
        if response.status != 200:
            raise ValueError("Unexpected download status")
        header_len = response.headers.get("Content-Length")
        if header_len is not None:
            if not header_len.isdigit() or int(header_len) != expected_size:
                raise ValueError("Content-Length mismatch")
        header_sha = response.headers.get("X-Moviestar-Transcript-SHA256")
        if header_sha is not None and header_sha.lower() != expected_sha256.lower():
            raise ValueError("Header SHA-256 mismatch")
        with destination.open("wb") as out_file:
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                written += len(chunk)
                if written > expected_size:
                    raise ValueError("Response exceeded expected transcript size")
                hasher.update(chunk)
                out_file.write(chunk)
    digest = hasher.hexdigest()
    if written != expected_size or digest != expected_sha256.lower():
        raise ValueError("Transcript byte count or SHA-256 mismatch")
    return digest


def register_asset_transcripts(assets) -> None:
    @assets.group("transcripts")
    def transcripts():
        """Attach, list, and read immutable SRT/VTT transcripts on a Cloud asset.

        Works directly on any ready owned video or audio asset_id without creating
        a Project. Supports inline uploads up to 1 MiB (--captions) and server-side
        binding of uploaded .srt/.vtt assets up to 32 MiB (--transcript-asset-id).
        """

    @transcripts.command("import")
    @click.argument("asset_id")
    @click.option(
        "--captions",
        type=click.Path(exists=True, dir_okay=False, path_type=Path),
        help="Local UTF-8 .srt or .vtt file (up to 1 MiB inline; larger files use --transcript-asset-id).",
    )
    @click.option(
        "--transcript-asset-id",
        help="Ready owned Cloud .srt/.vtt asset UUID to bind server-side (up to 32 MiB).",
    )
    @click.option(
        "--idempotency-key",
        help="Optional retry key (1–128 ASCII letters, digits, _ or -). Generated and saved when omitted.",
    )
    def import_transcript(asset_id: str, captions: Path | None, transcript_asset_id: str | None, idempotency_key: str | None):
        """Attach source-time SRT/VTT captions to a ready Cloud video/audio ASSET_ID.

        Provide either --captions FILE (up to 1 MiB) or --transcript-asset-id UUID
        (up to 32 MiB), not both. Saves private retry state before POST so repeating
        the command recovers safely after uncertain replies.
        """
        command = "cloud assets transcripts import"
        if (captions is None) == (transcript_asset_id is None):
            _fail("invalid_request", "Provide exactly one of --captions FILE or --transcript-asset-id UUID.")
        if idempotency_key is not None and not _KEY.fullmatch(idempotency_key):
            _fail("invalid_request", "Use 1–128 ASCII letters, digits, underscores or hyphens for --idempotency-key.")

        fmt: str | None = None
        raw: bytes | None = None
        text: str | None = None
        digest: str | None = None
        bound_id: str | None = None

        if captions is not None:
            fmt = captions.suffix.lower().removeprefix(".")
            if fmt not in ("srt", "vtt"):
                _fail("invalid_transcript", "Use a UTF-8 .srt or .vtt file (TXT and provider JSON are not accepted).")
            try:
                with captions.open("rb") as stream:
                    raw = stream.read(INLINE_MAX_BYTES + 1)
            except OSError:
                _fail("invalid_transcript", "Could not read the caption file.")
            if len(raw) > INLINE_MAX_BYTES:
                _fail(
                    "request_too_large",
                    "Inline --captions files must be at most 1 MiB. Upload larger .srt/.vtt files with 'moviestar cloud assets create' and pass --transcript-asset-id (up to 32 MiB).",
                )
            if len(raw) == 0:
                _fail("invalid_transcript", "Caption file is empty; provide valid UTF-8 SRT or VTT cues.")
            try:
                text = raw.decode("utf-8")  # Strict UTF-8; preserves BOM and CRLF verbatim.
            except UnicodeDecodeError:
                _fail("invalid_transcript", "Caption file must be valid UTF-8.")
            digest = hashlib.sha256(raw).hexdigest()
        else:
            assert transcript_asset_id is not None
            if not _UUID.fullmatch(transcript_asset_id):
                _fail("invalid_request", "Use a valid UUID for --transcript-asset-id.")
            bound_id = transcript_asset_id.lower()

        _, base, credential = _asset_base(command, asset_id, "asset_transcripts", TRANSCRIPT_CONTRACT)
        url = base + "/transcripts"
        asset_norm = asset_id.lower()
        identity = (
            json.dumps(["inline", url, fmt, digest], separators=(",", ":"))
            if bound_id is None
            else json.dumps(["bind", url, bound_id], separators=(",", ":"))
        )
        submitted = False
        snapshot: Path | None = None
        active_key = idempotency_key
        try:
            with creation_request(
                url,
                credential,
                identity,
                idempotency_key,
                recovery_directory="cloud-asset-transcript-requests",
            ) as record:
                active_key = record.key
                if bound_id is None:
                    snapshot = record.path.with_name(
                        record.path.stem
                        + "-"
                        + hashlib.sha256(record.key.encode()).hexdigest()
                        + ".asset-transcript.json"
                    )
                    _write(
                        snapshot,
                        {
                            "asset_id": asset_norm,
                            "format": fmt,
                            "text": text,
                            "idempotency_key": record.key,
                            "sha256": digest,
                        },
                    )
                record.save()
                submitted = True
                payload = {"format": fmt, "text": text} if bound_id is None else {"transcript_asset_id": bound_id}
                status, body = service._request(url, credential, payload=payload, key=record.key, timeout=120)
                if status not in (200, 201):
                    error = body.get("error")
                    if status >= 500 and isinstance(error, dict) and error.get("code") == "transcript_imports_unavailable":
                        _service_error(body, idempotency_key=record.key)
                    if status == 0 or status >= 500:
                        extra = {"import_outcome": "unknown", "idempotency_key": record.key}
                        if snapshot is not None:
                            extra["out"] = str(snapshot)
                        _fail(
                            "import_unconfirmed",
                            "Outcome may be unknown. Retry the same request and idempotency key to recover.",
                            **extra,
                        )
                    rejected = 400 <= status < 500 and not record.recovering
                    if rejected:
                        try:
                            record.resolve()
                        except CreationStateError:
                            pass
                    _service_error(
                        body,
                        import_outcome="rejected" if rejected else "unknown",
                        idempotency_key=record.key,
                    )

                receipt_ok = (
                    _exact_response(body, asset_norm)
                    and body.get("status") == "imported"
                    and body.get("idempotency_key") == record.key
                    and type(body.get("replayed")) is bool
                    and body.get("saved_edit_changed") is False
                    and body.get("asr_seconds_consumed") == 0
                )
                if receipt_ok and bound_id is None:
                    assert raw is not None
                    receipt_ok = (
                        body["transcript"]["sha256"] == digest
                        and body["transcript"]["size_bytes"] == len(raw)
                        and body["transcript"]["format"] == fmt
                        and body["transcript"].get("source_transcript_asset_id") is None
                    )
                elif receipt_ok and bound_id is not None:
                    src_id = body["transcript"].get("source_transcript_asset_id")
                    receipt_ok = isinstance(src_id, str) and src_id.lower() == bound_id

                if not receipt_ok:
                    extra = {"import_outcome": "unknown", "idempotency_key": record.key}
                    if snapshot is not None:
                        extra["out"] = str(snapshot)
                    _fail(
                        "invalid_response",
                        "Import could have succeeded. Retain the same request/key and verify before proceeding.",
                        **extra,
                    )
                record.resolve()
                click.echo(json.dumps(body, indent=2))
        except (CreationStateError, CreationBusy):
            if submitted:
                extra = {"import_outcome": "unknown"}
                if active_key is not None:
                    extra["idempotency_key"] = active_key
                if snapshot is not None:
                    extra["out"] = str(snapshot)
                _fail(
                    "import_unconfirmed",
                    "Could not update local recovery state after submission. Retry the SAME request/key.",
                    **extra,
                )
            _fail(
                "recovery_unavailable",
                "Could not safely retain this request, or another process holds its lock. No new request was submitted.",
            )

    @transcripts.command("list")
    @click.argument("asset_id")
    @click.option("--limit", type=click.IntRange(1, 100), default=20, show_default=True)
    @click.option("--cursor", help="Follow next_cursor unchanged until null.")
    def list_transcripts(asset_id: str, limit: int, cursor: str | None):
        """List attached transcript versions on ASSET_ID, newest first (metadata only)."""
        command = "cloud assets transcripts list"
        if cursor is not None and not _CURSOR.fullmatch(cursor):
            _fail("invalid_request", "Follow next_cursor unchanged.")
        _, base, credential = _asset_base(command, asset_id, "asset_transcripts", TRANSCRIPT_CONTRACT)
        query = urlencode({"limit": limit, **({"cursor": cursor} if cursor is not None else {})})
        status, body = service._request(f"{base}/transcripts?{query}", credential)
        if status != 200:
            _service_error(body)
        items = body.get("items")
        next_cursor = body.get("next_cursor", "missing")
        if (
            body.get("contract_version") != TRANSCRIPT_CONTRACT
            or not isinstance(body.get("asset_id"), str)
            or body["asset_id"].lower() != asset_id.lower()
            or not isinstance(items, list)
            or len(items) > limit
            or any(not _valid_metadata(item) or "text" in item for item in items)
            or not (next_cursor is None or (isinstance(next_cursor, str) and bool(_CURSOR.fullmatch(next_cursor))))
        ):
            _fail("invalid_response", "Service returned invalid transcript metadata. Retain the cursor and retry.")
        click.echo(json.dumps(body, indent=2))

    @transcripts.command("show")
    @click.argument("asset_id")
    @click.argument("transcript_version_id")
    @click.option(
        "--out",
        type=click.Path(path_type=Path),
        help="Optional destination file to stream exact transcript bytes (required for >2 MiB transcripts; never overwrites).",
    )
    def show_transcript(asset_id: str, transcript_version_id: str, out: Path | None):
        """Read one exact transcript version on ASSET_ID (no latest fallback).

        Transcripts up to 2 MiB return text inline as JSON. Larger transcripts return
        text: null with download_path; pass --out FILE to stream and SHA-256-verify
        exact bytes to disk.
        """
        command = "cloud assets transcripts show"
        if not _UUID.fullmatch(transcript_version_id):
            _fail("invalid_request", "Use the exact transcript_version_id UUID from 'cloud assets transcripts list'.")

        destination: Path | None = None
        if out is not None:
            destination = out.expanduser().absolute()
            if os.path.lexists(destination):
                _fail(
                    "destination_exists",
                    "Choose a new --out file; existing files, directories and symlinks are never overwritten.",
                )
            if not destination.parent.is_dir():
                _fail("invalid_destination", "Create the parent directory first, then choose a new --out file.")

        origin, base, credential = _asset_base(command, asset_id, "asset_transcripts", TRANSCRIPT_CONTRACT)
        version_norm = transcript_version_id.lower()
        status, body = service._request(
            f"{base}/transcripts/{version_norm}",
            credential,
            max_response_bytes=MAX_JSON_READ_BYTES,
            timeout=60,
        )
        if status != 200:
            _service_error(body)
        if not _exact_response(body, asset_id, version_norm):
            _fail("invalid_response", "Service did not return the requested exact transcript identity.")

        transcript = body["transcript"]
        text_value = body.get("text")
        omitted_reason = body.get("text_omitted_reason")
        if isinstance(text_value, str):
            encoded = text_value.encode("utf-8")
            if hashlib.sha256(encoded).hexdigest() != transcript["sha256"] or len(encoded) != transcript["size_bytes"]:
                _fail("invalid_response", "Inline transcript text did not match its SHA-256 or byte size.")
        elif text_value is None:
            if omitted_reason != "exceeds_inline_response_limit" or transcript["size_bytes"] <= INLINE_READ_MAX_BYTES:
                _fail("invalid_response", "Service omitted transcript text unexpectedly.")
        else:
            _fail("invalid_response", "Service returned an invalid transcript text field.")

        if destination is None:
            click.echo(json.dumps(body, indent=2))
            return

        try:
            with tempfile.TemporaryDirectory(
                prefix=".moviestar-transcript-",
                dir=destination.parent,
                ignore_cleanup_errors=True,
            ) as folder:
                staged = Path(folder) / "transcript"
                digest = _download_transcript_bytes(
                    origin,
                    credential,
                    body["download_path"],
                    transcript["size_bytes"],
                    transcript["sha256"],
                    staged,
                )
                os.link(staged, destination)
        except FileExistsError:
            _fail("destination_exists", "A destination appeared during transfer. Choose a new --out file.")
        except HTTPError as error:
            with error:
                try:
                    raw_err = error.read(4097)
                    parsed = json.loads(raw_err) if len(raw_err) <= 4096 else {}
                except (HTTPException, OSError, ValueError):
                    parsed = {}
            _service_error(parsed if isinstance(parsed, dict) else {})
        except (URLError, HTTPException, OSError, ValueError):
            _fail(
                "download_incomplete",
                "Could not verify and complete the transcript download. No destination file was created.",
            )

        click.echo(
            json.dumps(
                {
                    "command": command,
                    "status": "downloaded",
                    "asset_id": asset_id.lower(),
                    "transcript_version_id": version_norm,
                    "file": str(destination),
                    "format": transcript["format"],
                    "size_bytes": transcript["size_bytes"],
                    "sha256": digest,
                    "transcript": transcript,
                },
                indent=2,
            )
        )


def register_cloud_find(cloud) -> None:
    @cloud.command("find")
    @click.argument("asset_id")
    @click.argument("query")
    @click.option("--exact", is_flag=True, help="Case-insensitive exact substring match instead of fuzzy.")
    @click.option("--from", "from_tc", help="Start of source-time window: seconds, M:SS, or H:MM:SS.mmm.")
    @click.option("--to", "to_tc", help="End of source-time window: seconds, M:SS, or H:MM:SS.mmm.")
    @click.option("--limit", type=click.IntRange(1, 50), default=5, show_default=True, help="Maximum matches to return.")
    @click.option(
        "--context",
        "--context-cues",
        "context_cues",
        type=click.IntRange(0, 10),
        default=0,
        show_default=True,
        help="Adjacent transcript cues before/after each match.",
    )
    @click.option(
        "--include-low-score",
        is_flag=True,
        help="Return fuzzy matches even below the 70-point warning threshold.",
    )
    @click.option(
        "--transcript-version-id",
        help="Exact transcript version UUID to search (defaults to latest attached version).",
    )
    @click.option(
        "--source",
        "sources",
        type=click.Choice(["transcript", "ocr"]),
        multiple=True,
        help="Limit search sources (repeatable; defaults to transcript and ocr).",
    )
    def cloud_find(
        asset_id: str,
        query: str,
        exact: bool,
        from_tc: str | None,
        to_tc: str | None,
        limit: int,
        context_cues: int,
        include_low_score: bool,
        transcript_version_id: str | None,
        sources: tuple[str, ...],
    ):
        """Search spoken transcript timestamps on a ready Cloud ASSET_ID.

        Read-only, unmetered, synchronous search matching local 'moviestar find'
        semantics. Returned source_time bounds feed directly into 'cloud screenshot',
        'cloud inspect', and 'cloud watch'.
        """
        command = "cloud find"
        trimmed = query.strip()
        if not 1 <= len(trimmed) <= 500:
            _fail("invalid_request", "Provide a non-empty search query of at most 500 characters.")
        if transcript_version_id is not None and not _UUID.fullmatch(transcript_version_id):
            _fail("invalid_request", "Use a valid UUID for --transcript-version-id.")

        from_ms: int | None = None
        to_ms: int | None = None
        try:
            if from_tc is not None:
                start_s = parse_timecode(from_tc)
                if not math.isfinite(start_s):
                    raise ValueError()
                from_ms = round(start_s * 1000)
                if not 0 <= from_ms <= MAX_SOURCE_MS:
                    raise ValueError()
            if to_tc is not None:
                end_s = parse_timecode(to_tc)
                if not math.isfinite(end_s):
                    raise ValueError()
                to_ms = round(end_s * 1000)
                if not 1 <= to_ms <= MAX_SOURCE_MS:
                    raise ValueError()
            if from_ms is not None and to_ms is not None and to_ms <= from_ms:
                raise ValueError()
        except (ValueError, OverflowError):
            _fail(
                "invalid_request",
                "Use valid, increasing source timecodes for --from and --to (seconds, M:SS, or H:MM:SS.mmm).",
            )

        _, base, credential = _asset_base(command, asset_id, "asset_find", FIND_CONTRACT)
        payload: dict[str, object] = {
            "query": trimmed,
            "exact": exact,
            "limit": limit,
            "context_cues": context_cues,
            "include_low_score": include_low_score,
        }
        if from_ms is not None:
            payload["from_ms"] = from_ms
        if to_ms is not None:
            payload["to_ms"] = to_ms
        if transcript_version_id is not None:
            payload["transcript_version_id"] = transcript_version_id.lower()
        if sources:
            payload["sources"] = list(dict.fromkeys(sources))

        status, body = service._request(
            f"{base}/find",
            credential,
            payload=payload,
            max_response_bytes=FIND_MAX_RESPONSE_BYTES,
            timeout=60,
            report_overflow=True,
        )
        if status == 200 and body.get("_response_too_large") is service._RESPONSE_TOO_LARGE:
            _fail(
                "response_too_large",
                f"Cloud find response exceeded the {FIND_MAX_RESPONSE_BYTES // 1_048_576} MiB client limit. "
                "Reduce --context/--context-cues or --limit, or narrow --from/--to, then retry.",
            )
        if status != 200:
            _service_error(body)

        tx = body.get("transcript")
        ocr = body.get("ocr")
        search_transcript = (not sources) or ("transcript" in sources)
        tx_valid = False
        if isinstance(tx, dict) and isinstance(tx.get("matches"), list):
            tx_status = tx.get("status")
            tx_ver = tx.get("transcript_version_id")
            if not search_transcript:
                tx_valid = tx_status == "skipped"
            elif transcript_version_id is not None:
                tx_valid = (
                    tx_status == "searched"
                    and isinstance(tx_ver, str)
                    and tx_ver.lower() == transcript_version_id.lower()
                )
            elif tx_status == "searched":
                tx_valid = isinstance(tx_ver, str) and bool(_UUID.fullmatch(tx_ver))
            elif tx_status == "no_transcript":
                tx_valid = tx_ver is None

        if (
            body.get("contract_version") != FIND_CONTRACT
            or not isinstance(body.get("asset_id"), str)
            or body["asset_id"].lower() != asset_id.lower()
            or body.get("time_basis") != "source_time"
            or not tx_valid
            or not isinstance(ocr, dict)
            or ocr.get("status") not in ("not_analyzed", "searched", "skipped")
            or not isinstance(ocr.get("matches"), list)
        ):
            _fail("invalid_response", "Service returned an incomplete Cloud find response. Retry later.")

        click.echo(json.dumps(body, indent=2))
