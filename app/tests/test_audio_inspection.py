"""Real audio-only inspection, with independent decoded-signal checks."""
import copy
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest
from click.testing import CliRunner

from moviestar.cli import cli
from moviestar.project import load_project
from moviestar.spec import load_spec


def invoke(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def decode(path):
    return np.frombuffer(subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
        "-ar", "48000", "-ac", "2", "-f", "f32le", "-",
    ]), dtype="<f4").reshape(-1, 2)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    root = tmp_path_factory.mktemp("audio-inspection-originals")
    source, narration = root / "source.mp4", root / "narration.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
        "color=black:s=64x64:r=10:d=20", "-f", "lavfi", "-i",
        r"aevalsrc=if(lt(t\,5)\,0\,0.05*sin(2*PI*440*t)*(0.5+0.025*t)):s=48000:d=20", "-c:v", "libx264",
        "-c:a", "aac", "-b:a", "192k", str(source)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
        "aevalsrc=0.15*sin(2*PI*990*t)*(0.5+0.04*t):s=48000:d=8",
        "-c:a", "pcm_f32le", str(narration)], check=True)
    return source, narration


@pytest.fixture()
def project(media, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    invoke("load", str(media[0]), "--as", "speaker", "--no-transcribe", "--no-frames")
    invoke("audio", "add", str(media[1]), "--as", "narration", "--kind", "voiceover",
           "--at", "10", "--from", "2", "--to", "8", "--gain-db", "-6",
           "--fade-in", ".25", "--fade-out", ".25")
    return tmp_path


def test_cli_inspects_real_mix_without_picture_render_and_preserves_spec(project, media):
    before = (project / "moviestar/spec.json").read_bytes()
    result = invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "section.wav")
    actual = decode(project / "section.wav")
    voice = decode(media[1])[4*48000:6*48000] * 10**(-6/20)
    source = decode(media[0])[12*48000:14*48000]
    assert actual.shape == (96000, 2)
    assert np.max(np.abs(actual - source - voice)) < 1e-5
    assert (project / "moviestar/spec.json").read_bytes() == before
    assert result["status"] == "succeeded"
    assert result["effects"] == {"saved_revisions": 0, "video_renders": 0, "local_executions": 1}
    report = result["report"]
    assert report["layers"][1]["source_ranges_ms"] == [[4000, 6000]]
    assert report["final_mix"]["stage"] == "post_limiter_pcm_pre_mastering"
    assert report["final_mix"]["final_encoded_acceptance"] is None
    assert "AAC" in report["final_mix"]["note"]
    assert report["final_mix"]["limiter_ceiling_dbfs"] == -.5
    assert report["processing_context"]["processing_bounds_ms"] == [0, 20000]
    assert report["processing_context"]["strategy"] == "full_audio_then_crop"
    assert report["artifact"]["sample_count"] == 96000
    assert report["execution"]["runtime_sha256"]
    assert report["cost"]["processing_ms"] >= 0
    assert "revision_id" not in result and "job" not in result


@pytest.mark.parametrize("start,end", [(10, 10.2), (15.8, 16), (9.9, 10.3)])
def test_placed_track_fades_keep_original_phase(project, media, start, end):
    invoke("audio", "source", "--mute")
    invoke("audio", "inspect", "--from", str(start), "--to", str(end), "--out", "fade.wav")
    actual = decode(project / "fade.wav")
    clock = np.arange(round(start*48000), round(end*48000)) / 48000
    expected = np.zeros_like(actual)
    active = (clock >= 10) & (clock < 16)
    source = decode(media[1])
    indexes = np.rint((clock[active]-10+2)*48000).astype(int)
    envelope = np.clip((clock[active]-10)/.25, 0, 1) * np.clip((16-clock[active])/.25, 0, 1)
    expected[active] = source[indexes] * (10**(-6/20)*envelope[:, None])
    assert np.max(np.abs(actual-expected)) < 1e-5


def test_dry_run_does_not_create_files_or_measure_audio(project):
    before = {str(p): p.read_bytes() for p in project.rglob("*") if p.is_file()}
    result = invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "planned.wav", "--dry-run")
    assert result["status"] == "would_process"
    assert result["measurements"] is None
    assert result["effects"]["local_executions"] == 0
    assert before == {str(p): p.read_bytes() for p in project.rglob("*") if p.is_file()}


