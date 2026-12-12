"""Descriptive QC metrics and static subtitle diagnostics."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from statistics import median
from unicodedata import normalize

from archive_core.interfaces.bilingual_timing import chinese_half_units, empty_frame_count

from .models import ConfigFingerprint, CueRecord, HistorySnapshot, PreflightCueMetric


_HAN = r"[\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]"
_ASCII_ALNUM = r"[A-Za-z0-9]"
_STYLE_PATTERNS = {
    "forbidden_dash": re.compile(r"—|--"),
    "bad_ellipsis": re.compile(r"……|\.\.\.|⋯|^…[\s\S]"),
    "trailing_forbidden_punct": re.compile(r"[。，、]$"),
    "semicolon_used": re.compile(r"[；;]"),
    "dangling_colon": re.compile(r"[：:]$"),
    "stacked_punct": re.compile(r"[!?！？]{2}"),
    "fullwidth_alnum": re.compile(r"[０-９Ａ-Ｚａ-ｚ％]"),
    "cjk_latin_space": re.compile(rf"{_HAN}\s+{_ASCII_ALNUM}|{_ASCII_ALNUM}\s+{_HAN}"),
    "wrong_middle_dot": re.compile(r"[・•]"),
}
_ASCII_PARENTHETICAL = re.compile(r"\([ -'*-~]*[A-Za-z0-9][ -'*-~]*\)")
_ASCII_COMMA = re.compile(r"(?<=[A-Za-z0-9]),(?=\s*[A-Za-z0-9])")
_ASCII_SENTENCE_PUNCT = re.compile(r"(?<=[A-Za-z])[?!]")
_STYLE_CODES = (
    "forbidden_dash", "bad_ellipsis", "trailing_forbidden_punct", "semicolon_used",
    "dangling_colon", "stacked_punct", "halfwidth_punct", "fullwidth_alnum",
    "cjk_latin_space", "wrong_middle_dot", "unclosed_cross_cue_quote",
)


def _has_halfwidth_punctuation(text: str) -> bool:
    text = _ASCII_PARENTHETICAL.sub("A", text)
    text = _ASCII_COMMA.sub("", text)
    text = _ASCII_SENTENCE_PUNCT.sub("", text)
    return any(character in text for character in ",()?!")


def _cue_hit(cue: CueRecord, codes: list[str]) -> dict:
    return {"cue_id": cue.cue_id, "start_ms": cue.start_ms,
            "end_ms": cue.final_end_ms, "codes": codes}


def scan_adr0033_style_violations(cues: tuple[CueRecord, ...]) -> dict:
    """Count each style code once per affected cue, in input order."""
    cue_codes = []
    open_quotes = {"“": [], "《": []}
    closing_quotes = {"”": "“", "》": "《"}
    for index, cue in enumerate(cues):
        chinese = cue.chinese_text.strip()
        codes = {code for code, pattern in _STYLE_PATTERNS.items() if pattern.search(chinese)}
        if _has_halfwidth_punctuation(chinese):
            codes.add("halfwidth_punct")
        for character in chinese:
            if character in open_quotes:
                open_quotes[character].append(index)
            elif character in closing_quotes:
                stack = open_quotes[closing_quotes[character]]
                if stack:
                    stack.pop()
                else:
                    codes.add("unclosed_cross_cue_quote")
        cue_codes.append(codes)

    for stack in open_quotes.values():
        for index in stack:
            cue_codes[index].add("unclosed_cross_cue_quote")

    counts = dict.fromkeys(_STYLE_CODES, 0)
    hits = []
    for cue, codes in zip(cues, cue_codes):
        if codes:
            ordered_codes = [code for code in _STYLE_CODES if code in codes]
            for code in ordered_codes:
                counts[code] += 1
            hits.append(_cue_hit(cue, ordered_codes))
    return {"counts": counts, "hits": hits}


_FUNCTION_WORDS = frozenset("""
    a an the
    about above across after against along among around as at before behind below beneath beside
    between beyond by despite down during for from in inside into near of off on onto out outside
    over past since through throughout till to toward towards under underneath until up upon
    via with within without
    and although because but either even if lest neither nor or so than though unless whereas while
    am are be been being can could did do does had has have is may might must shall should was
    were will would
    he her hers him his i it its me mine my our ours she their theirs them they us we you your
    yours that these this those what whatever which whichever who whoever whom whose
