"""Unit tests for Python and pytest stack trace parsing."""

from __future__ import annotations

from pathlib import Path

from tracepatch.trace_parser import parse_traceback


def test_parse_standard_traceback_scores_non_test_frame_highest(tmp_path: Path) -> None:
    app_file = tmp_path / "app.py"
    app_file.write_text("def divide(a, b):\n    return a / b\n", encoding="utf-8")
    test_file = tmp_path / "tests" / "test_app.py"
    test_file.parent.mkdir()
    test_file.write_text(
        "from app import divide\n\ndef test_div():\n    divide(1, 0)\n", encoding="utf-8"
    )

    tb_text = f"""\
Traceback (most recent call last):
  File "{test_file}", line 4, in test_div
    divide(1, 0)
  File "{app_file}", line 2, in divide
    return a / b
ZeroDivisionError: division by zero
"""
    parsed = parse_traceback(tb_text, repo_root=tmp_path)

    assert parsed.exception_type == "ZeroDivisionError"
    assert parsed.exception_message == "division by zero"
    assert len(parsed.in_repo_frames) == 2
    assert parsed.primary_frame is not None
    assert parsed.primary_frame.file_path == "app.py"
    assert parsed.primary_frame.line_number == 2
    assert parsed.primary_frame.function_name == "divide"


def test_parse_pytest_output_extracts_nodeid_and_assertion(tmp_path: Path) -> None:
    src = tmp_path / "calc.py"
    src.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    test = tmp_path / "test_calc.py"
    test.write_text("def test_add():\n    assert False\n", encoding="utf-8")

    pytest_out = """\
=================================== FAILURES ===================================
___________________________________ test_add ___________________________________

    def test_add():
>       assert add(2, 3) == 5
E       assert -1 == 5
E        +  where -1 = add(2, 3)

test_calc.py:2: AssertionError
=========================== short test summary info ============================
FAILED test_calc.py::test_add - assert -1 == 5
"""
    parsed = parse_traceback(pytest_out, repo_root=tmp_path)

    assert parsed.failing_test == "test_calc.py::test_add"
    assert parsed.exception_type == "AssertionError"
    assert any("assert -1 == 5" in d for d in parsed.assertion_details)
    assert parsed.primary_frame is not None
    assert parsed.primary_frame.file_path == "test_calc.py"
