"""Unit tests for AST-based surgical context slicing."""

from __future__ import annotations

from pathlib import Path

from tracepatch.ast_context import extract_ast_slices
from tracepatch.trace_parser import parse_traceback


def test_extracts_enclosing_function_and_one_hop_callee(tmp_path: Path) -> None:
    module = tmp_path / "service.py"
    module.write_text(
        """\
def unused_helper_one() -> str:
    return "x" * 400


def sanitize(val: float) -> float:
    return max(0.0, val)


def compute_avg(items: list[float]) -> float:
    cleaned = [sanitize(x) for x in items]
    return sum(cleaned) / len(cleaned)
""",
        encoding="utf-8",
    )

    tb_text = f'''\
Traceback (most recent call last):
  File "{module}", line 11, in compute_avg
    return sum(cleaned) / len(cleaned)
ZeroDivisionError: division by zero
'''
    parsed = parse_traceback(tb_text, repo_root=tmp_path)
    slices, total_chars, sliced_chars = extract_ast_slices(parsed, repo_root=tmp_path)

    symbols = [s.symbol_name for s in slices]
    assert "compute_avg" in symbols
    assert "sanitize" in symbols
    assert "unused_helper_one" not in symbols
    assert total_chars > 0
    assert sliced_chars > 0
    # Highlight marker '>' should point to line 11
    main_slice = next(s for s in slices if s.symbol_name == "compute_avg")
    assert any(line.startswith("> 11 |") for line in main_slice.source.splitlines())
