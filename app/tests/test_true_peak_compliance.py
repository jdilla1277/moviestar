"""Final encoded true peak is independent of integrated-LUFS success (#99)."""

from decimal import Decimal
import json
import subprocess

import pytest
from click.testing import CliRunner

from moviestar.cli import cli, _add_loudness_result, _finalize_loudness_normalization
from moviestar.ffmpeg import normalize_loudness, run_loudness_probe
from tests.test_spatial_render import project  # noqa: F401
from tests.test_spatial_video import video_project  # noqa: F401


def finalize(tmp_path, monkeypatch, integrated, peak, true_peak_limit=-1.5):
    artifact = tmp_path / "encoded.mp4"
    artifact.write_bytes(b"already rendered artifact")
    metrics = {"integrated_lufs": integrated, "true_peak_dbtp": peak, "lra_lu": 0.0}
    monkeypatch.setattr("moviestar.cli.normalize_loudness", lambda *a, **kw: {
        "pre": {"integrated_lufs": -20.0, "true_peak_dbtp": -8.0, "lra_lu": 0.0},
        "plan": {"gain_db": 6.0, "limited_by_true_peak": False, "reason": None},
        "measured": metrics,
        "apply_command": ["ffmpeg", "postpass"],
    })
    result = {"warnings": [{"code": "existing_warning"}], "warning_count": 1,
              "audio_loudness": {"final_mix": {"loudness": {}}}}
    _add_loudness_result(result, -14.0, true_peak_limit=true_peak_limit)
    _finalize_loudness_normalization(
        "export", result, -14.0, str(artifact), true_peak_limit=true_peak_limit
    )
    assert artifact.read_bytes() == b"already rendered artifact"
    assert result["file_size_bytes"] == artifact.stat().st_size
    assert result["warning_count"] == len(result["warnings"])
    json.dumps(result, allow_nan=False)
    return result


@pytest.mark.parametrize("integrated,peak,lufs_met,peak_met", [
    (-14.0, -1.1, True, False),
    (-16.0, -1.8, False, True),
    (-14.0, -1.8, True, True),
    (-16.0, -1.1, False, False),
])
def test_loudness_and_peak_compliance_are_independent(
    tmp_path, monkeypatch, integrated, peak, lufs_met, peak_met
):
    result = finalize(tmp_path, monkeypatch, integrated, peak)
    env = result["loudness_normalization"]
    assert env["target_met"] is lufs_met  # preserve the existing LUFS contract
    assert env["true_peak_limit_met"] is peak_met
    assert env["acceptance_met"] is (lufs_met and peak_met)
    assert env["true_peak_status"] == ("compliant" if peak_met else "exceeded")
    assert env["true_peak_tolerance_db"] == 0.1
    assert env["true_peak_overshoot_db"] == pytest.approx(max(0, peak + 1.5))
    assert env["measured"]["true_peak_dbtp"] == peak
    assert result["audio_loudness"]["final_mix"]["loudness"]["true_peak_dbtp"] == peak
    codes = [w["code"] for w in result["warnings"]]
    assert codes[0] == "existing_warning"
    assert ("loudness_target_missed" in codes) is not lufs_met
    assert ("true_peak_limit_exceeded" in codes) is not peak_met
    if not peak_met:
        warning = next(w for w in result["warnings"]
                       if w["code"] == "true_peak_limit_exceeded")
        assert warning["measured_true_peak_dbtp"] == peak
        assert warning["true_peak_limit_dbtp"] == -1.5
        assert warning["true_peak_tolerance_db"] == 0.1
        assert warning["overshoot_db"] == pytest.approx(peak + 1.5)


@pytest.mark.parametrize("limit,peak,met", [
    (-1.5, -1.5, True),
    (-1.5, -1.4, True),
    (-1.5, -1.399, False),
    (-1.5, -1.399999999, False),
    (-1.5, -2.0, True),
    # Ceilings where float `limit + 0.1` rounds down by 1 ULP in IEEE-754
    (-0.8, -0.7, True),
    (-0.8, -0.699, False),
    (-0.4, -0.3, True),
    (-4.2, -4.1, True),
    (-6.2, -6.1, True),
    (-8.8, -8.7, True),
])
def test_peak_tolerance_boundary_uses_unrounded_measurement(
    tmp_path, monkeypatch, limit, peak, met
):
    env = finalize(
        tmp_path, monkeypatch, -14.0, peak, true_peak_limit=limit
    )["loudness_normalization"]
    assert env["true_peak_limit_dbtp"] == limit
    assert env["true_peak_limit_met"] is met
    assert env["acceptance_met"] is met