def test_mute_and_undo_change_fingerprint_without_history_or_cache(project):
    first = invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "before.wav")
    invoke("audio", "source", "--mute")
    second = invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "muted.wav")
    assert first["state"]["spec_sha256"] != second["state"]["spec_sha256"]
    assert second["report"]["layers"][0]["excluded_reason"] == "muted"
    invoke("undo", "--audio")
    third = invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "undone.wav")
    assert np.array_equal(decode(project / "before.wav"), decode(project / "undone.wav"))
    assert third["effects"]["local_executions"] == 1


def test_invalid_window_missing_input_and_existing_output_fail_without_publish(project, media):
    output = project / "existing.wav"
    output.write_bytes(b"keep this")
    for args in (["--from", "14", "--to", "12", "--out", "bad.wav"],
                 ["--from", "12", "--to", "21", "--out", "bad.wav"],
                 ["--from", "12", "--to", "14", "--out", str(output)]):
        result = CliRunner().invoke(cli, ["audio", "inspect", *args])
        assert result.exit_code != 0
    assert output.read_bytes() == b"keep this"
    assert not (project / "bad.wav").exists()
    from moviestar.audio_inspection import inspect_audio
    spec = copy.deepcopy(load_spec(project))
    spec["audio_mix"]["tracks"][0]["path"] = str(project / "missing.wav")
    with pytest.raises(ValueError):
        inspect_audio(load_project(project), spec, project, 12, 14, project / "missing-result.wav")
    assert not (project / "missing-result.wav").exists()


def test_shared_engine_rejects_unsupported_mix_before_outputs(project, media):
    from moviestar.audio_inspection import inspect_audio
    invoke("load", str(media[0]), "--add", "--as", "second", "--no-transcribe", "--no-frames")
    with pytest.raises(ValueError, match="unsupported_audio_profile"):
        inspect_audio(load_project(project), load_spec(project), project, 1, 3, project / "unsupported.wav")
    assert not (project / "unsupported.wav").exists()


def test_cli_unsupported_mix_has_code_and_preserves_authored_effects(tmp_path, media, monkeypatch):
    monkeypatch.chdir(tmp_path)
    invoke("load", str(media[0]), str(media[0]), "--as", "speaker", "--as", "second", "--no-transcribe", "--no-frames")
    invoke("concat", "--segment", "speaker", "--from", "0", "--to", "5", "--segment", "second", "--from", "0", "--to", "5")
    invoke("audio", "add", str(media[1]), "--as", "narration", "--kind", "voiceover",
           "--at", "1", "--from", "0", "--to", "3", "--gain-db", "-6")
    before = Path("moviestar/spec.json").read_bytes()
    result = CliRunner().invoke(cli, ["audio", "inspect", "--from", "1", "--to", "3", "--out", "multi.wav"])
    assert result.exit_code == 1
    value = json.loads(result.stdout)
    assert value["code"] == "unsupported_audio_profile"
    assert "export --loudness-report" in value["hint"]
    assert Path("moviestar/spec.json").read_bytes() == before
    assert not Path("multi.wav").exists()


def test_limiter_active_sections_match_full_mix_including_ending(project):
    invoke("audio", "source", "--gain-db", "24")
    invoke("audio", "inspect", "--from", "0", "--to", "20", "--out", "full.wav")
    full = decode(project / "full.wav")
    assert np.max(np.abs(full)) < 0.95
    for index, (start,end) in enumerate(((12.001,12.2), (15.998,16.01), (19.99,20))):
        name = f"limited-{index}.wav"
        result = invoke("audio", "inspect", "--from", str(start), "--to", str(end), "--out", name)
        assert result["report"]["final_mix"]["limiter_applied"] is True
        assert np.array_equal(decode(project / name), full[round(start*48000):round(end*48000)])


