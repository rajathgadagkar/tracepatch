"""Git diff and recent commit correlator for stack frames."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from tracepatch.models import GitContext, GitHunk, ParsedTraceback

_DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(?P<path>.+)$")
_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")


def _run_git(args: list[str], cwd: Path) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return False, ""


def _parse_diff_hunks(diff_output: str, frame_lines: dict[str, set[int]]) -> list[GitHunk]:
    """Parse unified diff output into GitHunks and flag hunks overlapping stack frames."""
    hunks: list[GitHunk] = []
    current_file: str | None = None
    current_start = 0
    current_count = 0
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_lines
        if current_file is None or not current_lines:
            return
        target_lines = frame_lines.get(current_file, set())
        # Consider +/- 5 lines around hunk as overlapping
        hunk_end = current_start + max(current_count, 1)
        overlaps = any((current_start - 5) <= ln <= (hunk_end + 5) for ln in target_lines)
        hunks.append(
            GitHunk(
                file_path=current_file,
                start_line=current_start,
                line_count=current_count,
                diff_text="\n".join(current_lines),
                overlaps_frame=overlaps,
            )
        )
        current_lines = []

    for line in diff_output.splitlines():
        file_match = _DIFF_FILE_RE.match(line)
        if file_match:
            flush()
            current_file = file_match.group("path").strip()
            continue

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            flush()
            current_start = int(hunk_match.group("start"))
            current_count = int(hunk_match.group("count") or "1")
            current_lines = [line]
            continue

        if current_lines:
            if line.startswith("diff --git "):
                flush()
                current_file = None
            else:
                current_lines.append(line)

    flush()
    # Sort overlapping hunks first
    hunks.sort(key=lambda h: (not h.overlaps_frame, h.file_path, h.start_line))
    return hunks


def collect_git_context(
    traceback: ParsedTraceback,
    repo_root: Path,
    max_commits: int = 5,
) -> GitContext:
    """Inspect local git state and correlate diffs/commits with failing stack frames."""
    root = repo_root.resolve()
    ok, inside = _run_git(["rev-parse", "--is-inside-work-tree"], root)
    if not ok or inside.strip() != "true":
        return GitContext(is_git_repo=False)

    _, branch_out = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], root)
    branch = branch_out.strip()

    frame_lines: dict[str, set[int]] = {}
    for frame in traceback.in_repo_frames:
        frame_lines.setdefault(frame.file_path, set()).add(frame.line_number)

    implicated_files = sorted(frame_lines.keys())

    # Capture unstaged + staged diff (against HEAD if commits exist, otherwise working tree)
    has_head, _ = _run_git(["rev-parse", "--verify", "HEAD"], root)
    diff_args = ["diff", "HEAD", "--unified=3"] if has_head else ["diff", "--unified=3"]
    _, diff_out = _run_git(diff_args, root)
    hunks = _parse_diff_hunks(diff_out, frame_lines)

    recent_commits: list[str] = []
    if has_head:
        log_args = ["log", f"-n{max_commits}", "--oneline"]
        if implicated_files:
            log_args.extend(["--", *implicated_files])
        ok_log, log_out = _run_git(log_args, root)
        if ok_log and log_out.strip():
            recent_commits = [ln.strip() for ln in log_out.splitlines() if ln.strip()]

    return GitContext(
        branch=branch,
        is_git_repo=True,
        hunks=hunks,
        recent_commits=recent_commits,
    )
