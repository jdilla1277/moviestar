"""Transcribe only a time range of a long source (issue #29).

``load --transcribe-range`` and ``retranscribe --range`` cut each window
out with FFmpeg and run Whisper on that window alone, so a 20-minute window
of a 4.6-hour meeting costs 20 minutes of Whisper, not the whole file.
Word times come back on the source clock, and a ranged run merges into the
existing transcript instead of replacing it.
"""

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from moviestar.cli import cli
from moviestar.transcribe import (
    ModelNotCachedError,
    TranscriptionError,
    merge_range_transcript,
    normalize_transcribe_ranges,
    transcribe_ranges,
)
from tests.conftest import (
    assert_error_envelope,
    inject_synthetic_transcript,
    make_segment,
    make_word,
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)


class _FakeWhisper:
    """Answers every window with the same window-relative words."""

    words: list[tuple[str, float, float]] = []
    segments: list[tuple[str, list[tuple[str, float, float]]]] = []
    windows: list[float] = []
    instances: list = []
    options: list[dict] = []

    def __init__(self, *args, **kwargs):
        type(self).instances.append(self)
        self.init_options = kwargs

    def transcribe(self, audio, **kwargs):
        seconds = len(audio) / 16000
        type(self).windows.append(seconds)
        type(self).options.append(kwargs)

        class _Word:
            def __init__(self, text, start, end):
                self.word, self.start, self.end, self.probability = text, start, end, 0.9

        class _Segment:
            def __init__(self, text, words):
                self.words = [_Word(*w) for w in words]
                self.text = text
                self.start = words[0][1]
                self.end = words[-1][2]

        class _Info:
            duration = seconds
            language = "en"

        segments = self.segments
        if not segments and self.words:
            segments = [(" ".join(word[0] for word in self.words), self.words)]
        return (_Segment(text, words) for text, words in segments), _Info()


@pytest.fixture
def fake_whisper(monkeypatch):
    import faster_whisper

    _FakeWhisper.words = [("hello", 0.5, 0.9), ("there", 1.0, 1.4)]
    _FakeWhisper.segments = []
    _FakeWhisper.windows = []
    _FakeWhisper.instances = []
    _FakeWhisper.options = []
    monkeypatch.setattr(faster_whisper, "WhisperModel", _FakeWhisper)
    monkeypatch.setattr("moviestar.transcribe.resolve_cached_model", lambda m: None)
    monkeypatch.setattr("moviestar.transcribe.is_model_cached", lambda m: True)
    return _FakeWhisper


@pytest.fixture
def tone(tmp_path) -> str:
    """12 seconds of stereo tone: audio everywhere, so windows are cut
    from real decoded media."""
    path = str(tmp_path / "tone.wav")
    _ffmpeg(
        "-f", "lavfi", "-i", "sine=frequency=300:duration=12:sample_rate=48000",
        "-ac", "2", path,
    )
    return path


def _words(transcript: dict) -> list[tuple[str, float]]:
    return [(w["text"], w["start"]["seconds"]) for w in transcript["words"]]


class TestNormalizeRanges:
    def test_sorts_merges_overlaps_and_clamps_to_the_source(self):
        assert normalize_transcribe_ranges(
            [(8.0, 20.0), (1.0, 3.0), (2.0, 4.0)], source_duration=12.0
        ) == [(1.0, 4.0), (8.0, 12.0)]

    @pytest.mark.parametrize(
        ("ranges", "message"),
        [
            ([(5.0, 5.0)], "must end after it starts"),
            ([(6.0, 2.0)], "must end after it starts"),
            ([(12.0, 14.0)], "starts at or after the source ends"),
        ],
    )
    def test_rejects_empty_or_out_of_bounds_ranges(self, ranges, message):
        with pytest.raises(TranscriptionError, match=message):
            normalize_transcribe_ranges(ranges, source_duration=12.0)


