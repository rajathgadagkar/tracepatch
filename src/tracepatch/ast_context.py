"""AST-based surgical code context slicer for stack frames and 1-hop callees."""

from __future__ import annotations

import ast
from pathlib import Path

from tracepatch.models import CodeSlice, ParsedTraceback, StackFrame

_IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    "dist",
    "build",
}


def _count_repo_python_chars(repo_root: Path) -> int:
    """Estimate total Python source size in the repo for context compression metrics."""
    total = 0
    for path in repo_root.rglob("*.py"):
        if any(part in _IGNORED_DIRS for part in path.parts):
            continue
        try:
            total += path.stat().st_size
        except OSError:
            continue
    return total


def _node_start_line(node: ast.AST) -> int:
    """Return the starting line of a node including decorators if present."""
    base_line = int(getattr(node, "lineno", 1))
    decorators = getattr(node, "decorator_list", None)
    if decorators:
        return min(int(getattr(dec, "lineno", base_line)) for dec in decorators)
    return base_line


def _node_end_line(node: ast.AST) -> int:
    return int(getattr(node, "end_lineno", getattr(node, "lineno", 1)))


def _format_numbered_source(
    lines: list[str], start_line: int, end_line: int, highlight: int | None
) -> str:
    """Format source lines with 1-based line numbers and a `>` marker on the highlighted line."""
    clamped_start = max(1, start_line)
    clamped_end = min(len(lines), end_line)
    width = len(str(clamped_end))
    formatted: list[str] = []
    for lineno in range(clamped_start, clamped_end + 1):
        marker = ">" if highlight == lineno else " "
        formatted.append(f"{marker} {lineno:>{width}} | {lines[lineno - 1]}")
    return "\n".join(formatted)


def _find_enclosing_symbol(tree: ast.Module, target_line: int) -> tuple[ast.AST | None, str, str]:
    """Find the innermost function, async function, method, or class enclosing target_line."""
    best_node: ast.AST | None = None
    best_span = float("inf")
    best_name = "<module>"
    best_kind = "module_window"

    def visit(node: ast.AST, class_prefix: str = "") -> None:
        nonlocal best_node, best_span, best_name, best_kind
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                start = _node_start_line(child)
                end = _node_end_line(child)
                if start <= target_line <= end:
                    span = end - start
                    if span <= best_span:
                        best_node = child
                        best_span = span
                        if isinstance(child, ast.ClassDef):
                            best_name = f"{class_prefix}{child.name}"
                            best_kind = "class"
                        elif class_prefix:
                            best_name = f"{class_prefix}{child.name}"
                            best_kind = "method"
                        elif isinstance(child, ast.AsyncFunctionDef):
                            best_name = child.name
                            best_kind = "async_function"
                        else:
                            best_name = child.name
                            best_kind = "function"
                next_prefix = (
                    f"{class_prefix}{child.name}."
                    if isinstance(child, ast.ClassDef)
                    else class_prefix
                )
                visit(child, next_prefix)

    visit(tree)
    return best_node, best_name, best_kind


def _collect_called_names(node: ast.AST) -> set[str]:
    """Collect simple function/method names called inside an AST node."""
    called: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            if isinstance(child.func, ast.Name):
                called.add(child.func.id)
            elif isinstance(child.func, ast.Attribute):
                called.add(child.func.attr)
    return called


