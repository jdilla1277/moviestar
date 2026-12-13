"""Opt-in dynamic mastering, saved audio_mix.mastering, and audio inspect audition (#10)."""

from decimal import Decimal
import json
from pathlib import Path
import subprocess

import pytest
from click.testing import CliRunner

from moviestar.cli import cli
from moviestar.ffmpeg import normalize_loudness, run_loudness_probe
from moviestar.spec import load_spec, validate_spec
from tests.test_spatial_render import project  # noqa: F401
from tests.test_spatial_video import video_project  # noqa: F401
from tests.test_true_peak_compliance import _video_packet_fingerprint


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _make_peaky_chapters_mp4(path: Path, *, duration: int = 15) -> Path:
    """Synthetic peaky dynamic speech (0-6s) + quiet music chapter (6-12s) + silence (12-15s)."""
    expr = (
        r"lt(t\,6)*(0.07*(sin(2*PI*200*t)+0.5*sin(2*PI*400*t))*gt(sin(2*PI*0.9*t)\,-0.1)"
        r"+0.55*exp(-220*mod(t\,1.1))*sin(2*PI*2500*mod(t\,1.1))*lt(mod(t\,1.1)\,0.02))"
        r"+lt(t\,12)*0.025*(sin(2*PI*330*t)+0.5*sin(2*PI*495*t))"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=10:duration={duration}",
            "-f", "lavfi", "-i", f"aevalsrc={expr}:s=48000:d={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(path),
        ],
        check=True,
    )
    return path


def test_dynamic_mode_reaches_target_on_peaky_speech_and_preserves_chapter_balance(
    tmp_path, loaded_project
):
    source = _make_peaky_chapters_mp4(tmp_path / "peaky_chapters.mp4")
    loaded_project(source, frames=False)

    # Default linear mode stays peak-capped and reports honest miss
    linear_out = tmp_path / "linear.mp4"
    linear = invoke(
        "export", "--out", str(linear_out),
        "--loudness-target", "-14", "--loudness-true-peak", "-1.5",
    )
    lin_env = linear["loudness_normalization"]
    assert lin_env["mode"] == "linear"
    assert lin_env["method"] == "measured_linear_gain"
    assert lin_env["target_met"] is False
    assert lin_env["acceptance_met"] is False

    # Opt-in dynamic mode reaches -14 LUFS and meets encoded true-peak ceiling
    dynamic_out = tmp_path / "dynamic.mp4"
    dynamic = invoke(
        "export", "--out", str(dynamic_out),
        "--loudness-target", "-14", "--loudness-true-peak", "-1.5",
        "--loudness-mode", "dynamic",
    )
    measured, _ = run_loudness_probe(str(dynamic_out), target_lufs=-14.0, true_peak=-1.5)
    dyn_env = dynamic["loudness_normalization"]
    assert dyn_env["mode"] == "dynamic"
    assert dyn_env["method"] == "oversampled_true_peak_limiter"
    assert dyn_env["oversample_rate"] == 192000
    assert dyn_env["limiter_ceiling_dbtp"] == -1.7
    assert dyn_env["passes"] >= 1
    assert dyn_env["measured"]["integrated_lufs"] == measured["integrated_lufs"]
    assert dyn_env["measured"]["true_peak_dbtp"] == measured["true_peak_dbtp"]
    assert abs(measured["integrated_lufs"] - (-14.0)) <= 1.0
    assert Decimal(str(measured["true_peak_dbtp"])) <= Decimal("-1.5") + Decimal("0.1")
    assert dyn_env["target_met"] is True
    assert dyn_env["true_peak_limit_met"] is True
    assert dyn_env["acceptance_met"] is True
    assert not any(
        w["code"] in ("loudness_target_missed", "true_peak_limit_exceeded")
        for w in dynamic.get("warnings", [])
    )

    # Constant pre-limiter drive preserves speech-to-music chapter separation (no pumping)
    speech_probe, _ = run_loudness_probe(str(dynamic_out), start_time=0.0, duration=6.0)
    music_probe, _ = run_loudness_probe(str(dynamic_out), start_time=6.0, duration=6.0)
    separation = speech_probe["integrated_lufs"] - music_probe["integrated_lufs"]
    assert separation >= 6.0, f"Expected chapter separation >= 6.0 LU, got {separation:.2f}"