class TestTranscribeRanges:
    def test_cpu_thread_budget_reaches_reused_model(self, tone, fake_whisper):
        transcribe_ranges(
            tone, "src_0", [(1, 3), (9, 11)], source_duration=12,
            model="tiny", quiet=True, speech_check=False, cpu_threads=2,
        )
        assert len(fake_whisper.instances) == 1
        assert fake_whisper.instances[0].init_options["cpu_threads"] == 2

    @pytest.mark.parametrize("cpu_threads", [0, -1, True, 1.5])
    def test_invalid_cpu_thread_budget(self, tone, fake_whisper, cpu_threads):
        with pytest.raises(TranscriptionError, match="positive integer"):
            transcribe_ranges(
                tone, "src_0", [(1, 3)], source_duration=12,
                model="tiny", quiet=True, cpu_threads=cpu_threads,
            )
        assert fake_whisper.instances == []

    def test_reuses_weights_within_job_but_not_between_jobs(self, tone, fake_whisper):
        options = dict(
            source_duration=12.0, model="tiny", quiet=True,
            speech_check=False, language="en", vocabulary=["Moviestar"],
        )
        first = transcribe_ranges(tone, "src_0", [(1, 3), (9, 11)], **options)
        assert len(fake_whisper.instances) == 1
        assert len(fake_whisper.options) == 2
        assert fake_whisper.instances[0].init_options["cpu_threads"] == 4
        assert fake_whisper.options[0] == fake_whisper.options[1]
        assert fake_whisper.options[0]["language"] == "en"
        assert "Moviestar" in fake_whisper.options[0]["initial_prompt"]
        second = transcribe_ranges(tone, "src_0", [(1, 3), (9, 11)], **options)
        assert len(fake_whisper.instances) == 2
        assert first == second

    def test_speech_free_ranges_do_not_load_model(self, tone, fake_whisper, monkeypatch):
        monkeypatch.setattr("moviestar.transcribe._detect_speech", lambda audio: [])
        result = transcribe_ranges(
            tone, "src_0", [(1, 3), (9, 11)], source_duration=12,
            model="tiny", quiet=True,
        )
        assert fake_whisper.instances == []
        assert result["words"] == []
        assert result["duration"]["seconds"] == 12

    def test_first_speech_range_loads_lazily(self, tone, fake_whisper, monkeypatch):
        checks = iter([[], [(0, 2)], [(0, 2)]])
        monkeypatch.setattr(
            "moviestar.transcribe._detect_speech", lambda audio: next(checks)
        )
        result = transcribe_ranges(
            tone, "src_0", [(1, 3), (5, 7), (9, 11)], source_duration=12,
            model="tiny", quiet=True,
        )
        assert len(fake_whisper.instances) == 1
        assert len(fake_whisper.windows) == 2
        assert _words(result) == [
            ("hello", 5.5), ("there", 6), ("hello", 9.5), ("there", 10),
        ]

    def test_uncached_no_download_fails_before_loading(self, tone, fake_whisper):
        with pytest.raises(ModelNotCachedError):
            transcribe_ranges(
                tone, "src_0", [(1, 3), (9, 11)], source_duration=12,
                model="tiny", quiet=True, speech_check=False, allow_download=False,
            )
        assert fake_whisper.instances == []

    def test_later_range_failure_does_not_return_a_partial_transcript(
        self, tone, fake_whisper, monkeypatch
    ):
        original = fake_whisper.transcribe

        def fail_second(model, audio, **options):
            if fake_whisper.windows:
                raise RuntimeError("inference failed")
            return original(model, audio, **options)

        monkeypatch.setattr(fake_whisper, "transcribe", fail_second)
        with pytest.raises(TranscriptionError, match="inference failed"):
            transcribe_ranges(
                tone, "src_0", [(1, 3), (9, 11)], source_duration=12,
                model="tiny", quiet=True, speech_check=False,
            )
        assert len(fake_whisper.instances) == 1

    def test_whisper_sees_only_the_window_and_times_are_on_the_source_clock(
        self, tone, fake_whisper
    ):
        result = transcribe_ranges(
            tone, "src_0", [(4.0, 8.0)], source_duration=12.0,
            model="tiny", quiet=True, speech_check=False,
        )

        assert fake_whisper.windows == [pytest.approx(4.0, abs=0.05)]
        assert _words(result) == [("hello", 4.5), ("there", 5.0)]
        assert result["segments"][0]["start"]["seconds"] == pytest.approx(4.5)
        assert result["duration"]["seconds"] == 12.0
        assert result["coverage"] == "ranges"
        [window] = result["transcribed_ranges"]
        assert window["from"]["seconds"] == 4.0
        assert window["to"]["seconds"] == 8.0
        assert window["model"] == "tiny"
        assert window["audio"]["channel"]["requested"] == "auto"
        assert result["source_path"] == str(Path(tone).resolve())
        assert result["backend"] == "faster-whisper"

    def test_multiple_ranges_merge_in_source_order(self, tone, fake_whisper):
        result = transcribe_ranges(
            tone, "src_0", [(9.0, 11.0), (1.0, 3.0)], source_duration=12.0,
            model="tiny", quiet=True, speech_check=False,
        )

        assert len(fake_whisper.windows) == 2
        assert _words(result) == [
            ("hello", 1.5), ("there", 2.0), ("hello", 9.5), ("there", 10.0),
        ]
        assert result["text"] == "hello there hello there"
        assert [r["from"]["seconds"] for r in result["transcribed_ranges"]] == [
            1.0, 9.0,
        ]


