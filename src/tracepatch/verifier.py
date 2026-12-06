"""Unified diff applicator and isolated sandbox patch verifier."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from tracepatch.models import VerificationResult

_HUNK_RE = re.compile(
    r"^@@ -(?P<old_start>\d+)(?:,(?P<old_count>\d+))? \+(?P<new_start>\d+)(?:,(?P<new_count>\d+))? @@"
)

_IGNORE_COPY = shutil.ignore_patterns(
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    "*.pyc",
)


def _strip_diff_prefix(path: str) -> str:
    if path.startswith(("a/", "b/")):
        return path[2:]
    return path


def apply_unified_diff(root: Path, diff_text: str) -> tuple[bool, str]:
    """Apply a unified diff cleanly under `root` without mutating files on failure.

    Returns (success, error_message).
    """
    if not diff_text.strip():
        return False, "Proposed patch is empty."

    lines = diff_text.splitlines()
    file_patches: list[tuple[str, list[tuple[int, list[str]]]]] = []

    i = 0
    current_target: str | None = None
    current_hunks: list[tuple[int, list[str]]] = []

    while i < len(lines):
        line = lines[i]
        if line.startswith("--- "):
            if current_target is not None and current_hunks:
                file_patches.append((current_target, current_hunks))
                current_hunks = []
            if i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
                target_raw = lines[i + 1][4:].strip().split("\t", 1)[0]
                current_target = _strip_diff_prefix(target_raw)
                i += 2
                continue
        hunk_match = _HUNK_RE.match(line)
        if hunk_match and current_target is not None:
            old_start = int(hunk_match.group("old_start"))
            i += 1
            hunk_body: list[str] = []
            while i < len(lines):
                body_line = lines[i]
                if body_line.startswith(("--- ", "+++ ", "@@ ", "diff --git ")):
                    break
                if body_line.startswith("\\ No newline"):
                    i += 1
                    continue
                hunk_body.append(body_line)
                i += 1
            current_hunks.append((old_start, hunk_body))
            continue
        i += 1

    if current_target is not None and current_hunks:
        file_patches.append((current_target, current_hunks))

    if not file_patches:
        return False, "No valid unified diff hunks found."

    staged_writes: dict[Path, str] = {}
    root_resolved = root.resolve()

    for rel_path, hunks in file_patches:
        target_path = (root_resolved / rel_path).resolve()
        try:
            target_path.relative_to(root_resolved)
        except ValueError:
            return False, f"Refusing to patch path outside repository: {rel_path}"

        if not target_path.exists():
            return False, f"Target file does not exist: {rel_path}"

        original_text = target_path.read_text(encoding="utf-8")
        had_trailing_newline = original_text.endswith("\n")
        source_lines = original_text.splitlines()

        offset = 0
        for old_start, hunk_body in hunks:
            idx = max(0, old_start - 1 + offset)
            expected_old: list[str] = []
            replacement: list[str] = []
            for hline in hunk_body:
                if hline.startswith(" "):
                    expected_old.append(hline[1:])
                    replacement.append(hline[1:])
                elif hline.startswith("-"):
                    expected_old.append(hline[1:])
                elif hline.startswith("+"):
                    replacement.append(hline[1:])
                else:
                    # Treat bare empty line inside hunk as context
                    expected_old.append(hline)
                    replacement.append(hline)

            end_idx = idx + len(expected_old)
            if source_lines[idx:end_idx] != expected_old:
                return False, (
                    f"Hunk mismatch in {rel_path} at line {old_start}: "
                    "patch context does not match current file contents."
                )

            source_lines[idx:end_idx] = replacement
            offset += len(replacement) - len(expected_old)

        new_text = "\n".join(source_lines)
        if had_trailing_newline:
            new_text += "\n"
        staged_writes[target_path] = new_text

    for path, content in staged_writes.items():
        path.write_text(content, encoding="utf-8")

    return True, ""


def _normalize_command(command: str) -> list[str]:
    """Convert a shell command string to argv, ensuring `pytest` uses the active Python."""
    parts = shlex.split(command)
    if parts and parts[0] == "pytest":
        return [sys.executable, "-m", "pytest", *parts[1:]]
    if parts and parts[0] in {"python", "python3"}:
        return [sys.executable, *parts[1:]]
    return parts


def verify_patch_in_sandbox(
    repo_root: Path,
    diff_text: str,
    verification_command: str,
    timeout: int = 30,
) -> VerificationResult:
    """Copy the repository to a temp sandbox, apply the patch, and run verification_command."""
    if not diff_text.strip():
        return VerificationResult(
            applied_cleanly=False,
            tests_passed=False,
            command=verification_command,
            exit_code=-1,
            stdout="",
            stderr="",
            error="No patch was proposed to verify.",
        )

    with tempfile.TemporaryDirectory(prefix="tracepatch_sandbox_") as tmpdir:
        sandbox_root = Path(tmpdir) / "repo"
        shutil.copytree(repo_root.resolve(), sandbox_root, ignore=_IGNORE_COPY)

        applied, err = apply_unified_diff(sandbox_root, diff_text)
        if not applied:
            return VerificationResult(
                applied_cleanly=False,
                tests_passed=False,
                command=verification_command,
                exit_code=-1,
                stdout="",
                stderr="",
                error=err,
            )

        argv = _normalize_command(verification_command)
        try:
            proc = subprocess.run(
                argv,
                cwd=sandbox_root,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return VerificationResult(
                applied_cleanly=True,
                tests_passed=proc.returncode == 0,
                command=verification_command,
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
            )
        except subprocess.TimeoutExpired:
            return VerificationResult(
                applied_cleanly=True,
                tests_passed=False,
                command=verification_command,
                exit_code=-1,
                stdout="",
                stderr="",
                error=f"Verification command timed out after {timeout}s.",
            )
        except OSError as exc:
            return VerificationResult(
                applied_cleanly=True,
                tests_passed=False,
                command=verification_command,
                exit_code=-1,
                stdout="",
                stderr="",
                error=str(exc),
            )