def test_dynamic_mode_post_trim_catches_aac_square_wave_overshoot(tmp_path, loaded_project):
    source = tmp_path / "square.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=4",
            "-f", "lavfi", "-i", r"aevalsrc=0.4*(2*gt(sin(2*PI*440*t)\,0)-1):s=48000:d=4",
            "-af", "afade=t=in:d=0.02,afade=t=out:st=3.98:d=0.02",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(source),
        ],
        check=True,
    )
    loaded_project(source, frames=False)
    out = tmp_path / "square-dynamic.mp4"
    result = invoke(
        "export", "--out", str(out),
        "--loudness-target", "-5", "--loudness-true-peak", "-1.5",
        "--loudness-mode", "dynamic",
    )
    env = result["loudness_normalization"]
    assert env["mode"] == "dynamic"
    assert env["post_trim_db"] < 0.0
    assert env["true_peak_limit_met"] is True
    assert Decimal(str(env["measured"]["true_peak_dbtp"])) <= Decimal("-1.5") + Decimal("0.1")


def test_dynamic_mode_reports_honest_failure_on_impossible_target_and_silence(
    tmp_path, loaded_project
):
    tone = tmp_path / "tone.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-af", "volume=0.2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(tone),
        ],
        check=True,
    )
    loaded_project(tone, frames=False)

    # -5 LUFS is physically unreachable below a -9.0 dBTP ceiling
    out = tmp_path / "unreachable.mp4"
    res = invoke(
        "export", "--out", str(out),
        "--loudness-target", "-5", "--loudness-true-peak", "-9.0",
        "--loudness-mode", "dynamic",
    )
    env = res["loudness_normalization"]
    assert env["mode"] == "dynamic"
    assert env["target_met"] is False
    assert env["true_peak_limit_met"] is True
    assert env["acceptance_met"] is False
    assert env["limiting_constraint"] == "limiter_ceiling"
    assert any(w["code"] == "loudness_target_missed" for w in res.get("warnings", []))

    # Pure silence stays unmeasurable without amplifying noise
    silent = tmp_path / "silent.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=2",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(silent),
        ],
        check=True,
    )
    info = normalize_loudness(str(silent), target_lufs=-14.0, true_peak_limit=-1.5, mode="dynamic")
    assert info["plan"]["reason"] == "input_unmeasurable"
    assert info["plan"]["gain_db"] is None
    assert info["apply_command"] is None


@pytest.mark.parametrize("composition", [False, True], ids=["source", "scene"])
def test_dynamic_mastering_preserves_encoded_video_packets(
    tmp_path, loaded_project, composition
):
    source = _make_peaky_chapters_mp4(tmp_path / "video_parity.mp4", duration=6)
    loaded_project(source, frames=False)
    if composition:
        invoke(
            "scenes", "set", "--canvas", "160x90",
            "--scene", "main=single", "--slot", "main:main=src_0",
            "--from", "0", "--to", "6",
        )
    artifact = tmp_path / "rendered.mp4"
    invoke("export", "--out", str(artifact))
    before_packets, before_md5 = _video_packet_fingerprint(artifact)
    assert len(before_packets) >= 50

    normalize_loudness(str(artifact), target_lufs=-14.0, true_peak_limit=-1.5, mode="dynamic")
    after_packets, after_md5 = _video_packet_fingerprint(artifact)
    assert after_packets == before_packets
    assert after_md5 == before_md5


