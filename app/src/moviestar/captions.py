"""Caption compilers: transcript words and SRT/VTT cues into caption
overlay records.

Captions are generated timed overlays. This module owns the
pure logic: grouping transcript words into readable cues, mapping
source-time words into composition result-time through audio windows,
and parsing caption files. The CLI layer builds the windows (it knows
the composition shapes) and persists the resulting overlay records.

Cue policy (deterministic, documented in envelopes): a new cue starts
when adding the next word would exceed ``MAX_CUE_CHARS`` characters,
the silence gap since the previous word exceeds ``CUE_GAP_SECONDS``,
or the cue would run longer than ``MAX_CUE_SECONDS``.
"""

from __future__ import annotations

import copy
import re
import unicodedata

from .timecodes import parse_timecode

MAX_CUE_CHARS = 42
MAX_CUE_SECONDS = 3.5
CUE_GAP_SECONDS = 0.8

CUE_POLICY = {
    "max_chars": MAX_CUE_CHARS,
    "max_seconds": MAX_CUE_SECONDS,
    "gap_seconds": CUE_GAP_SECONDS,
}

CAPTION_RULE_TYPES = {"merge", "replace", "split"}


def parse_caption_rule_expression(expression: str, rule_type: str) -> dict:
    """Parse ``MATCH=REPLACEMENT`` into one exact caption token rule.

    Same-cardinality ``replace`` rules (`N == M`) let each replacement word
    inherit its matched token's exact timing and provenance. Generalized
    ``replace`` rules (`N != M`) span the matched token range, preserving
    verified outer bounds when `M == 1` and interpolating `M` equal slices
    marked ``timing_verified: False`` (`timing_source: "rule_interpolated"`)
    when `M >= 2`. ``merge`` (`N >= 2, M == 1`) and ``split`` (`N == 1,
    M >= 2`) remain explicit aliases for collapsing and expanding tokens.
    """
    if rule_type not in CAPTION_RULE_TYPES:
        raise ValueError(
            f"Unknown caption rule type {rule_type!r}; expected merge, replace, "
            "or split."
        )
    match_text, separator, replacement = str(expression).partition("=")
    match = match_text.split()
    replacement_tokens = replacement.split()
    if not separator or not match or not replacement_tokens:
        raise ValueError(
            "Caption rules use MATCH=REPLACEMENT with non-empty text on "
            "both sides."
        )
    if rule_type == "merge":
        if len(match) < 2:
            raise ValueError("A merge rule must match at least two tokens.")
        if len(replacement_tokens) != 1:
            raise ValueError(
                "A merge rule must produce exactly one replacement token."
            )
    elif rule_type == "split":
        if len(match) != 1 or len(replacement_tokens) < 2:
            raise ValueError(
                "A split rule must expand one token into two or more "
                "replacement tokens."
            )
    return {
        "type": rule_type,
        "match": match,
        "replacement": " ".join(replacement_tokens),
    }


def validate_caption_rules(rules, *, where: str = "project.caption_rules") -> None:
    """Validate an optional project-level or recipe-level caption rule array."""
    if not isinstance(rules, list):
        raise ValueError(f"{where} must be an array.")
    seen_ids: set[str] = set()
    for index, rule in enumerate(rules):
        item_where = f"{where}[{index}]"
        if not isinstance(rule, dict):
            raise ValueError(f"{item_where} must be an object.")
        for field in ("id", "type", "match", "replacement"):
            if field not in rule:
                raise ValueError(
                    f"{item_where} is missing required field {field!r}."
                )
        rule_id = rule["id"]
        if not isinstance(rule_id, str) or not rule_id:
            raise ValueError(f"{item_where}.id must be a non-empty string.")
        if rule_id in seen_ids:
            raise ValueError(f"{where} has duplicate id {rule_id!r}.")
        seen_ids.add(rule_id)
        rule_type = rule["type"]
        if rule_type not in CAPTION_RULE_TYPES:
            raise ValueError(
                f"{item_where}.type must be merge, replace, or split."
            )
        match = rule["match"]
        if (
            not isinstance(match, list)
            or not match
            or any(not isinstance(token, str) or not token for token in match)
        ):
            raise ValueError(
                f"{item_where}.match must be a non-empty string array."
            )
        replacement = rule["replacement"]
        replacement_tokens = (
            replacement.split() if isinstance(replacement, str) else []
        )
        if not replacement_tokens:
            raise ValueError(f"{item_where}.replacement must contain text.")
        if rule_type == "merge":
            if len(match) < 2:
                raise ValueError(
                    f"{item_where}: a merge rule must match at least two tokens."
                )
            if len(replacement_tokens) != 1:
                raise ValueError(
                    f"{item_where}: a merge rule must produce exactly one token."
                )
        elif rule_type == "split":
            if len(match) != 1 or len(replacement_tokens) < 2:
                raise ValueError(
                    f"{item_where}: a split rule must expand one token into two "
                    "or more replacement tokens."
                )


def rule_timing_effect(rule: dict, applications_count: int = 1) -> str:
    """Return ``"none"``, ``"preserved"``, or ``"estimated"`` for a rule."""
    if not applications_count:
        return "none"
    replacement_count = len(str(rule.get("replacement", "")).split())
    match_count = len(rule.get("match") or [])
    if rule.get("type") == "split" or (
        rule.get("type") == "replace"
        and match_count != replacement_count
        and replacement_count >= 2
    ):
        return "estimated"
    return "preserved"


def next_caption_rule_id(rules: list[dict]) -> str:
    """Return the next stable ``caption_rule_NNNN`` project rule ID."""
    highest = 0
    for rule in rules:
        rule_id = rule.get("id") if isinstance(rule, dict) else None
        if not isinstance(rule_id, str) or not rule_id.startswith("caption_rule_"):
            continue
        suffix = rule_id.removeprefix("caption_rule_")
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    return f"caption_rule_{highest + 1:04d}"


def _is_punctuation(text: str) -> bool:
    return all(unicodedata.category(char).startswith("P") for char in text)


def _match_rule_token(
    text: str, token: str, *, allow_lead: bool, allow_trail: bool
) -> tuple[str, str] | None:
    """Return the punctuation around ``token`` in ``text``, or ``None``.

    A word matches when it equals the rule token exactly, or differs only
    by leading/trailing Unicode punctuation (``Moviestar.`` matches
    ``Moviestar``). The surrounding punctuation is returned so the
    replacement can keep it.
    """
    if text == token:
        return "", ""
    start = text.find(token)
    while start != -1:
        lead, trail = text[:start], text[start + len(token) :]
        if (
            (allow_lead or not lead)
            and (allow_trail or not trail)
            and _is_punctuation(lead)
            and _is_punctuation(trail)
        ):
            return lead, trail
        start = text.find(token, start + 1)
    return None


def _keep_punctuation(lead: str, text: str, trail: str) -> str:
    """Wrap a replacement in kept punctuation without doubling it.

    Punctuation the replacement already carries at that edge is not added
    again: ``AI.`` with ``AI=A.I.`` becomes ``A.I.``, not ``A.I..``, while
    ``AI."`` becomes ``A.I."``.
    """
    for size in range(min(len(lead), len(text)), 0, -1):
        if text.startswith(lead[-size:]):
            lead = lead[:-size]
            break
    for size in range(min(len(trail), len(text)), 0, -1):
        if text.endswith(trail[:size]):
            trail = trail[size:]
            break
    return lead + text + trail


def _match_rule(candidate: list[dict], rule: dict) -> list[tuple[str, str]] | None:
    """Match one rule against candidate words, returning per-word punctuation.

    Replace rules keep every word's own punctuation. Merge and split rules
    collapse or expand tokens, so only the outer edges may carry punctuation;
    punctuation between merged tokens would otherwise be silently dropped.
    """
    match = rule["match"]
    if len(candidate) != len(match):
        return None
    per_word = rule["type"] == "replace"
    last = len(match) - 1
    affixes = []
    for index, (word, token) in enumerate(zip(candidate, match)):
        found = _match_rule_token(
            str(word.get("text", "")),
            token,
            allow_lead=per_word or index == 0,
            allow_trail=per_word or index == last,
        )
        if found is None:
            return None
        affixes.append(found)
    return affixes


