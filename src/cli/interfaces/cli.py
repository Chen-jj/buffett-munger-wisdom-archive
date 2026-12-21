"""Parse commands and delegate execution to the public orchestration interface."""

import argparse
from pathlib import Path
import sys
import webbrowser

from archive_core.domain import AssetId
from cli.interfaces.formatting import format_result
from orchestration import interfaces as orchestration_interfaces


_PREPARE_ACTIONS = (
    "acquisition",
    "media_download",
    "media_derivation",
    "transcription_fusion",
    "source_alignment",
    "source_chunking",
    "translation",
    "bilingual_postprocessing",
    "srt_export",
    "quality_inspection",
)


class _UsageError(ValueError):
    pass


def _asset_id(raw):
    parts = raw.split(":")
    if len(parts) != 3:
        raise argparse.ArgumentTypeError("expected source:group:item")
    try:
        return AssetId(*parts)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _positive_int(raw):
    value = int(raw)
    if value <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def _resolved_path(raw):
    try:
        return Path(raw).resolve()
    except (OSError, RuntimeError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _config_path(raw):
    path = _resolved_path(raw)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"config is not a file: {path}")
    return path


def _build_parser():
    parser = argparse.ArgumentParser(prog="python -m cli", description="Run or inspect the archive pipeline.")
    parser.set_defaults(
        video_cache=None,
        no_video_cache=False,
        disable_fusion_arbiter=False,
        review_gate_mode="pause",
    )
    commands = parser.add_subparsers(dest="subcommand", required=True)
    for name, description in (
        ("prepare", "Prepare media and run quality inspection."),
        ("render", "Render the final subtitled video."),
        ("verify", "Inspect existing workspace stages."),
    ):
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument("--asset-id", required=True, type=_asset_id, metavar="SOURCE:GROUP:ITEM")
        command.add_argument("--output-root", required=True, type=_resolved_path, metavar="DIR")
        command.add_argument("--config", type=_config_path, metavar="PATH")
        command.add_argument("--json", action="store_true", help="Emit one JSON result.")
        command.add_argument("--locator", required=name == "prepare")
        command.add_argument("--model-bundle", type=_resolved_path, metavar="DIR")
        command.add_argument("--download-height", type=_positive_int)
        if name == "prepare":
            cache = command.add_mutually_exclusive_group()
            cache.add_argument("--video-cache", type=_resolved_path, metavar="DIR", help="Use this local video cache.")
            cache.add_argument("--no-video-cache", action="store_true", help="Disable local video cache reads and writes.")
            command.add_argument(
                "--disable-fusion-arbiter",
                action="store_true",
                help="Disable local Parakeet-TDT fusion arbiter (degraded single-ASR branch).",
            )
            command.add_argument(
                "--review-gate-mode",
                default="pause",
                choices=("pause", "auto"),
                help="Pre-chunking listening gate mode: pause (default) or auto (headless).",
            )
        if name != "verify":
            command.add_argument("--dry-run", action="store_true", help="Show the execution plan.")
            command.add_argument("--open", action="store_true", help="Open the QC report in a browser.")
    review = commands.add_parser(
        "review",
        help="Start the local interactive QC review workbench.",
        description="Start the local interactive QC review workbench.",
    )
    review.add_argument("--asset-id", required=True, type=_asset_id, metavar="SOURCE:GROUP:ITEM")
    review.add_argument("--output-root", required=True, type=_resolved_path, metavar="DIR")
    review.add_argument("--config", type=_config_path, metavar="PATH")
    review.add_argument("--host", default="127.0.0.1")
    review.add_argument("--port", default=8765, type=_positive_int)
    review.add_argument("--mode", default="final_qc", choices=("final_qc", "pre_chunking"))
    review.add_argument("--media-fallback", type=_resolved_path, metavar="DIR")
    review.add_argument("--open", action="store_true", help="Open the review workbench in a browser.")
    review.add_argument("--json", action="store_true", help="Emit one JSON result.")
    review.add_argument("--check", action="store_true", help="Verify server startup and exit immediately.")
    return parser