""".split())
_LAST_ENGLISH_WORD = re.compile(r"\b([A-Za-z]+(?:['’\-\u2010\u2011][A-Za-z]+)*)[\s,;:\"”’')\]]*$")
_TERMINAL_PUNCTUATION = re.compile(r"[.?!。？！…][\s\"”’')\]]*$")


def count_orphan_function_word_endings(cues: tuple[CueRecord, ...]) -> dict:
    cue_ids = []
    for cue in cues:
        if _TERMINAL_PUNCTUATION.search(cue.english_text):
            continue
        match = _LAST_ENGLISH_WORD.search(cue.english_text)
        if match and match[1].lower() in _FUNCTION_WORDS:
            cue_ids.append(cue.cue_id)
    return {"count": len(cue_ids), "ratio": len(cue_ids) / len(cues) if cues else 0.0,
            "cue_ids": cue_ids}


_ARABIC_MAGNITUDE = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+"
_UNITS_EN = "zero one two three four five six seven eight nine".split()
_TEENS_EN = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_SMALL_EN = dict(zip(
    _UNITS_EN + _TEENS_EN, range(20),
))
_TENS_EN = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
_SCALE_EN = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12}
_SEPARATOR_EN = r"[-\s]+"
_TWO_DIGIT_EN = rf"(?:{'|'.join(_TENS_EN)})(?:{_SEPARATOR_EN}(?:{'|'.join(_UNITS_EN[1:])}))?"
_INTEGER_WORDS_EN = rf"(?:{_TWO_DIGIT_EN}|{'|'.join(_SMALL_EN)})"
_FRACTION_EN = rf"{_SEPARATOR_EN}point(?:{_SEPARATOR_EN}(?:{'|'.join(_UNITS_EN)}))+"
_CARDINAL_EN = rf"(?:{_INTEGER_WORDS_EN}(?:{_FRACTION_EN})?|{_ARABIC_MAGNITUDE})"
_ATOM_EN = rf"(?:{_CARDINAL_EN}{_SEPARATOR_EN}and{_SEPARATOR_EN}a{_SEPARATOR_EN}half|{_CARDINAL_EN}|half)"
_JOIN_EN = rf"{_SEPARATOR_EN}(?:and{_SEPARATOR_EN})?"
_GROUP_EN = rf"(?:(?:(?:{_ATOM_EN}|a){_SEPARATOR_EN})?hundred(?:{_JOIN_EN}{_ATOM_EN})?|{_ATOM_EN})"
_MAJOR_EN = rf"(?:(?:{_GROUP_EN}|half{_SEPARATOR_EN}a|a){_SEPARATOR_EN})?(?:{'|'.join(_SCALE_EN)})"
_NUMBER_EN = re.compile(
    rf"(?<![a-z0-9])(?P<negative>-|(?:minus|negative)\s+)?\+?"
    rf"(?P<value>{_MAJOR_EN}(?:{_JOIN_EN}{_MAJOR_EN})*(?:{_JOIN_EN}{_GROUP_EN})?|{_GROUP_EN})"
    r"(?![a-z0-9]|['’][a-z])(?P<percent>\s*(?:%|percent\b|per\s+cent\b))?",
    re.IGNORECASE,
)
_NUMBER_EN_TOKEN = re.compile(rf"{_ARABIC_MAGNITUDE}|[a-z]+")
_DIGITS_ZH = str.maketrans("零〇一二两三四五六七八九", "001223456789")
_SMALL_SCALE_ZH = {"十": 10, "百": 100, "千": 1000}
_DIGIT_RUN_ZH = "[零〇一二两三四五六七八九]+"
_NUMBER_ZH_TOKEN = re.compile(rf"{_ARABIC_MAGNITUDE}|{_DIGIT_RUN_ZH}|[十百千万亿点半几]")
_NUMBER_ZH = re.compile(
    rf"(?P<percent>百分之\s*)?(?P<negative>零下负?|负|(?<![0-9零〇一二两三四五六七八九十百千万亿])-)?"
    rf"(?P<value>(?:(?:{_ARABIC_MAGNITUDE})|[零〇一二两三四五六七八九十百千万亿点半几])+)(?P<suffix>\s*%)?",
)


def _english_value(expression: str) -> Decimal:
    total = Decimal(0)
    group = None
    fraction_place = None
    for token in _NUMBER_EN_TOKEN.findall(expression.lower()):
        if token == "point":
            fraction_place = Decimal("0.1")
            continue
        if fraction_place is not None and token in _UNITS_EN:
            group += _SMALL_EN[token] * fraction_place
            fraction_place /= 10
            continue
        fraction_place = None
        if token == "hundred":
            group = (1 if group is None else group) * 100
        elif token in _SCALE_EN:
            total += (1 if group is None else group) * _SCALE_EN[token]
            group = None
        elif token == "half":
            group = (group or 0) + Decimal("0.5")
        elif token in _SMALL_EN or token in _TENS_EN:
            group = (group or 0) + _SMALL_EN.get(token, _TENS_EN.get(token, 0))
        elif token not in {"a", "and"}:
            group = (group or 0) + Decimal(token.replace(",", ""))
    return total + (group or 0)


def _signed_english_value(match: re.Match) -> Decimal:
    value = _english_value(match["value"])
    return -value if match["negative"] else value


def _chinese_value(expression: str) -> Decimal:
    for scale, multiplier in (("亿", 10**8), ("万", 10**4)):
        if scale in expression:
            left, _, right = expression.rpartition(scale)
            return (_chinese_value(left) if left else 1) * multiplier + _chinese_value(right)

    if "点" in expression:
        if expression[-1] in _SMALL_SCALE_ZH:
            return _chinese_value(expression[:-1]) * _SMALL_SCALE_ZH[expression[-1]]
        left, _, right = expression.partition("点")
        digits = right.translate(_DIGITS_ZH)
        if digits.isascii() and digits.isdecimal():
            return _chinese_value(left) + Decimal("0." + digits)
        raise ValueError("invalid Chinese decimal fraction")
    if expression == "一半":
        return Decimal("0.5")
    total = Decimal(0)
    pending = None
    for token in _NUMBER_ZH_TOKEN.findall(expression):
        if token in _SMALL_SCALE_ZH:
            total += (1 if pending is None else pending) * _SMALL_SCALE_ZH[token]
            pending = None
        else:
            pending = Decimal("0.5" if token == "半" else token.translate(_DIGITS_ZH).replace(",", ""))
    return total + (pending or 0)


def _format_numbers(values: set[tuple[Decimal, bool]]) -> list[str]:
    numbers = []
    for value, percent in sorted(values):
        text = format(value or Decimal(0), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        numbers.append(text + ("%" if percent else ""))
    return numbers


def find_number_mismatch_cues(cues: tuple[CueRecord, ...]) -> list[dict]:
    """Compare definite values and percentages as sets for each bilingual cue."""
    hits = []
    for cue in cues:
        english = {
            (_signed_english_value(match), bool(match["percent"]))
            for match in _NUMBER_EN.finditer(normalize("NFKC", cue.english_text))
        }
        chinese = set()
        for match in _NUMBER_ZH.finditer(normalize("NFKC", cue.chinese_text)):
            expression = match["value"]
            if "几" in expression:
                continue
            try:
                value = _chinese_value(expression)
            except ValueError:
                continue
            chinese.add((-value if match["negative"] else value, bool(match["percent"] or match["suffix"])))
        if english != chinese:
            hits.append({**_cue_hit(cue, ["number_mismatch"]),
                         "english_numbers": _format_numbers(english),
                         "chinese_numbers": _format_numbers(chinese)})
    return hits


_DURATION_BUCKETS = ("<0.834s", "[0.834s, 2.0s)", "[2.0s, 4.0s)", "[4.0s, 7.0s]", ">7.0s")
_CPS_BUCKET_EDGES = (5, 10, 15, 20, 25, 30)
_CPS_BUCKETS = ("[0, 5)", "[5, 10)", "[10, 15)", "[15, 20)", "[20, 25)", "[25, 30)", ">=30")


def _cps_distribution(values: list[float]) -> dict:
    histogram = dict.fromkeys(_CPS_BUCKETS, 0)
    for value in values:
        histogram[_CPS_BUCKETS[bisect_right(_CPS_BUCKET_EDGES, value)]] += 1
    if not values:
        return {"histogram": histogram, "min": None, "median": None, "p95": None, "max": None}
    values.sort()
    rank = 0.95 * (len(values) - 1)
    lower = int(rank)
    upper = min(lower + 1, len(values) - 1)
    p95 = values[lower] + (rank - lower) * (values[upper] - values[lower])
    return {"histogram": histogram, "min": values[0], "median": median(values),
            "p95": p95, "max": values[-1]}


def postprocessing_window_changed(window: dict) -> bool:
    """Use explicit change evidence when available, or the successful v4 action."""
    if window.get("retained_initial_draft"):
        return False
    flags = ("changed", "text_changed", "boundary_changed")
    if any(flag in window for flag in flags):
        return any(window.get(flag) is True for flag in flags)
    decision = window.get("judge_decision") or {}
    return decision.get("decision") in {"revise_text", "adjust_boundary", "omit"}


def _postprocessing_counts(report: dict) -> dict:
    windows = report.get("windows", ())
    trigger_counts = report.get("trigger_counts", {})
    return {
        "trigger_counts": dict(trigger_counts),
        "trigger_count": sum(trigger_counts.values()),
        "triggered_chunk_count": report.get("triggered_chunks", 0),
        "window_count": len(windows),
        "rewritten_count": sum(postprocessing_window_changed(window) for window in windows),
        "fallback_count": sum(window.get("retained_initial_draft") is True for window in windows),
    }


@dataclass(frozen=True)
class _FrameTiming:
    frame_timestamps_us: tuple[int, ...] | None


def compute_distributions_and_kpis(
    cues: tuple[CueRecord, ...],
    media_data: dict,
    cue_metrics: tuple[PreflightCueMetric, ...],
    postprocessing_report: dict,
    srt_report: dict | None = None,
) -> dict:
    """Summarize rendered-cue measurements, including exact decoded-frame gaps."""
    duration_histogram = dict.fromkeys(_DURATION_BUCKETS, 0)
    english_cps, chinese_cps = [], []
    for cue in cues:
        duration_ms = cue.final_end_ms - cue.start_ms
        bucket = bisect_right((834, 2000, 4000, 7001), duration_ms)
        duration_histogram[_DURATION_BUCKETS[bucket]] += 1
        if duration_ms > 0:
            seconds = duration_ms / 1000
            english_cps.append(len(cue.english_text) / seconds)
            chinese_cps.append(chinese_half_units(cue.chinese_text) / (2 * seconds))

    frame_timing = _FrameTiming(media_data.get("frame_timestamps_us"))
    frame_gaps = {"short_gap_count": 0, "unverified_gap_count": 0}
    for left, right in zip(cues, cues[1:]):
        if left.final_end_ms > right.start_ms:
            continue
        count = empty_frame_count(frame_timing, left.final_end_ms, right.start_ms)
        if count is None:
            frame_gaps["unverified_gap_count"] += 1
        elif count < 2:
            frame_gaps["short_gap_count"] += 1

    # The export report may carry exact frame evidence for a historical snapshot.
    if frame_timing.frame_timestamps_us is None and srt_report is not None:
        reported_short = sum(
            finding.get("code") == "timing.short_frame_gap"
            for finding in srt_report.get("findings", ())
        )
        frame_gaps["short_gap_count"] = reported_short
        frame_gaps["unverified_gap_count"] = max(0, frame_gaps["unverified_gap_count"] - reported_short)

    line_counts = {2: 0, 3: 0, 4: 0}
    for metric in cue_metrics:
        lines = metric.chinese_line_count + metric.english_line_count
        if lines in line_counts:
            line_counts[lines] += 1
    line_percentages = {
        str(lines): 100 * count / len(cue_metrics) if cue_metrics else 0.0
        for lines, count in line_counts.items()
    }

    english = _cps_distribution(english_cps)
    chinese = _cps_distribution(chinese_cps)
    style = scan_adr0033_style_violations(cues)
    orphan = count_orphan_function_word_endings(cues)
    postprocessing = _postprocessing_counts(postprocessing_report)
    return {
        "kpis": {
            "cue_count": len(cues),
            "total_duration_ms": media_data.get("duration_ms"),
            "median_en_cps": english["median"],
            "median_zh_cps": chinese["median"],
            "short_cue_count": duration_histogram[_DURATION_BUCKETS[0]],
            "long_cue_count": duration_histogram[_DURATION_BUCKETS[-1]],
            "short_gap_count": frame_gaps["short_gap_count"],
            "four_line_count": line_counts[4],
            "style_violation_total": sum(style["counts"].values()),
            "postprocess_rewritten_count": postprocessing["rewritten_count"],
            "orphan_ending_ratio": orphan["ratio"],
        },
        "distributions": {
            "english_duration": duration_histogram,
            "english_cps": english,
            "chinese_cps": chinese,
            "line_layout_percentages": line_percentages,
            "frame_gaps": frame_gaps,
            "orphan_endings": orphan,
            "style_violations": style,
            "postprocessing": postprocessing,
        },
    }


def _completion_key(snapshot: HistorySnapshot) -> tuple:
    time = datetime.min.replace(tzinfo=timezone.utc)
    if snapshot.completed_at:
        try:
            time = datetime.fromisoformat(snapshot.completed_at.replace("Z", "+00:00"))
        except ValueError:
            pass
        if time.tzinfo is None:
            time = time.replace(tzinfo=timezone.utc)
    return time, snapshot.run_label, snapshot.workspace_path


def compute_history_comparison(
    current_kpis: dict,
    current_distributions: dict,
    current_fingerprint: ConfigFingerprint | dict,
    history_snapshots: tuple[HistorySnapshot, ...],
) -> dict:
    """Compare to the latest snapshot, or a selected snapshot passed on its own."""
    baseline = max(history_snapshots, key=_completion_key, default=None)
    if baseline is None:
        return {"baseline": None, "kpi_deltas": {}, "fingerprint_diffs": {},
                "current_distributions": current_distributions, "baseline_distributions": None}

    deltas = {}
    for key, current in current_kpis.items():
        previous = baseline.kpis.get(key)
        if type(current) in (int, float) and type(previous) in (int, float):
            deltas[key] = current - previous

    fingerprint = asdict(current_fingerprint) if isinstance(current_fingerprint, ConfigFingerprint) else current_fingerprint
    fingerprint_diffs = {
        key: {"baseline": baseline.config_fingerprint.get(key), "current": fingerprint.get(key)}
        for key in sorted(fingerprint.keys() | baseline.config_fingerprint.keys())
        if key not in fingerprint or key not in baseline.config_fingerprint
        or fingerprint[key] != baseline.config_fingerprint[key]
    }
    return {
        "baseline": {"run_label": baseline.run_label, "workspace_path": baseline.workspace_path,
                     "completed_at": baseline.completed_at},
        "kpi_deltas": deltas,
        "fingerprint_diffs": fingerprint_diffs,
        "current_distributions": current_distributions,
        "baseline_distributions": baseline.distributions,
    }