def test_source_cut_keeps_hole_and_external_track_continuous(project, media):
    invoke("cut", "--from", "5", "--to", "10")
    invoke("audio", "dump", "--out", "mix.json")
    document = json.loads(Path("mix.json").read_text())
    document["audio_mix"]["tracks"][0]["at"] = "0:00:04.000"
    Path("mix.json").write_text(json.dumps(document))
    invoke("audio", "set", "mix.json")
    result = invoke("audio", "inspect", "--from", "4.75", "--to", "5.25", "--out", "cut.wav")
    assert result["report"]["layers"][0]["source_ranges_ms"] == [[4750,5000], [10000,10250]]
    assert result["report"]["layers"][1]["source_ranges_ms"] == [[2750,3250]]
    source = decode(media[0])
    expected = np.concatenate((source[228000:240000], source[480000:492000]))
    expected += decode(media[1])[132000:156000] * 10**(-6/20)
    assert np.max(np.abs(decode(project / "cut.wav")-expected)) < 1e-5


def test_short_silent_window_is_nullable_not_encoded_success(project):
    invoke("audio", "source", "--mute")
    result = invoke("audio", "inspect", "--from", "1", "--to", "1.1", "--out", "silent.wav")
    assert not np.any(decode(project / "silent.wav"))
    assert result["report"]["layers"][1]["excluded_reason"] == "outside_window"
    assert result["report"]["final_mix"]["loudness"]["integrated_lufs"] is None
    assert result["report"]["final_mix"]["final_encoded_acceptance"] is None


def test_source_only_default_does_not_add_a_limiter(project):
    invoke("undo", "--audio")
    result = invoke("audio", "inspect", "--from", "1", "--to", "2", "--out", "original.wav")
    assert result["report"]["final_mix"]["limiter_applied"] is False
    assert result["report"]["final_mix"]["stage"] == "routed_pcm_pre_mastering"


@pytest.mark.parametrize("processed", [False, True])
def test_source_layer_measures_requested_signal_with_global_fade_phase(project, media, processed):
    from moviestar.ffmpeg import run_loudness_probe

    if processed:
        # Keep the placed track and put this window inside the source's global fade.
        invoke("audio", "source", "--gain-db", "-3", "--fade-in", "16", "--fade-out", "8")
    else:
        invoke("undo", "--audio")
    result = invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "measured.wav")
    samples = decode(media[0])[12*48000:14*48000].copy()
    if processed:
        clock = np.arange(12*48000, 14*48000) / 48000
        envelope = np.clip(clock/16, 0, 1) * np.clip((20-clock)/8, 0, 1)
        samples *= (10**(-3/20) * envelope[:, None])
    # Independent decode, sample selection and analytical controls: no mix graph
    # or inspection crop helper participates in the expected measurement.
    reference = project / "reference.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "f32le", "-ar", "48000",
                    "-ac", "2", "-i", "-", "-c:a", "pcm_f32le", str(reference)],
                   input=samples.astype("<f4").tobytes(), check=True)
    expected, _ = run_loudness_probe(str(reference))
    actual = result["report"]["layers"][0]["loudness"]
    for metric in ("integrated_lufs", "true_peak_dbtp", "lra_lu"):
        assert expected[metric] is not None
        assert actual[metric] == pytest.approx(expected[metric], abs=.02)
    if not processed:
        assert actual == result["report"]["final_mix"]["loudness"]


def test_changed_input_does_not_publish_partial_result(project, monkeypatch):
    import moviestar.audio_inspection as inspection
    original, calls = inspection._manifest, []
    def changed(inputs):
        result = original(inputs)
        calls.append(True)
        if len(calls) == 2:
            result[0]["sha256"] = "0" * 64
        return result
    monkeypatch.setattr(inspection, "_manifest", changed)
    with pytest.raises(RuntimeError, match="inputs changed"):
        inspection.inspect_audio(load_project(project), load_spec(project), project,
                                 12, 14, project / "changed.wav")
    assert not (project / "changed.wav").exists()
    assert not list(project.glob(".moviestar-audio-*"))


def test_changed_runtime_does_not_publish_misidentified_result(project, monkeypatch):
    import moviestar.audio_inspection as inspection
    original, calls = inspection.inspection_runtime, []
    def changed():
        result = original()
        calls.append(True)
        if len(calls) > 1:
            result["runtime_sha256"] = "0" * 64
        return result
    monkeypatch.setattr(inspection, "inspection_runtime", changed)
    with pytest.raises(RuntimeError, match="runtime changed"):
        inspection.inspect_audio(load_project(project), load_spec(project), project,
                                 12, 14, project / "runtime-changed.wav")
    assert not (project / "runtime-changed.wav").exists()