def _default_model_bundle():
    return Path(__file__).resolve().parents[3] / "output" / "models" / "stanza-en-1.11.0"


def _build_command(args):
    asset_id = args.asset_id
    source_asset_id, selection = asset_id, None
    locator, height, model_bundle = args.locator, args.download_height, args.model_bundle
    if args.subcommand != "verify" and model_bundle is not None and not model_bundle.is_dir():
        raise _UsageError(f"--model-bundle is not a directory: {model_bundle}")

    identity = None
    if args.subcommand != "prepare":
        identity = orchestration_interfaces.load_latest_run_identity(asset_id, args.output_root)
    if identity is None:
        if locator is None or not locator.strip():
            raise _UsageError("--locator must be supplied and non-blank")
    else:
        identity_bundle = (
            _resolved_path(identity.model_bundle_path) if identity.model_bundle_path is not None else None
        )
        for option, explicit, saved in (
            ("--locator", locator, identity.locator),
            ("--download-height", height, identity.download_height),
            ("--model-bundle", model_bundle, identity_bundle),
            ("--output-root", args.output_root, _resolved_path(identity.output_root)),
        ):
            if explicit is not None and explicit != saved and (option != "--model-bundle" or saved is not None):
                raise _UsageError(f"{option} conflicts with the latest successful run")
        source_asset_id, selection = identity.source_asset_id, identity.selection
        locator, height = identity.locator, identity.download_height
        if model_bundle is None:
            model_bundle = identity_bundle

    if args.subcommand != "verify":
        if model_bundle is None or not model_bundle.is_dir():
            default_bundle = _default_model_bundle()
            model_bundle = default_bundle.resolve() if default_bundle.is_dir() else None
        if not args.dry_run and model_bundle is None:
            raise _UsageError("no model bundle directory found; supply --model-bundle")

    if args.subcommand == "prepare":
        target, actions, budget = "quality_inspection", _PREPARE_ACTIONS, len(_PREPARE_ACTIONS)
    elif args.subcommand == "render":
        target, actions, budget = "subtitle_rendering", ("subtitle_rendering",), 1
    else:
        target, actions, budget = "subtitle_rendering", (), 0
    return orchestration_interfaces.PipelineCommand(
        asset_id=asset_id,
        source_asset_id=source_asset_id,
        locator=locator,
        output_root=str(args.output_root),
        selection=selection,
        target_stage=target,
        allowed_actions=actions,
        max_stage_executions=budget,
        model_bundle_path=str(model_bundle) if model_bundle is not None else None,
        download_height=height,
        start_stage=None,
        video_cache_dir=str(args.video_cache) if args.video_cache is not None else None,
        disable_video_cache=args.no_video_cache,
        disable_fusion_arbiter=bool(getattr(args, "disable_fusion_arbiter", False)),
        review_gate_mode=str(getattr(args, "review_gate_mode", "pause")),
    )


def _run_result(receipt, subcommand):
    stages = {stage["stage"]: stage for stage in receipt.get("stages", ())}
    quality = stages.get("quality_inspection", {})
    rendering = stages.get("subtitle_rendering", {})
    report = quality.get("qc_report_html_path")
    payload = {
        **receipt,
        "hard_redline_passed": receipt.get("hard_redline_passed", quality.get("hard_redline_passed")),
        "redlines": receipt.get("redlines", quality.get("redlines")),
        "comparison_summary": receipt.get("comparison_summary", quality.get("comparison_summary")),
    }
    if subcommand == "render":
        report = rendering.get("qc_report_html_path") or report
        payload["rendered_video_path"] = (
            receipt.get("rendered_video_path") or rendering.get("video_path") or receipt.get("video_path")
        )
        for key in ("r7_passed", "r7_status"):
            payload[key] = receipt.get(key, rendering.get(key))
    report = receipt.get("qc_report_html_path") or report
    if not report:
        for stage in receipt.get("plan", {}).get("stages", ()):
            if stage["stage"] == "quality_inspection":
                evidence = stage.get("evidence", {})
                report = evidence.get("qc_report_html") or evidence.get("qc_report.html")
                break
    payload["qc_report_html_path"] = str(_resolved_path(report)) if report else None
    return payload


