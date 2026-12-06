"""Core triage orchestration pipeline for tracepatch."""

from __future__ import annotations

import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from tracepatch.ast_context import extract_ast_slices
from tracepatch.git_context import collect_git_context
from tracepatch.models import ContextBundle, TriageReport
from tracepatch.providers import resolve_provider
from tracepatch.trace_parser import parse_traceback
from tracepatch.verifier import apply_unified_diff, verify_patch_in_sandbox


def build_context_bundle(
    traceback_text: str,
    repo_root: Path,
    max_context_chars: int = 8000,
) -> ContextBundle:
    """Parse a traceback and assemble AST + Git context within a character budget."""
    root = repo_root.resolve()
    parsed = parse_traceback(traceback_text, repo_root=root)
    slices, total_chars, sliced_chars = extract_ast_slices(
        parsed, repo_root=root, max_chars=max_context_chars
    )
    git_ctx = collect_git_context(parsed, repo_root=root)
    return ContextBundle(
        traceback=parsed,
        slices=slices,
        git_context=git_ctx,
        total_repo_chars=total_chars,
        sliced_chars=sliced_chars,
    )


def triage_traceback(
    traceback_text: str,
    repo_root: Path,
    provider_name: str = "auto",
    model: str | None = None,
    verification_command: str = "pytest",
    verify: bool = False,
    apply_patch: bool = False,
    max_context_chars: int = 8000,
) -> TriageReport:
    """Run the end-to-end triage pipeline on raw traceback or pytest output."""
    root = repo_root.resolve()
    bundle = build_context_bundle(
        traceback_text=traceback_text,
        repo_root=root,
        max_context_chars=max_context_chars,
    )
    provider = resolve_provider(provider_name, repo_root=root, model=model)
    report = provider.analyze(bundle, verification_command=verification_command)

    if verify and report.proposed_patch:
        ver_result = verify_patch_in_sandbox(
            repo_root=root,
            diff_text=report.proposed_patch,
            verification_command=report.verification_command,
        )
        report = replace(report, verification=ver_result)

    if (
        apply_patch
        and report.proposed_patch
        and (report.verification is None or report.verification.tests_passed)
    ):
        applied, err = apply_unified_diff(root, report.proposed_patch)
        if not applied:
            raise RuntimeError(f"Failed to apply patch to repository: {err}")

    return report


def run_test_command(command: str, repo_root: Path, timeout: int = 120) -> tuple[int, str]:
    """Execute a test command inside repo_root and return (exit_code, combined_output)."""
    parts = shlex.split(command)
    if parts and parts[0] == "pytest":
        argv = [sys.executable, "-m", "pytest", *parts[1:]]
    elif parts and parts[0] in {"python", "python3"}:
        argv = [sys.executable, *parts[1:]]
    else:
        argv = parts

    proc = subprocess.run(
        argv,
        cwd=repo_root.resolve(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    combined = proc.stdout
    if proc.stderr:
        combined = f"{combined}\n{proc.stderr}" if combined else proc.stderr
    return proc.returncode, combined