class TestMergeRangeTranscript:
    def _base(self, backend: str = "imported-captions") -> dict:
        return {
            "source_id": "src_0",
            "model": None,
            "backend": backend,
            "language": "en",
            "text": "one two three four",
            "duration": {"text": "", "seconds": 12.0},
            "words": [
                make_word("one", 1.0, 1.5),
                make_word("two", 4.5, 5.0),
                make_word("three", 6.0, 6.5),
                make_word("four", 10.0, 10.5),
            ],
            "segments": [
                make_segment("one", 1.0, 1.5),
                make_segment("two three", 4.5, 6.5),
                make_segment("four", 10.0, 10.5),
            ],
        }

    def _ranged(self) -> dict:
        return {
            "source_id": "src_0",
            "model": "tiny",
            "backend": "faster-whisper",
            "language": "en",
            "duration": {"text": "", "seconds": 12.0},
            "words": [make_word("TWO", 4.6, 5.0)],
            "segments": [make_segment("TWO", 4.6, 5.0)],
            "coverage": "ranges",
            "transcribed_ranges": [
                {
                    "from": {"text": "", "seconds": 4.0},
                    "to": {"text": "", "seconds": 5.5},
                    "model": "tiny",
                }
            ],
            "vocabulary": [],
        }

    def test_replaces_words_inside_ranges_and_keeps_the_rest(self):
        merged = merge_range_transcript(self._base(), self._ranged())

        assert [w["text"] for w in merged["words"]] == ["one", "TWO", "three", "four"]
        # The segment straddling the range keeps only its outside part.
        assert [
            (s["text"], s["start"]["seconds"], s["end"]["seconds"])
            for s in merged["segments"]
        ] == [
            ("one", 1.0, 1.5),
            ("TWO", 4.6, 5.0),
            ("three", 5.5, 6.5),
            ("four", 10.0, 10.5),
        ]
        assert merged["text"] == "one TWO three four"
        assert merged["backend"] == "imported-captions"
        assert merged["coverage"] == "full"
        assert len(merged["transcribed_ranges"]) == 1

    def _coverage_warning(self, start: float, end: float) -> dict:
        return {
            "code": "speech_energy_without_words",
            "severity": "warning",
            "message": "old",
            "source": "src_0",
            "source_id": "src_0",
            "from": {"text": "", "seconds": start},
            "to": {"text": "", "seconds": end},
            "duration": {"text": "", "seconds": end - start},
            "likely_cause": "old",
        }

    def test_a_repaired_window_clears_its_old_coverage_warning(self):
        base = self._base("faster-whisper")
        base["warnings"] = [
            self._coverage_warning(4.0, 5.5),
            self._coverage_warning(7.0, 9.0),
            {"code": "audio_channels_out_of_phase", "source_id": "src_0"},
        ]

        merged = merge_range_transcript(base, self._ranged())

        codes = [w["code"] for w in merged["warnings"]]
        assert codes == ["speech_energy_without_words", "audio_channels_out_of_phase"]
        untouched = merged["warnings"][0]
        assert (untouched["from"]["seconds"], untouched["to"]["seconds"]) == (7.0, 9.0)

    def test_a_partly_repaired_gap_keeps_only_its_outside_part(self):
        base = self._base("faster-whisper")
        base["warnings"] = [
            self._coverage_warning(0.0, 12.0),
            self._coverage_warning(5.0, 6.0),
        ]

        merged = merge_range_transcript(base, self._ranged())

        # Of the 0-12 s gap, 5.5-12 s is still long enough to report; 0-4 s
        # and 5.5-6 s fall under the coverage threshold.
        [warning] = merged["warnings"]
        assert (warning["from"]["seconds"], warning["to"]["seconds"]) == (5.5, 12.0)
        assert warning["duration"]["seconds"] == 6.5
        assert warning["from"]["text"] in warning["message"]

    def test_merging_without_remaining_warnings_drops_the_key(self):
        base = self._base("faster-whisper")
        base["warnings"] = [self._coverage_warning(4.0, 5.5)]
        merged = merge_range_transcript(base, self._ranged())
        assert "warnings" not in merged

    def test_without_a_base_the_ranged_transcript_stands_alone(self):
        ranged = self._ranged()
        assert merge_range_transcript(None, ranged) == ranged

    def test_ranges_accumulate_on_a_ranges_only_transcript(self):
        first = self._ranged()
        second = self._ranged()
        second["words"] = [make_word("later", 9.2, 9.6)]
        second["segments"] = [make_segment("later", 9.2, 9.6)]
        second["transcribed_ranges"] = [
            {
                "from": {"text": "", "seconds": 9.0},
                "to": {"text": "", "seconds": 10.0},
                "model": "base",
            }
        ]

        merged = merge_range_transcript(first, second)

        assert [w["text"] for w in merged["words"]] == ["TWO", "later"]
        assert merged["coverage"] == "ranges"
        assert [
            (r["from"]["seconds"], r["to"]["seconds"], r["model"])
            for r in merged["transcribed_ranges"]
        ] == [(4.0, 5.5, "tiny"), (9.0, 10.0, "base")]

    def test_a_redone_window_replaces_the_overlapping_old_window(self):
        first = self._ranged()
        second = self._ranged()
        second["transcribed_ranges"] = [
            {
                "from": {"text": "", "seconds": 5.0},
                "to": {"text": "", "seconds": 6.0},
                "model": "base",
            }
        ]
        second["words"] = [make_word("redo", 5.2, 5.4)]
        second["segments"] = [make_segment("redo", 5.2, 5.4)]

        merged = merge_range_transcript(first, second)

        assert [
            (r["from"]["seconds"], r["to"]["seconds"], r["model"])
            for r in merged["transcribed_ranges"]
        ] == [(4.0, 5.0, "tiny"), (5.0, 6.0, "base")]
        assert [w["text"] for w in merged["words"]] == ["TWO", "redo"]


