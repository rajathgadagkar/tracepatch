"""Unit tests for Git diff correlation."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tracepatch.git_context import collect_git_context
from tracepatch.trace_parser import parse_traceback


def test_collect_git_context_outside_git_repo(tmp_path: Path) -> None:
    parsed = parse_traceback("ValueError: boom", repo_root=tmp_path)
    ctx = collect_git_context(parsed, repo_root=tmp_path)
    assert ctx.is_git_repo is False
    assert ctx.hunks == []


def test_collect_git_context_detects_overlapping_hunk(tmp_path: Path) -> None:
    target = tmp_path / "billing.py"
    target.write_text("def total(x: int) -> int:\n    return x * 2\n", encoding="utf-8")

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "tester"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial commit"], cwd=tmp_path, check=True)

    # Introduce a regression
    target.write_text("def total(x: int) -> int:\n    return x * 3\n", encoding="utf-8")

    tb = f'Traceback (most recent call last):\n  File "{target}", line 2, in total\n    return x * 3\nValueError: bad\n'
    parsed = parse_traceback(tb, repo_root=tmp_path)
    ctx = collect_git_context(parsed, repo_root=tmp_path)

    assert ctx.is_git_repo is True
    assert len(ctx.hunks) == 1
    assert ctx.hunks[0].file_path == "billing.py"
    assert ctx.hunks[0].overlaps_frame is True
    assert any("initial commit" in c for c in ctx.recent_commits)