def test_saved_mastering_workflow_export_override_bypass_and_undo(tmp_path, loaded_project):
    source = _make_peaky_chapters_mp4(tmp_path / "one_project.mp4", duration=8)
    loaded_project(source, frames=False)
    runner = CliRunner()

    # Initially unset
    initial = invoke("audio", "mastering")
    assert initial["status"] == "audio_mastering"
    assert initial["mastering"] is None
    assert initial["writes_spec"] is False

    # Validation guards
    assert runner.invoke(cli, ["audio", "mastering", "--mode", "dynamic"]).exit_code != 0
    assert runner.invoke(cli, ["audio", "mastering", "--clear", "--target", "-14"]).exit_code != 0
    assert runner.invoke(cli, ["export", "--dry-run", "--loudness-mode", "dynamic"]).exit_code != 0
    assert (
        runner.invoke(
            cli, ["export", "--dry-run", "--no-mastering", "--loudness-target", "-14"]
        ).exit_code
        != 0
    )

    # Dry-run previews without creating or modifying spec.json
    spec_path = Path("moviestar/spec.json")
    spec_before = spec_path.read_bytes() if spec_path.exists() else None
    # Clearing when already unset is a no-op (no spec write, no bogus undo hint)
    noop_clear = invoke("audio", "mastering", "--clear")
    assert noop_clear["status"] == "mastering_unchanged"
    assert noop_clear["writes_spec"] is False
    assert noop_clear["unchanged"] is True
    assert "undo" not in noop_clear["hint"].lower()
    assert (spec_path.read_bytes() if spec_path.exists() else None) == spec_before

    dry_save = invoke(
        "audio", "mastering", "--target", "-14", "--true-peak", "-1.5", "--mode", "dynamic", "--dry-run"
    )
    assert dry_save["dry_run"] is True
    assert dry_save["writes_spec"] is False
    assert dry_save["unchanged"] is False
    assert dry_save["mastering"] == {
        "target_lufs": -14.0,
        "true_peak_dbtp": -1.5,
        "mode": "dynamic",
    }
    assert (spec_path.read_bytes() if spec_path.exists() else None) == spec_before

    # Save mastering settings to spec.json and validate spec
    saved = invoke(
        "audio", "mastering", "--target", "-14", "--true-peak", "-1.5", "--mode", "dynamic"
    )
    assert saved["status"] == "mastering_updated"
    assert saved["writes_spec"] is True
    assert saved["unchanged"] is False
    assert saved["mastering"] == {
        "target_lufs": -14.0,
        "true_peak_dbtp": -1.5,
        "mode": "dynamic",
    }
    # Repeating identical settings is a no-op (no extra write or undo revision)
    spec_after_first_save = spec_path.read_bytes()
    noop_repeat = invoke(
        "audio", "mastering", "--target", "-14", "--true-peak", "-1.5", "--mode", "dynamic"
    )
    assert noop_repeat["status"] == "mastering_unchanged"
    assert noop_repeat["writes_spec"] is False
    assert noop_repeat["unchanged"] is True
    assert "undo" not in noop_repeat["hint"].lower()
    assert spec_path.read_bytes() == spec_after_first_save
    spec = load_spec()
    validate_spec(spec)
    assert spec["audio_mix"]["mastering"] == saved["mastering"]

    # Round-trip through audio dump / audio set preserves audio_mix.mastering
    dumped_path = tmp_path / "audio.json"
    invoke("audio", "dump", "--out", str(dumped_path))
    dumped_doc = json.loads(dumped_path.read_text())
    assert dumped_doc["audio_mix"]["mastering"] == saved["mastering"]
    set_dry = invoke("audio", "set", str(dumped_path), "--dry-run")
    assert set_dry["audio_mix"]["mastering"] == saved["mastering"]

    # Partial update modifies only true_peak_dbtp
    updated = invoke("audio", "mastering", "--true-peak", "-2.0")
    assert updated["mastering"] == {
        "target_lufs": -14.0,
        "true_peak_dbtp": -2.0,
        "mode": "dynamic",
    }

    # Export with zero loudness flags inherits saved mastering automatically
    out_saved = tmp_path / "export-saved.mp4"
    exp_saved = invoke("export", "--out", str(out_saved))
    env_saved = exp_saved["loudness_normalization"]
    assert env_saved["settings_source"] == "project_audio_mix"
    assert env_saved["target_lufs"] == -14.0
    assert env_saved["true_peak_limit_dbtp"] == -2.0
    assert env_saved["mode"] == "dynamic"
    assert env_saved["acceptance_met"] is True

    # Per-run CLI override works without mutating spec.json
    spec_saved_bytes = Path("moviestar/spec.json").read_bytes()
    exp_override = invoke("export", "--dry-run", "--loudness-mode", "linear")
    env_override = exp_override["loudness_normalization"]
    assert env_override["settings_source"] == "project_audio_mix_with_cli_overrides"
    assert env_override["mode"] == "linear"
    assert env_override["target_lufs"] == -14.0
    assert env_override["true_peak_limit_dbtp"] == -2.0
    assert Path("moviestar/spec.json").read_bytes() == spec_saved_bytes

    # --no-mastering bypasses saved mastering for one export
    exp_bypass = invoke("export", "--dry-run", "--no-mastering")
    assert "loudness_normalization" not in exp_bypass

    # Undo restores previous mastering (-1.5), then unsets it completely
    invoke("undo", "--audio")
    assert load_spec()["audio_mix"]["mastering"]["true_peak_dbtp"] == -1.5
    invoke("undo", "--audio")
    assert "mastering" not in load_spec()["audio_mix"]

    # Set again and clear explicitly
    invoke("audio", "mastering", "--target", "-16", "--mode", "linear")
    cleared = invoke("audio", "mastering", "--clear")
    assert cleared["status"] == "mastering_cleared"
    assert cleared["mastering"] is None
    assert "mastering" not in load_spec()["audio_mix"]


