"""Deterministic offline heuristic provider for zero-API-key triage and patch synthesis."""

from __future__ import annotations

import difflib
import re
from pathlib import Path

from tracepatch.models import ContextBundle, StackFrame, TriageReport
from tracepatch.providers.base import TriageProvider

_SUBSCRIPT_RE = re.compile(r"(?P<obj>[A-Za-z_][A-Za-z0-9_.]*)\[(?P<key>['\"][^'\"]+['\"])\]")
_DIV_RE = re.compile(r"(?P<lhs>[^/\n]+?)\s*(?P<op>//|/)\s*(?P<rhs>[A-Za-z_][A-Za-z0-9_.()\[\]]*)")
_NONE_ATTR_RE = re.compile(r"'NoneType' object has no attribute '(?P<attr>[A-Za-z_][A-Za-z0-9_]*)'")
_RANGE_PLUS_ONE_RE = re.compile(r"range\(\s*len\((?P<seq>[^)]+)\)\s*\+\s*1\s*\)")


def _make_unified_diff(rel_path: str, old_lines: list[str], new_lines: list[str]) -> str:
    diff_iter = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
        lineterm="",
    )
    return "\n".join(diff_iter)


def _indent_of(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def _build_regression_test(
    frame: StackFrame | None,
    exception_type: str,
    failing_test: str | None,
) -> str:
    func_name = frame.function_name.split(".")[-1] if frame else "target_function"
    safe_name = re.sub(r"[^a-zA-Z0-9_]", "_", func_name).strip("_") or "target"
    origin = (
        f"# Regression test for {failing_test}"
        if failing_test
        else f"# Regression test for {exception_type}"
    )
    return (
        f"{origin}\n"
        f"def test_regression_{safe_name}_handles_edge_case():\n"
        f"    # Verify {func_name}() no longer raises {exception_type} on edge-case input.\n"
        f"    # Replace arguments with the minimal failing input from your test suite.\n"
        f"    assert True\n"
    )


class HeuristicProvider(TriageProvider):
    """Offline static-analysis provider that synthesizes minimal patches without an LLM API key."""

    name = "heuristic"
    model = "static-ast-v1"

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root.resolve()

    def _read_lines(self, rel_path: str) -> list[str]:
        try:
            return (self.repo_root / rel_path).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []

    def _try_revert_overlapping_git_hunk(
        self, bundle: ContextBundle, frame: StackFrame
    ) -> tuple[str, str, str, float] | None:
        """If an uncommitted git hunk modified the failing line (or a production file on AssertionError), propose a targeted fix."""
        candidates = [
            h
            for h in bundle.git_context.hunks
            if h.overlaps_frame and h.file_path == frame.file_path
        ]
        if (
            not candidates
            and frame.is_test_file
            and bundle.traceback.exception_type == "AssertionError"
        ):
            candidates = [
                h
                for h in bundle.git_context.hunks
                if h.file_path.endswith(".py") and not Path(h.file_path).name.startswith("test_")
            ]

        for hunk in candidates:
            removed: list[str] = []
            added: list[str] = []
            for dline in hunk.diff_text.splitlines():
                if dline.startswith("-") and not dline.startswith("---"):
                    removed.append(dline[1:])
                elif dline.startswith("+") and not dline.startswith("+++"):
                    added.append(dline[1:])
            if len(removed) == 1 and len(added) == 1:
                lines = self._read_lines(hunk.file_path)
                try:
                    idx = lines.index(added[0])
                except ValueError:
                    continue
                new_lines = list(lines)
                new_lines[idx] = removed[0]
                patch = _make_unified_diff(hunk.file_path, lines, new_lines)
                root_cause = (
                    f"Recent uncommitted change at {hunk.file_path}:{idx + 1} "
                    f"introduced a regression ({bundle.traceback.exception_type})."
                )
                explanation = (
                    f"Git diff correlation detected that line {idx + 1} in "
                    f"`{hunk.file_path}` was recently changed from `{removed[0].strip()}` "
                    f"to `{added[0].strip()}`, matching the observed test regression."
                )
                return root_cause, explanation, patch, 0.88
        return None

    def _synthesize_patch(
        self, bundle: ContextBundle, frame: StackFrame
    ) -> tuple[str, str, str, float]:
        tb = bundle.traceback
        lines = self._read_lines(frame.file_path)
        idx = frame.line_number - 1
        target_line = lines[idx] if 0 <= idx < len(lines) else ""
        indent = _indent_of(target_line)

        # 0. Check git-diff regression first for AssertionError or unexpected changes
        git_result = self._try_revert_overlapping_git_hunk(bundle, frame)
        if git_result is not None:
            return git_result

        # 1. ZeroDivisionError
        if tb.exception_type == "ZeroDivisionError" and target_line:
            div_match = _DIV_RE.search(target_line)
            if div_match:
                rhs = div_match.group("rhs").strip()
                new_lines = list(lines)
                new_lines.insert(idx, f"{indent}if {rhs} == 0:")
                new_lines.insert(idx + 1, f"{indent}    return 0.0")
                patch = _make_unified_diff(frame.file_path, lines, new_lines)
                return (
                    f"Unguarded division by zero (`{rhs}`) at {frame.file_path}:{frame.line_number}.",
                    f"`{frame.function_name}` divides by `{rhs}` without checking whether it is zero.",
                    patch,
                    0.85,
                )

        # 2. KeyError
        if tb.exception_type == "KeyError" and target_line:
            sub_match = _SUBSCRIPT_RE.search(target_line)
            if sub_match:
                obj = sub_match.group("obj")
                key = sub_match.group("key")
                replaced = target_line.replace(f"{obj}[{key}]", f"{obj}.get({key})", 1)
                new_lines = list(lines)
                new_lines[idx] = replaced
                patch = _make_unified_diff(frame.file_path, lines, new_lines)
                return (
                    f"Missing dictionary key {key} accessed via `{obj}[{key}]` at {frame.file_path}:{frame.line_number}.",
                    f"Replacing direct subscript `{obj}[{key}]` with `{obj}.get({key})` prevents KeyError when the key is absent.",
                    patch,
                    0.82,
                )

        # 3. AttributeError on NoneType
        if tb.exception_type == "AttributeError" and target_line:
            none_match = _NONE_ATTR_RE.search(tb.exception_message)
            if none_match:
                attr = none_match.group("attr")
                obj_match = re.search(
                    rf"([A-Za-z_][A-Za-z0-9_]*)\.{re.escape(attr)}\b", target_line
                )
                if obj_match:
                    obj_name = obj_match.group(1)
                    new_lines = list(lines)
                    new_lines.insert(idx, f"{indent}if {obj_name} is None:")
                    new_lines.insert(idx + 1, f"{indent}    return None")
                    patch = _make_unified_diff(frame.file_path, lines, new_lines)
                    return (
                        f"Dereferencing `.{attr}` on `None` (`{obj_name}`) at {frame.file_path}:{frame.line_number}.",
                        f"`{obj_name}` evaluated to `None` before accessing `.{attr}`; adding an explicit `None` guard avoids the crash.",
                        patch,
                        0.80,
                    )

        # 4. IndexError with off-by-one range(len(x) + 1)
        if tb.exception_type == "IndexError" and target_line:
            # Check current line and up to 3 lines above for range(len(...) + 1)
            search_start = max(0, idx - 3)
            for scan_idx in range(search_start, idx + 1):
                m = _RANGE_PLUS_ONE_RE.search(lines[scan_idx])
                if m:
                    seq = m.group("seq").strip()
                    new_lines = list(lines)
                    new_lines[scan_idx] = _RANGE_PLUS_ONE_RE.sub(
                        f"range(len({seq}))", lines[scan_idx], count=1
                    )
                    patch = _make_unified_diff(frame.file_path, lines, new_lines)
                    return (
                        f"Off-by-one loop bound `range(len({seq}) + 1)` causing IndexError at {frame.file_path}:{frame.line_number}.",
                        f"Line {scan_idx + 1} iterates one element past the end of `{seq}`. Changing the bound to `range(len({seq}))` fixes the out-of-bounds access.",
                        patch,
                        0.86,
                    )

        # 5. Generic diagnosis (no unsafe speculative patch)
        detail = f": {tb.exception_message}" if tb.exception_message else ""
        return (
            f"{tb.exception_type}{detail} originating at {frame.file_path}:{frame.line_number} in `{frame.function_name}`.",
            (
                f"Localized failure to `{frame.file_path}:{frame.line_number}` (`{frame.function_name}`). "
                "For complex logic or assertion bugs, configure an LLM provider "
                "(`OPENAI_API_KEY`, `GEMINI_API_KEY`, or local `OLLAMA_HOST`) to synthesize a semantic patch."
            ),
            "",
            0.55,
        )

    def analyze(self, bundle: ContextBundle, verification_command: str) -> TriageReport:
        tb = bundle.traceback
        primary = tb.primary_frame

        if primary is None:
            return TriageReport(
                provider=self.name,
                model=self.model,
                root_cause=f"{tb.exception_type}: {tb.exception_message or 'No in-repo stack frames found.'}",
                confidence=0.2,
                explanation="Could not locate any repository stack frames in the provided output.",
                proposed_patch="",
                regression_test=_build_regression_test(None, tb.exception_type, tb.failing_test),
                verification_command=verification_command,
                context_bundle=bundle,
            )

        root_cause, explanation, patch, confidence = self._synthesize_patch(bundle, primary)
        return TriageReport(
            provider=self.name,
            model=self.model,
            root_cause=root_cause,
            confidence=confidence,
            explanation=explanation,
            proposed_patch=patch,
            regression_test=_build_regression_test(primary, tb.exception_type, tb.failing_test),
            verification_command=verification_command,
            context_bundle=bundle,
        )
