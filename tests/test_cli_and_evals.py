"""End-to-end tests for the CLI and built-in benchmark suite."""

from __future__ import annotations

import json
from pathlib import Path

from tracepatch.cli import main
from tracepatch.evals import run_benchmark_suite


def test_cli_run_and_verify_on_demo_bug(tmp_path: Path, capsys: object) -> None:
    (tmp_path / "metrics.py").write_text(
        "def avg(nums: list[float]) -> float:\n    return sum(nums) / len(nums)\n",
        encoding="utf-8",
    )
    (tmp_path / "test_metrics.py").write_text(
        "from metrics import avg\n\ndef test_empty():\n    assert avg([]) == 0.0\n",
        encoding="utf-8",
    )

    exit_code = main(
        [
            "run",
            "--repo",
            str(tmp_path),
            "--provider",
            "heuristic",
            "--verify",
            "--format",
            "json",
        ]
    )
    assert exit_code == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    payload = json.loads(captured.out)
    assert payload["provider"] == "heuristic"
    assert payload["verification"]["tests_passed"] is True
    assert "--- a/metrics.py" in payload["proposed_patch"]


def test_benchmark_suite_passes_all_cases() -> None:
    summary = run_benchmark_suite(provider_name="heuristic")
    assert summary.total_cases == 5
    assert summary.localization_accuracy == 1.0
    assert summary.patch_pass_rate == 1.0
    assert summary.avg_compression_ratio > 0.5