def test_audio_inspect_mastering_audition_comparison_and_solo(tmp_path, loaded_project):
    source = _make_peaky_chapters_mp4(tmp_path / "audition.mp4", duration=12)
    loaded_project(source, frames=False)
    invoke("audio", "mastering", "--target", "-14", "--true-peak", "-1.5", "--mode", "dynamic")
    spec_bytes = Path("moviestar/spec.json").read_bytes()

    # Dry-run shows planned mastering without writing output
    dry_wav = tmp_path / "dry.wav"
    dry = invoke(
        "audio", "inspect", "--from", "0", "--to", "6", "--out", str(dry_wav), "--dry-run"
    )
    assert not dry_wav.exists()
    assert dry["mastering"]["mode"] == "dynamic"
    assert dry["mastering"]["status"] == "would_apply"

    # Real audition applies saved whole-program dynamic mastering before cropping
    after_wav = tmp_path / "after.wav"
    after = invoke("audio", "inspect", "--from", "0", "--to", "6", "--out", str(after_wav))
    assert after_wav.exists()
    after_report = after["report"]
    assert after_report["artifact"]["selection"] == "mastered_mix"
    assert after_report["final_mix"]["final_encoded_acceptance"] is None
    m = after_report["mastering"]
    assert m["mode"] == "dynamic"
    assert m["method"] == "oversampled_true_peak_limiter"
    assert m["stage"] == "full_mix_pcm_post_mastering_pre_aac"
    assert m["final_encoded_acceptance"] is None
    assert m["pcm_target_met"] is True
    assert m["pcm_true_peak_limit_met"] is True
    # Section mastered loudness is markedly louder than pre-mastering final_mix
    pre_sec_lufs = after_report["final_mix"]["loudness"]["integrated_lufs"]
    post_sec_lufs = m["section_measured_pcm"]["integrated_lufs"]
    assert post_sec_lufs > pre_sec_lufs + 8.0

    # Before/after audition with --no-mastering matches pre-mastering section
    before_wav = tmp_path / "before.wav"
    before = invoke(
        "audio", "inspect", "--from", "0", "--to", "6", "--no-mastering", "--out", str(before_wav)
    )
    before_report = before["report"]
    assert before_report["artifact"]["selection"] == "combined_mix"
    assert "mastering" not in before_report
    assert before_report["final_mix"]["loudness"]["integrated_lufs"] == pytest.approx(
        pre_sec_lufs, abs=0.05
    )

    # Linear vs dynamic mode override comparison without mutating spec.json
    linear_wav = tmp_path / "linear.wav"
    linear = invoke(
        "audio", "inspect", "--from", "0", "--to", "6",
        "--loudness-mode", "linear", "--out", str(linear_wav),
    )
    assert linear["report"]["mastering"]["mode"] == "linear"
    assert linear["report"]["mastering"]["pcm_target_met"] is False
    assert (
        m["whole_program_measured_pcm"]["integrated_lufs"]
        > linear["report"]["mastering"]["whole_program_measured_pcm"]["integrated_lufs"] + 6.0
    )

    # --solo still isolates the requested layer even when mastering is saved
    solo_wav = tmp_path / "solo.wav"
    solo = invoke(
        "audio", "inspect", "--from", "0", "--to", "6", "--solo", "source", "--out", str(solo_wav)
    )
    assert solo["report"]["artifact"]["selection"] == "solo_layer"
    assert solo["report"]["solo_layer"] == "source"
    # Explicit --loudness-* flags cannot be combined with --solo
    solo_conflict = CliRunner().invoke(
        cli,
        [
            "audio", "inspect", "--from", "0", "--to", "6",
            "--solo", "source", "--loudness-target", "-14", "--loudness-mode", "dynamic",
            "--out", str(tmp_path / "solo_conflict.wav"),
        ],
    )
    assert solo_conflict.exit_code != 0
    assert "--solo cannot be combined" in solo_conflict.output
    assert not (tmp_path / "solo_conflict.wav").exists()
    assert Path("moviestar/spec.json").read_bytes() == spec_bytes