@pytest.mark.parametrize("peak", [None, float("nan"), float("inf"), -float("inf")])
def test_unmeasurable_peak_never_claims_compliance(tmp_path, monkeypatch, peak):
    result = finalize(tmp_path, monkeypatch, -14.0, peak)
    env = result["loudness_normalization"]
    assert env["target_met"] is True
    assert env["true_peak_limit_met"] is None
    assert env["acceptance_met"] is False
    assert env["true_peak_status"] == "unmeasurable"
    assert env["true_peak_overshoot_db"] is None
    assert env["measured"]["true_peak_dbtp"] is None
    codes = [w["code"] for w in result["warnings"]]
    assert "true_peak_unmeasurable" in codes
    assert "true_peak_limit_exceeded" not in codes


@pytest.mark.parametrize("integrated", [None, float("nan"), -float("inf")])
def test_unmeasurable_loudness_does_not_hide_valid_peak(tmp_path, monkeypatch, integrated):
    result = finalize(tmp_path, monkeypatch, integrated, -1.1)
    env = result["loudness_normalization"]
    assert env["target_met"] is False
    assert env["delta_lu"] is None
    assert env["measured"]["integrated_lufs"] is None
    assert env["true_peak_limit_met"] is False
    assert env["acceptance_met"] is False


def test_dry_run_does_not_claim_peak_was_measured():
    result = {}
    _add_loudness_result(result, -14.0, dry_run=True)
    env = result["loudness_normalization"]
    assert env["true_peak_status"] == "not_measured"
    assert env["true_peak_limit_met"] is None
    assert env["true_peak_overshoot_db"] is None
    assert env["acceptance_met"] is None
    assert env["measured"] is None
    assert "target_met" not in env
    assert "warnings" not in result


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize("composition", [False, True], ids=["source", "scene"])
def test_export_peak_report_matches_finished_aac_artifact(
    tmp_path, loaded_project, composition
):
    source = tmp_path / "square.mp4"
    # Abrupt square-wave edges stress AAC round trips. Choose the target from
    # an unnormalized render's measured headroom so LUFS remains achievable.
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
        "color=black:s=160x120:r=30:d=3", "-f", "lavfi", "-i",
        "aevalsrc=0.5*sgn(sin(2*PI*330*t)):s=48000:d=3",
        "-c:v", "mpeg4", "-q:v", "5", "-c:a", "aac",
        "-b:a", "192k", "-shortest", str(source),
    ], check=True)
    loaded_project(source, frames=False)
    if composition:
        invoke("scenes", "set", "--canvas", "160x120", "--scene", "test=single",
               "--slot", "test:main=src_0", "--from", "0", "--to", "3")
    spec = tmp_path / "moviestar" / "spec.json"
    before = spec.read_bytes() if spec.exists() else None
    base = tmp_path / "base.mp4"
    invoke("export", "--out", str(base))
    pre, _ = run_loudness_probe(str(base))
    target = round(pre["integrated_lufs"] - 1.5 - pre["true_peak_dbtp"], 2)
    out = tmp_path / "normalized.mp4"
    result = invoke("export", "--out", str(out), "--loudness-target", str(target),
                    "--loudness-report")
    # Probe the delivered artifact again, independently of the JSON result.
    measured, _ = run_loudness_probe(str(out))
    assert abs(measured["integrated_lufs"] - target) <= 1.0
    peak_met = measured["true_peak_dbtp"] <= -1.4
    env = result["loudness_normalization"]
    assert env["target_met"] is True
    assert env["true_peak_limit_met"] is peak_met
    assert env["acceptance_met"] is peak_met
    assert env["true_peak_status"] == ("compliant" if peak_met else "exceeded")
    assert env["measured"]["true_peak_dbtp"] == measured["true_peak_dbtp"]
    assert result["audio_loudness"]["final_mix"]["loudness"]["true_peak_dbtp"] == measured["true_peak_dbtp"]
    warnings = result.get("warnings", [])
    exceeded = [w for w in warnings if w["code"] == "true_peak_limit_exceeded"]
    assert bool(exceeded) is not peak_met
    if exceeded:
        assert exceeded[0]["measured_true_peak_dbtp"] == measured["true_peak_dbtp"]
    assert not any(w["code"] == "loudness_target_missed" for w in warnings)
    assert result["file_size_bytes"] == out.stat().st_size
    assert (spec.read_bytes() if spec.exists() else None) == before
    json.dumps(result, allow_nan=False)


