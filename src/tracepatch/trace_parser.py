"""Parsers for Python tracebacks and pytest failure output."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from tracepatch.models import ParsedTraceback, StackFrame


def _infer_function_name(file_path: Path, line_number: int) -> str:
    """Use AST to infer the enclosing function/method name when pytest omits `in <func>`."""
    try:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    except (OSError, SyntaxError):
        return "<module>"

    best_name = "<module>"
    best_span = float("inf")

    def visit(node: ast.AST, prefix: str = "") -> None:
        nonlocal best_name, best_span
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = getattr(child, "lineno", 1)
                end = getattr(child, "end_lineno", start) or start
                if start <= line_number <= end and (end - start) <= best_span:
                    best_span = end - start
                    best_name = f"{prefix}{child.name}"
                visit(child, prefix)
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")

    visit(tree)
    return best_name


# Standard Python traceback frame:
#   File "/path/to/file.py", line 42, in func_name
_STD_FRAME_RE = re.compile(r'^\s*File "(?P<path>[^"]+)", line (?P<line>\d+), in (?P<func>.+?)\s*$')

# Pytest default/short frame formats:
#   src/app.py:42: in compute
#   tests/test_app.py:15:
#   src/app.py:42: ZeroDivisionError
_PYTEST_FRAME_RE = re.compile(
    r"^(?P<path>[^\s:]+\.py):(?P<line>\d+):(?:\s+(?:in\s+(?P<func>.+?)|(?P<etype>[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Exit|Interrupt|StopIteration))))?\s*$"
)

# Pytest failing test header:
#   ___________________________ test_discount_floor ____________________________
#   FAILED tests/test_billing.py::test_discount_floor - AssertionError: ...
_PYTEST_FAILED_LINE_RE = re.compile(r"^FAILED\s+(?P<nodeid>[^\s]+)(?:\s+-\s+(?P<err>.+))?$")
_PYTEST_HEADER_RE = re.compile(r"^_{3,}\s+(?P<name>[^_\s][^_]*?)\s+_{3,}$")

# Exception line:
#   ValueError: invalid literal
#   E       AssertionError: assert 5 == 6
_PYTEST_ERR_RE = re.compile(
    r"^E\s+(?P<etype>[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Exit|Interrupt|StopIteration))"
    r"(?::\s*(?P<msg>.*))?$"
)
_STD_ERR_RE = re.compile(
    r"^(?P<etype>[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning|Exit|Interrupt|StopIteration))"
    r"(?::\s*(?P<msg>.*))?$"
)


def _is_test_path(rel_path: str) -> bool:
    p = Path(rel_path)
    name = p.name.lower()
    parts = {part.lower() for part in p.parts}
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or "tests" in parts
        or "test" in parts
    )


def _resolve_repo_path(raw_path: str, repo_root: Path) -> tuple[str, bool]:
    """Resolve a frame path relative to repo_root and determine whether it belongs to the repo."""
    candidate = Path(raw_path)
    root_resolved = repo_root.resolve()

    resolved_candidates: list[Path] = []
    if candidate.is_absolute():
        resolved_candidates.append(candidate.resolve())
    else:
        resolved_candidates.append((root_resolved / candidate).resolve())

    for resolved in resolved_candidates:
        try:
            rel = resolved.relative_to(root_resolved)
            rel_str = rel.as_posix()
            # Exclude virtualenvs or site-packages nested inside repo
            lower_parts = {part.lower() for part in rel.parts}
            if lower_parts & {".venv", "venv", "site-packages", "dist-packages"}:
                return raw_path, False
            if resolved.exists():
                return rel_str, True
        except ValueError:
            continue

    return raw_path, False


def _score_frames(frames: list[StackFrame]) -> list[StackFrame]:
    """Score frames so non-test in-repo frames deepest in the call stack rank highest."""
    total = len(frames)
    scored: list[StackFrame] = []
    for idx, frame in enumerate(frames):
        depth_bonus = (idx + 1) / max(total, 1)
        score = 0.0
        if frame.in_repo:
            score += 1.0 + depth_bonus
            if not frame.is_test_file:
                score += 1.5
        else:
            score += 0.1 * depth_bonus

        scored.append(
            StackFrame(
                file_path=frame.file_path,
                line_number=frame.line_number,
                function_name=frame.function_name,
                code_line=frame.code_line,
                in_repo=frame.in_repo,
                is_test_file=frame.is_test_file,
                relevance_score=round(score, 4),
            )
        )
    return scored


def parse_traceback(text: str, repo_root: Path | None = None) -> ParsedTraceback:
    """Parse Python or pytest failure output into a structured ParsedTraceback."""
    root = (repo_root or Path.cwd()).resolve()
    lines = text.splitlines()

    raw_frames: list[StackFrame] = []
    assertion_details: list[str] = []
    exception_type = "UnknownError"
    exception_message = ""
    failing_test: str | None = None

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Check pytest FAILED summary line
        failed_match = _PYTEST_FAILED_LINE_RE.match(stripped)
        if failed_match:
            failing_test = failed_match.group("nodeid")
            err_summary = failed_match.group("err")
            if err_summary and exception_type == "UnknownError":
                if err_summary.startswith("assert "):
                    exception_type = "AssertionError"
                    exception_message = err_summary.strip()
                elif ":" in err_summary:
                    etype, emsg = err_summary.split(":", 1)
                    exception_type = etype.strip()
                    exception_message = emsg.strip()
                else:
                    exception_type = err_summary.strip()
            i += 1
            continue

        # Check pytest section header for test name fallback
        header_match = _PYTEST_HEADER_RE.match(stripped)
        if header_match and failing_test is None:
            candidate_name = header_match.group("name").strip()
            if candidate_name.lower() not in {"failures", "errors", "short test summary info"}:
                failing_test = candidate_name

        # Check standard Python traceback frame
        std_match = _STD_FRAME_RE.match(line)
        if std_match:
            raw_path = std_match.group("path")
            line_no = int(std_match.group("line"))
            func = std_match.group("func").strip()
            code_line = ""
            if i + 1 < len(lines):
                next_line = lines[i + 1]
                if (
                    next_line.startswith("    ")
                    and not _STD_FRAME_RE.match(next_line)
                    and not next_line.strip().startswith("^")
                ):
                    code_line = next_line.strip()
                    i += 1
            norm_path, in_repo = _resolve_repo_path(raw_path, root)
            raw_frames.append(
                StackFrame(
                    file_path=norm_path,
                    line_number=line_no,
                    function_name=func,
                    code_line=code_line,
                    in_repo=in_repo,
                    is_test_file=_is_test_path(norm_path) if in_repo else False,
                )
            )
            i += 1
            continue

        # Check pytest frame format (path.py:42: in func OR path.py:42: ZeroDivisionError)
        pt_match = _PYTEST_FRAME_RE.match(stripped)
        if pt_match:
            raw_path = pt_match.group("path")
            line_no = int(pt_match.group("line"))
            func = (pt_match.group("func") or "").strip()
            trailing_etype = (pt_match.group("etype") or "").strip()
            if trailing_etype and exception_type == "UnknownError":
                exception_type = trailing_etype
            norm_path, in_repo = _resolve_repo_path(raw_path, root)
            if not func and in_repo:
                func = _infer_function_name(root / norm_path, line_no)
            raw_frames.append(
                StackFrame(
                    file_path=norm_path,
                    line_number=line_no,
                    function_name=func or "<module>",
                    code_line="",
                    in_repo=in_repo,
                    is_test_file=_is_test_path(norm_path) if in_repo else False,
                )
            )
            i += 1
            continue

        # Check pytest E-lines (assertion details & exception type)
        if line.startswith("E   "):
            detail = line[4:].strip()
            if detail:
                assertion_details.append(detail)
            pt_err = _PYTEST_ERR_RE.match(line)
            if pt_err:
                exception_type = pt_err.group("etype").strip()
                exception_message = (pt_err.group("msg") or "").strip()
            i += 1
            continue

        # Check standard exception line
        std_err = _STD_ERR_RE.match(stripped)
        if std_err and not stripped.startswith(("File ", "Traceback ")):
            exception_type = std_err.group("etype").strip()
            exception_message = (std_err.group("msg") or "").strip()

        i += 1

    # Deduplicate consecutive identical frames
    deduped: list[StackFrame] = []
    for frame in raw_frames:
        if deduped and (
            deduped[-1].file_path == frame.file_path
            and deduped[-1].line_number == frame.line_number
        ):
            continue
        deduped.append(frame)

    scored_frames = _score_frames(deduped)

    # If pytest didn't emit AssertionError explicitly, infer from `assert ...` E-lines
    if exception_type == "UnknownError" and assertion_details:
        if any(d.startswith("assert ") for d in assertion_details):
            exception_type = "AssertionError"
            exception_message = " | ".join(assertion_details[:3])
        else:
            exception_message = assertion_details[0]

    # Build concise raw excerpt (last 40 lines max)
    excerpt_lines = lines[-40:] if len(lines) > 40 else lines
    raw_excerpt = "\n".join(excerpt_lines).strip()

    return ParsedTraceback(
        exception_type=exception_type,
        exception_message=exception_message,
        frames=scored_frames,
        failing_test=failing_test,
        assertion_details=assertion_details,
        raw_excerpt=raw_excerpt,
    )
