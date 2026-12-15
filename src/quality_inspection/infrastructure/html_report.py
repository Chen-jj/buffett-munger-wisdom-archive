"""Render a standalone QC report with local video and interactive SVG comparisons."""

from html import escape
import json
from pathlib import PurePath
from urllib.parse import quote

from quality_inspection.domain.models import HistorySnapshot
from quality_inspection.domain.statistics import compute_history_comparison


_FINGERPRINT_FIELDS = {
    "chunking_version": "Chunking version",
    "translation_prompt_version": "Translation prompt version",
    "postprocessing_version": "Postprocessing version",
    "render_profile_summary": "Render profile summary",
}
_KPI_LABELS = {
    "cue_count": "Cues",
    "total_duration_ms": "Media duration (ms)",
    "median_en_cps": "Median English CPS",
    "median_zh_cps": "Median Chinese CPS",
    "short_cue_count": "Cues under 0.834 s",
    "long_cue_count": "Cues over 7.0 s",
    "short_gap_count": "Gaps under 2 frames",
    "four_line_count": "Four-line cues",
    "style_violation_total": "Style violations",
    "postprocess_rewritten_count": "Rewritten windows",
    "orphan_ending_ratio": "Orphan function-word endings",
    "display_merge_pair_count": "Merged Chinese display pairs",
    "display_merge_coverage_ratio": "English screens sharing Chinese",
    "display_merge_fallback_count": "Pass 2 mechanical fallbacks",
}
_RATIO_KPIS = {"orphan_ending_ratio", "display_merge_coverage_ratio"}
_DURATION_BUCKETS = ("<0.834s", "[0.834s, 2.0s)", "[2.0s, 4.0s)", "[4.0s, 7.0s]", ">7.0s")
_CPS_BUCKETS = ("[0, 5)", "[5, 10)", "[10, 15)", "[15, 20)", "[20, 25)", "[25, 30)", ">=30")
_CATEGORIES = {"A": "A 风险定向", "B": "B 观感连播", "full": "full"}
_STATUS_CLASSES = {"PASS": "pass", "FAIL": "fail", "NOT_RUN": "pending"}
_BAR_WIDTH = 300
_LAYOUT_WIDTH = 560

_STYLE = """
:root { color-scheme: light; font: 16px/1.55 system-ui, sans-serif; color: #202b3e; background: #f1f4f9; }
body { margin: 0 auto; padding: clamp(1rem, 4vw, 3rem); max-width: 78rem; }
header, section { background: white; border: 1px solid #d9e2ee; border-radius: .85rem; padding: clamp(1rem, 3vw, 2rem); margin-bottom: 1.25rem; }
h1, h2, h3, h4, p { margin: 0 0 .7rem; }
h1 { font-size: clamp(1.7rem, 4vw, 2.65rem); overflow-wrap: anywhere; }
h2 { font-size: 1.4rem; }
h3 { font-size: 1rem; }
.pills, .legend, .kpis { display: flex; flex-wrap: wrap; gap: .55rem; margin-bottom: 1rem; }
.pill, .delta { border-radius: .45rem; padding: .15rem .55rem; font-size: .85rem; font-weight: 600; }
.pass { background: #dcfce7; color: #14532d; }
.fail { background: #fee2e2; color: #991b1b; }
.pending, .delta { background: #ebeff7; color: #354568; }
.charts, .clips, .diff-pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 29rem), 1fr)); gap: 1rem; }
figure, article, .kpi { margin: 0; border: 1px solid #d9e2ee; border-radius: .65rem; padding: .85rem; min-width: 0; }
.kpi { flex: 1 1 9rem; }
.kpi strong { display: block; font-size: 1.4rem; margin: .2rem 0; }
figcaption { font-weight: 650; margin-bottom: .4rem; }
svg { width: 100%; height: auto; display: block; }
svg text { fill: #26364d; font-size: 15px; }
.current-bar { fill: #3564a8; }
.baseline-bar { fill: #9cabc0; }
.duration-tail { fill: #79539e; }
.layout-2 { fill: #3564a8; background: #3564a8; }
.layout-3 { fill: #237c8b; background: #237c8b; }
.layout-4 { fill: #79539e; background: #79539e; }
.swatch { display: inline-block; width: .75em; height: .75em; margin-right: .35em; border-radius: .15em; }
.swatch.current { background: #3564a8; }
.swatch.baseline { background: #9cabc0; }
.swatch.tail { background: #79539e; }
dl { display: grid; grid-template-columns: minmax(8rem, 14rem) 1fr; margin-top: .4rem; }
dt, dd { padding: .35rem 0; }
dt { font-weight: 600; }
dd { margin: 0; }
.table { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; margin: .65rem 0 1rem; }
th, td { border-bottom: 1px solid #d9e2ee; text-align: left; vertical-align: top; padding: .5rem; }
dd, td, article, option { overflow-wrap: anywhere; }
select { font: inherit; max-width: 100%; margin: .35rem 0; }
video { width: 100%; max-height: 26rem; margin: .5rem 0; background: #171d2a; border-radius: .4rem; }
details { margin-top: .75rem; }
summary { cursor: pointer; font-weight: 600; }
li { margin: .45rem 0; }
.subtitle { white-space: pre-wrap; }
"""