def test_scene_and_spatial_export_forward_dynamic_mode_and_saved_mastering(
    tmp_path, video_project
):
    # Spatial composition dry-run forwards --loudness-mode dynamic
    spatial_dry = invoke(
        "export", "--dry-run",
        "--loudness-target", "-14", "--loudness-true-peak", "-2.0",
        "--loudness-mode", "dynamic",
    )
    assert spatial_dry["mode"] == "spatial_composition"
    env = spatial_dry["loudness_normalization"]
    assert env["mode"] == "dynamic"
    assert env["method"] == "oversampled_true_peak_limiter"
    assert env["true_peak_limit_dbtp"] == -2.0

    # Saved audio_mix.mastering also applies automatically on spatial export
    invoke("audio", "mastering", "--target", "-14", "--true-peak", "-1.8", "--mode", "dynamic")
    spatial_saved = invoke("export", "--dry-run")
    assert spatial_saved["loudness_normalization"]["settings_source"] == "project_audio_mix"
    assert spatial_saved["loudness_normalization"]["mode"] == "dynamic"
    assert spatial_saved["loudness_normalization"]["true_peak_limit_dbtp"] == -1.8


def test_scene_composition_export_with_saved_dynamic_mastering(tmp_path, loaded_project):
    source = _make_peaky_chapters_mp4(tmp_path / "scene_master.mp4", duration=6)
    loaded_project(source, frames=False)
    invoke(
        "scenes", "set", "--canvas", "160x90",
        "--scene", "main=single", "--slot", "main:main=src_0",
        "--from", "0", "--to", "6",
    )
    invoke("audio", "mastering", "--target", "-14", "--true-peak", "-1.5", "--mode", "dynamic")

    out = tmp_path / "scene-mastered.mp4"
    res = invoke("export", "--out", str(out))
    env = res["loudness_normalization"]
    assert env["settings_source"] == "project_audio_mix"
    assert env["mode"] == "dynamic"
    assert env["method"] == "oversampled_true_peak_limiter"
    assert env["target_met"] is True
    assert env["true_peak_limit_met"] is True
    assert env["acceptance_met"] is True


