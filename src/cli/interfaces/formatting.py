"""Format CLI results for people and scripts."""

import json


def format_result(payload, *, json_output):
    if json_output:
        return json.dumps(payload, ensure_ascii=False, allow_nan=False)

    lines = [f"{payload['subcommand']} {payload['status']}"]
    stages = payload.get("stages") or payload.get("plan", {}).get("stages", ())
    for stage in stages:
        state = " / ".join(stage[key] for key in ("action", "status") if key in stage)
        detail = stage.get("error_message") or stage.get("reason")
        lines.append(f"  {stage['stage']}: {state}" + (f" ({detail})" if detail else ""))
    error = payload.get("error_message") or payload.get("error_category")
    if error:
        lines.append(error)

    hard_redlines = payload.get("hard_redline_passed")
    if hard_redlines is not None:
        lines.append(f"Hard redlines: {'PASS' if hard_redlines else 'FAIL'}")
    for label, key in (
        ("Redlines", "redlines"),
        ("Historical comparison", "comparison_summary"),
        ("Rendered video", "rendered_video_path"),
        ("R7", "r7_status"),
        ("QC report", "qc_report_html_path"),
        ("Review URL", "url"),
    ):
        value = payload.get(key)
        if value is not None:
            detail = json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else value
            lines.append(f"{label}: {detail}")
    if payload["subcommand"] == "prepare" and hard_redlines is False:
        lines.append("Review the QC report to identify the failed redlines.")
    if payload["subcommand"] == "render" and any(
        stage["stage"] != "subtitle_rendering" and stage.get("action") == "blocked"
        for stage in stages
    ):
        lines.append("Run prepare to resolve the upstream block.")
    if payload["subcommand"] == "verify" and not payload.get("has_conflict"):
        states = {stage["stage"]: stage["status"] for stage in stages}
        if states.get("quality_inspection") == "verified" and states.get("subtitle_rendering") == "absent":
            lines.append("Run render to continue.")
    return "\n".join(lines)