_SCRIPT = """
const report = JSON.parse(document.getElementById("qc-report-data").textContent);
const picker = document.getElementById("history-baseline");
const number = (value) => value.toLocaleString("en-US", {useGrouping: false, maximumFractionDigits: 2});
const numeric = (value) => typeof value === "number" && Number.isFinite(value);
const display = (value) => value == null ? "—" : typeof value === "string" ? value : JSON.stringify(value);

picker.addEventListener("change", () => {
  const baseline = report.history_snapshots?.[picker.value];
  const distributions = baseline?.distributions;
  for (const badge of document.querySelectorAll("[data-kpi-delta]")) {
    const key = badge.dataset.kpiDelta;
    const current = report.kpis[key];
    const previous = baseline?.kpis?.[key];
    const delta = numeric(current) && numeric(previous) ? current - previous : null;
    const ratio = badge.hasAttribute("data-kpi-ratio");
    badge.textContent = delta == null ? "—" :
      (delta > 0 ? "+" : "") + number(delta * (ratio ? 100 : 1)) + (ratio ? " pp" : "");
  }
  for (const row of document.querySelectorAll("[data-fingerprint]")) {
    const key = row.dataset.fingerprint;
    const current = report.config_fingerprint?.[key];
    const previous = baseline?.config_fingerprint?.[key];
    row.querySelector(".previous").textContent = display(previous);
    row.querySelector(".change").textContent = baseline ?
      (JSON.stringify(current) === JSON.stringify(previous) ? "Same" : "Changed") : "—";
  }
  for (const chart of document.querySelectorAll("[data-chart]")) {
    const {chart: metric, group, scale, ratio} = chart.dataset;
    let values = distributions?.[metric];
    if (group) values = values?.[group];
    for (const bar of chart.querySelectorAll("[data-bucket]")) {
      const bucket = bar.dataset.bucket;
      const value = values?.[bucket];
      const width = numeric(value) ? value * Number(scale) : 0;
      bar.setAttribute("width", width);
      bar.nextElementSibling.textContent = numeric(value) ?
        number(value * (ratio ? 100 : 1)) + (ratio ? "%" : "") : "—";
    }
  }
  let offset = 0;
  for (const bar of document.querySelectorAll("[data-layout]")) {
    const lines = bar.dataset.layout;
    const value = distributions?.line_layout_percentages?.[lines];
    const width = numeric(value) ? value * Number(bar.dataset.scale) : 0;
    bar.setAttribute("x", offset);
    bar.setAttribute("width", width);
    offset += width;
    document.querySelector('[data-layout-value="' + lines + '"]').textContent =
      numeric(value) ? number(value) + "%" : "—";
  }
});
"""


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _text(value) -> str:
    if value is None:
        return "—"
    return escape(value if isinstance(value, str) else _json(value))


def _numeric(value) -> bool:
    return type(value) in (int, float)


def _number(value, *, multiplier: int = 1, suffix: str = "", signed: bool = False) -> str:
    if not _numeric(value):
        return "—"
    sign = "+" if signed and value > 0 else ""
    return sign + f"{value * multiplier:.2f}".rstrip("0").rstrip(".") + suffix


def _status_pill(label: str, status: str) -> str:
    return f'<span class="pill {_STATUS_CLASSES.get(status, "pending")}">{escape(label)} {escape(status)}</span>'


