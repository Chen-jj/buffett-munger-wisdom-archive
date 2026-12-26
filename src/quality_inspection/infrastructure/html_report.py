"""Render a standalone offline QC report (ADR-0041) with bullet gauges, funnel, and evidence."""

from __future__ import annotations

from html import escape
import json
from pathlib import PurePath
from urllib.parse import quote

from quality_inspection.domain.models import HistorySnapshot
from quality_inspection.domain.statistics import DIRECT_METRIC_BANDS, compute_history_comparison


_FINGERPRINT_FIELDS = {
    "chunking_version": "Chunking version",
    "translation_prompt_version": "Translation prompt version",
    "postprocessing_version": "Postprocessing version",
    "render_profile_summary": "Render profile summary",
}
_KPI_LABELS = {
    "cue_count": "Cues",
    "display_group_count": "Chinese display groups",
    "total_duration_ms": "Media duration (ms)",
    "fusion_divergence_rate": "D1 Fusion divergence (%)",
    "zh_cps_p95": "D2 ZH CPS P95 (字/秒)",
    "zh_flash_rate": "D3 ZH flash rate (条/小时)",
    "zh_multiline_rate": "D4 ZH multiline (%)",
    "pass1_intervention_rate": "D5 Pass 1 intervention (%)",
    "pass2_rejection_rate": "D6 Pass 2 rejection (%)",
    "display_merge_coverage_pct": "Pass 2 merge coverage (%)",
    "zh_comfort_duration_ratio": "O3 ZH comfort duration (%)",
    "s1_lint_total": "S1 Lint violations",
}
_ZH_CPS_BUCKETS = ("[0, 4)", "[4, 6)", "[6, 8)", "[8, 10)", ">=10")
_CATEGORIES = {"A": "A 风险定向", "B": "B 无偏连播", "full": "full"}
_STATUS_CLASSES = {"PASS": "pass", "FAIL": "fail", "WAIVED": "waived", "NOT_RUN": "pending", "WARN": "warn"}

_STYLE = """
:root { color-scheme: dark; font: 15px/1.55 system-ui, -apple-system, sans-serif; color: #e2e8f0; background: #0e1116; }
body { margin: 0 auto; padding: clamp(1rem, 3vw, 2.5rem); max-width: 82rem; }
header, section { background: #161b22; border: 1px solid #263040; border-radius: .75rem; padding: 1.35rem 1.5rem; margin-bottom: 1.15rem; }
h1, h2, h3, h4, p { margin: 0 0 .65rem; }
h1 { font-size: 1.75rem; overflow-wrap: anywhere; }
h2 { font-size: 1.2rem; color: #f8fafc; }
.pills, .kpis { display: flex; flex-wrap: wrap; gap: .5rem; margin-bottom: .85rem; }
.pill, .delta { border-radius: .4rem; padding: .2rem .55rem; font-size: .82rem; font-weight: 600; font-family: ui-monospace, monospace; }
.pass { background: #064e3b; color: #a7f3d0; }
.fail { background: #7f1d1d; color: #fecaca; }
.waived { background: #1e3a5f; color: #bae6fd; }
.warn { background: #78350f; color: #fde68a; }
.pending, .delta { background: #1e293b; color: #cbd5e1; }
.gate-BLOCKED { background: #991b1b; color: #fff; font-size: .95rem; padding: .35rem .8rem; }
.gate-REVIEW_NEEDED { background: #92400e; color: #fef3c7; font-size: .95rem; padding: .35rem .8rem; }
.gate-READY { background: #065f46; color: #d1fae5; font-size: .95rem; padding: .35rem .8rem; }
.gauges, .funnel, .clips { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 19rem), 1fr)); gap: .85rem; }
.card, article, .kpi { background: #0f141b; border: 1px solid #263040; border-radius: .6rem; padding: .9rem; min-width: 0; }
.kpi { flex: 1 1 10rem; }
.kpi strong { display: block; font-size: 1.35rem; margin: .15rem 0; font-family: ui-monospace, monospace; }
.gauge-track { position: relative; height: 14px; background: #1e293b; border-radius: 7px; margin: .5rem 0; overflow: hidden; }
.gauge-band { position: absolute; top: 0; bottom: 0; background: rgba(16, 185, 129, .24); }
.gauge-bar { position: absolute; top: 2px; bottom: 2px; left: 0; background: #38bdf8; border-radius: 5px; }
.table { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; margin: .5rem 0; font-size: .9rem; }
th, td { border-bottom: 1px solid #263040; text-align: left; vertical-align: top; padding: .48rem; }
dd, td, article, option { overflow-wrap: anywhere; }
select { font: inherit; background: #0f141b; color: #e2e8f0; border: 1px solid #334155; border-radius: .35rem; padding: .25rem .5rem; }
video { width: 100%; max-height: 22rem; margin: .5rem 0; background: #000; border-radius: .4rem; }
details { margin-top: .6rem; }
summary { cursor: pointer; font-weight: 600; }
.subtitle { white-space: pre-wrap; }
"""