def _contributing_source_starts(words: list[dict]) -> list[float]:
    """Collect all contributing raw transcript word ``start_s`` anchors in
    order across ``words`` so multi-token ``merge`` / ``replace`` / ``split``
    outputs preserve every raw word needed for atomic suppression."""
    starts: list[float] = []
    seen: set[float] = set()
    for word in words:
        raw_list = word.get("source_token_starts_s")
        if isinstance(raw_list, list) and raw_list:
            items = [round(float(val), 3) for val in raw_list if val is not None]
        elif word.get("source_token_start_s") is not None:
            items = [round(float(word["source_token_start_s"]), 3)]
        elif word.get("source_start_s") is not None:
            items = [round(float(word["source_start_s"]), 3)]
        else:
            items = []
        for ts in items:
            if ts not in seen:
                seen.add(ts)
                starts.append(ts)
    return starts


def _same_rule_window(candidate: list[dict]) -> bool:
    """Return True iff ``candidate`` stays within one continuous source,
    speaker, scene, and routed source-time window (never matching or
    interpolating across scene cuts, interior cuts, or reordered clips)."""
    if not candidate:
        return False
    first = candidate[0]
    for prev, curr in zip(candidate, candidate[1:]):
        if (
            curr.get("source") != first.get("source")
            or curr.get("speaker") != first.get("speaker")
            or curr.get("scene") != first.get("scene")
            or curr.get("window_id") != first.get("window_id")
        ):
            return False
        prev_src_start = prev.get("source_start_s")
        curr_src_start = curr.get("source_start_s")
        if prev_src_start is not None and curr_src_start is not None:
            p_ss = float(prev_src_start)
            c_ss = float(curr_src_start)
            if c_ss < p_ss - 1e-3:
                return False
            p_rs = float(prev["start_s"])
            p_re = float(prev["end_s"])
            c_rs = float(curr["start_s"])
            c_re = float(curr["end_s"])
            if prev.get("source_end_s") is not None:
                p_se = float(prev["source_end_s"])
                c_se = float(curr.get("source_end_s", c_ss))
                src_gap = c_ss - p_se
                res_gap = c_rs - p_re
                speeds: list[float] = []
                if (p_re - p_rs) >= 0.01 and (p_se - p_ss) > 0:
                    speeds.append((p_se - p_ss) / (p_re - p_rs))
                if (c_re - c_rs) >= 0.01 and (c_se - c_ss) > 0:
                    speeds.append((c_se - c_ss) / (c_re - c_rs))
                if not speeds:
                    speeds.append(1.0)
                if not any(
                    abs(src_gap - k * res_gap) <= max(0.006, 0.006 * k)
                    for k in speeds
                ):
                    return False
            else:
                if abs((c_ss - p_ss) - (c_rs - p_rs)) > 0.006:
                    return False
    return True


def apply_caption_rules(
    words: list[dict], rules: list[dict]
) -> tuple[list[dict], dict]:
    """Apply project rules to result-time transcript words.

    Rules run in stored order and each rule scans left-to-right using
    non-overlapping matches. Tokens match case-sensitively but ignore
    leading/trailing punctuation on the transcript word, which is kept in
    the output. A match cannot cross a source, speaker, scene, or
    discontinuous source-window boundary.
    Split and N-to-M timing is interpolated evenly in both result and source
    time while carrying every contributing raw transcript word start anchor
    for atomic suppression.
    """
    validate_caption_rules(rules)
    transformed = copy.deepcopy(words)
    applied: list[dict] = []
    per_rule: list[dict] = []
    applications_count = 0

    for rule in rules:
        match_len = len(rule["match"])
        replacement_tokens = rule["replacement"].split()
        rule_applications = 0
        output: list[dict] = []
        index = 0
        while index < len(transformed):
            candidate = transformed[index : index + match_len]
            same_boundary = _same_rule_window(candidate)
            affixes = _match_rule(candidate, rule) if same_boundary else None
            if affixes is not None:
                lead, trail = affixes[0][0], affixes[-1][1]
                rep_len = len(replacement_tokens)
                raw_starts = _contributing_source_starts(candidate)
                if rule["type"] == "merge" or (
                    rule["type"] == "replace" and rep_len == 1 and match_len > 1
                ):
                    replacement = copy.deepcopy(candidate[0])
                    replacement["text"] = _keep_punctuation(
                        lead, replacement_tokens[0], trail
                    )
                    replacement["end_s"] = candidate[-1]["end_s"]
                    if candidate[-1].get("source_end_s") is not None:
                        replacement["source_end_s"] = candidate[-1][
                            "source_end_s"
                        ]
                    if raw_starts:
                        replacement["source_token_start_s"] = raw_starts[0]
                        if len(raw_starts) > 1:
                            replacement["source_token_starts_s"] = list(
                                raw_starts
                            )
                    if any("timing_verified" in w for w in candidate):
                        all_verified = all(
                            bool(w.get("timing_verified")) for w in candidate
                        )
                        replacement["timing_verified"] = all_verified
                        if not all_verified:
                            unverified_src = next(
                                (
                                    w.get("timing_source")
                                    for w in candidate
                                    if w.get("timing_source")
                                ),
                                None,
                            )
                            if unverified_src is not None:
                                replacement["timing_source"] = unverified_src
                    output.append(replacement)
                elif rule["type"] == "split" or (
                    rule["type"] == "replace" and rep_len != match_len
                ):
                    first = candidate[0]
                    last_word = candidate[-1]
                    count = rep_len
                    result_start = float(first["start_s"])
                    result_end = float(last_word["end_s"])
                    source_start = first.get("source_start_s")
                    source_end = last_word.get("source_end_s")
                    source_token_start = (
                        raw_starts[0]
                        if raw_starts
                        else first.get("source_token_start_s", source_start)
                    )
                    for split_index, replacement_text in enumerate(
                        replacement_tokens
                    ):
                        replacement = copy.deepcopy(first)
                        replacement["text"] = _keep_punctuation(
                            lead if split_index == 0 else "",
                            replacement_text,
                            trail if split_index == count - 1 else "",
                        )
                        replacement["start_s"] = round(
                            result_start
                            + (result_end - result_start) * split_index / count,
                            3,
                        )
                        replacement["end_s"] = round(
                            result_start
                            + (result_end - result_start)
                            * (split_index + 1)
                            / count,
                            3,
                        )
                        if source_start is not None and source_end is not None:
                            replacement["source_start_s"] = round(
                                float(source_start)
                                + (float(source_end) - float(source_start))
                                * split_index
                                / count,
                                3,
                            )
                            replacement["source_end_s"] = round(
                                float(source_start)
                                + (float(source_end) - float(source_start))
                                * (split_index + 1)
                                / count,
                                3,
                            )
                            replacement["source_token_start_s"] = (
                                source_token_start
                            )
                            if len(raw_starts) > 1:
                                replacement["source_token_starts_s"] = list(
                                    raw_starts
                                )
                        replacement["timing_verified"] = False
                        replacement["timing_source"] = "rule_interpolated"
                        output.append(replacement)
                else:
                    for original, replacement_text, (
                        word_lead,
                        word_trail,
                    ) in zip(candidate, replacement_tokens, affixes):
                        replacement = copy.deepcopy(original)
                        replacement["text"] = _keep_punctuation(
                            word_lead, replacement_text, word_trail
                        )
                        output.append(replacement)
                index += match_len
                rule_applications += 1
                continue
            output.append(copy.deepcopy(transformed[index]))
            index += 1
        transformed = output
        per_rule.append(
            {"id": rule["id"], "applications_count": rule_applications}
        )
        if rule_applications:
            applied.append(
                {
                    "id": rule["id"],
                    "applications_count": rule_applications,
                }
            )
            applications_count += rule_applications

    return transformed, {
        "configured_count": len(rules),
        "applied_rules_count": len(applied),
        "applications_count": applications_count,
        "applied": applied,
        "rules": per_rule,
        "unmatched_rule_ids": [
            item["id"] for item in per_rule if not item["applications_count"]
        ],
    }