def _findings_table(findings: list[dict]) -> str:
    if not findings:
        return ""
    rows = "".join(
        f'<tr><td>{_text(row.get("rule_id"))}</td><td>{_text(row.get("code"))}</td>'
        f'<td>{_text(row.get("cue_id"))}</td><td>{_text(row.get("start_ms"))}–{_text(row.get("end_ms"))}</td>'
        f'<td>{_text(row.get("reason"))}</td></tr>'
        for row in findings
    )
    return (
        '<h2>Redline findings</h2><div class="table"><table><thead><tr>'
        '<th>Rule</th><th>Code</th><th>Cue ID</th><th>Range (ms)</th><th>Reason</th>'
        f'</tr></thead><tbody>{rows}</tbody></table></div>'
    )


def _overview(report: dict, deltas: dict) -> str:
    status = "PASS" if report.get("hard_redline_passed") else "FAIL"
    rules = report.get("redlines", {})
    pills = "".join(_status_pill(rule, rules.get(rule, "NOT_RUN")) for rule in (f"R{i}" for i in range(1, 8)))
    fingerprint = report.get("config_fingerprint", {})
    versions = "".join(f"<dt>{label}</dt><dd>{_text(fingerprint.get(key))}</dd>"
                       for key, label in _FINGERPRINT_FIELDS.items())
    cards = []
    for key, value in report.get("kpis", {}).items():
        ratio = key in _RATIO_KPIS
        amount = _number(value, multiplier=100 if ratio else 1, suffix="%" if ratio else "")
        delta = _number(deltas.get(key), multiplier=100 if ratio else 1, suffix=" pp" if ratio else "", signed=True)
        ratio_attribute = " data-kpi-ratio" if ratio else ""
        cards.append(
            f'<div class="kpi">{escape(_KPI_LABELS.get(key, key))}<strong>{amount}</strong>'
            f'<span class="delta" data-kpi-delta="{escape(key)}"{ratio_attribute} aria-label="Delta from historical baseline">{delta}</span></div>'
        )
    return (
        f'<header><h1>Quality inspection · {_text(report.get("asset_id"))}</h1>'
        f'<div class="pills">{_status_pill("Overall redlines", status)}{pills}</div>'
        f'{_findings_table(report.get("findings", []))}'
        f'<h2>Configuration fingerprint</h2><dl>{versions}</dl>'
        f'<h2>Key metrics</h2><div class="kpis">{"".join(cards)}</div></header>'
    )


def _history_panel(history: tuple[HistorySnapshot, ...], selected: int | None, fingerprint: dict) -> str:
    baseline = history[selected] if selected is not None else None
    previous = baseline.config_fingerprint if baseline else {}
    options = []
    for index, snapshot in enumerate(history):
        timestamp = f" · {escape(snapshot.completed_at)}" if snapshot.completed_at else ""
        selected_attr = " selected" if index == selected else ""
        options.append(f'<option value="{index}"{selected_attr}>{escape(snapshot.run_label)}{timestamp}</option>')
    disabled = "" if history else " disabled"
    option_list = "".join(options) if history else "<option>No historical runs</option>"
    rows = []
    for key, label in _FINGERPRINT_FIELDS.items():
        change = "—"
        if baseline:
            change = "Same" if fingerprint.get(key) == previous.get(key) and (key in fingerprint) == (key in previous) else "Changed"
        rows.append(
            f'<tr data-fingerprint="{key}"><th scope="row">{label}</th><td>{_text(fingerprint.get(key))}</td>'
            f'<td class="previous">{_text(previous.get(key))}</td><td class="change">{change}</td></tr>'
        )
    return (
        '<section><h2>History comparison</h2><label for="history-baseline">Historical baseline</label> '
        f'<select id="history-baseline"{disabled}>{option_list}</select>'
        '<div class="table"><table><caption>Configuration fingerprint differences</caption>'
        '<thead><tr><th>Field</th><th>Current</th><th>Baseline</th><th>Difference</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div></section>'
    )


def _series(distributions: dict, metric: str, group: str) -> dict:
    result = distributions.get(metric, {})
    return result.get(group, {}) if group else result