def test_inspection_never_invokes_picture_rendering(project, monkeypatch):
    actual, commands = subprocess.run, []
    def observed(command, *args, **kwargs):
        commands.append(command)
        return actual(command, *args, **kwargs)
    monkeypatch.setattr(subprocess, "run", observed)
    invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "audio-only.wav")
    assert any("ffmpeg" in str(c[0]) for c in commands)
    for command in commands:
        assert "-c:v" not in command and "-vf" not in command
        assert not any("[0:v]" in str(part) for part in command)


def test_concurrent_output_creation_is_never_overwritten(project, monkeypatch):
    import moviestar.audio_inspection as inspection
    actual = inspection.os.link
    output = project / "raced.wav"
    def competing(source, target):
        output.write_bytes(b"another writer")
        return actual(source, target)
    monkeypatch.setattr(inspection.os, "link", competing)
    with pytest.raises(FileExistsError):
        inspection.inspect_audio(load_project(project), load_spec(project), project, 12, 14, output)
    assert output.read_bytes() == b"another writer"
    assert not list(project.glob(".moviestar-audio-*"))


def test_measurement_failure_does_not_publish_audio(project, monkeypatch):
    import moviestar.audio_inspection as inspection
    def unavailable(*args, **kwargs):
        raise RuntimeError("analysis failed")
    monkeypatch.setattr(inspection, "run_loudness_probe", unavailable)
    with pytest.raises(RuntimeError, match="analysis failed"):
        inspection.inspect_audio(load_project(project), load_spec(project), project, 12, 14, project/"failed.wav")
    assert not (project/"failed.wav").exists()
    assert not list(project.glob(".moviestar-audio-*"))


def test_audio_less_video_still_plays_the_independent_track(project, media):
    from moviestar.audio_inspection import inspect_audio
    silent = project / "no-audio.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "color=s=64x64:r=10:d=20", "-an", "-c:v", "libx264", str(silent)], check=True)
    spec = copy.deepcopy(load_spec(project))
    spec["sources"][0]["path"] = str(silent)
    result = inspect_audio(load_project(project), spec, project, 12, 14, project/"voice-only.wav")
    assert result["report"]["source_audio_availability"] == "no_audio_stream"
    assert result["report"]["layers"][0]["excluded_reason"] == "no_audio_stream"
    expected = decode(media[1])[4*48000:6*48000]*10**(-6/20)
    assert np.max(np.abs(decode(project/"voice-only.wav")-expected)) < 1e-5


def test_positive_audio_origin_keeps_the_silent_prefix(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "offset.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
        "color=s=64x64:r=10:d=8", "-itsoffset", "0.125", "-f", "lavfi", "-i",
        "sine=f=440:r=48000:d=8", "-c:v", "mpeg4", "-c:a", "pcm_s16le", str(source)], check=True)
    invoke("load", str(source), "--as", "speaker", "--no-transcribe", "--no-frames")
    result = invoke("audio", "inspect", "--from", "0", "--to", ".25", "--out", "origin.wav")
    actual = decode(tmp_path / "origin.wav")
    assert actual.shape == (12000, 2)
    assert not np.any(actual[:6000])
    assert np.sqrt(np.mean(actual[6000:]**2)) > .04
    assert result["report"]["final_mix"]["limiter_applied"] is False