def _open_report(report_path):
    if not report_path:
        return
    path = Path(report_path)
    try:
        if path.is_file() and webbrowser.open(path.resolve().as_uri()) is False:
            print(f"Could not open QC report: {path}", file=sys.stderr)
    except Exception as error:
        print(f"Could not open QC report {path}: {error}", file=sys.stderr)


def _execute(args, command):
    if args.subcommand == "verify":
        summary = orchestration_interfaces.inspect_workspace_stages(command, translation_config_path=args.config)
        payload = {
            **summary.to_dict(),
            "status": "conflict" if summary.has_conflict else "verified",
        }
        return payload, 1 if summary.has_conflict else 0

    handler = orchestration_interfaces.build_pipeline_handler(translation_config_path=args.config)
    if args.dry_run:
        plan = handler.plan_asset(command)
        return {
            **plan.to_dict(),
            "status": "planned" if plan.executable else "blocked",
            "executable": plan.executable,
        }, 0 if plan.executable else 3

    payload = _run_result(handler.run_asset(command), args.subcommand)
    if payload["status"] == "blocked":
        return payload, 3
    if payload["status"] == "failed":
        return payload, 1
    if args.subcommand == "render" and (payload["r7_passed"] is False or payload["r7_status"] == "failed"):
        return payload, 1
    if args.open:
        _open_report(payload["qc_report_html_path"])
    if args.subcommand == "prepare" and payload["hard_redline_passed"] is False:
        return payload, 3
    return payload, 0


def _run_review(args):
    server = orchestration_interfaces.build_review_workbench(
        args.asset_id,
        args.output_root,
        host=args.host,
        port=args.port,
        mode=args.mode,
        translation_config_path=args.config,
        media_fallback_workspace=args.media_fallback,
    )
    url = server.url
    payload = {
        "status": "ready" if args.check else "stopped",
        "asset_id": args.asset_id.value,
        "url": url,
        "mode": args.mode,
    }
    if args.check:
        server.server_close()
        return payload, 0
    if args.open:
        try:
            webbrowser.open(url)
        except Exception as error:
            print(f"Could not open review workbench {url}: {error}", file=sys.stderr)
    if not args.json:
        print(f"Review workbench running at {url} (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return payload, 0


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    parser = _build_parser()
    try:
        args = parser.parse_args(arguments)
        if args.subcommand == "review":
            payload, code = _run_review(args)
        else:
            command = _build_command(args)
            payload, code = _execute(args, command)
        payload = {**payload, "subcommand": args.subcommand, "exit_code": code}
        print(format_result(payload, json_output=args.json))
        return code
    except _UsageError as error:
        parser.print_usage(sys.stderr)
        print(f"{parser.prog}: error: {error}", file=sys.stderr)
        if "--json" in arguments:
            print(format_result({"status": "error", "error": str(error), "exit_code": 2}, json_output=True))
        return 2
    except SystemExit as error:
        if error.code == 2 and "--json" in arguments:
            print(format_result({"status": "error", "exit_code": 2}, json_output=True))
        return int(error.code or 0) if error.code in (None, 0, 1, 2, 3) else 1
    except Exception as error:
        busy_error = getattr(orchestration_interfaces, "AssetBusyError", None)
        message = f"asset lock is busy: {error}" if busy_error and isinstance(error, busy_error) else str(error)
        print(f"{parser.prog}: {message}", file=sys.stderr)
        if "--json" in arguments:
            print(format_result({"status": "error", "error": message, "exit_code": 1}, json_output=True))
        return 1
