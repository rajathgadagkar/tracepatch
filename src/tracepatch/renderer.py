"""Output renderers for terminal (Rich), Markdown, and JSON."""

from __future__ import annotations

import json

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

from tracepatch.models import TriageReport


def render_json(report: TriageReport) -> str:
    return json.dumps(report.to_dict(), indent=2)


def render_markdown(report: TriageReport) -> str:
    bundle = report.context_bundle
    tb = bundle.traceback
    lines: list[str] = [
        "# tracepatch Triage Report",
        "",
        f"- **Provider:** `{report.provider}` (`{report.model}`)",
        f"- **Exception:** `{tb.exception_type}: {tb.exception_message}`",
        f"- **Confidence:** `{report.confidence:.0%}`",
        f"- **Context Slicing:** `{bundle.sliced_chars:,}` / `{bundle.total_repo_chars:,}` chars "
        f"(`{bundle.compression_ratio:.1%}` saved, {len(bundle.slices)} AST slices)",
    ]
    if tb.failing_test:
        lines.append(f"- **Failing Test:** `{tb.failing_test}`")

    lines.extend(
        ["", "## Root Cause", "", report.root_cause, "", "## Explanation", "", report.explanation]
    )

    if report.proposed_patch:
        lines.extend(["", "## Proposed Minimal Patch", "", "```diff", report.proposed_patch, "```"])

    if report.regression_test:
        lines.extend(
            ["", "## Suggested Regression Test", "", "```python", report.regression_test, "```"]
        )

    if report.verification is not None:
        v = report.verification
        status = (
            "PASSED"
            if v.tests_passed
            else ("PATCH FAILED" if not v.applied_cleanly else "TESTS FAILED")
        )
        lines.extend(
            [
                "",
                "## Sandbox Verification",
                "",
                f"- **Status:** `{status}`",
                f"- **Command:** `{v.command}`",
                f"- **Exit Code:** `{v.exit_code}`",
            ]
        )
        if v.error:
            lines.append(f"- **Error:** `{v.error}`")

    return "\n".join(lines)


def render_terminal(report: TriageReport, console: Console | None = None) -> None:
    out = console or Console()
    bundle = report.context_bundle
    tb = bundle.traceback

    summary = Table(show_header=False, box=None, padding=(0, 1))
    summary.add_column("Key", style="bold cyan", no_wrap=True)
    summary.add_column("Value")
    summary.add_row("Provider", f"{report.provider} ({report.model})")
    summary.add_row("Exception", f"[bold red]{tb.exception_type}[/]: {tb.exception_message}")
    if tb.failing_test:
        summary.add_row("Failing Test", tb.failing_test)
    if tb.primary_frame:
        pf = tb.primary_frame
        summary.add_row("Primary Frame", f"{pf.file_path}:{pf.line_number} in {pf.function_name}()")
    summary.add_row(
        "AST Context",
        f"{len(bundle.slices)} slices | {bundle.sliced_chars:,} / {bundle.total_repo_chars:,} chars "
        f"([green]{bundle.compression_ratio:.1%} saved[/])",
    )
    summary.add_row("Confidence", f"{report.confidence:.0%}")

    out.print(Panel(summary, title="[bold]tracepatch Triage Summary[/]", border_style="cyan"))
    out.print(
        Panel(
            f"[bold]{report.root_cause}[/]\n\n{report.explanation}",
            title="Diagnosis",
            border_style="yellow",
        )
    )

    if report.proposed_patch:
        out.print(
            Panel(
                Syntax(report.proposed_patch, "diff", theme="monokai", word_wrap=False),
                title="Proposed Minimal Patch",
                border_style="green",
            )
        )

    if report.regression_test:
        out.print(
            Panel(
                Syntax(report.regression_test, "python", theme="monokai", word_wrap=False),
                title="Suggested Regression Test",
                border_style="blue",
            )
        )

    if report.verification is not None:
        v = report.verification
        if v.tests_passed:
            ver_style = "green"
            ver_text = f"[bold green]VERIFIED[/] — Patch applied cleanly and `{v.command}` passed in isolated sandbox."
        elif not v.applied_cleanly:
            ver_style = "red"
            ver_text = f"[bold red]PATCH FAILED[/] — {v.error or 'Could not apply patch cleanly.'}"
        else:
            ver_style = "red"
            ver_text = f"[bold red]TESTS FAILED[/] — `{v.command}` exited with code {v.exit_code}."
            if v.error:
                ver_text += f"\n{v.error}"
        out.print(Panel(ver_text, title="Sandbox Verification", border_style=ver_style))