def test_layered_multi_track_and_repeated_asset_inspection(project, media):
    # Reuse the same narration WAV on a second overlapping track with different source range & gain.
    invoke("audio", "add", str(media[1]), "--as", "narration_2", "--kind", "voiceover",
           "--at", "11", "--from", "0", "--to", "4", "--gain-db", "-12")
    result = invoke("audio", "inspect", "--from", "12", "--to", "14", "--out", "layered.wav")
    actual = decode(project / "layered.wav")
    source = decode(media[0])[12 * 48000:14 * 48000]
    voice1 = decode(media[1])[4 * 48000:6 * 48000] * 10 ** (-6 / 20)
    voice2 = decode(media[1])[1 * 48000:3 * 48000] * 10 ** (-12 / 20)
    assert actual.shape == (96000, 2)
    assert np.max(np.abs(actual - (source + voice1 + voice2))) < 2e-5
    layers = {layer["id"]: layer for layer in result["report"]["layers"]}
    assert set(layers) == {"source", "narration", "narration_2"}
    assert layers["narration"]["source_ranges_ms"] == [[4000, 6000]]
    assert layers["narration_2"]["source_ranges_ms"] == [[1000, 3000]]
    assert layers["narration_2"]["loudness"]["integrated_lufs"] is not None


def test_looping_track_preserves_loop_phase_and_source_ranges(project, media):
    invoke("audio", "source", "--mute")
    invoke("audio", "add", str(media[1]), "--as", "bed", "--kind", "music",
           "--at", "0", "--from", "1", "--to", "3", "--gain-db", "-12", "--loop")
    result = invoke("audio", "inspect", "--from", "2.5", "--to", "5.5", "--out", "looped.wav")
    actual = decode(project / "looped.wav")
    clip = decode(media[1])[1 * 48000:3 * 48000] * 10 ** (-12 / 20)
    # Placed at 0s with 2s clip: 2.5-3.0 -> clip[0.5:1.0], 3.0-4.0 -> clip[1.0:2.0], 4.0-5.5 -> clip[0.0:1.5]
    expected = np.concatenate((clip[24000:96000], clip[0:72000]))
    assert actual.shape == (144000, 2)
    assert np.max(np.abs(actual - expected)) < 2e-5
    layers = {layer["id"]: layer for layer in result["report"]["layers"]}
    assert layers["bed"]["loop"] is True
    assert layers["bed"]["source_ranges_ms"] == [[1500, 3000], [1000, 2500]]


def test_ducking_preserves_compressor_history_and_post_effects_solo(tmp_path, monkeypatch):
    from moviestar.ffmpeg import run_loudness_probe

    monkeypatch.chdir(tmp_path)
    video = tmp_path / "speech-gap.mp4"
    music = tmp_path / "music.wav"
    # Speech active 0..4s (440 Hz @ -6 dBFS), silent 4..6s.
    subprocess.run([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=black:s=64x64:r=10:d=6",
        "-f", "lavfi", "-i", r"aevalsrc=if(lt(t\,4)\,0.5*sin(2*PI*440*t)\,0):s=48000:d=6",
        "-c:v", "libx264", "-c:a", "aac", "-b:a", "192k", str(video),
    ], check=True)
    # Steady 880 Hz music bed for 6s.
    subprocess.run([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "aevalsrc=0.25*sin(2*PI*880*t):s=48000:d=6",
        "-c:a", "pcm_f32le", str(music),
    ], check=True)
    invoke("load", str(video), "--as", "speaker", "--no-transcribe", "--no-frames")
    invoke("audio", "add", str(music), "--as", "music", "--kind", "music",
           "--at", "0", "--gain-db", "0", "--duck-under", "source")

    # Full-duration combined mix vs post-speech release window [4.0, 4.5].
    invoke("audio", "inspect", "--from", "0", "--to", "6", "--out", "full-mix.wav")
    invoke("audio", "inspect", "--from", "4.0", "--to", "4.5", "--out", "tail-mix.wav")
    full_mix = decode(tmp_path / "full-mix.wav")
    tail_mix = decode(tmp_path / "tail-mix.wav")
    assert np.array_equal(tail_mix, full_mix[round(4.0 * 48000):round(4.5 * 48000)])

    # Full-duration --solo music vs [4.0, 4.5] release tail AND [2.0, 3.0] active ducking window.
    invoke("audio", "inspect", "--from", "0", "--to", "6", "--solo", "music", "--out", "full-solo.wav")
    tail_solo_res = invoke("audio", "inspect", "--from", "4.0", "--to", "4.5", "--solo", "music", "--out", "tail-solo.wav")
    ducked_res = invoke("audio", "inspect", "--from", "2.0", "--to", "3.0", "--solo", "music", "--out", "ducked-solo.wav")

    full_solo = decode(tmp_path / "full-solo.wav")
    tail_solo = decode(tmp_path / "tail-solo.wav")
    ducked_solo = decode(tmp_path / "ducked-solo.wav")
    assert np.array_equal(tail_solo, full_solo[round(4.0 * 48000):round(4.5 * 48000)])

    # During speech [2, 3], ducked music must be heavily attenuated relative to raw music (-12 dB raw RMS vs ducked).
    raw_music_rms = float(np.sqrt(np.mean(decode(music)[2 * 48000:3 * 48000] ** 2)))
    ducked_rms = float(np.sqrt(np.mean(ducked_solo ** 2)))
    attenuation_db = 20.0 * np.log10(ducked_rms / raw_music_rms)
    assert attenuation_db < -6.0, f"expected strong ducking attenuation, got {attenuation_db:.2f} dB"

    # Solo music must contain zero 440 Hz speech bleed; check FFT bin ratio.
    spec_mag = np.abs(np.fft.rfft(ducked_solo[:, 0]))
    freqs = np.fft.rfftfreq(len(ducked_solo), 1 / 48000)
    speech_energy = spec_mag[np.argmin(np.abs(freqs - 440))]
    music_energy = spec_mag[np.argmin(np.abs(freqs - 880))]
    assert speech_energy / max(music_energy, 1e-12) < 1e-3

    # Layer loudness reported for `music` must match the actual post-ducking solo WAV.
    expected_lufs, _ = run_loudness_probe(str(tmp_path / "ducked-solo.wav"))
    report = ducked_res["report"]
    music_layer = next(l for l in report["layers"] if l["id"] == "music")
    assert music_layer["ducking"]["under"] == ["source"]
    assert music_layer["loudness"]["integrated_lufs"] == pytest.approx(expected_lufs["integrated_lufs"], abs=0.02)
    assert report["solo_layer"] == "music"
    assert report["solo_stage"] == "post_layer_processing_pre_sum"
    assert report["artifact"]["selection"] == "solo_layer"
    assert report["final_mix"]["loudness"]["integrated_lufs"] > music_layer["loudness"]["integrated_lufs"] + 3.0
    assert tail_solo_res["report"]["solo_layer"] == "music"