_SCRIPT = """
const report = JSON.parse(document.getElementById("qc-report-data").textContent);
const picker = document.getElementById("history-baseline");
const number = (value) => value.toLocaleString("en-US", {useGrouping: false, maximumFractionDigits: 2});
const numeric = (value) => typeof value === "number" && Number.isFinite(value);
const display = (value) => value == null ? "—" : typeof value === "string" ? value : JSON.stringify(value);

if (picker) {
  picker.addEventListener("change", () => {
    const baseline = report.history_snapshots?.[picker.value];
    for (const badge of document.querySelectorAll("[data-kpi-delta]")) {
      const key = badge.dataset.kpiDelta;
      const current = report.kpis?.[key];
      const previous = baseline?.kpis?.[key];
      const delta = numeric(current) && numeric(previous) ? current - previous : null;
      badge.textContent = delta == null ? "—" : (delta > 0 ? "+" : "") + number(delta);
    }
    for (const row of document.querySelectorAll("[data-fingerprint]")) {
      const key = row.dataset.fingerprint;
      const current = report.config_fingerprint?.[key];
      const previous = baseline?.config_fingerprint?.[key];
      row.querySelector(".previous").textContent = display(previous);
      row.querySelector(".change").textContent = baseline ?
        (JSON.stringify(current) === JSON.stringify(previous) ? "Same" : "Changed") : "—";
    }
  });
}
"""