def _bar_chart(
    title: str, metric: str, rows: dict[str, str], current: dict, baseline: dict, all_history: list[dict],
    *, group: str = "", ratio: bool = False, highlights: tuple[str, ...] = (),
) -> str:
    values = (value for series in (current, *all_history) for key in rows
              if _numeric(value := series.get(key)))
    scale = _BAR_WIDTH / max(1, max(values, default=0))
    ratio_attr = ' data-ratio="true"' if ratio else ""
    body = []
    for index, (key, label) in enumerate(rows.items()):
        top = index * 40
        current_value, baseline_value = current.get(key), baseline.get(key)
        current_width = current_value * scale if _numeric(current_value) else 0
        baseline_width = baseline_value * scale if _numeric(baseline_value) else 0
        bar_class = "duration-tail" if key in highlights else "current-bar"
        multiplier, suffix = (100, "%") if ratio else (1, "")
        body.append(
            f'<text x="0" y="{top + 20}">{escape(label)}</text>'
            f'<rect class="{bar_class}" x="244" y="{top + 2}" width="{current_width:.8g}" height="11" />'
            f'<text x="554" y="{top + 12}">{_number(current_value, multiplier=multiplier, suffix=suffix)}</text>'
            f'<rect class="baseline-bar" x="244" y="{top + 18}" width="{baseline_width:.8g}" height="11"'
            f' data-bucket="{escape(key)}" />'
            f'<text x="554" y="{top + 28}">{_number(baseline_value, multiplier=multiplier, suffix=suffix)}</text>'
        )
    return (
        f'<figure><figcaption>{title}</figcaption>'
        f'<svg role="img" aria-label="{title}" viewBox="0 0 620 {max(len(rows), 1) * 40}"'
        f' data-chart="{metric}" data-group="{group}" data-scale="{scale:.12g}"{ratio_attr}>'
        f'{"".join(body)}</svg></figure>'
    )


def _layout_chart(current: dict, baseline: dict) -> str:
    scale = _LAYOUT_WIDTH / 100
    bars, legend = [], []
    for label, series, y in (("Current", current, 21), ("Baseline", baseline, 60)):
        bars.append(f'<text x="0" y="{y - 4}">{label}</text>')
        offset = 0.0
        for lines in ("2", "3", "4"):
            width = series.get(lines, 0) * scale
            attrs = f' data-layout="{lines}" data-scale="{scale}"' if label == "Baseline" else ""
            bars.append(
                f'<rect class="layout-{lines}" x="{offset:.8g}" y="{y}" width="{width:.8g}" height="12"{attrs} />'
            )
            offset += width
    for lines in ("2", "3", "4"):
        legend.append(
            f'<li><i class="swatch layout-{lines}"></i>{lines} lines · {_number(current.get(lines), suffix="%")} / '
            f'<span data-layout-value="{lines}">{_number(baseline.get(lines), suffix="%")}</span></li>'
        )
    return (
        '<figure><figcaption>Subtitle line layout</figcaption>'
        f'<svg role="img" aria-label="2-line, 3-line and 4-line layout shares" viewBox="0 0 560 78">{"".join(bars)}</svg>'
        f'<ul class="legend">{"".join(legend)}</ul></figure>'
    )


def _distribution_panel(current: dict, baseline: dict, history: tuple[HistorySnapshot, ...]) -> str:
    def chart(title, metric, rows, *, group="", ratio=False, highlights=()):
        return _bar_chart(
            title, metric, rows, _series(current, metric, group), _series(baseline, metric, group),
            [_series(run.distributions, metric, group) for run in history], group=group, ratio=ratio,
            highlights=highlights,
        )

    style_codes = sorted({
        code for distributions in (current, *(run.distributions for run in history))
        for code in _series(distributions, "style_violations", "counts")
    })
    charts = [
        chart("English duration distribution", "english_duration", dict(zip(_DURATION_BUCKETS, _DURATION_BUCKETS)),
              highlights=(_DURATION_BUCKETS[0], _DURATION_BUCKETS[-1])),
        chart("Chinese CPS distribution", "chinese_cps", dict(zip(_CPS_BUCKETS, _CPS_BUCKETS)), group="histogram"),
        chart("English CPS distribution", "english_cps", dict(zip(_CPS_BUCKETS, _CPS_BUCKETS)), group="histogram"),
        _layout_chart(current.get("line_layout_percentages", {}), baseline.get("line_layout_percentages", {})),
        chart("Frame gaps", "frame_gaps", {"short_gap_count": "<2 frames", "unverified_gap_count": "Unverified"}),
        chart("Orphan function-word endings", "orphan_endings", {"ratio": "Share of cues"}, ratio=True),
        chart("ADR-0033 style violations", "style_violations", {code: code for code in style_codes}, group="counts"),
        chart("ADR-0034 postprocessing", "postprocessing",
              {"trigger_count": "Triggers", "rewritten_count": "Rewrites", "fallback_count": "Fallbacks"}),
    ]
    return (
        '<section><h2>Distribution overview</h2><div class="legend">'
        '<span><i class="swatch current"></i>Current</span>'
        '<span><i class="swatch baseline"></i>Baseline</span>'
        '<span><i class="swatch tail"></i>Duration tails</span>'
        f'</div><div class="charts">{"".join(charts)}</div></section>'
    )