def test_solo_source_excluded_layer_dry_run_and_unknown_layer(project, media):
    # --solo source isolates dialogue without narration bleed.
    solo_src = invoke("audio", "inspect", "--from", "12", "--to", "14", "--solo", "source", "--out", "solo-src.wav")
    expected_src = decode(media[0])[12 * 48000:14 * 48000]
    assert np.max(np.abs(decode(project / "solo-src.wav") - expected_src)) < 1e-5
    assert solo_src["report"]["solo_layer"] == "source"
    assert solo_src["report"]["artifact"]["selection"] == "solo_layer"

    # --solo on a track outside the requested window emits exact silent PCM + solo_excluded_reason.
    outside = invoke("audio", "inspect", "--from", "1", "--to", "2", "--solo", "narration", "--out", "solo-out.wav")
    silent = decode(project / "solo-out.wav")
    assert silent.shape == (48000, 2)
    assert not np.any(silent)
    assert outside["report"]["solo_excluded_reason"] == "outside_window"

    # --solo with --dry-run plans cleanly with zero files written.
    dry = invoke("audio", "inspect", "--from", "12", "--to", "14", "--solo", "narration", "--out", "dry-solo.wav", "--dry-run")
    assert dry["status"] == "would_process"
    assert dry["solo_layer"] == "narration"
    assert not (project / "dry-solo.wav").exists()

    # Unknown --solo layer fails cleanly without creating files.
    bad = CliRunner().invoke(cli, ["audio", "inspect", "--from", "12", "--to", "14", "--solo", "nonexistent", "--out", "bad-solo.wav"])
    assert bad.exit_code != 0
    assert not (project / "bad-solo.wav").exists()