def test_silent_encoded_audio_reports_unknown_peak(tmp_path, loaded_project):
    source = tmp_path / "silence.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
        "color=black:s=160x120:r=30:d=1", "-f", "lavfi", "-i",
        "anullsrc=r=48000:cl=mono", "-t", "1", "-c:v", "mpeg4",
        "-q:v", "5", "-c:a", "aac", str(source),
    ], check=True)
    loaded_project(source, frames=False)
    result = invoke("export", "--out", str(tmp_path / "silent-out.mp4"),
                    "--loudness-target", "-14")
    env = result["loudness_normalization"]
    assert env["target_met"] is False
    assert env["true_peak_limit_met"] is None
    assert env["true_peak_status"] == "unmeasurable"
    assert env["measured"]["true_peak_dbtp"] is None
    assert env["limiting_constraint"] == "input_unmeasurable"
    json.dumps(result, allow_nan=False)


def test_real_aac_roundtrip_warns_even_when_lufs_is_met(tmp_path):
    # Normalize an actual encoded artifact. Unlike a source export, this
    # isolates the final AAC pass from earlier, encoder-dependent generations.
    artifact = tmp_path / "square.m4a"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
        "aevalsrc=0.5*sgn(sin(2*PI*330*t)):s=48000:d=3",
        "-c:a", "aac", "-b:a", "192k", str(artifact),
    ], check=True)
    pre, _ = run_loudness_probe(str(artifact))
    target = round(pre["integrated_lufs"] - 1.5 - pre["true_peak_dbtp"], 2)
    result = {}
    _add_loudness_result(result, target)
    _finalize_loudness_normalization("export", result, target, str(artifact))
    measured, _ = run_loudness_probe(str(artifact))
    assert abs(measured["integrated_lufs"] - target) <= 1.0
    assert measured["true_peak_dbtp"] > -1.4
    env = result["loudness_normalization"]
    assert env["target_met"] is True
    assert env["true_peak_limit_met"] is False
    assert env["acceptance_met"] is False
    assert env["true_peak_status"] == "exceeded"
    assert env["measured"]["true_peak_dbtp"] == measured["true_peak_dbtp"]
    warning = next(w for w in result["warnings"] if w["code"] == "true_peak_limit_exceeded")
    assert warning["measured_true_peak_dbtp"] == measured["true_peak_dbtp"]
    assert result["file_size_bytes"] == artifact.stat().st_size


def _video_packet_fingerprint(path) -> tuple[list[dict], str]:
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_packets", "-show_entries",
            "packet=pts,dts,duration,size,flags", "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    packets = json.loads(probe.stdout)["packets"]
    md5 = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(path),
            "-map", "0:v:0", "-c:v", "copy", "-f", "framemd5", "-",
        ],
        capture_output=True, text=True, check=True,
    )
    return packets, md5.stdout


def test_loudness_true_peak_option_validation_and_propagation(tmp_path, loaded_project):
    source = tmp_path / "tone.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
        "color=black:s=160x120:r=10:d=3", "-f", "lavfi", "-i",
        "sine=frequency=440:sample_rate=48000:duration=3",
        "-af", "volume=0.2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(source),
    ], check=True)
    loaded_project(source, frames=False)
    runner = CliRunner()

    # --loudness-true-peak without --loudness-target fails cleanly
    missing_target = runner.invoke(cli, ["export", "--dry-run", "--loudness-true-peak", "-2.0"])
    assert missing_target.exit_code != 0
    assert "--loudness-true-peak requires --loudness-target" in missing_target.output

    # Out-of-range and non-finite true-peak values fail cleanly
    for bad in ("-9.5", "0.5", "nan"):
        res = runner.invoke(
            cli,
            ["export", "--dry-run", "--loudness-target", "-18", "--loudness-true-peak", bad],
        )
        assert res.exit_code != 0

    # Dry-run propagates custom ceiling with acceptance_met: None
    dry = invoke("export", "--dry-run", "--loudness-target", "-18", "--loudness-true-peak", "-2.5")
    dry_env = dry["loudness_normalization"]
    assert dry_env["true_peak_limit_dbtp"] == -2.5
    assert dry_env["acceptance_met"] is None

    # Real export enforces custom ceiling and reports independent + combined acceptance
    out = tmp_path / "custom-tp.mp4"
    real = invoke(
        "export", "--out", str(out),
        "--loudness-target", "-18", "--loudness-true-peak", "-2.5",
    )
    measured, _ = run_loudness_probe(str(out), target_lufs=-18.0, true_peak=-2.5)
    env = real["loudness_normalization"]
    assert env["true_peak_limit_dbtp"] == -2.5
    assert env["measured"]["true_peak_dbtp"] == measured["true_peak_dbtp"]
    assert env["target_met"] is True
    assert env["true_peak_limit_met"] is (
        Decimal(str(measured["true_peak_dbtp"])) <= Decimal("-2.5") + Decimal("0.1")
    )
    assert env["acceptance_met"] is (env["target_met"] and env["true_peak_limit_met"] is True)

    # Scene composition export also forwards non-default --loudness-true-peak
    invoke(
        "scenes", "set", "--canvas", "160x90",
        "--scene", "main=single", "--slot", "main:main=src_0",
        "--from", "0", "--to", "3",
    )
    scene_dry = invoke(
        "export", "--dry-run", "--loudness-target", "-18", "--loudness-true-peak", "-2.5",
    )
    assert scene_dry["loudness_normalization"]["true_peak_limit_dbtp"] == -2.5
    assert scene_dry["loudness_normalization"]["acceptance_met"] is None

    scene_out = tmp_path / "scene-custom-tp.mp4"
    scene_real = invoke(
        "export", "--out", str(scene_out),
        "--loudness-target", "-18", "--loudness-true-peak", "-2.5",
    )
    scene_measured, _ = run_loudness_probe(str(scene_out), target_lufs=-18.0, true_peak=-2.5)
    scene_env = scene_real["loudness_normalization"]
    assert scene_env["true_peak_limit_dbtp"] == -2.5
    assert scene_env["measured"]["true_peak_dbtp"] == scene_measured["true_peak_dbtp"]
    assert scene_env["target_met"] is True
    assert scene_env["true_peak_limit_met"] is (
        Decimal(str(scene_measured["true_peak_dbtp"])) <= Decimal("-2.5") + Decimal("0.1")
    )
    assert scene_env["acceptance_met"] is (
        scene_env["target_met"] and scene_env["true_peak_limit_met"] is True
    )