def _single_line_preview(text: str, limit: int = 80) -> str:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def normalized_caption_token_text(tokens: list[dict]) -> str:
    """Return the caption text implied by token text, with whitespace
    collapsed the same way generated cues do."""
    return " ".join(
        part
        for part in (
            " ".join(str(token.get("text") or "").split()) for token in tokens
        )
        if part
    )


def caption_text_matches_tokens(text: str, tokens: list[dict]) -> bool:
    """Whether stored caption text still matches its word-token text."""
    return " ".join(str(text).split()) == normalized_caption_token_text(tokens)


def validate_caption_overlay_content(records: list[dict]) -> list[dict]:
    """Find non-fatal caption/token issues in canonical overlay records.

    Returns issue dicts with ``code``, ``message``, ``overlay_id`` and
    optional details. These are warnings at authoring/import time because
    base caption rendering can still proceed, but spoken-word highlighting
    would flicker, skip words, or show stale token text.
    """
    issues: list[dict] = []
    for record in records:
        tokens = record.get("tokens")
        if not tokens or not isinstance(tokens, list):
            continue
        oid = record.get("id") or "<unknown>"
        bad_indexes = []
        for index, token in enumerate(tokens):
            if not isinstance(token, dict):
                continue
            try:
                t_from = parse_timecode(token["from"])
                t_to = parse_timecode(token["to"])
            except (KeyError, TypeError, ValueError):
                continue
            if t_to <= t_from:
                bad_indexes.append(index)
        if bad_indexes:
            count = len(bad_indexes)
            issues.append(
                {
                    "code": "captions_zero_duration_tokens",
                    "overlay_id": oid,
                    "token_indexes": bad_indexes,
                    "token_count": count,
                    "message": (
                        f"{oid}: {count} word token(s) have zero or negative "
                        "duration; spoken-word highlighting may flicker or "
                        "skip those words. Regenerate captions or fix token "
                        "from/to values via overlays dump/set."
                    ),
                }
            )
        if not caption_text_matches_tokens(record.get("text", ""), tokens):
            token_text = normalized_caption_token_text(tokens)
            issues.append(
                {
                    "code": "captions_token_text_drift",
                    "overlay_id": oid,
                    "token_text": token_text,
                    "message": (
                        f"{oid}: caption text does not match its word tokens; "
                        f"tokens read {_single_line_preview(token_text)!r}. "
                        "Spoken-word highlighting may show stale words. "
                        "Regenerate captions or update tokens via overlays "
                        "dump/set."
                    ),
                }
            )
    return issues

_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)
# VTT allows MM:SS.mmm without the hour field.
_VTT_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})\.(\d{3})\s*-->\s*"
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})\.(\d{3})"
)
_VTT_TAG_RE = re.compile(r"<[^>]*>")


class CaptionParseError(ValueError):
    """Raised when a caption file can't be parsed into cues."""