def test_scene_attached_track_inspection(tmp_path, media, monkeypatch):
    monkeypatch.chdir(tmp_path)
    invoke("load", str(media[0]), "--as", "speaker", "--no-transcribe", "--no-frames")
    invoke(
        "scenes", "set", "--canvas", "1280x720",
        "--scene", "intro=single", "--slot", "intro:main=speaker", "--from", "0", "--to", "5",
        "--scene", "main=single", "--slot", "main:main=speaker", "--from", "5", "--to", "15",
    )
    main_scene_id = invoke("scenes", "list")["scenes"][1]["scene_id"]
    invoke("audio", "add", str(media[1]), "--as", "vo_main", "--kind", "voiceover",
           "--scene", main_scene_id, "--at", "1", "--from", "2", "--to", "6", "--gain-db", "-6")
    # Scene `main` starts at result 5s, so --at 1 places vo_main at result 6..10s.
    result = invoke("audio", "inspect", "--from", "7", "--to", "9", "--out", "scene-vo.wav", "--solo", "vo_main")
    actual = decode(tmp_path / "scene-vo.wav")
    expected = decode(media[1])[3 * 48000:5 * 48000] * 10 ** (-6 / 20)
    assert np.max(np.abs(actual - expected)) < 2e-5
    vo_layer = next(l for l in result["report"]["layers"] if l["id"] == "vo_main")
    assert vo_layer["scene"] == main_scene_id
    assert vo_layer["source_ranges_ms"] == [[3000, 5000]]
    assert vo_layer["result_range_ms"] == [7000, 9000]

    # Attach another track at scene-local 8s, then trim `main` to 5s -> outside_scene.
    invoke("audio", "add", str(media[1]), "--as", "vo_late", "--kind", "voiceover",
           "--scene", main_scene_id, "--at", "8", "--from", "0", "--to", "2", "--gain-db", "-6")
    invoke(
        "scenes", "set", "--canvas", "1280x720",
        "--scene", "intro=single", "--slot", "intro:main=speaker", "--from", "0", "--to", "5",
        "--scene", "main=single", "--slot", "main:main=speaker", "--from", "5", "--to", "10",
    )
    trimmed = invoke("audio", "inspect", "--from", "0", "--to", "10", "--out", "trimmed-scene.wav", "--solo", "vo_late")
    late_layer = next(l for l in trimmed["report"]["layers"] if l["id"] == "vo_late")
    assert late_layer["excluded_reason"] == "outside_scene"
    assert trimmed["report"]["solo_excluded_reason"] == "outside_scene"
    assert not np.any(decode(tmp_path / "trimmed-scene.wav"))

    # Remove `main` scene -> scene_removed.
    invoke(
        "scenes", "set", "--canvas", "1280x720",
        "--scene", "intro=single", "--slot", "intro:main=speaker", "--from", "0", "--to", "5",
    )
    removed = invoke("audio", "inspect", "--from", "0", "--to", "5", "--out", "removed-scene.wav", "--solo", "vo_main")
    removed_layer = next(l for l in removed["report"]["layers"] if l["id"] == "vo_main")
    assert removed_layer["excluded_reason"] == "scene_removed"
    assert removed["report"]["solo_excluded_reason"] == "scene_removed"
    assert not np.any(decode(tmp_path / "removed-scene.wav"))


@pytest.mark.parametrize("loop", [False, True])
def test_sub_sample_boundary_quantization_excludes_track_consistently(tmp_path, media, monkeypatch, loop):
    monkeypatch.chdir(tmp_path)
    invoke("load", str(media[0]), "--as", "speaker", "--no-transcribe", "--no-frames")
    args = ["audio", "add", str(media[1]), "--as", "bed", "--kind", "music",
            "--at", "2", "--from", "0", "--to", "4", "--gain-db", "-6"]
    if loop:
        args.append("--loop")
    invoke(*args)
    # 2.000004 * 48000 = 96000.192 -> rounds to 96000 = exact 2.0s (zero samples of `bed`).
    result = invoke("audio", "inspect", "--from", "1.0", "--to", "2.000004", "--out", "boundary.wav")
    bed_layer = next(l for l in result["report"]["layers"] if l["id"] == "bed")
    assert bed_layer["excluded_reason"] == "outside_window"
    assert bed_layer["result_range_ms"] == []
    assert bed_layer["source_ranges_ms"] == []
    assert bed_layer["coverage_fraction"] == 0.0
    assert bed_layer["loudness"] is None