def test_spatial_export_forwards_custom_loudness_true_peak(video_project):
    dry = invoke(
        "export", "--dry-run", "--loudness-target", "-18", "--loudness-true-peak", "-2.5",
    )
    assert dry["mode"] == "spatial_composition"
    env = dry["loudness_normalization"]
    assert env["true_peak_limit_dbtp"] == -2.5
    assert env["acceptance_met"] is None


@pytest.mark.parametrize("composition", [False, True], ids=["source", "scene"])
def test_loudness_postpass_preserves_encoded_video_packets(tmp_path, loaded_project, composition):
    source = tmp_path / "video.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=160x90:rate=10:duration=4", "-f", "lavfi", "-i",
        "sine=frequency=440:sample_rate=48000:duration=4",
        "-af", "volume=0.15",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(source),
    ], check=True)
    loaded_project(source, frames=False)
    if composition:
        invoke(
            "scenes", "set", "--canvas", "160x90",
            "--scene", "main=single", "--slot", "main:main=src_0",
            "--from", "0", "--to", "4",
        )
    artifact = tmp_path / "rendered.mp4"
    invoke("export", "--out", str(artifact))
    before_packets, before_md5 = _video_packet_fingerprint(artifact)
    assert len(before_packets) >= 35

    normalize_loudness(str(artifact), target_lufs=-18.0, true_peak_limit=-1.5)
    after_packets, after_md5 = _video_packet_fingerprint(artifact)
    assert after_packets == before_packets
    assert after_md5 == before_md5


def test_dynamic_speech_baseline_linear_cap_and_independent_aac_check(tmp_path, loaded_project):
    # Synthetic peaky dynamic speech + quiet music bed + music-only chapter (#10 baseline).
    # Linear gain is peak-limited far below -16 LUFS and must report honest failure + independent AAC metrics.
    source = tmp_path / "peaky_chapters.mp4"
    expr = (
        r"lt(t\,6)*(0.07*(sin(2*PI*200*t)+0.5*sin(2*PI*400*t))*gt(sin(2*PI*0.9*t)\,-0.1)"
        r"+0.55*exp(-220*mod(t\,1.1))*sin(2*PI*2500*mod(t\,1.1))*lt(mod(t\,1.1)\,0.02))"
        r"+0.025*(sin(2*PI*330*t)+0.5*sin(2*PI*495*t))"
    )
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
        "color=black:s=160x90:r=10:d=12", "-f", "lavfi", "-i",
        f"aevalsrc={expr}:s=48000:d=12",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(source),
    ], check=True)
    loaded_project(source, frames=False)
    out = tmp_path / "linear-peaky.mp4"
    result = invoke(
        "export", "--out", str(out),
        "--loudness-target", "-16", "--loudness-true-peak", "-1.5",
    )
    measured, _ = run_loudness_probe(str(out), target_lufs=-16.0, true_peak=-1.5)
    env = result["loudness_normalization"]
    assert env["method"] == "measured_linear_gain"
    assert env["gain_limited_by_true_peak"] is True
    assert env["target_met"] is False
    assert env["acceptance_met"] is False
    assert env["limiting_constraint"] == "true_peak_limit"
    assert env["measured"]["integrated_lufs"] == measured["integrated_lufs"]
    assert env["measured"]["true_peak_dbtp"] == measured["true_peak_dbtp"]
    assert any(w["code"] == "loudness_target_missed" for w in result.get("warnings", []))
