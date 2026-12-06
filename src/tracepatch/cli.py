"""Command-line interface for tracepatch."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from rich.console import Console

from tracepatch import __version__
from tracepatch.engine import run_test_command, triage_traceback
from tracepatch.renderer import render_json, render_markdown, render_terminal


def _add_shared_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="Path to the target repository root (default: current directory).",
    )
    parser.add_argument(
        "--provider",
        choices=["auto", "openai", "gemini", "ollama", "heuristic"],
        default="auto",
        help="Reasoning provider (default: auto, falls back to offline heuristic).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override the model name for the selected LLM provider.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Apply the proposed patch in an isolated sandbox and re-run tests to verify.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the proposed patch directly to the repository (requires passing verification if --verify is set).",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=8000,
        help="Character budget for AST context slicing (default: 8000).",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=["terminal", "markdown", "json"],
        default="terminal",
        help="Output format (default: terminal).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tracepatch",
        description="AI-powered local test-failure triage and minimal patch synthesis CLI.",
    )
    parser.add_argument("--version", action="version", version=f"tracepatch {__version__}")

    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # `tracepatch run`
    run_parser = subparsers.add_parser(
        "run",
        help="Run a test command, capture failures, triage root cause, and optionally verify a patch.",
    )
    run_parser.add_argument(
        "--cmd",
        type=str,
        default="pytest",
        help="Test command to execute (default: 'pytest').",
    )
    _add_shared_args(run_parser)

    # `tracepatch analyze`
    analyze_parser = subparsers.add_parser(
        "analyze",
        help="Analyze an existing traceback log file or piped stdin (`pytest | tracepatch analyze -`).",
    )
    analyze_parser.add_argument(
        "source",
        help="Path to a traceback log file, or '-' to read from stdin.",
    )
    analyze_parser.add_argument(
        "--cmd",
        type=str,
        default="pytest",
        help="Verification command to use with --verify (default: 'pytest').",
    )
    _add_shared_args(analyze_parser)

    # `tracepatch eval`
    eval_parser = subparsers.add_parser(
        "eval",
        help="Run the built-in benchmark suite measuring localization, AST compression, and patch pass rate.",
    )
    eval_parser.add_argument(
        "--provider",
        choices=["auto", "openai", "gemini", "ollama", "heuristic"],
        default="heuristic",
        help="Provider to evaluate (default: heuristic).",
    )
    eval_parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Optional model override for LLM evaluation.",
    )
    eval_parser.add_argument(
        "--format",
        dest="output_format",
        choices=["terminal", "markdown", "json"],
        default="terminal",
        help="Output format for benchmark results.",
    )

    return parser


def _emit_report(report_format: str, report: object, console: Console) -> None:
    from tracepatch.models import TriageReport

    assert isinstance(report, TriageReport)
    if report_format == "json":
        print(render_json(report))
    elif report_format == "markdown":
        print(render_markdown(report))
    else:
        render_terminal(report, console=console)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console()

    if args.subcommand == "run":
        exit_code, output = run_test_command(args.cmd, repo_root=args.repo)
        if exit_code == 0:
            if args.output_format == "terminal":
                console.print(f"[bold green]All tests passed[/] (`{args.cmd}`). Nothing to triage.")
            elif args.output_format == "json":
                print('{"status": "passed", "command": ' + repr(args.cmd).replace("'", '"') + "}")
            else:
                print(f"All tests passed (`{args.cmd}`).")
            return 0

        report = triage_traceback(
            traceback_text=output,
            repo_root=args.repo,
            provider_name=args.provider,
            model=args.model,
            verification_command=args.cmd,
            verify=args.verify,
            apply_patch=args.apply,
            max_context_chars=args.max_chars,
        )
        _emit_report(args.output_format, report, console)
        if args.verify and report.verification is not None:
            return 0 if report.verification.tests_passed else 1
        return 0

    if args.subcommand == "analyze":
        if args.source == "-":
            raw_text = sys.stdin.read()
        else:
            src_path = Path(args.source)
            if not src_path.exists():
                console.print(f"[bold red]Error:[/] Traceback file not found: {src_path}")
                return 2
            raw_text = src_path.read_text(encoding="utf-8")

        report = triage_traceback(
            traceback_text=raw_text,
            repo_root=args.repo,
            provider_name=args.provider,
            model=args.model,
            verification_command=args.cmd,
            verify=args.verify,
            apply_patch=args.apply,
            max_context_chars=args.max_chars,
        )
        _emit_report(args.output_format, report, console)
        if args.verify and report.verification is not None:
            return 0 if report.verification.tests_passed else 1
        return 0

    if args.subcommand == "eval":
        from tracepatch.evals import format_eval_results, run_benchmark_suite

        summary = run_benchmark_suite(provider_name=args.provider, model=args.model)
        print(format_eval_results(summary, output_format=args.output_format))
        return 0

    return 1