def map_words_through_windows(
    words_by_source: dict[str, list[dict]],
    windows: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Map source-time transcript words into result-time.

    ``windows`` describe what audio is heard when:
    ``{"source", "source_from", "source_to", "result_from"}`` — the
    source range plays starting at ``result_from``, half-open. Words
    are assigned to a window when the word's midpoint falls inside the
    window's source range, so boundary words land in exactly one
    window.

    Returns ``(mapped_words, unmapped_spans)``. Mapped words carry result-time
    ``start_s``/``end_s`` plus source-time ``source_start_s``/``source_end_s``
    anchors and are sorted. Unmapped spans report transcript ranges no window
    plays, per source.
    """
    mapped: list[dict] = []
    used_by_source: dict[str, list[tuple[float, float]]] = {}
    for window in windows:
        source = window["source"]
        s_from = float(window["source_from"])
        s_to = float(window["source_to"])
        r_from = float(window["result_from"])
        speed = float(window.get("speed", 1.0))
        used_by_source.setdefault(source, []).append((s_from, s_to))
        for word in words_by_source.get(source, []):
            mid = (word["start_s"] + word["end_s"]) / 2
            if not (s_from <= mid < s_to):
                continue
            start = max(word["start_s"], s_from)
            end = min(word["end_s"], s_to)
            mapped.append(
                {
                    "text": word["text"],
                    "start_s": round(r_from + (start - s_from) / speed, 3),
                    "end_s": round(r_from + (end - s_from) / speed, 3),
                    # Source-time anchor: word-anchored recipe edits
                    # (break/join/suppress) key on this, so they follow
                    # the word through every timeline change.
                    "source_start_s": round(word["start_s"], 3),
                    "source_end_s": round(word["end_s"], 3),
                    **(
                        {"scene": window["scene"]}
                        if window.get("scene") is not None
                        else {}
                    ),
                    **(
                        {"window_id": window["window_id"]}
                        if window.get("window_id") is not None
                        else {}
                    ),
                    "source": source,
                    **(
                        {"speaker": word["speaker"]}
                        if word.get("speaker") is not None
                        else {}
                    ),
                    **(
                        {"timing_verified": bool(word["timing_verified"])}
                        if "timing_verified" in word
                        else {}
                    ),
                    **(
                        {"timing_source": word["timing_source"]}
                        if word.get("timing_source") is not None
                        else {}
                    ),
                }
            )
    mapped.sort(key=lambda w: (w["start_s"], w["end_s"]))

    unmapped: list[dict] = []
    for source, words in words_by_source.items():
        ranges = sorted(used_by_source.get(source, []))
        missed = [
            w
            for w in words
            if not any(
                lo <= (w["start_s"] + w["end_s"]) / 2 < hi for lo, hi in ranges
            )
        ]
        if missed:
            unmapped.append(
                {
                    "source": source,
                    "words": len(missed),
                    "source_span": {
                        "from_s": round(missed[0]["start_s"], 3),
                        "to_s": round(missed[-1]["end_s"], 3),
                    },
                }
            )
    return mapped, unmapped


def group_words_into_cues(words: list[dict]) -> list[dict]:
    """Group result-time words into caption cues per ``CUE_POLICY``.

    Returns ``{"text", "from_s", "to_s", "tokens"}`` dicts; tokens
    preserve per-word timing for spoken-word highlighting.
    """
    cues: list[dict] = []
    current: list[dict] = []

    def flush() -> None:
        if not current:
            return
        cues.append(
            {
                "text": " ".join(w["text"] for w in current),
                "from_s": current[0]["start_s"],
                "to_s": current[-1]["end_s"],
                **(
                    {"source": current[0]["source"]}
                    if current[0].get("source") is not None
                    else {}
                ),
                **(
                    {"scene": current[0]["scene"]}
                    if current[0].get("scene") is not None
                    else {}
                ),
                "tokens": [
                    {
                        "text": w["text"],
                        "from_s": w["start_s"],
                        "to_s": w["end_s"],
                        **(
                            {"source": w["source"]}
                            if w.get("source") is not None
                            else {}
                        ),
                        **(
                            {"source_start_s": w["source_start_s"]}
                            if w.get("source_start_s") is not None
                            else {}
                        ),
                        **(
                            {"source_token_start_s": w["source_token_start_s"]}
                            if w.get("source_token_start_s") is not None
                            else {}
                        ),
                        **(
                            {
                                "source_token_starts_s": list(
                                    w["source_token_starts_s"]
                                )
                            }
                            if w.get("source_token_starts_s")
                            else {}
                        ),
                        **(
                            {"scene": w["scene"]}
                            if w.get("scene") is not None
                            else {}
                        ),
                        **(
                            {"speaker": w["speaker"]}
                            if w.get("speaker") is not None
                            else {}
                        ),
                        **(
                            {"timing_verified": bool(w["timing_verified"])}
                            if "timing_verified" in w
                            else {}
                        ),
                        **(
                            {"timing_source": w["timing_source"]}
                            if w.get("timing_source") is not None
                            else {}
                        ),
                    }
                    for w in current
                ],
            }
        )
        current.clear()

    for word in words:
        if not word["text"]:
            continue
        if current:
            chars = len(" ".join(w["text"] for w in current)) + 1 + len(
                word["text"]
            )
            gap = word["start_s"] - current[-1]["end_s"]
            duration = word["end_s"] - current[0]["start_s"]
            if (
                chars > MAX_CUE_CHARS
                or gap > CUE_GAP_SECONDS
                or duration > MAX_CUE_SECONDS
                or word.get("source") != current[-1].get("source")
                # Scene and speaker changes are hard boundaries (#351):
                # a cue never spans two scenes or two speakers, even
                # when the audio source is the same.
                or word.get("scene") != current[-1].get("scene")
                or word.get("speaker") != current[-1].get("speaker")
            ):
                flush()
        current.append(word)
    flush()
    return [cue for cue in cues if cue["to_s"] > cue["from_s"]]


def segments_to_cues(segments: list[dict]) -> list[dict]:
    """Fallback when the transcript has segment timing only: one cue
    per transcript segment, no tokens (no word timing to highlight)."""
    cues = []
    for seg in segments:
        text = (seg["text"] or "").strip()
        if not text or seg["to_s"] <= seg["from_s"]:
            continue
        cues.append(
            {
                "text": text,
                "from_s": seg["from_s"],
                "to_s": seg["to_s"],
                "tokens": None,
            }
        )
    return cues


def _srt_seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_srt(content: str) -> list[dict]:
    """Parse SRT content into ``{"from_s", "to_s", "text"}`` cues.
    Line breaks inside a cue are preserved as ``\\n`` in the text."""
    cues: list[dict] = []
    for block in re.split(r"\n\s*\n", content.replace("\r\n", "\n").strip()):
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        time_index = next(
            (i for i, line in enumerate(lines) if _SRT_TIME_RE.search(line)),
            None,
        )
        if time_index is None:
            raise CaptionParseError(
                f"SRT block without a 'HH:MM:SS,mmm --> HH:MM:SS,mmm' "
                f"timing line: {lines[0][:60]!r}"
            )
        match = _SRT_TIME_RE.search(lines[time_index])
        text = "\n".join(lines[time_index + 1:]).strip()
        if not text:
            continue
        cues.append(
            {
                "from_s": _srt_seconds(*match.groups()[0:4]),
                "to_s": _srt_seconds(*match.groups()[4:8]),
                "text": text,
            }
        )
    if not cues:
        raise CaptionParseError("No cues found in SRT file.")
    return cues


def parse_vtt(content: str) -> list[dict]:
    """Parse WEBVTT content into cues. NOTE/STYLE/REGION blocks are
    skipped; cue settings after the timing line and inline ``<...>``
    tags are stripped."""
    content = content.replace("\r\n", "\n").lstrip("﻿")
    if not content.lstrip().startswith("WEBVTT"):
        raise CaptionParseError(
            "Not a WEBVTT file (missing 'WEBVTT' header on line 1)."
        )
    cues: list[dict] = []
    blocks = re.split(r"\n\s*\n", content.strip())
    for block in blocks[1:] if blocks and blocks[0].startswith("WEBVTT") else blocks:
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        first = lines[0].strip()
        if first.startswith(("NOTE", "STYLE", "REGION")):
            continue
        time_index = next(
            (i for i, line in enumerate(lines) if _VTT_TIME_RE.search(line)),
            None,
        )
        if time_index is None:
            continue
        match = _VTT_TIME_RE.search(lines[time_index])
        text = "\n".join(lines[time_index + 1:]).strip()
        text = _VTT_TAG_RE.sub("", text).strip()
        if not text:
            continue
        cues.append(
            {
                "from_s": _srt_seconds(*match.groups()[0:4]),
                "to_s": _srt_seconds(*match.groups()[4:8]),
                "text": text,
            }
        )
    if not cues:
        raise CaptionParseError("No cues found in VTT file.")
    return cues


def normalize_cues(cues: list[dict]) -> tuple[list[dict], list[str]]:
    """Validate and normalize parsed cues. Returns (cues, notes).

    - a cue whose end <= start is an error (CaptionParseError)
    - cues out of order are re-sorted, reported as a normalization
    """
    for i, cue in enumerate(cues):
        if cue["to_s"] <= cue["from_s"]:
            raise CaptionParseError(
                f"Cue {i + 1} has non-increasing timing "
                f"({cue['from_s']}s --> {cue['to_s']}s)."
            )
    notes: list[str] = []
    ordered = sorted(cues, key=lambda c: (c["from_s"], c["to_s"]))
    if ordered != cues:
        notes.append(
            "Cue start times were not monotonically increasing; cues "
            "were re-sorted by start time."
        )
    return ordered, notes


# ---------- Recipe edits ----------
#
# Word-anchored edits stored in a caption recipe's `edits` array and
# applied on every derivation. Anchors are source-time word starts
# (`source_start_s`), so edits follow their words through pacing
# changes, reorders, and cuts. An edit whose anchor word is no longer
# derived (cut out, suppressed, outside the captioned range) is
# dormant, not an error: derivation skips it and it re-applies when
# the word returns.

_ANCHOR_EPSILON_S = 0.02


class CaptionAnchorError(ValueError):
    """Structured word-anchor validation or swap-conflict error."""

    def __init__(self, reason: str, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.details = dict(details or {})


class CaptionJoinLimitError(ValueError):
    """Structured error when a join edit exceeds cue limits or boundaries."""

    def __init__(self, message: str, *, details: dict):
        super().__init__(message)
        self.reason = "caption_join_exceeds_limit"
        self.message = message
        self.details = dict(details)


def normalize_anchor_word(text: str) -> str:
    """Normalize a word for lexical target-anchor verification.

    Strips leading and trailing Unicode punctuation (`\\p{P}`) while keeping
    interior punctuation (such as hyphens in ``pop-up``) and case-insensitive
    lexical identity (`"um,"` -> `"um"`, `"VoltaGrids."` -> `"voltagrids"`).
    """
    raw = str(text).strip()
    if not raw:
        return ""
    start = 0
    end = len(raw)
    while start < end and unicodedata.category(raw[start]).startswith("P"):
        start += 1
    while end > start and unicodedata.category(raw[end - 1]).startswith("P"):
        end -= 1
    core = raw[start:end].lower()
    return core if core else raw.lower()


def summarize_caption_timing_provenance(
    tokens: list[dict], *, source_word_timing_verified: bool
) -> dict:
    """Summarize verified vs. estimated token provenance across active cues."""
    active_count = len(tokens)
    verified_count = sum(
        1
        for token in tokens
        if token.get("timing_verified", source_word_timing_verified)
    )
    estimated_count = active_count - verified_count
    reasons: list[str] = []
    if not source_word_timing_verified and estimated_count:
        reasons.append("cue_interpolated")
    if any(token.get("timing_source") == "rule_interpolated" for token in tokens):
        reasons.append("n_to_m_rule")
    effective_verified = (
        bool(source_word_timing_verified)
        and (active_count == 0 or estimated_count == 0)
    )
    return {
        "source_word_timing_verified": bool(source_word_timing_verified),
        "effective_word_timing_verified": effective_verified,
        "active_token_count": active_count,
        "verified_token_count": verified_count,
        "estimated_token_count": estimated_count,
        "estimated_reasons": reasons,
    }


def _suppress_edit_spans(edit: dict) -> list[dict]:
    """Normalize local `spans` (`from_s`/`to_s`) and Cloud (`from_ms`/`to_ms`)
    suppression edits into
    `{"source", "from_s", "to_s", "expected_words", "transcript_sha256"}`."""
    if "spans" in edit:
        raw_spans = edit.get("spans") or []
        single_span = len(raw_spans) == 1
        normalized = []
        for span in raw_spans:
            source = span.get("source") if "source" in span else span.get("source_id")
            from_s = (
                span["from_ms"] / 1000.0
                if "from_ms" in span
                else float(span["from_s"])
            )
            to_s = (
                span["to_ms"] / 1000.0
                if "to_ms" in span
                else float(span["to_s"])
            )
            span_expected = (
                span["expected_words"]
                if span.get("expected_words") is not None
                else (edit.get("expected_words") if single_span else None)
            )
            span_sha = (
                span["transcript_sha256"]
                if span.get("transcript_sha256") is not None
                else (edit.get("transcript_sha256") if single_span else None)
            )
            normalized.append(
                {
                    "source": source,
                    "from_s": from_s,
                    "to_s": to_s,
                    "expected_words": span_expected,
                    "transcript_sha256": span_sha,
                }
            )
        return normalized
    source = edit.get("source_id") if "source_id" in edit else edit.get("source")
    from_s = (
        edit["from_ms"] / 1000.0
        if "from_ms" in edit
        else float(edit["from_s"])
    )
    to_s = (
        edit["to_ms"] / 1000.0
        if "to_ms" in edit
        else float(edit["to_s"])
    )
    return [
        {
            "source": source,
            "from_s": from_s,
            "to_s": to_s,
            "expected_words": edit.get("expected_words"),
            "transcript_sha256": edit.get("transcript_sha256"),
        }
    ]


def _point_edit_anchor(edit: dict) -> tuple[str | None, float, str | None, int | None]:
    source = edit.get("source_id") if "source_id" in edit else edit.get("source")
    time_s = (
        edit["at_ms"] / 1000.0
        if "at_ms" in edit
        else float(edit["source_time_s"])
    )
    expected_word = edit.get("expected_word")
    token_index = edit.get("token_index")
    return source, time_s, expected_word, token_index


def _matches_anchor(
    token: dict,
    source: str | None,
    time_s: float,
    expected_word: str | None = None,
) -> bool:
    anchor = token.get("source_start_s")
    if anchor is None:
        return False
    if source is not None and token.get("source") != source:
        return False
    if abs(anchor - time_s) > _ANCHOR_EPSILON_S:
        return False
    if expected_word is not None:
        return normalize_anchor_word(token.get("text", "")) == normalize_anchor_word(
            expected_word
        )
    return True


def apply_suppressions_with_report(
    words_by_source: dict[str, list[dict]], edits: list[dict]
) -> tuple[dict[str, list[dict]], list[dict]]:
    """Drop source-time word spans covered by suppress edits, verifying
    ``expected_words`` identity whenever present so a changed transcript never
    silently drops a different word at the same timestamp."""
    active_spans_by_source: dict[str, list[tuple[float, float]]] = {}
    report: list[dict] = []
    for edit in edits:
        if edit.get("op") != "suppress":
            continue
        spans = _suppress_edit_spans(edit)
        edit_status = "dormant_no_match"
        observed_all: list[str] = []
        expected_all: list[str] = []
        primary_source = spans[0]["source"] if spans else None
        for span in spans:
            source = span["source"]
            lo, hi = span["from_s"], span["to_s"]
            source_words = words_by_source.get(source, [])
            covered = [
                w for w in source_words if lo <= float(w["start_s"]) <= hi
            ]
            observed_norm = [normalize_anchor_word(w["text"]) for w in covered]
            observed_all.extend(w["text"] for w in covered)
            expected = span.get("expected_words")
            if expected is not None:
                expected_norm = [normalize_anchor_word(w) for w in expected]
                expected_all.extend(expected)
                if not covered:
                    if edit_status != "conflict":
                        edit_status = "dormant_no_match"
                    continue
                if observed_norm != expected_norm:
                    edit_status = "conflict"
                    continue
            elif not covered:
                continue
            active_spans_by_source.setdefault(source, []).append((lo, hi))
            if edit_status != "conflict":
                edit_status = "applied"
        report.append(
            {
                "id": edit.get("id"),
                "op": "suppress",
                "source_id": primary_source,
                "status": edit_status,
                "expected_words": expected_all or edit.get("words") or [],
                "observed_words": observed_all,
            }
        )
    if not active_spans_by_source:
        return words_by_source, report
    out: dict[str, list[dict]] = {}
    for source, words in words_by_source.items():
        spans = active_spans_by_source.get(source)
        if not spans:
            out[source] = words
            continue
        out[source] = [
            word
            for word in words
            if not any(
                lo <= float(word["start_s"]) <= hi for lo, hi in spans
            )
        ]
    return out, report


def apply_suppressions(
    words_by_source: dict[str, list[dict]], edits: list[dict]
) -> dict[str, list[dict]]:
    """Drop source-time word spans covered by suppress edits.

    Applied before window mapping: a suppressed word is never heard by
    grouping, so cues re-balance around the gap on every derivation.
    When ``expected_words`` is stored on a span/edit, lexical identity is
    checked before dropping so replacing a transcript never suppresses
    an unrelated word that landed on the old timestamp.
    """
    filtered, _report = apply_suppressions_with_report(words_by_source, edits)
    return filtered


def apply_break_edits_with_report(
    cues: list[dict], edits: list[dict]
) -> tuple[list[dict], list[dict], list[dict]]:
    """Split cues at word-anchored break edits and report per-edit status and
    non-fatal ``caption_break_already_at_cue_start`` warnings."""
    cues = list(cues)
    report: list[dict] = []
    warnings: list[dict] = []
    for edit in edits:
        if edit.get("op") != "break":
            continue
        source, time_s, expected_word, token_index = _point_edit_anchor(edit)
        status = "dormant_no_match"
        observed_words: list[str] = []
        for i, cue in enumerate(cues):
            tokens = cue.get("tokens") or []
            time_hits = [
                j
                for j, token in enumerate(tokens)
                if _matches_anchor(token, source, time_s)
            ]
            if not time_hits:
                continue
            if token_index is not None:
                if 0 <= token_index < len(time_hits):
                    time_hits = [time_hits[token_index]]
                else:
                    continue
            matched_idx = next(
                (
                    j
                    for j in time_hits
                    if _matches_anchor(token=tokens[j], source=source, time_s=time_s, expected_word=expected_word)
                ),
                None,
            )
            if matched_idx is None:
                observed_words = [tokens[j]["text"] for j in time_hits]
                status = "conflict"
                break
            observed_words = [tokens[matched_idx]["text"]]
            if matched_idx == 0:
                status = "already_at_cue_start"
                warnings.append(
                    {
                        "code": "caption_break_already_at_cue_start",
                        "severity": "warning",
                        "edit_id": edit.get("id"),
                        "source_id": source,
                        "at_ms": round(time_s * 1000),
                        "word": tokens[0]["text"],
                        "message": (
                            f"Break edit {edit.get('id') or '<break>'!r} targets "
                            f"{tokens[0]['text']!r} at {round(time_s * 1000)} ms, "
                            "which already starts a cue."
                        ),
                        "hint": (
                            "Remove the redundant break or target an interior "
                            "word of the cue."
                        ),
                    }
                )
                break
            head, tail = tokens[:matched_idx], tokens[matched_idx:]

            def _cue_from(parts: list[dict], parent: dict = cue) -> dict:
                return {
                    "text": " ".join(t["text"] for t in parts),
                    "from_s": parts[0]["from_s"],
                    "to_s": parts[-1]["to_s"],
                    **(
                        {"source": parent["source"]}
                        if parent.get("source") is not None
                        else {}
                    ),
                    **(
                        {"scene": parent["scene"]}
                        if parent.get("scene") is not None
                        else {}
                    ),
                    "tokens": parts,
                }

            cues[i : i + 1] = [_cue_from(head), _cue_from(tail)]
            status = "applied"
            break
        report.append(
            {
                "id": edit.get("id"),
                "op": "break",
                "source_id": source,
                "status": status,
                "expected_words": (
                    [expected_word]
                    if expected_word is not None
                    else ([edit["word"]] if edit.get("word") else [])
                ),
                "observed_words": observed_words,
            }
        )
    return cues, report, warnings


def apply_break_edits(cues: list[dict], edits: list[dict]) -> list[dict]:
    """Split cues at word-anchored break edits.

    A break means "a new cue starts at this word". Splitting a cue
    recomputes both halves' text and ranges from their tokens; a break
    whose anchor is already a cue start (or missing) is dormant.
    """
    updated, _report, _warnings = apply_break_edits_with_report(cues, edits)
    return updated


def _join_boundary_conflict(left: dict, right: dict) -> str | None:
    if left.get("source") != right.get("source"):
        return "source"
    if left.get("scene") != right.get("scene"):
        return "scene"
    left_tokens = left.get("tokens") or []
    right_tokens = right.get("tokens") or []
    if (
        left_tokens
        and right_tokens
        and left_tokens[-1].get("speaker") != right_tokens[0].get("speaker")
    ):
        return "speaker"
    return None


def apply_join_edits_with_report(
    cues: list[dict],
    edits: list[dict],
    *,
    strict_limits: bool = False,
    strict_edit_ids: set[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Merge adjacent cues at word-anchored join edits.

    When ``strict_limits`` is ``True`` (or an edit's ``id`` is in
    ``strict_edit_ids``), a matched join that exceeds ``MAX_CUE_CHARS``,
    ``MAX_CUE_SECONDS``, or crosses a ``source``/``scene``/``speaker`` boundary
    raises :class:`CaptionJoinLimitError` with exact measurements instead of
    silently becoming a no-op.
    """
    cues = list(cues)
    report: list[dict] = []
    for edit in edits:
        if edit.get("op") != "join":
            continue
        enforce_strict = strict_limits or (
            strict_edit_ids is not None and edit.get("id") in strict_edit_ids
        )
        source, time_s, expected_word, _token_index = _point_edit_anchor(edit)
        status = "dormant_no_match"
        observed_words: list[str] = []
        limit_details: dict | None = None
        for i in range(len(cues) - 1):
            left, right = cues[i], cues[i + 1]
            tokens = left.get("tokens") or []
            if not tokens or not _matches_anchor(tokens[-1], source, time_s):
                continue
            if not _matches_anchor(
                tokens[-1], source, time_s, expected_word=expected_word
            ):
                observed_words = [tokens[-1]["text"]]
                status = "conflict"
                break
            observed_words = [tokens[-1]["text"]]
            merged_text = f"{left['text']} {right['text']}"
            merged_span = right["to_s"] - left["from_s"]
            merged_chars = len(merged_text)
            merged_duration_ms = round(merged_span * 1000)
            boundary = _join_boundary_conflict(left, right)
            if (
                merged_chars > MAX_CUE_CHARS
                or merged_span > MAX_CUE_SECONDS
                or boundary is not None
            ):
                limit_details = {
                    "reason": "caption_join_exceeds_limit",
                    "edit_id": edit.get("id"),
                    "source_id": source,
                    "at_ms": round(time_s * 1000),
                    "merged_chars": merged_chars,
                    "max_chars": MAX_CUE_CHARS,
                    "merged_duration_ms": merged_duration_ms,
                    "max_duration_ms": round(MAX_CUE_SECONDS * 1000),
                    "boundary": boundary,
                    "hint": (
                        f"Joining across a {boundary} boundary is not allowed; "
                        "keep separate cues per source, scene, and speaker."
                        if boundary is not None
                        else "Break a neighboring cue first or shorten the "
                        "merged text with a rule so the joined cue stays "
                        f"within {MAX_CUE_CHARS} chars and {MAX_CUE_SECONDS}s."
                    ),
                }
                if enforce_strict:
                    why = (
                        f"crosses {boundary} boundary"
                        if boundary is not None
                        else f"{merged_chars} chars / {round(merged_span, 3)}s "
                        f"exceeds {MAX_CUE_CHARS} chars / {MAX_CUE_SECONDS}s"
                    )
                    raise CaptionJoinLimitError(
                        f"Joining cues after {tokens[-1]['text']!r} ({why}) "
                        "exceeds caption cue limits.",
                        details=limit_details,
                    )
                status = "skipped_limit"
                break
            merged = {
                "text": merged_text,
                "from_s": left["from_s"],
                "to_s": right["to_s"],
                **(
                    {"source": left["source"]}
                    if left.get("source") is not None
                    else {}
                ),
                **(
                    {"scene": left["scene"]}
                    if left.get("scene") is not None
                    else {}
                ),
                "tokens": (left.get("tokens") or [])
                + (right.get("tokens") or []),
            }
            cues[i : i + 2] = [merged]
            status = "applied"
            break
        entry = {
            "id": edit.get("id"),
            "op": "join",
            "source_id": source,
            "status": status,
            "expected_words": (
                [expected_word]
                if expected_word is not None
                else ([edit["word"]] if edit.get("word") else [])
            ),
            "observed_words": observed_words,
        }
        if limit_details is not None:
            entry["limit_details"] = limit_details
        report.append(entry)
    return cues, report


def apply_join_edits(cues: list[dict], edits: list[dict]) -> list[dict]:
    """Merge adjacent cues at word-anchored join edits.

    A join is anchored at the last word of the earlier cue. Cue limits
    apply on every derivation: a join that would exceed the character,
    duration, or source/scene/speaker budget is skipped for that
    derivation rather than producing an unreadable cue.
    """
    updated, _report = apply_join_edits_with_report(
        cues, edits, strict_limits=False
    )
    return updated


def _nearest_words_around(words: list[dict], target_s: float, limit: int = 5) -> list[dict]:
    ranked = sorted(
        words,
        key=lambda w: abs(
            float(w.get("source_start_s", w.get("start_s", 0.0))) - target_s
        ),
    )[:limit]
    ranked.sort(
        key=lambda w: float(w.get("source_start_s", w.get("start_s", 0.0)))
    )
    return [
        {
            "word": w["text"],
            "at_ms": round(
                float(w.get("source_start_s", w.get("start_s", 0.0))) * 1000
            ),
            "to_ms": round(
                float(w.get("source_end_s", w.get("end_s", 0.0))) * 1000
            ),
        }
        for w in ranked
    ]


def _candidate_remaps(
    words: list[dict],
    expected_norm: list[str],
    center_s: float,
    *,
    window_s: float = 10.0,
    limit: int = 3,
) -> list[dict]:
    """Find nearby occurrences of ``expected_norm`` within ``+-window_s``."""
    if not expected_norm or not words:
        return []
    width = len(expected_norm)
    candidates: list[tuple[float, dict]] = []
    for idx in range(len(words) - width + 1):
        chunk = words[idx : idx + width]
        start_s = float(chunk[0].get("source_start_s", chunk[0].get("start_s", 0.0)))
        end_s = float(chunk[-1].get("source_end_s", chunk[-1].get("end_s", start_s)))
        dist = abs(start_s - center_s)
        if dist > window_s:
            continue
        if [normalize_anchor_word(w["text"]) for w in chunk] == expected_norm:
            candidates.append(
                (
                    dist,
                    {
                        "from_ms": round(start_s * 1000),
                        "to_ms": round(end_s * 1000),
                        "words": [w["text"] for w in chunk],
                    },
                )
            )
    candidates.sort(key=lambda pair: (pair[0], pair[1]["from_ms"]))
    return [item for _dist, item in candidates[:limit]]


def validate_caption_edit_targets(
    edits: list[dict],
    *,
    raw_words_by_source: dict[str, list[dict]],
    rules: list[dict] | None = None,
    bound_sources: set[str] | None = None,
    transcript_sha256_by_source: dict[str, str | None] | None = None,
    newly_added_ids: set[str] | None = None,
    anchor_conflict_resolution: str = "reject",
    confirm_rebind_ids: set[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Statelessly bind and verify word-anchored ``suppress``, ``break``, and
    ``join`` targets against current bound transcripts.

    - Newly authored edits resolve and populate ``expected_words`` /
      ``expected_word`` and ``transcript_sha256``, failing closed with
      :class:`CaptionAnchorError` if the source is unbound or the target word
      is missing, mismatched, or ambiguous.
    - Retained edits on unbound sources remain ``dormant_unbound_source``
      keeping their ``expected_word(s)`` and ``transcript_sha256``.
    - Retained edits active on a bound source are verified whenever the bound
      transcript's ``sha256`` changed (covering both direct ``v1 -> v2`` swaps
      and two-step ``v1 -> null -> v2`` unbind/rebind) or when target text is
      absent: mismatches raise ``transcript_swap_anchor_conflict`` under
      ``"reject"``, drop only conflicting edits under ``"drop_conflicting"``,
      or rebind non-empty observed words for IDs in ``confirm_rebind_ids``.
    """
    if anchor_conflict_resolution not in {"reject", "drop_conflicting"}:
        raise ValueError(
            "anchor_conflict_resolution must be 'reject' or 'drop_conflicting'."
        )
    active_bound = (
        set(bound_sources)
        if bound_sources is not None
        else set(raw_words_by_source)
    )
    sha_map = transcript_sha256_by_source or {}
    added_ids = newly_added_ids or set()
    rebind_ids = confirm_rebind_ids or set()
    rule_list = rules or []

    # Post-rule source-clock tokens let break/join verify post-rule targets
    # (e.g. "VoltaGrids" from a 5-to-2 replace rule) across the full/halo source.
    def _post_rule_words_for_source(
        sid: str, effective_suppressions: list[dict]
    ) -> list[dict]:
        suppressed = apply_suppressions(
            {sid: raw_words_by_source.get(sid, [])}, effective_suppressions
        ).get(sid, [])
        seeded = [
            {
                **w,
                "source": sid,
                "source_start_s": float(w["start_s"]),
                "source_end_s": float(w["end_s"]),
            }
            for w in suppressed
        ]
        if not rule_list:
            return seeded
        transformed, _rep = apply_caption_rules(seeded, rule_list)
        return transformed

    resolved_edits: list[dict] = []
    conflicts: list[dict] = []
    confirmed_suppressions: list[dict] = []

    # Pass 1: validate every span of every suppress edit against its own
    # source's raw transcript words (including multi-span suppressions where
    # an earlier span's source is unbound or unchanged).
    fully_dropped_suppress_ids: set[str | None] = set()
    for edit in edits:
        if edit.get("op") != "suppress":
            continue
        updated = copy.deepcopy(edit)
        eid = updated.get("id")
        has_spans_list = "spans" in updated
        spans = _suppress_edit_spans(updated)
        edit_explicitly_new = eid in added_ids
        edit_all_uninitialized = all(
            sp.get("expected_words") is None
            and sp.get("transcript_sha256") is None
            for sp in spans
        )
        if not spans:
            if edit_explicitly_new or edit_all_uninitialized:
                raise CaptionAnchorError(
                    "caption_anchor_not_found",
                    "Suppress edit contains no target spans.",
                    details={"edit_id": eid},
                )
            resolved_edits.append(updated)
            continue

        kept_raw_spans: list[dict] = []
        confirmed_raw_spans: list[dict] = []
        single_dropped = False

        for span_idx, span in enumerate(spans):
            sid = span["source"]
            raw_span = (
                copy.deepcopy(updated["spans"][span_idx])
                if has_spans_list
                else None
            )
            expected_raw = span.get("expected_words")
            span_prev_sha = span.get("transcript_sha256")
            span_is_new = edit_explicitly_new or (
                expected_raw is None and span_prev_sha is None
            )

            if sid not in active_bound:
                if edit_explicitly_new or edit_all_uninitialized:
                    raise CaptionAnchorError(
                        "caption_source_unbound",
                        f"Cannot add caption edit on unbound source {sid!r}.",
                        details={"source_id": sid, "edit_id": eid},
                    )
                if raw_span is not None:
                    kept_raw_spans.append(raw_span)
                continue

            current_sha = sha_map.get(sid)
            source_words = raw_words_by_source.get(sid, [])
            lo, hi = span["from_s"], span["to_s"]
            from_ms, to_ms = round(lo * 1000), round(hi * 1000)
            covered = [
                w for w in source_words if lo <= float(w["start_s"]) <= hi
            ]
            observed_norm = [normalize_anchor_word(w["text"]) for w in covered]
            observed_raw = [w["text"] for w in covered]
            expected_norm = (
                [normalize_anchor_word(w) for w in expected_raw]
                if expected_raw is not None
                else None
            )

            def _bind_span(words_norm: list[str], sha_val: str | None) -> None:
                if raw_span is not None:
                    raw_span["expected_words"] = words_norm
                    if sha_val is not None:
                        raw_span["transcript_sha256"] = sha_val
                    kept_raw_spans.append(raw_span)
                    confirmed_raw_spans.append(raw_span)
                else:
                    updated["expected_words"] = words_norm
                    if sha_val is not None:
                        updated["transcript_sha256"] = sha_val
                    confirmed_raw_spans.append(
                        {
                            "source": sid,
                            "from_s": lo,
                            "to_s": hi,
                            "expected_words": words_norm,
                            **(
                                {"transcript_sha256": sha_val}
                                if sha_val is not None
                                else {}
                            ),
                        }
                    )

            if span_is_new:
                if not covered:
                    raise CaptionAnchorError(
                        "caption_anchor_not_found",
                        f"No transcript words found in {sid!r} between "
                        f"{from_ms} ms and {to_ms} ms.",
                        details={
                            "edit_id": eid,
                            "source_id": sid,
                            "span_ms": [from_ms, to_ms],
                            "nearest_words": _nearest_words_around(
                                source_words, (lo + hi) / 2
                            ),
                        },
                    )
                if expected_norm is not None and expected_norm != observed_norm:
                    raise CaptionAnchorError(
                        "caption_anchor_mismatch",
                        f"Expected {expected_raw!r} in {sid!r} at "
                        f"{from_ms}..{to_ms} ms, found {observed_raw!r}.",
                        details={
                            "edit_id": eid,
                            "source_id": sid,
                            "span_ms": [from_ms, to_ms],
                            "expected_words": expected_raw,
                            "observed_words": observed_raw,
                        },
                    )
                _bind_span(observed_norm, current_sha)
                continue

            # Retained span on a bound source: check target statelessly across
            # direct swaps (v1 -> v2) and unbind/rebind (v1 -> null -> v2).
            sha_changed = (
                current_sha is not None and span_prev_sha != current_sha
            ) or span_prev_sha is None
            if expected_norm is not None and observed_norm == expected_norm:
                _bind_span(expected_norm, current_sha)
            elif eid in rebind_ids:
                if not covered:
                    raise CaptionAnchorError(
                        "caption_anchor_not_found",
                        f"Cannot confirm_rebind {eid!r}: 0 words at "
                        f"{from_ms}..{to_ms} ms in {sid!r}.",
                        details={
                            "edit_id": eid,
                            "source_id": sid,
                            "span_ms": [from_ms, to_ms],
                        },
                    )
                _bind_span(observed_norm, current_sha)
            elif sha_changed or (covered and expected_norm != observed_norm):
                conflicts.append(
                    {
                        "edit_id": eid,
                        "op": "suppress",
                        "source_id": sid,
                        "span_ms": [from_ms, to_ms],
                        "expected_words": expected_raw or [],
                        "observed_words": observed_raw,
                        "candidate_remaps": _candidate_remaps(
                            source_words, expected_norm or [], (lo + hi) / 2
                        ),
                    }
                )
                if anchor_conflict_resolution == "drop_conflicting":
                    if not has_spans_list:
                        single_dropped = True
                elif raw_span is not None:
                    kept_raw_spans.append(raw_span)
            elif raw_span is not None:
                kept_raw_spans.append(raw_span)

        if confirmed_raw_spans:
            confirmed_suppressions.append(
                {"id": eid, "op": "suppress", "spans": confirmed_raw_spans}
            )

        if has_spans_list:
            if not kept_raw_spans:
                fully_dropped_suppress_ids.add(eid)
                continue
            updated["spans"] = kept_raw_spans
            agg_expected = [
                w
                for sp in kept_raw_spans
                for w in (sp.get("expected_words") or [])
            ]
            if agg_expected:
                updated["expected_words"] = agg_expected
            span_sources = {
                sp.get("source") if "source" in sp else sp.get("source_id")
                for sp in kept_raw_spans
            }
            if len(span_sources) == 1:
                only_sha = kept_raw_spans[0].get("transcript_sha256")
                if only_sha is not None:
                    updated["transcript_sha256"] = only_sha
            else:
                updated.pop("transcript_sha256", None)
            resolved_edits.append(updated)
        else:
            if single_dropped:
                fully_dropped_suppress_ids.add(eid)
                continue
            resolved_edits.append(updated)

    # Pass 2: validate break/join edits against post-rule source tokens,
    # preserving original edit ordering.
    post_rule_cache: dict[str, list[dict]] = {}
    suppressed_by_id = {
        e.get("id"): e for e in resolved_edits if e.get("op") == "suppress"
    }
    dropped_suppress_ids = fully_dropped_suppress_ids

    final_edits: list[dict] = []
    for edit in edits:
        op = edit.get("op")
        if op == "suppress":
            eid = edit.get("id")
            if eid in dropped_suppress_ids:
                continue
            final_edits.append(suppressed_by_id.get(eid, copy.deepcopy(edit)))
            continue
        if op not in {"break", "join"}:
            final_edits.append(copy.deepcopy(edit))
            continue

        updated = copy.deepcopy(edit)
        eid = updated.get("id")
        sid, time_s, expected_word, token_index = _point_edit_anchor(updated)
        is_new = eid in added_ids or (
            expected_word is None and updated.get("transcript_sha256") is None
        )
        if sid not in active_bound:
            if is_new:
                raise CaptionAnchorError(
                    "caption_source_unbound",
                    f"Cannot add caption edit on unbound source {sid!r}.",
                    details={"source_id": sid, "edit_id": eid},
                )
            final_edits.append(updated)
            continue

        if sid not in post_rule_cache:
            post_rule_cache[sid] = _post_rule_words_for_source(
                sid, confirmed_suppressions
            )
        tokens = post_rule_cache[sid]
        at_ms = round(time_s * 1000)
        hits = [
            tok
            for tok in tokens
            if abs(float(tok.get("source_start_s", tok["start_s"])) - time_s)
            <= _ANCHOR_EPSILON_S
        ]
        if token_index is not None:
            hits = [hits[token_index]] if 0 <= token_index < len(hits) else []

        expected_norm_single = (
            normalize_anchor_word(expected_word)
            if expected_word is not None
            else None
        )
        current_sha = sha_map.get(sid)

        if is_new:
            if not hits:
                raise CaptionAnchorError(
                    "caption_anchor_not_found",
                    f"No caption word found in {sid!r} near {at_ms} ms.",
                    details={
                        "edit_id": eid,
                        "source_id": sid,
                        "at_ms": at_ms,
                        "nearest_words": _nearest_words_around(tokens, time_s),
                    },
                )
            matching = (
                [
                    tok
                    for tok in hits
                    if normalize_anchor_word(tok["text"]) == expected_norm_single
                ]
                if expected_norm_single is not None
                else hits
            )
            if expected_norm_single is not None and not matching:
                raise CaptionAnchorError(
                    "caption_anchor_mismatch",
                    f"Expected word {expected_word!r} in {sid!r} near "
                    f"{at_ms} ms, found {[t['text'] for t in hits]!r}.",
                    details={
                        "edit_id": eid,
                        "source_id": sid,
                        "at_ms": at_ms,
                        "expected_words": [expected_word],
                        "observed_words": [t["text"] for t in hits],
                    },
                )
            distinct_norms = {normalize_anchor_word(t["text"]) for t in matching}
            if len(matching) > 1 and len(distinct_norms) > 1:
                raise CaptionAnchorError(
                    "caption_anchor_ambiguous",
                    f"Multiple words match near {at_ms} ms in {sid!r}; pass "
                    "expected_word or token_index to disambiguate.",
                    details={
                        "edit_id": eid,
                        "source_id": sid,
                        "at_ms": at_ms,
                        "observed_words": [t["text"] for t in matching],
                    },
                )
            chosen = matching[0]
            updated["expected_word"] = normalize_anchor_word(chosen["text"])
            if current_sha is not None:
                updated["transcript_sha256"] = current_sha
            final_edits.append(updated)
            continue

        sha_changed = (
            current_sha is not None
            and updated.get("transcript_sha256") != current_sha
        ) or updated.get("transcript_sha256") is None
        matching = (
            [
                tok
                for tok in hits
                if normalize_anchor_word(tok["text"]) == expected_norm_single
            ]
            if expected_norm_single is not None
            else hits
        )
        distinct_hits = {normalize_anchor_word(t["text"]) for t in hits}
        unambiguous_match = len(matching) == 1 or (
            len(matching) > 1 and len(distinct_hits) == 1
        )
        if expected_norm_single is not None and unambiguous_match and len(hits) == len(matching):
            if current_sha is not None:
                updated["transcript_sha256"] = current_sha
            final_edits.append(updated)
        elif eid in rebind_ids:
            if len(hits) != 1:
                raise CaptionAnchorError(
                    "caption_anchor_not_found" if not hits else "caption_anchor_ambiguous",
                    f"Cannot confirm_rebind {eid!r} near {at_ms} ms in {sid!r} "
                    f"(found {len(hits)} candidate tokens).",
                    details={
                        "edit_id": eid,
                        "source_id": sid,
                        "at_ms": at_ms,
                        "observed_words": [t["text"] for t in hits],
                    },
                )
            updated["expected_word"] = normalize_anchor_word(hits[0]["text"])
            if current_sha is not None:
                updated["transcript_sha256"] = current_sha
            final_edits.append(updated)
        elif sha_changed or (hits and not matching):
            conflicts.append(
                {
                    "edit_id": eid,
                    "op": op,
                    "source_id": sid,
                    "span_ms": [at_ms, at_ms],
                    "expected_words": [expected_word] if expected_word else [],
                    "observed_words": [t["text"] for t in hits],
                    "candidate_remaps": _candidate_remaps(
                        tokens,
                        [expected_norm_single] if expected_norm_single else [],
                        time_s,
                    ),
                }
            )
            if anchor_conflict_resolution != "drop_conflicting":
                final_edits.append(updated)
        else:
            final_edits.append(updated)

    if conflicts and anchor_conflict_resolution == "reject":
        first = conflicts[0]
        exp_desc = " ".join(first["expected_words"]) or "<none>"
        obs_desc = " ".join(first["observed_words"]) or "<none>"
        raise CaptionAnchorError(
            "transcript_swap_anchor_conflict",
            f"Binding transcript for source {first['source_id']!r} changes "
            f"{len(conflicts)} anchored caption edit target(s) "
            f"({exp_desc!r} -> {obs_desc!r} at {first['span_ms'][0]} ms). "
            "Remap, remove, or explicitly resolve conflicting edits before "
            "saving.",
            details={
                "reason": "transcript_swap_anchor_conflict",
                "source_id": first["source_id"],
                "conflicts": conflicts,
                "hint": (
                    "Pass edits.remove_ids, edits.set with updated timestamps, "
                    "anchor_conflict_resolution: 'drop_conflicting', or "
                    f"confirm_rebind_ids: {[c['edit_id'] for c in conflicts if c.get('edit_id')]!r} "
                    "to apply deliberately."
                ),
            },
        )
    return final_edits, conflicts


def rebalance_orphan_cues(cues: list[dict]) -> list[dict]:
    """Merge single-word orphan cues into the preceding cue (#351).

    Grouping's char budget can strand a lone trailing word ("you.",
    "go?") as its own cue. When the merge fits every cue budget and
    crosses no hard boundary — source, scene, speaker, or a real
    pause — the orphan joins the previous cue with its word timing
    intact. Otherwise it deterministically stays: a kept one-word cue
    is readable; a cue over budget or spanning scenes is not.
    """
    out: list[dict] = []
    for cue in cues:
        prev = out[-1] if out else None
        tokens = cue.get("tokens") or []
        if (
            prev is not None
            and len(tokens) == 1
            and prev.get("tokens")
            and prev.get("source") == cue.get("source")
            and prev.get("scene") == cue.get("scene")
            and cue["from_s"] - prev["to_s"] <= CUE_GAP_SECONDS
            and len(f"{prev['text']} {cue['text']}") <= MAX_CUE_CHARS
            and cue["to_s"] - prev["from_s"] <= MAX_CUE_SECONDS
        ):
            out[-1] = {
                **prev,
                "text": f"{prev['text']} {cue['text']}",
                "to_s": cue["to_s"],
                "tokens": (prev.get("tokens") or []) + tokens,
            }
            continue
        out.append(cue)
    return out
