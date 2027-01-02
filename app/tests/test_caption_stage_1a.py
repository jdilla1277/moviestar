"""Milestone 3.10 Stage 1a acceptance tests for local caption rules, target
anchors, recipe bindings, bundled DM Serif Display, and HarfBuzz overflow
diagnostics."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from moviestar.captions import (
    CaptionAnchorError,
    CaptionJoinLimitError,
    apply_break_edits_with_report,
    apply_caption_rules,
    apply_join_edits_with_report,
    apply_suppressions,
    group_words_into_cues,
    normalize_anchor_word,
    rule_timing_effect,
    summarize_caption_timing_provenance,
    validate_caption_edit_targets,
)
from moviestar.cli import cli
from moviestar.fonts import BUNDLED_FONT_FAMILIES, FontResolutionError, resolve_font
from moviestar.overlays import plan_overlays, summarize_caption_overflows, truncate_utf8_bytes
from moviestar.spec import SpecValidationError, validate_spec
from tests.conftest import inject_synthetic_transcript, make_segment, make_word


def _invoke(runner: CliRunner, *args: str) -> dict:
    result = runner.invoke(cli, list(args))
    assert result.exit_code == 0, f"{args}: {result.stdout}"
    return json.loads(result.stdout)


class TestNToMRulesAndSpokenWordProvenance:
    """Acceptance Case 1: 5-to-2 replacement + verified neighbors + libass render."""

    def test_five_to_two_replace_marks_only_derived_tokens_unverified_and_exports_libass(
        self, test_video, tmp_path, monkeypatch
    ):
        runner = CliRunner()
        monkeypatch.chdir(tmp_path)
        _invoke(
            runner,
            "load",
            test_video,
            "--as",
            "src_0",
            "--no-frames",
            "--no-transcribe",
        )
        words = [
            make_word("Deploying", 0.05, 0.35),
            make_word("pop", 0.38, 0.52),
            make_word("up", 0.52, 0.65),
            make_word("wall", 0.65, 0.80),
            make_word("to", 0.80, 0.92),
            make_word("grids", 0.92, 1.18),
            make_word("today.", 1.22, 1.75),
        ]
        segments = [
            make_segment("Deploying pop up wall to grids today.", 0.05, 1.75)
        ]
        inject_synthetic_transcript(tmp_path, words, segments)
        transcript_path = tmp_path / "moviestar" / "transcripts" / "src_0.json"
        transcript_doc = json.loads(transcript_path.read_text())
        transcript_doc["word_timing_verified"] = True
        transcript_path.write_text(json.dumps(transcript_doc, indent=2))
        original_transcript_bytes = transcript_path.read_bytes()

        _invoke(
            runner,
            "scenes",
            "set",
            "--canvas",
            "short",
            "--scene",
            "intro=single",
            "--slot",
            "intro:main=src_0",
            "--from",
            "0",
            "--to",
            "1.9",
            "--audio-from",
            "intro=src_0",
        )
        added_rule = _invoke(
            runner,
            "captions",
            "rules",
            "add",
            "--replace",
            "pop up wall to grids=pop-up VoltaGrids",
        )
        assert rule_timing_effect(added_rule["rule"], 1) == "estimated"
        rules_help = runner.invoke(cli, ["captions", "rules", "--help"])
        assert rules_help.exit_code == 0
        assert "pop up wall to grids=pop-up VoltaGrids" in rules_help.stdout
        assert "timing_verified: false" in rules_help.stdout

        generated = _invoke(
            runner,
            "captions",
            "generate",
            "--highlight",
            "spoken-word",
            "--highlight-color",
            "#ffcc00",
        )
        tokens = [
            tok
            for overlay in generated["overlays"]
            for tok in overlay["tokens"]
        ]
        assert [t["text"] for t in tokens] == [
            "Deploying",
            "pop-up",
            "VoltaGrids",
            "today.",
        ]
        assert [t["timing_verified"] for t in tokens] == [
            True,
            False,
            False,
            True,
        ]
        assert tokens[1]["timing_source"] == "rule_interpolated"
        assert tokens[2]["timing_source"] == "rule_interpolated"
        assert "timing_source" not in tokens[0]
        assert "timing_source" not in tokens[3]

        prov = summarize_caption_timing_provenance(
            tokens, source_word_timing_verified=True
        )
        assert prov == {
            "source_word_timing_verified": True,
            "effective_word_timing_verified": False,
            "active_token_count": 4,
            "verified_token_count": 2,
            "estimated_token_count": 2,
            "estimated_reasons": ["n_to_m_rule"],
        }

        # Stored source transcript remains untouched and word-verified for find.
        assert transcript_path.read_bytes() == original_transcript_bytes
        assert json.loads(transcript_path.read_text())["word_timing_verified"] is True
        found = _invoke(runner, "find", "wall to grids")
        hits = found.get("matches") or found.get("results") or []
        assert len(hits) >= 1

        out_mp4 = tmp_path / "highlighted.mp4"
        exported = _invoke(runner, "export", "--out", str(out_mp4))
        assert exported["status"] == "exported"
        assert out_mp4.is_file() and out_mp4.stat().st_size > 0
        [item] = exported["overlays"]["items"]
        assert item["text"] == "Deploying pop-up VoltaGrids today."
        assert item["highlight"] == {
            "mode": "spoken-word",
            "color": "#ffcc00",
            "rendered": True,
            "tokens_count": 4,
        }


class TestAnchorTargetVerificationAndSwaps:
    """Acceptance Case 2 pure engine semantics: direct v1 -> v2 and v1 -> null -> v2."""

    def _v1_words(self) -> list[dict]:
        return [
            {"text": "we", "start_s": 1.50, "end_s": 1.75},
            {"text": "um,", "start_s": 2.00, "end_s": 2.18},
            {"text": "ship", "start_s": 2.25, "end_s": 2.60},
        ]

    def _v2_words(self) -> list[dict]:
        return [
            {"text": "um", "start_s": 1.62, "end_s": 1.78},
            {"text": "do", "start_s": 1.80, "end_s": 1.98},
            {"text": "not", "start_s": 2.00, "end_s": 2.18},
            {"text": "ship", "start_s": 2.25, "end_s": 2.60},
        ]

    def test_direct_and_unbind_rebind_swaps_block_silent_not_suppression(self):
        assert normalize_anchor_word('"um,"') == "um"
        assert normalize_anchor_word("VoltaGrids.") == "voltagrids"

        authored, conflicts = validate_caption_edit_targets(
            [
                {
                    "id": "edit_drop_um",
                    "op": "suppress",
                    "source_id": "s1",
                    "from_ms": 2000,
                    "to_ms": 2180,
                }
            ],
            raw_words_by_source={"s1": self._v1_words(), "s2": []},
            bound_sources={"s1", "s2"},
            transcript_sha256_by_source={"s1": "sha_v1", "s2": "sha_s2"},
            newly_added_ids={"edit_drop_um"},
        )
        assert conflicts == []
        assert authored[0]["expected_words"] == ["um"]
        assert authored[0]["transcript_sha256"] == "sha_v1"

        # Passive derivation against v2 never silently suppresses "not".
        passive = apply_suppressions({"s1": self._v2_words()}, authored)
        assert [w["text"] for w in passive["s1"]] == ["um", "do", "not", "ship"]

        # (a) Direct v1 -> v2 swap rejects with candidate remap at 1620..1780 ms.
        with pytest.raises(CaptionAnchorError) as direct_err:
            validate_caption_edit_targets(
                authored,
                raw_words_by_source={"s1": self._v2_words(), "s2": []},
                bound_sources={"s1", "s2"},
                transcript_sha256_by_source={"s1": "sha_v2", "s2": "sha_s2"},
            )
        assert direct_err.value.reason == "transcript_swap_anchor_conflict"
        conflict = direct_err.value.details["conflicts"][0]
        assert conflict["expected_words"] == ["um"]
        assert conflict["observed_words"] == ["not"]
        assert conflict["candidate_remaps"] == [
            {"from_ms": 1620, "to_ms": 1780, "words": ["um"]}
        ]

        # (b) Two-step v1 -> null (unbind s1 while s2 stays bound) -> v2 (rebind).
        dormant_after_unbind, unbind_conflicts = validate_caption_edit_targets(
            authored,
            raw_words_by_source={"s2": []},
            bound_sources={"s2"},
            transcript_sha256_by_source={"s2": "sha_s2"},
        )
        assert unbind_conflicts == []
        assert dormant_after_unbind[0]["expected_words"] == ["um"]
        assert dormant_after_unbind[0]["transcript_sha256"] == "sha_v1"

        with pytest.raises(CaptionAnchorError) as rebind_err:
            validate_caption_edit_targets(
                dormant_after_unbind,
                raw_words_by_source={"s1": self._v2_words(), "s2": []},
                bound_sources={"s1", "s2"},
                transcript_sha256_by_source={"s1": "sha_v2", "s2": "sha_s2"},
            )
        assert rebind_err.value.reason == "transcript_swap_anchor_conflict"

        # Explicit drop_conflicting drops only the conflicting edit.
        dropped, dropped_conflicts = validate_caption_edit_targets(
            dormant_after_unbind,
            raw_words_by_source={"s1": self._v2_words(), "s2": []},
            bound_sources={"s1", "s2"},
            transcript_sha256_by_source={"s1": "sha_v2", "s2": "sha_s2"},
            anchor_conflict_resolution="drop_conflicting",
        )
        assert dropped == []
        assert len(dropped_conflicts) == 1

        # Explicit confirm_rebind_ids rebinds to v2's observed words + sha_v2.
        rebound, rebound_conflicts = validate_caption_edit_targets(
            dormant_after_unbind,
            raw_words_by_source={"s1": self._v2_words(), "s2": []},
            bound_sources={"s1", "s2"},
            transcript_sha256_by_source={"s1": "sha_v2", "s2": "sha_s2"},
            confirm_rebind_ids={"edit_drop_um"},
        )
        assert rebound_conflicts == []
        assert rebound[0]["expected_words"] == ["not"]
        assert rebound[0]["transcript_sha256"] == "sha_v2"

    def test_post_rule_break_binds_n_to_m_replacement_word(self):
        raw_words = [
            {"text": "Deploying", "start_s": 5.00, "end_s": 5.20},
            {"text": "pop", "start_s": 5.22, "end_s": 5.30},
            {"text": "up", "start_s": 5.30, "end_s": 5.38},
            {"text": "wall", "start_s": 5.38, "end_s": 5.46},
            {"text": "to", "start_s": 5.46, "end_s": 5.54},
            {"text": "grids", "start_s": 5.54, "end_s": 5.62},
        ]
        rules = [
            {
                "id": "rule_volta",
                "type": "replace",
                "match": ["pop", "up", "wall", "to", "grids"],
                "replacement": "pop-up VoltaGrids",
            }
        ]
        # Interpolated 2nd half of [5.22, 5.62] starts at 5.42 s (5420 ms).
        validated, conflicts = validate_caption_edit_targets(
            [
                {
                    "id": "edit_break_volta",
                    "op": "break",
                    "source_id": "s1",
                    "at_ms": 5420,
                    "expected_word": "VoltaGrids",
                }
            ],
            raw_words_by_source={"s1": raw_words},
            rules=rules,
            bound_sources={"s1"},
            transcript_sha256_by_source={"s1": "sha_v1"},
            newly_added_ids={"edit_break_volta"},
        )
        assert conflicts == []
        assert validated[0]["expected_word"] == "voltagrids"


class TestRecipeRulesAndUnboundSilentSources:
    """Recipe-scoped rules and explicit transcripts bindings leave silent/B-roll unbound."""

    def test_explicit_transcripts_binding_skips_unbound_broll_without_dummy_srt(
        self, test_video, tmp_path, monkeypatch
    ):
        runner = CliRunner()
        monkeypatch.chdir(tmp_path)
        _invoke(
            runner,
            "load",
            test_video,
            test_video,
            "--as",
            "interview",
            "--as",
            "broll",
            "--no-frames",
            "--no-transcribe",
        )
        inject_synthetic_transcript(
            tmp_path,
            [
                make_word("pop", 0.10, 0.25),
                make_word("up", 0.25, 0.40),
                make_word("wall", 0.40, 0.55),
                make_word("to", 0.55, 0.70),
                make_word("grids", 0.70, 0.90),
            ],
            [make_segment("pop up wall to grids", 0.10, 0.90)],
            source_id="interview",
        )
        # Note: broll intentionally has NO transcript file on disk, while still
        # carrying an audio stream in test_video.
        _invoke(
            runner,
            "scenes",
            "set",
            "--canvas",
            "short",
            "--scene",
            "talk=single",
            "--slot",
            "talk:main=interview",
            "--from",
            "0",
            "--to",
            "1.0",
            "--audio-from",
            "talk=interview",
            "--scene",
            "cutaway=single",
            "--slot",
            "cutaway:main=broll",
            "--from",
            "0",
            "--to",
            "0.8",
            "--audio-from",
            "cutaway=broll",
        )
        spec_path = tmp_path / "moviestar" / "spec.json"
        spec = json.loads(spec_path.read_text())
        spec["captions"] = [
            {
                "track": "captions",
                "transcripts": {"interview": "ver_interview_1", "broll": None},
                "style": "social-bold",
                "css": "font-family: DM Serif Display; color: #ffffff",
                "highlight": {"mode": "none", "color": None},
                "rules": [
                    {
                        "id": "rule_voltagrids",
                        "type": "replace",
                        "match": ["pop", "up", "wall", "to", "grids"],
                        "replacement": "pop-up VoltaGrids",
                    }
                ],
                "edits": [],
            }
        ]
        validate_spec(spec)
        spec_path.write_text(json.dumps(spec, indent=2))

        dumped = _invoke(runner, "captions", "dump")
        assert [cue["text"] for cue in dumped["cues"]] == ["pop-up VoltaGrids"]
        dump_file = tmp_path / "dumped_overlays.json"
        _invoke(runner, "overlays", "dump", "--out", str(dump_file))
        overlays_dumped = json.loads(dump_file.read_text())
        assert (
            overlays_dumped["overlays"][0]["style"]["resolved"]["font_family"]
            == "DM Serif Display"
        )
        assert (
            overlays_dumped["overlays"][0]["style"]["resolved"]["font_weight"]
            == "normal"
        )

        out_mp4 = tmp_path / "serif-broll.mp4"
        exported = _invoke(runner, "export", "--out", str(out_mp4))
        assert exported["status"] == "exported"
        assert out_mp4.is_file() and out_mp4.stat().st_size > 0
        [item] = exported["overlays"]["items"]
        assert item["text"] == "pop-up VoltaGrids"
        assert item["font"] == {
            "family": "DM Serif Display",
            "weight": "normal",
            "source": "bundled",
        }

    def test_spec_validation_rejects_invalid_recipe_rules_or_transcripts_map(self):
        base = {
            "version": "0.2",
            "sources": [{"id": "s1", "path": "a.mp4", "operations": []}],
            "composition": None,
            "overlays": [],
            "captions": [
                {
                    "track": "captions",
                    "transcripts": {"s1": 123},
                    "edits": [],
                }
            ],
            "revisions": [],
        }
        with pytest.raises(SpecValidationError, match="transcripts.s1"):
            validate_spec(base)


class TestFontsCueLimitsAndOverflowDiagnostics:
    """Acceptance Case 7: DM Serif Display + Inter, limits, and HarfBuzz overflows."""

    def test_bundled_fonts_and_unsupported_font_error(self, test_video, tmp_path, monkeypatch):
        assert BUNDLED_FONT_FAMILIES == ("DM Serif Display", "Inter")
        with pytest.raises(FontResolutionError) as cloud_exc:
            resolve_font("Comic Sans MS", bundled_only=True)
        assert "'DM Serif Display'" in str(cloud_exc.value)
        assert "'Inter'" in str(cloud_exc.value)

        with pytest.raises(FontResolutionError) as local_exc:
            resolve_font("NoSuchFontFamilyXYZ")
        assert "'DM Serif Display'" in str(local_exc.value)
        assert "'Inter'" in str(local_exc.value)

        # Also verify DM Serif Display renders via libass (spoken-word highlight).
        runner = CliRunner()
        monkeypatch.chdir(tmp_path)
        _invoke(runner, "load", test_video, "--as", "src_0", "--no-frames", "--no-transcribe")
        inject_synthetic_transcript(
            tmp_path,
            [make_word("Serif", 0.10, 0.45), make_word("highlight", 0.50, 0.90)],
            [make_segment("Serif highlight", 0.10, 0.90)],
        )
        _invoke(
            runner,
            "scenes",
            "set",
            "--canvas",
            "short",
            "--scene",
            "intro=single",
            "--slot",
            "intro:main=src_0",
            "--from",
            "0",
            "--to",
            "1.2",
            "--audio-from",
            "intro=src_0",
        )
        gen = _invoke(
            runner,
            "captions",
            "generate",
            "--style",
            "social-bold",
            "--css",
            "font-family: DM Serif Display",
            "--highlight",
            "spoken-word",
        )
        assert gen["overlays"][0]["style"]["resolved"]["font_family"] == "DM Serif Display"
        assert gen["overlays"][0]["style"]["resolved"]["font_weight"] == "normal"

        out_mp4 = tmp_path / "serif-libass.mp4"
        exported = _invoke(runner, "export", "--out", str(out_mp4))
        assert exported["status"] == "exported"
        assert out_mp4.is_file() and out_mp4.stat().st_size > 0
        [item] = exported["overlays"]["items"]
        assert item["font"] == {
            "family": "DM Serif Display",
            "weight": "normal",
            "source": "bundled",
        }
        assert item["highlight"]["mode"] == "spoken-word"
        assert item["highlight"]["rendered"] is True

    def test_strict_join_limits_and_break_at_cue_start_warning(self):
        words = [
            {
                "text": "alpha",
                "start_s": 0.0,
                "end_s": 0.4,
                "source_start_s": 0.0,
                "source": "s1",
                "scene": "sc1",
                "speaker": "spk_a",
            },
            {
                "text": "beta",
                "start_s": 0.5,
                "end_s": 0.9,
                "source_start_s": 0.5,
                "source": "s1",
                "scene": "sc1",
                "speaker": "spk_a",
            },
        ]
        cues = group_words_into_cues(words)
        _updated, _rep, break_warnings = apply_break_edits_with_report(
            cues,
            [{"id": "brk_0", "op": "break", "source_id": "s1", "at_ms": 0}],
        )
        assert len(break_warnings) == 1
        assert break_warnings[0]["code"] == "caption_break_already_at_cue_start"

        # Over-char-limit join raises CaptionJoinLimitError under strict_limits=True.
        long_a = {
            "text": "a" * 25,
            "from_s": 0.0,
            "to_s": 1.0,
            "source": "s1",
            "scene": "sc1",
            "tokens": [
                {
                    "text": "a" * 25,
                    "from_s": 0.0,
                    "to_s": 1.0,
                    "source": "s1",
                    "source_start_s": 0.0,
                    "speaker": "spk_a",
                }
            ],
        }
        long_b = {
            "text": "b" * 25,
            "from_s": 1.1,
            "to_s": 2.0,
            "source": "s1",
            "scene": "sc1",
            "tokens": [
                {
                    "text": "b" * 25,
                    "from_s": 1.1,
                    "to_s": 2.0,
                    "source": "s1",
                    "source_start_s": 1.1,
                    "speaker": "spk_a",
                }
            ],
        }
        with pytest.raises(CaptionJoinLimitError) as char_err:
            apply_join_edits_with_report(
                [long_a, long_b],
                [{"id": "jn_1", "op": "join", "source_id": "s1", "at_ms": 0}],
                strict_limits=True,
            )
        assert char_err.value.details["merged_chars"] == 51
        assert char_err.value.details["max_chars"] == 42
        assert char_err.value.details["boundary"] is None

        # Cross-speaker join raises CaptionJoinLimitError naming boundary == "speaker".
        spk_left = {
            "text": "hi",
            "from_s": 0.0,
            "to_s": 0.4,
            "source": "s1",
            "scene": "sc1",
            "tokens": [
                {
                    "text": "hi",
                    "from_s": 0.0,
                    "to_s": 0.4,
                    "source": "s1",
                    "source_start_s": 0.0,
                    "speaker": "spk_1",
                }
            ],
        }
        spk_right = {
            "text": "there",
            "from_s": 0.5,
            "to_s": 0.9,
            "source": "s1",
            "scene": "sc1",
            "tokens": [
                {
                    "text": "there",
                    "from_s": 0.5,
                    "to_s": 0.9,
                    "source": "s1",
                    "source_start_s": 0.5,
                    "speaker": "spk_2",
                }
            ],
        }
        with pytest.raises(CaptionJoinLimitError) as spk_err:
            apply_join_edits_with_report(
                [spk_left, spk_right],
                [{"id": "jn_spk", "op": "join", "source_id": "s1", "at_ms": 0}],
                strict_limits=True,
            )
        assert spk_err.value.details["boundary"] == "speaker"

    def test_harfbuzz_max_width_only_and_canvas_bounds_overflow_summarization(self):
        # 1) Single unbreakable token wider than 30% max-width (324px) while centered
        # inside a 1080x1920 canvas -> max_width overflow without canvas_bounds overflow.
        max_width_record = {
            "id": "cap_0001",
            "track": "captions",
            "kind": "caption",
            "source": "s1",
            "from": "0:00:01.000",
            "to": "0:00:02.500",
            "text": "interconnection-architecture",
            "z_index": 100,
            "position": {"anchor": "bottom-center", "margin_y": 240},
            "style": {
                "resolved": {
                    "font_family": "Inter",
                    "font_weight": "bold",
                    "font_size": 44,
                    "color": "#ffffff",
                    "max_width": "30%",
                }
            },
            "tokens": [
                {
                    "text": "interconnection-architecture",
                    "from": "0:00:01.000",
                    "to": "0:00:02.500",
                    "source": "s1",
                    "source_from": "0:00:11.000",
                }
            ],
        }
        # 2) Massive unbreakable token overflowing the 1080px canvas edges.
        canvas_record = {
            **max_width_record,
            "id": "cap_0002",
            "from": "0:00:20.000",
            "to": "0:00:22.000",
            "text": "distributed-microgrid-interconnection-architecture",
            "style": {
                "resolved": {
                    "font_family": "Inter",
                    "font_weight": "bold",
                    "font_size": 72,
                    "color": "#ffffff",
                    "max_width": "88%",
                }
            },
            "tokens": [
                {
                    "text": "distributed-microgrid-interconnection-architecture",
                    "from": "0:00:20.000",
                    "to": "0:00:22.000",
                    "source": "s1",
                    "source_from": "0:00:30.000",
                }
            ],
        }

        mw_plan = plan_overlays([max_width_record], (1080, 1920), 1.0, 2.5)["plans"][0]
        assert mw_plan["overflow"] is not None
        assert mw_plan["overflow"]["kind"] == "max_width"
        assert mw_plan["overflow"]["code"] == "captions_line_exceeds_max_width"

        cv_plan = plan_overlays([canvas_record], (1080, 1920), 20.0, 22.0)["plans"][0]
        assert cv_plan["overflow"] is not None
        assert cv_plan["overflow"]["kind"] == "canvas_bounds"
        assert cv_plan["overflow"]["code"] == "captions_canvas_overflow"

        summary, warnings = summarize_caption_overflows(
            [max_width_record, canvas_record],
            (1080, 1920),
            result_duration_s=30.0,
        )
        assert summary["total_cue_count"] == 2
        assert summary["canvas_bounds_cue_count"] == 1
        assert summary["max_width_only_cue_count"] == 1
        assert summary["truncated"] is False
        assert len(summary["buckets"]) == 2
        assert {w["code"] for w in warnings} == {
            "captions_canvas_overflow",
            "captions_line_exceeds_max_width",
        }

        # UTF-8 byte truncation never splits a 3-byte CJK codepoint or exceeds max_bytes.
        truncated = truncate_utf8_bytes("字" * 40, 80)
        assert len(truncated.encode("utf-8")) <= 80
        assert truncated.endswith("...")


class TestPR473ReviewRegressions:
    """Regressions for the four review findings on PR #473."""

    def test_suppressing_n_to_m_or_n_to_1_correction_leaves_only_neighbors(
        self, test_video, tmp_path, monkeypatch
    ):
        runner = CliRunner()
        monkeypatch.chdir(tmp_path)
        _invoke(
            runner,
            "load",
            test_video,
            "--as",
            "src_0",
            "--no-frames",
            "--no-transcribe",
        )
        words = [
            make_word("Deploying", 0.05, 0.25),
            make_word("pop", 0.30, 0.50),
            make_word("up", 0.50, 0.70),
            make_word("wall", 0.70, 0.90),
            make_word("to", 0.90, 1.10),
            make_word("grids", 1.10, 1.30),
            make_word("today.", 1.35, 1.75),
        ]
        segments = [
            make_segment("Deploying pop up wall to grids today.", 0.05, 1.75)
        ]
        inject_synthetic_transcript(tmp_path, words, segments)
        _invoke(
            runner,
            "scenes",
            "set",
            "--canvas",
            "short",
            "--scene",
            "intro=single",
            "--slot",
            "intro:main=src_0",
            "--from",
            "0",
            "--to",
            "1.9",
            "--audio-from",
            "intro=src_0",
        )
        _invoke(
            runner,
            "captions",
            "rules",
            "add",
            "--replace",
            "pop up wall to grids=pop-up VoltaGrids",
        )
        _invoke(runner, "captions", "generate")
        stored_spec = json.loads(
            (tmp_path / "moviestar" / "spec.json").read_text()
        )
        volta_tokens = [
            tok
            for ov in stored_spec["overlays"]
            for tok in ov["tokens"]
            if tok["text"] in {"pop-up", "VoltaGrids"}
        ]
        assert len(volta_tokens) == 2
        for tok in volta_tokens:
            assert len(tok["source_token_froms"]) == 5

        suppressed = _invoke(
            runner, "captions", "suppress", "--from", "0.3", "--to", "1.3"
        )
        assert suppressed["suppressed_words"] == ["pop-up", "VoltaGrids"]
        dumped = _invoke(runner, "captions", "dump")
        # Suppressing the 1.0s phrase leaves a 1.1s silence gap (> CUE_GAP_SECONDS),
        # so only the two neighboring words remain as two clean cues.
        assert [cue["text"] for cue in dumped["cues"]] == [
            "Deploying",
            "today.",
        ]

        # Also verify N -> 1 (replace 2 -> 1) removes all contributing raw words.
        _invoke(
            runner,
            "captions",
            "suppress",
            "--remove",
            suppressed["edit"]["id"],
        )
        _invoke(runner, "captions", "rules", "remove", "caption_rule_0001")
        _invoke(
            runner,
            "captions",
            "rules",
            "add",
            "--replace",
            "wall to=Volta",
        )
        _invoke(runner, "captions", "generate")
        sup_n1 = _invoke(
            runner, "captions", "suppress", "--from", "0.70", "--to", "1.10"
        )
        assert sup_n1["suppressed_words"] == ["Volta"]
        dumped_n1 = _invoke(runner, "captions", "dump")
        assert [cue["text"] for cue in dumped_n1["cues"]] == [
            "Deploying pop up grids today."
        ]

    def test_multispan_suppress_verifies_every_span_including_when_first_source_is_unbound(
        self,
    ):
        words_a_v1 = [
            {"text": "hello", "start_s": 0.50, "end_s": 0.80},
            {"text": "um", "start_s": 1.00, "end_s": 1.20},
        ]
        words_b_v1 = [
            {"text": "uh", "start_s": 2.00, "end_s": 2.20},
            {"text": "world", "start_s": 2.30, "end_s": 2.60},
        ]
        words_b_v2 = [
            {"text": "not", "start_s": 2.00, "end_s": 2.20},
            {"text": "world", "start_s": 2.30, "end_s": 2.60},
        ]
        authored, conflicts = validate_caption_edit_targets(
            [
                {
                    "id": "edit_multi",
                    "op": "suppress",
                    "spans": [
                        {"source": "A", "from_s": 1.00, "to_s": 1.20},
                        {"source": "B", "from_s": 2.00, "to_s": 2.20},
                    ],
                }
            ],
            raw_words_by_source={"A": words_a_v1, "B": words_b_v1},
            bound_sources={"A", "B"},
            transcript_sha256_by_source={"A": "sha_a1", "B": "sha_b1"},
        )
        assert conflicts == []
        assert authored[0]["spans"][0]["expected_words"] == ["um"]
        assert authored[0]["spans"][0]["transcript_sha256"] == "sha_a1"
        assert authored[0]["spans"][1]["expected_words"] == ["uh"]
        assert authored[0]["spans"][1]["transcript_sha256"] == "sha_b1"

        # Passive derivation never silently removes "not" on B after B changes.
        passive = apply_suppressions(
            {"A": words_a_v1, "B": words_b_v2}, authored
        )
        assert [w["text"] for w in passive["A"]] == ["hello"]
        assert [w["text"] for w in passive["B"]] == ["not", "world"]

        # Swapping only B's transcript fails default validation on B's span.
        with pytest.raises(CaptionAnchorError) as swap_b_err:
            validate_caption_edit_targets(
                authored,
                raw_words_by_source={"A": words_a_v1, "B": words_b_v2},
                bound_sources={"A", "B"},
                transcript_sha256_by_source={"A": "sha_a1", "B": "sha_b2"},
            )
        assert swap_b_err.value.reason == "transcript_swap_anchor_conflict"
        assert swap_b_err.value.details["conflicts"][0]["source_id"] == "B"
        assert swap_b_err.value.details["conflicts"][0]["expected_words"] == ["uh"]
        assert swap_b_err.value.details["conflicts"][0]["observed_words"] == ["not"]

        # Unbinding A while swapping B still checks B's span and rejects!
        with pytest.raises(CaptionAnchorError) as unbound_first_err:
            validate_caption_edit_targets(
                authored,
                raw_words_by_source={"B": words_b_v2},
                bound_sources={"B"},
                transcript_sha256_by_source={"B": "sha_b2"},
            )
        assert unbound_first_err.value.reason == "transcript_swap_anchor_conflict"
        assert unbound_first_err.value.details["conflicts"][0]["source_id"] == "B"

    def test_cli_captions_join_rejects_speaker_and_same_source_scene_boundaries_without_mutating_spec(
        self, test_video, tmp_path, monkeypatch
    ):
        runner = CliRunner()
        monkeypatch.chdir(tmp_path)
        _invoke(
            runner,
            "load",
            test_video,
            "--as",
            "src_0",
            "--no-frames",
            "--no-transcribe",
        )
        words = [
            {**make_word("one", 0.10, 0.40), "speaker": "SPEAKER_A"},
            {**make_word("two", 0.45, 0.80), "speaker": "SPEAKER_A"},
            {**make_word("three", 0.95, 1.30), "speaker": "SPEAKER_B"},
            {**make_word("four", 1.35, 1.70), "speaker": "SPEAKER_B"},
        ]
        segments = [make_segment("one two three four", 0.10, 1.70)]
        inject_synthetic_transcript(tmp_path, words, segments)

        # 1) Cross-speaker boundary on a single scene.
        _invoke(
            runner,
            "scenes",
            "set",
            "--canvas",
            "short",
            "--scene",
            "talk=single",
            "--slot",
            "talk:main=src_0",
            "--from",
            "0",
            "--to",
            "1.9",
            "--audio-from",
            "talk=src_0",
        )
        _invoke(runner, "captions", "generate")
        spec_path = tmp_path / "moviestar" / "spec.json"
        spec_before_speaker = spec_path.read_bytes()

        res_speaker = runner.invoke(
            cli, ["captions", "join", "--after-word", "two"]
        )
        assert res_speaker.exit_code == 1, res_speaker.stdout
        err_speaker = json.loads(res_speaker.stdout)
        assert "speaker boundary" in err_speaker["error"]
        assert spec_path.read_bytes() == spec_before_speaker

        # 2) Same-source scene boundary (same speaker across scene_a -> scene_b).
        same_spk_words = [
            make_word("one", 0.10, 0.40),
            make_word("two", 0.45, 0.80),
            make_word("three", 1.05, 1.35),
            make_word("four", 1.40, 1.75),
        ]
        inject_synthetic_transcript(tmp_path, same_spk_words, segments)
        _invoke(
            runner,
            "scenes",
            "set",
            "--canvas",
            "short",
            "--scene",
            "scene_a=single",
            "--slot",
            "scene_a:main=src_0",
            "--from",
            "0",
            "--to",
            "0.9",
            "--audio-from",
            "scene_a=src_0",
            "--scene",
            "scene_b=single",
            "--slot",
            "scene_b:main=src_0",
            "--from",
            "0.9",
            "--to",
            "1.9",
            "--audio-from",
            "scene_b=src_0",
        )
        _invoke(runner, "captions", "generate")
        spec_before_scene = spec_path.read_bytes()

        res_scene = runner.invoke(
            cli, ["captions", "join", "--after-word", "two"]
        )
        assert res_scene.exit_code == 1, res_scene.stdout
        err_scene = json.loads(res_scene.stdout)
        assert "scene boundary" in err_scene["error"]
        assert spec_path.read_bytes() == spec_before_scene

    def test_rules_do_not_match_or_interpolate_across_scene_cuts_or_reordered_windows(
        self,
    ):
        from moviestar.captions import map_words_through_windows

        raw_words = {
            "s1": [
                {"text": "wall", "start_s": 1.00, "end_s": 1.20},
                {"text": "pop", "start_s": 10.00, "end_s": 10.20},
                {"text": "up", "start_s": 10.20, "end_s": 10.40},
            ]
        }
        # Reordered same-source cut: scene A plays 10.0-10.5s, scene B plays 1.0-1.5s.
        reordered_windows = [
            {
                "source": "s1",
                "source_from": 10.0,
                "source_to": 10.5,
                "result_from": 0.0,
                "scene": "scene_a",
            },
            {
                "source": "s1",
                "source_from": 1.0,
                "source_to": 1.5,
                "result_from": 0.5,
                "scene": "scene_b",
            },
        ]
        mapped, _unmapped = map_words_through_windows(
            raw_words, reordered_windows
        )
        rule = {
            "id": "rule_cross_cut",
            "type": "replace",
            "match": ["pop", "up", "wall"],
            "replacement": "pop-up wall",
        }
        transformed, report = apply_caption_rules(mapped, [rule])
        assert report["applications_count"] == 0
        assert [w["text"] for w in transformed] == ["pop", "up", "wall"]
        assert [w["source_start_s"] for w in transformed] == [10.0, 10.2, 1.0]
        assert [w["scene"] for w in transformed] == [
            "scene_a",
            "scene_a",
            "scene_b",
        ]
        cues = group_words_into_cues(transformed)
        assert [(c["scene"], c["text"]) for c in cues] == [
            ("scene_a", "pop up"),
            ("scene_b", "wall"),
        ]

        # Forward interior cut without named scenes (edited single-source timeline
        # cutting out [1.5, 10.0)) must also reject cross-cut rule interpolation.
        interior_cut_windows = [
            {
                "source": "s1",
                "source_from": 0.8,
                "source_to": 1.5,
                "result_from": 0.0,
            },
            {
                "source": "s1",
                "source_from": 10.0,
                "source_to": 10.6,
                "result_from": 0.7,
            },
        ]
        mapped_cut, _ = map_words_through_windows(
            {
                "s1": [
                    {"text": "pop", "start_s": 1.00, "end_s": 1.20},
                    {"text": "up", "start_s": 1.20, "end_s": 1.45},
                    {"text": "wall", "start_s": 10.05, "end_s": 10.30},
                ]
            },
            interior_cut_windows,
        )
        transformed_cut, report_cut = apply_caption_rules(mapped_cut, [rule])
        assert report_cut["applications_count"] == 0
        assert [w["source_start_s"] for w in transformed_cut] == [
            1.0,
            1.2,
            10.05,
        ]