def _number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    if isinstance(value, int):
        return str(value)
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _delta(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    prefix = "+" if value > 0 else ""
    return f"{prefix}{_number(value)}"


def _display(value: object) -> str:
    if value is None:
        return "—"
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _timecode(ms: object) -> str:
    if type(ms) is not int or ms < 0:
        return "—"
    seconds, millis = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _clip_src(output_path: object) -> str:
    name = PurePath(str(output_path or "")).name
    return f"clips/{quote(name, safe='')}"


def _bullet_gauge(metric_id: str, spec: dict, value: object, extra: str = "") -> str:
    scale_max = float(spec.get("scale_max") or 100.0)
    cmin = max(0.0, min(100.0, float(spec.get("comfort_min") or 0.0) / scale_max * 100.0))
    cmax = max(cmin, min(100.0, float(spec.get("comfort_max") or scale_max) / scale_max * 100.0))
    pct = max(0.0, min(100.0, float(value) / scale_max * 100.0)) if isinstance(value, (int, float)) else 0.0
    unit = spec.get("unit", "")
    return (
        f'<div class="card">'
        f'<div><strong>{escape(metric_id)} {escape(spec["label"])}</strong> '
        f'<span class="pill pending">{escape(_number(value))} {escape(unit)}</span></div>'
        f'<div class="gauge-track">'
        f'<div class="gauge-band" style="left:{cmin:.1f}%;width:{max(1.0, cmax - cmin):.1f}%"></div>'
        f'<div class="gauge-bar" style="width:{pct:.1f}%"></div>'
        f'</div>'
        f'<div style="font-size:.82rem;color:#94a3b8">舒适区 {escape(_number(spec["comfort_min"]))}–'
        f'{escape(_number(spec["comfort_max"]))} {escape(unit)}{escape(extra)}</div>'
        f'</div>'
    )


def _clip_html(clip: dict) -> str:
    category = _CATEGORIES.get(clip.get("category"), clip.get("category", ""))
    heading = f"{category} · {clip.get('dimension', '')}"
    timing = f"{_timecode(clip.get('start_ms'))}–{_timecode(clip.get('end_ms'))}"
    cues = [
        f'<li class="subtitle"><strong>{escape(str(cue.get("cue_id", "")))}</strong> '
        f'{escape(str(cue.get("chinese_text", "")))}<br>{escape(str(cue.get("english_text", "")))}</li>'
        for cue in clip.get("cues", ())
    ]
    cues_block = f"<details><summary>Subtitles ({len(cues)})</summary><ul>{''.join(cues)}</ul></details>" if cues else ""
    return (
        f"<article><h3>{escape(heading)}</h3>"
        f"<p>{escape(str(clip.get('reason', '')))} ({escape(timing)})</p>"
        f'<video controls preload="metadata" src="{escape(_clip_src(clip.get("output_path")), quote=True)}"></video>'
        f"{cues_block}</article>"
    )


def _chunking_drilldown(diagnostics: dict) -> str:
    if not diagnostics:
        return ""
    c1, c2, c3 = (diagnostics[key] for key in ("C1", "C2", "C3"))
    rows = "".join(
        f'<tr><th scope="row">{label}</th><td>{_number(c1["breakdown"][key])}</td></tr>'
        for key, label in (
            ("dangling_determiner", "悬空限定词"),
            ("dangling_preposition", "悬空介词"),
            ("pronoun_subject_verb", "代词主语与动词"),
            ("infinitive_to_verb", "不定式 to 与动词"),
            ("phrasal_verb_particle", "短语动词与小词"),
            ("proper_name_split", "专名拆裂"),
            ("reduplication_split", "叠词拆裂"),
            ("bare_conjunction_after", "裸连词后硬切"),
        )
    )
    return (
        '<details><summary>切块质量下钻诊断（C1–C3）</summary>'
        '<h4>C1 八大禁拆违规明细</h4>'
        f'<p>撕裂率 {_number(c1["tear_rate_pct"])}%（{_number(c1["violating_cut_count"])} / '
        f'{_number(c1["intra_sentence_cut_count"])} 个句内切口），共 {_number(c1["total_violations"])} 项违规</p>'
        f'<table><thead><tr><th>类别</th><th>次数</th></tr></thead><tbody>{rows}</tbody></table>'
        '<h4>C2 声学停顿贴合度</h4>'
        f'<p>≥200 ms 停顿 {_number(c2["pause_ge_200ms_rate_pct"])}%（{_number(c2["pause_ge_200ms_count"])} 处）<br>'
        f'≥400 ms 停顿 {_number(c2["pause_ge_400ms_rate_pct"])}%（{_number(c2["pause_ge_400ms_count"])} 处）<br>'
        f'&lt;50 ms 硬切 {_number(c2["hard_cut_lt_50ms_rate_pct"])}%（{_number(c2["hard_cut_lt_50ms_count"])} 处）<br>'
        f'停顿中位数 {_number(c2["median_cut_pause_ms"])} ms</p>'
        '<h4>C3 残余句内异常长静音分布</h4>'
        f'<p>共 {_number(c3["total_cue_count"])} 屏，&gt;2.0 秒 {_number(c3["gt_2000ms_cue_count"])} 屏，'
        f'&gt;2.5 秒 {_number(c3["gt_2500ms_cue_count"])} 屏，最长 {_number(c3["max_internal_pause_ms"])} ms</p>'
        f'<p>R11 S0 全量截取必审 · {_number(c3["r11_s0_cue_count"])} 屏（≥3.5 秒或首词后 ≥2.5 秒）<br>'
        f'S1 Cat-A 优先抽取 · {_number(c3["s1_mid_pause_cue_count"])} 屏（句中 ≥2.5 秒且 &lt;3.5 秒）<br>'
        f'仅统计 · {_number(c3["band_2000_2500_count"])} 屏（&gt;2.0 秒且 &lt;2.5 秒）</p></details>'
    )


class LocalHtmlReportRenderer:
    """Render an offline ADR-0041 QC report with no external URLs."""

    def render(self, report_data: dict) -> str:
        asset_id = str(report_data.get("asset_id", ""))
        redlines = report_data.get("redlines", {})
        passed = bool(report_data.get("hard_redline_passed"))
        gate_status = str(report_data.get("gate_status") or ("READY" if passed else "BLOCKED"))
        unresolved_s0 = int(report_data.get("unresolved_s0_count") or 0)
        findings = report_data.get("findings", ())
        s1_lint = report_data.get("s1_lint", {})
        direct_metrics = report_data.get("direct_metrics", {})
        outcome_metrics = report_data.get("outcome_metrics", {})
        funnel = report_data.get("health_funnel", ())
        review_queue = report_data.get("review_queue", {})
        kpis = report_data.get("kpis", {})
        fingerprint = report_data.get("config_fingerprint", {})
        history = report_data.get("history_snapshots", ())

        comparison = compute_history_comparison(
            kpis, report_data.get("distributions", {}), fingerprint,
            tuple(HistorySnapshot(
                item.get("run_label", ""), item.get("workspace_path", ""), item.get("completed_at"),
                item.get("config_fingerprint", {}), item.get("kpis", {}), item.get("distributions", {}),
            ) for item in history),
        ) if history else {"baseline": None, "kpi_deltas": {}, "fingerprint_diffs": {}}

        baseline_index = next(
            (i for i, item in enumerate(history)
             if comparison["baseline"]
             and item.get("run_label") == comparison["baseline"]["run_label"]
             and item.get("workspace_path") == comparison["baseline"]["workspace_path"]),
            0,
        ) if history else None

        pills = [
            f'<span class="pill gate-{escape(gate_status)}">{escape(gate_status)}</span>',
            f'<span class="pill {"pass" if passed else "fail"}">Overall redlines {"PASS" if passed else "FAIL"}</span>',
            f'<span class="pill {"fail" if unresolved_s0 else "pass"}">Unresolved S0: {unresolved_s0}</span>',
            *(f'<span class="pill {_STATUS_CLASSES.get(status, "pending")}">{escape(rule)} {escape(str(status))}</span>'
              for rule, status in redlines.items()),
        ]

        findings_rows = [
            f"<tr><td>{escape(str(item.get('rule_id', '')))}</td>"
            f"<td>{escape(str(item.get('code', '')))}</td>"
            f"<td>{escape(str(item.get('cue_id') or '—'))}</td>"
            f"<td>{escape(_timecode(item.get('start_ms')))}–{escape(_timecode(item.get('end_ms')))}</td>"
            f"<td>{escape(str(item.get('reason', '')))}</td></tr>"
            for item in findings
        ]
        findings_section = (
            f'<div class="table"><table><thead><tr><th>Rule</th><th>Code</th><th>Cue</th><th>Window</th><th>Reason</th></tr></thead>'
            f'<tbody>{"".join(findings_rows)}</tbody></table></div>'
        ) if findings_rows else ""

        # Bullet Gauges for D1-D6 + O3
        gauges_html = []
        for metric_id, spec in DIRECT_METRIC_BANDS.items():
            entry = direct_metrics.get(metric_id, {})
            val = entry.get("value", kpis.get(spec["key"]))
            extra = ""
            if metric_id == "D6" and entry.get("coverage_pct") is not None:
                extra = f" · 合屏覆盖率 {_number(entry['coverage_pct'])}%"
            gauges_html.append(_bullet_gauge(metric_id, spec, val, extra))
        o3_val = (outcome_metrics.get("O3") or {}).get("value", kpis.get("zh_comfort_duration_ratio"))
        gauges_html.append(_bullet_gauge(
            "O3",
            {"label": "中文阅读舒适时长占比", "unit": "%", "comfort_min": 92.0, "comfort_max": 100.0, "scale_max": 100.0},
            o3_val,
            "（仅物理可读性，不代表语义分）",
        ))

        # Four-stage funnel
        funnel_cards = [
            f'<div class="card"><h3>{escape(str(stage.get("title", "")))} '
            f'<span class="pill {_STATUS_CLASSES.get(stage.get("status", "PASS"), "pending")}">{escape(str(stage.get("status", "")))}</span></h3>'
            f'<p>{escape(str((stage.get("primary_metric") or {}).get("label", "")))}: '
            f'<strong>{escape(_number((stage.get("primary_metric") or {}).get("value")))} '
            f'{escape(str((stage.get("primary_metric") or {}).get("unit", "")))}</strong></p>'
            f'<p style="font-size:.82rem;color:#94a3b8">S0 阻断: {int(stage.get("s0_blockers") or 0)}</p>'
            f'{_chunking_drilldown(stage.get("drilldown") or {}) if stage.get("stage") == "chunking" else ""}</div>'
            for stage in funnel
        ]
        funnel_section = f'<section><h2>四阶段健康漏斗</h2><div class="funnel">{"".join(funnel_cards)}</div></section>' if funnel_cards else ""

        # KPI cards + History comparison
        options = [
            f'<option value="{i}"{" selected" if i == baseline_index else ""}>'
            f'{escape(str(item.get("run_label", "")))} ({escape(str(item.get("completed_at") or "unknown"))})</option>'
            for i, item in enumerate(history)
        ]
        picker = (
            f'<select id="history-baseline">{"".join(options)}</select>'
            if options else '<select id="history-baseline" disabled><option>No historical runs</option></select>'
        )
        baseline_fp = history[baseline_index].get("config_fingerprint", {}) if baseline_index is not None else {}
        fp_rows = []
        for key, label in _FINGERPRINT_FIELDS.items():
            cur, prev = fingerprint.get(key), baseline_fp.get(key) if baseline_index is not None else None
            changed = "—" if baseline_index is None else ("Same" if cur == prev else "Changed")
            fp_rows.append(
                f'<tr data-fingerprint="{key}"><td>{label}</td><td>{escape(_display(cur))}</td>'
                f'<td class="previous">{escape(_display(prev))}</td><td class="change">{changed}</td></tr>'
            )
        kpi_cards = [
            f'<div class="kpi"><span>{escape(_KPI_LABELS.get(key, key))}</span>'
            f'<strong>{escape(_number(value))}</strong>'
            f'<span class="delta" data-kpi-delta="{escape(key)}">{escape(_delta(comparison["kpi_deltas"].get(key)))}</span></div>'
            for key, value in kpis.items()
        ]

        # Review queue summary
        q_summary = review_queue.get("summary") or {}
        queue_section = (
            f'<section><h2>审片队列概览</h2><div class="pills">'
            f'<span class="pill fail">必审阻断 Must-Review: {int(q_summary.get("must_review_count", 0))}</span>'
            f'<span class="pill warn">高危排序 Cat-A: {int(q_summary.get("cat_a_count", 0))}</span>'
            f'<span class="pill waived">无偏连播 Cat-B: {int(q_summary.get("cat_b_count", 0))}</span>'
            f'<span class="pill pending">S1 Lint: {int(s1_lint.get("total", 0))}</span>'
            f'</div><p style="color:#94a3b8">使用 <code>python -m cli review --asset-id {escape(asset_id)} --output-root &lt;DIR&gt;</code> 启动本地交互审片台。</p></section>'
        )

        # Clips or preview error
        clips = report_data.get("clips", ())
        preview_error = report_data.get("preview_error")
        if preview_error is not None:
            clips_body = f"<p>Preview unavailable. {escape(str(preview_error))}</p>"
        elif clips:
            clips_body = f'<div class="clips">{"".join(_clip_html(clip) for clip in clips)}</div>'
        else:
            clips_body = "<p>No preview clips rendered (use local WebUI for full-timeline playback).</p>"

        embedded = (
            json.dumps(report_data, ensure_ascii=False, sort_keys=True, allow_nan=False)
            .replace("<", r"\u003c")
            .replace("://", r":\/\/")
        )
        return (
            f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>QC Report · {escape(asset_id)}</title><style>{_STYLE}</style></head><body>'
            f'<header><h1>Quality Inspection · {escape(asset_id)}</h1>'
            f'<div class="pills">{"".join(pills)}</div>{findings_section}</header>'
            f'<section><h2>核心直觉指标（Bullet Gauges · D1–D6 &amp; O3）</h2><div class="gauges">{"".join(gauges_html)}</div></section>'
            f'{funnel_section}'
            f'{queue_section}'
            f'<section><h2>历史基线对比与配置指纹</h2><p><label for="history-baseline">Baseline run </label>{picker}</p>'
            f'<div class="kpis">{"".join(kpi_cards)}</div>'
            f'<div class="table"><table><thead><tr><th>Setting</th><th>Current</th><th>Baseline</th><th>Status</th></tr></thead>'
            f'<tbody>{"".join(fp_rows)}</tbody></table></div></section>'
            f'<section><h2>Preview Clips</h2>{clips_body}</section>'
            f'<script id="qc-report-data" type="application/json">{embedded}</script>'
            f'<script>{_SCRIPT}</script></body></html>'
        )