def _index_file_definitions(tree: ast.Module) -> dict[str, tuple[ast.AST, str, str]]:
    """Map function/method names in a file to their AST nodes for 1-hop callee lookup."""
    defs: dict[str, tuple[ast.AST, str, str]] = {}

    def walk(node: ast.AST, class_prefix: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = (
                    "method"
                    if class_prefix
                    else (
                        "async_function" if isinstance(child, ast.AsyncFunctionDef) else "function"
                    )
                )
                qualified = f"{class_prefix}{child.name}"
                defs.setdefault(child.name, (child, qualified, kind))
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{class_prefix}{child.name}.")

    walk(tree)
    return defs


def extract_ast_slices(
    traceback: ParsedTraceback,
    repo_root: Path,
    max_chars: int = 8000,
    include_callees: bool = True,
) -> tuple[list[CodeSlice], int, int]:
    """Extract surgical AST-bounded code slices for in-repo stack frames.

    Returns (slices, total_repo_chars, sliced_chars).
    """
    root = repo_root.resolve()
    total_repo_chars = _count_repo_python_chars(root)

    # Order frames by relevance descending so highest-signal code fits in budget first
    ordered_frames: list[StackFrame] = sorted(
        traceback.in_repo_frames,
        key=lambda f: f.relevance_score,
        reverse=True,
    )

    slices: list[CodeSlice] = []
    seen_ranges: set[tuple[str, int, int]] = set()
    used_chars = 0

    parsed_cache: dict[str, tuple[list[str], ast.Module | None]] = {}

    def load_file(rel_path: str) -> tuple[list[str], ast.Module | None]:
        if rel_path in parsed_cache:
            return parsed_cache[rel_path]
        abs_path = root / rel_path
        try:
            source = abs_path.read_text(encoding="utf-8")
        except OSError:
            parsed_cache[rel_path] = ([], None)
            return [], None
        lines = source.splitlines()
        try:
            tree: ast.Module | None = ast.parse(source, filename=rel_path)
        except SyntaxError:
            tree = None
        parsed_cache[rel_path] = (lines, tree)
        return lines, tree

    def add_slice(code_slice: CodeSlice) -> bool:
        nonlocal used_chars
        key = (code_slice.file_path, code_slice.start_line, code_slice.end_line)
        if key in seen_ranges:
            return False
        slice_len = len(code_slice.source)
        if slices and used_chars + slice_len > max_chars:
            return False
        seen_ranges.add(key)
        slices.append(code_slice)
        used_chars += slice_len
        return True

    callee_candidates: list[tuple[str, ast.AST, str, str]] = []

    for frame in ordered_frames:
        lines, tree = load_file(frame.file_path)
        if not lines:
            continue

        if tree is not None:
            node, sym_name, sym_kind = _find_enclosing_symbol(tree, frame.line_number)
            if node is not None:
                start = _node_start_line(node)
                end = _node_end_line(node)
                snippet = _format_numbered_source(lines, start, end, frame.line_number)
                added = add_slice(
                    CodeSlice(
                        file_path=frame.file_path,
                        symbol_name=sym_name,
                        symbol_kind=sym_kind,
                        start_line=start,
                        end_line=end,
                        highlight_line=frame.line_number,
                        source=snippet,
                        reason="stack_frame",
                    )
                )
                if added and include_callees and not frame.is_test_file:
                    called = _collect_called_names(node)
                    file_defs = _index_file_definitions(tree)
                    for cname in sorted(called):
                        if cname in file_defs and cname != sym_name.split(".")[-1]:
                            cnode, cqual, ckind = file_defs[cname]
                            callee_candidates.append((frame.file_path, cnode, cqual, ckind))
                continue

        # Fallback: ±10 line window if syntax error or module-level code
        start = max(1, frame.line_number - 10)
        end = min(len(lines), frame.line_number + 10)
        snippet = _format_numbered_source(lines, start, end, frame.line_number)
        add_slice(
            CodeSlice(
                file_path=frame.file_path,
                symbol_name=frame.function_name,
                symbol_kind="module_window",
                start_line=start,
                end_line=end,
                highlight_line=frame.line_number,
                source=snippet,
                reason="stack_frame",
            )
        )

    # Add 1-hop intra-file callees within remaining character budget
    for rel_path, cnode, cqual, ckind in callee_candidates:
        lines, _ = load_file(rel_path)
        if not lines:
            continue
        start = _node_start_line(cnode)
        end = _node_end_line(cnode)
        snippet = _format_numbered_source(lines, start, end, None)
        add_slice(
            CodeSlice(
                file_path=rel_path,
                symbol_name=cqual,
                symbol_kind=ckind,
                start_line=start,
                end_line=end,
                highlight_line=None,
                source=snippet,
                reason="callee_dependency",
            )
        )

    return slices, total_repo_chars, used_chars