def test_dynamic_mode_handles_quiet_boost_and_large_attenuation_like_linear(
    tmp_path, loaded_project
):
    # Quiet measurable source (~-59 LUFS / -55 dBTP) needing > +44 dB clean boost
    quiet = tmp_path / "quiet.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-af", "volume=-38dB",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(quiet),
        ],
        check=True,
    )
    loaded_project(quiet, frames=False)
    boosted_out = tmp_path / "quiet-dynamic.mp4"
    boosted = invoke(
        "export", "--out", str(boosted_out),
        "--loudness-target", "-14", "--loudness-true-peak", "-1.5",
        "--loudness-mode", "dynamic",
    )
    boost_env = boosted["loudness_normalization"]
    assert boost_env["applied_gain_db"] > 40.0
    assert boost_env["target_met"] is True
    assert boost_env["true_peak_limit_met"] is True
    assert boost_env["acceptance_met"] is True

    # Loud source (~-6 LUFS) needing > 40 dB attenuation down to -50 LUFS
    loud = tmp_path / "loud.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=black:s=160x90:r=10:d=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-af", "volume=12dB",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(loud),
        ],
        check=True,
    )
    loud_dir = tmp_path / "loud_proj"
    loud_dir.mkdir()
    loaded_project(loud, frames=False, cwd=loud_dir)
    atten_out = tmp_path / "loud-attenuated.mp4"
    atten = invoke(
        "export", "--out", str(atten_out),
        "--loudness-target", "-50", "--loudness-true-peak", "-1.5",
        "--loudness-mode", "dynamic",
    )
    atten_env = atten["loudness_normalization"]
    assert atten_env["applied_gain_db"] < -40.0
    assert atten_env["target_met"] is True
    assert atten_env["true_peak_limit_met"] is True
    assert atten_env["acceptance_met"] is True


def test_dynamic_mode_does_not_misattribute_gain_limit_to_limiter_ceiling(
    tmp_path, monkeypatch
):
    from moviestar.cli import _add_loudness_result, _finalize_loudness_normalization

    artifact = tmp_path / "clamped.mp4"
    artifact.write_bytes(b"rendered")
    monkeypatch.setattr(
        "moviestar.cli.normalize_loudness",
        lambda *a, **kw: {
            "pre": {"integrated_lufs": -68.0, "true_peak_dbtp": -63.0, "lra_lu": 0.0},
            "plan": {
                "mode": "dynamic",
                "gain_db": 65.0,
                "post_trim_db": 0.0,
                "limiter_ceiling_dbtp": -1.7,
                "oversample_rate": 192000,
                "passes": 1,
                "gain_clamped": True,
                "limiter_engaged": False,
                "limited_by_true_peak": False,
                "predicted_lufs": None,
                "reason": None,
            },
            "measured": {"integrated_lufs": -7.0, "true_peak_dbtp": -18.0, "lra_lu": 0.0},
            "apply_command": ["ffmpeg", "postpass"],
        },
    )
    result = {}
    _add_loudness_result(result, -5.0, true_peak_limit=-1.5, mode="dynamic")
    _finalize_loudness_normalization(
        "export", result, -5.0, str(artifact), true_peak_limit=-1.5, mode="dynamic"
    )
    env = result["loudness_normalization"]
    assert env["target_met"] is False
    assert env["limiting_constraint"] == "gain_limit"