class TestCli:
    def _load(self, *args):
        return CliRunner().invoke(cli, ["load", *args])

    def test_load_transcribes_only_the_requested_window(
        self, test_video, tmp_path, monkeypatch, fake_whisper
    ):
        monkeypatch.chdir(tmp_path)
        _FakeWhisper.words = [("hello", 0.1, 0.3)]

        result = self._load(
            test_video, "--as", "src_0", "--no-frames", "--model", "tiny",
            "--no-speech-check", "--transcribe-range", "0.5", "00:01.5",
        )

        assert result.exit_code == 0, result.stdout
        assert fake_whisper.windows == [pytest.approx(1.0, abs=0.05)]
        [source] = json.loads(result.stdout)["sources"]
        assert source["transcript"]["word_count"] == 1
        assert source["transcript"]["coverage"] == "ranges"
        [window] = source["transcript"]["transcribed_ranges"]
        assert window["from"]["seconds"] == 0.5
        on_disk = json.loads(
            (tmp_path / "moviestar" / "transcripts" / "src_0.json").read_text()
        )
        assert _words(on_disk) == [("hello", pytest.approx(0.6))]

    def test_range_past_the_end_fails_before_the_workspace_changes(
        self, test_video, tmp_path, monkeypatch, fake_whisper
    ):
        monkeypatch.chdir(tmp_path)
        result = self._load(test_video, "--transcribe-range", "5", "6")
        assert result.exit_code == 1
        data = json.loads(result.stdout)
        assert_error_envelope(data, command="load")
        assert "after the source ends" in data["error"]
        assert not (tmp_path / "moviestar").exists()
        assert fake_whisper.windows == []

    def test_invalid_range_timecode_is_rejected(self, test_video, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = self._load(test_video, "--transcribe-range", "soon", "1")
        assert result.exit_code == 1
        assert_error_envelope(json.loads(result.stdout), command="load")

    def test_range_with_multiple_videos_is_rejected(
        self, test_video, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        result = self._load(test_video, test_video, "--transcribe-range", "0", "1")
        assert result.exit_code == 1
        assert "--transcribe-range" in json.loads(result.stdout)["error"]

    def test_range_with_no_transcribe_is_rejected(
        self, test_video, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        result = self._load(
            test_video, "--no-transcribe", "--transcribe-range", "0", "1"
        )
        assert result.exit_code == 1
        assert not (tmp_path / "moviestar").exists()

    def test_captions_outside_and_whisper_inside_the_range(
        self, test_video, tmp_path, monkeypatch, fake_whisper
    ):
        monkeypatch.chdir(tmp_path)
        _FakeWhisper.words = [("whisper", 0.1, 0.4)]
        captions = tmp_path / "a.srt"
        captions.write_text(
            "1\n00:00:00,000 --> 00:00:00,800\nbefore\n\n"
            "2\n00:00:01,000 --> 00:00:01,400\ninside\n\n"
            "3\n00:00:01,600 --> 00:00:02,000\nafter\n"
        )

        result = self._load(
            test_video, "--as", "src_0", "--no-frames", "--no-speech-check",
            "--model", "tiny", "--captions", str(captions),
            "--transcribe-range", "0.9", "1.5",
        )

        assert result.exit_code == 0, result.stdout
        on_disk = json.loads(
            (tmp_path / "moviestar" / "transcripts" / "src_0.json").read_text()
        )
        assert [w["text"] for w in on_disk["words"]] == ["before", "whisper", "after"]
        assert on_disk["backend"] == "imported-captions"
        assert on_disk["coverage"] == "full"

    @pytest.mark.parametrize("vocabulary_args", [[], ["--vocabulary", "new"]])
    def test_retranscribe_range_merges_into_the_existing_transcript(
        self, loaded_project, test_video, tmp_path, fake_whisper, vocabulary_args
    ):
        loaded_project(test_video, frames=False)
        inject_synthetic_transcript(
            tmp_path,
            [make_word("keep", 0.1, 0.3), make_word("old", 1.1, 1.3)],
            [make_segment("keep", 0.1, 0.3), make_segment("old", 1.1, 1.3)],
        )
        _FakeWhisper.words = [("new", 0.1, 0.3)]

        result = CliRunner().invoke(
            cli,
            [
                "retranscribe", "--model", "tiny", "--no-speech-check",
                "--range", "1", "1.5", "--quiet", *vocabulary_args,
            ],
        )

        assert result.exit_code == 0, result.stdout
        data = json.loads(result.stdout)
        assert data["transcript"]["word_count"] == 2
        assert [r["from"]["seconds"] for r in data["transcript"]["transcribed_ranges"]] == [1.0]
        on_disk = json.loads(
            (tmp_path / "moviestar" / "transcripts" / "src_0.json").read_text()
        )
        assert _words(on_disk) == [("keep", 0.1), ("new", pytest.approx(1.1))]

    @pytest.mark.parametrize("case", [
        "terms-only", "full-prompt", "split-term", "split-segments", "speech", "english-boundary",
    ])
    def test_retranscribe_range_checks_vocabulary_against_coverage(
        self, loaded_project, speech_wav, tmp_path, fake_whisper, case
    ):
        video = tmp_path / "synthetic.mp4"
        _ffmpeg(
            "-f", "lavfi", "-i", "color=size=160x120:rate=10:duration=16",
            "-stream_loop", "-1", "-i", speech_wav,
            "-c:v", "libx264", "-c:a", "aac", "-shortest", str(video),
        )
        loaded_project(video, frames=False)
        original = [
            ("before", 0.1, 0.3),
            ("prior", 2, 2.3),
            ("speech", 8, 8.3),
            ("here", 12, 12.3),
            ("after", 15.2, 15.5),
        ]
        inject_synthetic_transcript(
            tmp_path, [make_word(*w) for w in original],
            [make_segment(*w) for w in original],
        )
        project_dir = tmp_path / "moviestar"
        transcript_path = project_dir / "transcripts" / "src_0.json"
        project_path = project_dir / "project.json"
        transcript_before = transcript_path.read_bytes()
        project_before = project_path.read_bytes()
        vocabulary = "Flock,Atlanta"
        fake_whisper.words = [("FLOCK,", 0.1, 0.3), ("Atlanta.", 0.4, 0.6)]
        if case == "speech":
            fake_whisper.words.insert(1, ("visited", 0.3, 0.4))
        elif case in {"split-term", "split-segments"}:
            vocabulary = "東京都"
            fake_whisper.words = [("東京", 0.1, 0.3), ("都", 0.4, 0.6)]
            fake_whisper.segments = [("東京都。", fake_whisper.words)]
            if case == "split-segments":
                fake_whisper.segments = [("東京", fake_whisper.words[:1]), ("都。", fake_whisper.words[1:])]
        elif case == "english-boundary":
            vocabulary = "NewYork"
            fake_whisper.words = [("New", 0.1, 0.3), ("York", 0.4, 0.6)]
            fake_whisper.segments = [("New", fake_whisper.words[:1]), (" York", fake_whisper.words[1:])]

        prompt = (
            "This recording mentions the following names and terms: "
            + vocabulary.replace(",", ", ") + "."
        )
        if case == "full-prompt":
            fake_whisper.words = [
                (word, index * 0.1, (index + 1) * 0.1)
                for index, word in enumerate(prompt.split())
            ]

        result = CliRunner().invoke(
            cli,
            [
                "retranscribe", "--model", "tiny", "--no-speech-check",
                "--range", "1", "15", "--vocabulary", vocabulary, "--quiet",
            ],
        )

        assert fake_whisper.windows == [pytest.approx(14.0)]
        assert fake_whisper.options[0]["initial_prompt"] == prompt
        data = json.loads(result.stdout)
        if case not in {"speech", "english-boundary"}:
            assert result.exit_code == 1, data
            assert_error_envelope(data, command="retranscribe")
            [diagnostic] = data["diagnostics"]
            assert diagnostic["code"] == "unreliable_vocabulary_replacement"
            assert diagnostic["source_id"] == "src_0"
            assert (diagnostic["from"]["seconds"], diagnostic["to"]["seconds"]) == (1, 15)
            assert diagnostic["replacement_word_count"] == len(fake_whisper.words)
            assert diagnostic["coverage_warnings"][0]["code"] == "speech_energy_without_words"
            assert transcript_path.read_bytes() == transcript_before
            assert project_path.read_bytes() == project_before
        else:
            assert result.exit_code == 0, data
            assert data["status"] == "retranscribed"
            assert data["warnings"][0]["code"] == "speech_energy_without_words"
            on_disk = json.loads(transcript_path.read_bytes())
            replacement_words = (
                [("New", 1.1), ("York", 1.4)] if case == "english-boundary"
                else [("FLOCK,", 1.1), ("visited", 1.3), ("Atlanta.", 1.4)]
            )
            assert _words(on_disk) == [("before", 0.1), *replacement_words, ("after", 15.2)]
            previous_words = json.loads(transcript_before)["words"]
            assert on_disk["words"][0] == previous_words[0]
            assert on_disk["words"][-1] == previous_words[-1]


@pytest.mark.parametrize("command", ["load", "retranscribe"])
@pytest.mark.parametrize("ranged", [False, True])
def test_cli_thread_budget_reaches_inference(
    command, ranged, test_video, loaded_project, tmp_path, monkeypatch, fake_whisper
):
    monkeypatch.chdir(tmp_path)
    args = [command]
    if command == "load":
        args += [test_video, "--no-frames"]
    else:
        loaded_project(test_video, frames=False)
    if ranged:
        args += ["--transcribe-range" if command == "load" else "--range", "0", "1"]
    args += ["--model", "tiny", "--no-speech-check", "--transcribe-threads", "2", "--quiet"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    assert fake_whisper.instances[-1].init_options["cpu_threads"] == 2
    json.loads(result.stdout)  # progress and option handling preserve JSON stdout


@pytest.mark.parametrize("command", ["load", "retranscribe"])
def test_cli_rejects_invalid_thread_budget_before_mutation(command, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = [command] + (["missing.mp4"] if command == "load" else [])
    result = CliRunner().invoke(cli, args + ["--transcribe-threads", "0"])
    assert result.exit_code != 0
    assert "range" in result.output.lower()
    assert not (tmp_path / "moviestar").exists()


class TestRealWhisper:
    def test_tiny_model_finds_speech_inside_a_late_window(self, speech_wav, tmp_path):
        delayed = str(tmp_path / "delayed.wav")
        _ffmpeg("-i", speech_wav, "-af", "adelay=6000,apad=whole_dur=10", delayed)

        result = transcribe_ranges(
            delayed, "src_0", [(5.0, 9.5)], source_duration=10.0,
            model="tiny", quiet=True,
        )

        glad = [w for w in result["words"] if "glad" in w["text"].lower()]
        assert glad, result["text"]
        assert 6.0 < glad[0]["start"]["seconds"] < 9.0