def _timestamp(ms: int | None) -> str:
    if ms is None:
        return "—"
    minutes, remainder = divmod(ms, 60_000)
    hours, minutes = divmod(minutes, 60)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def _subtitles(chinese, english) -> str:
    return (
        f'<div class="subtitle" lang="zh">{_text(chinese)}</div>'
        f'<div class="subtitle" lang="en">{_text(english)}</div>'
    )


def _postprocessing_diff(window: dict) -> str:
    columns = []
    for phase in ("before", "after"):
        subtitles = _subtitles(window.get(f"{phase}_chinese"), window.get(f"{phase}_english"))
        boundaries = ""
        if window.get("boundary_changed") and window.get(phase):
            ranges = "".join(
                f'<li>{_timestamp(row.get("start_ms"))}–{_timestamp(row.get("end_ms"))}'
                f'{" · Omitted" if row.get("omitted") else ""}</li>'
                for row in window[phase]
            )
            boundaries = f'<ul>{ranges}</ul>'
        columns.append(f'<div><h4>{phase.title()}</h4>{subtitles}{boundaries}</div>')
    label = "ADR-0038 display merge" if window.get("pass") == 2 else "ADR-0034 postprocessing"
    return (
        f'<details open><summary>{label} · {_text(window.get("window_id"))}</summary>'
        f'<div class="diff-pair">{"".join(columns)}</div></details>'
    )


def _clip_card(clip: dict, windows: list[dict]) -> str:
    start, end = clip["start_ms"], clip["end_ms"]
    filename = PurePath(clip["output_path"]).name
    source = escape("clips/" + quote(filename, safe=""))
    category = clip.get("category")
    cues = "".join(
        f'<li><strong>{_text(cue.get("cue_id"))}</strong>'
        f'{_subtitles(cue.get("chinese_text"), cue.get("english_text"))}</li>'
        for cue in clip.get("cues", [])
    )
    cue_list = f"<details><summary>Bilingual cues</summary><ul>{cues}</ul></details>" if cues else ""
    diffs = "".join(
        _postprocessing_diff(window) for window in windows
        if window.get("start_ms") is not None and window.get("end_ms") is not None
        and max(start, window["start_ms"]) < min(end, window["end_ms"])
    )
    return (
        f'<article><h3>{_text(_CATEGORIES.get(category, category))} · {_text(clip.get("dimension"))}</h3>'
        f'<p>{_timestamp(start)}–{_timestamp(end)}</p><p>{_text(clip.get("reason"))}</p>'
        f'<video controls preload="metadata" src="{source}"></video>{cue_list}{diffs}</article>'
    )


class LocalHtmlReportRenderer:
    def render(self, report_data: dict) -> str:
        history = tuple(HistorySnapshot(
            row["run_label"], row.get("workspace_path", ""), row.get("completed_at"),
            row.get("config_fingerprint", {}), row.get("kpis", {}), row.get("distributions", {}),
        ) for row in report_data.get("history_snapshots", []))
        fingerprint = report_data.get("config_fingerprint", {})
        distributions = report_data.get("distributions", {})
        comparison = compute_history_comparison(report_data.get("kpis", {}), distributions, fingerprint, history)
        baseline = comparison["baseline"]
        selected = next((index for index, row in enumerate(history)
                         if baseline and (row.run_label, row.workspace_path, row.completed_at)
                         == (baseline["run_label"], baseline["workspace_path"], baseline["completed_at"])), None)
        clips = "".join(_clip_card(clip, report_data.get("postprocessing_diffs", []))
                        for clip in report_data.get("clips", []))
        if report_data.get("preview_error"):
            clips = f'<p>Preview unavailable. {_text(report_data["preview_error"])}</p>'
        embedded = _json(report_data).replace("<", r"\u003c").replace("://", r":\/\/")
        return (
            '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Quality inspection · {_text(report_data.get("asset_id"))}</title><style>{_STYLE}</style></head><body>'
            f'{_overview(report_data, comparison["kpi_deltas"])}'
            f'{_distribution_panel(distributions, comparison["baseline_distributions"] or {}, history)}'
            f'{_history_panel(history, selected, fingerprint)}'
            f'<section><h2>Audio-video samples</h2><div class="clips">{clips}</div></section>'
            f'<script id="qc-report-data" type="application/json">{embedded}</script><script>{_SCRIPT}</script></body></html>\n'
        )
