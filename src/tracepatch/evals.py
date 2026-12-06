"""Built-in benchmark suite measuring localization accuracy, AST compression, and patch pass rate."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from tracepatch.engine import run_test_command, triage_traceback


@dataclass(frozen=True)
class BenchmarkCase:
    """A self-contained buggy mini-repo scenario."""

    case_id: str
    category: str
    expected_file: str
    expected_symbol: str
    files: dict[str, str]
    git_initial_files: dict[str, str] | None = None


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    category: str
    localized_correctly: bool
    patch_applied: bool
    tests_passed: bool
    total_repo_chars: int
    sliced_chars: int
    compression_ratio: float
    latency_ms: float


@dataclass(frozen=True)
class BenchmarkSummary:
    provider: str
    total_cases: int
    localization_accuracy: float
    patch_pass_rate: float
    avg_compression_ratio: float
    avg_latency_ms: float
    results: list[CaseResult]


# Realistic unrelated utility module included in each mini-repo to measure AST slicing savings
_NOISE_MODULE = '''"""Shared formatting, validation, and telemetry helpers."""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timezone


def slugify(text: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text.strip())
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned.strip("-")


def stable_hash(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * clamp(pct, 0.0, 100.0) / 100.0
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return ordered[int(k)]
    return ordered[f] * (c - k) + ordered[c] * (k - f)


def utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def chunk_list(items: list[str], size: int) -> list[list[str]]:
    if size <= 0:
        raise ValueError("size must be positive")
    return [items[i : i + size] for i in range(0, len(items), size)]


def redact_secret(value: str, visible: int = 4) -> str:
    if len(value) <= visible:
        return "*" * len(value)
    return "*" * (len(value) - visible) + value[-visible:]
'''


BENCHMARK_CASES: list[BenchmarkCase] = [
    BenchmarkCase(
        case_id="zero_div_metrics",
        category="ZeroDivisionError",
        expected_file="metrics.py",
        expected_symbol="average_latency",
        files={
            "helpers.py": _NOISE_MODULE,
            "metrics.py": (
                "def normalize_ms(raw_ms: float) -> float:\n"
                "    return max(0.0, round(raw_ms, 2))\n\n"
                "def average_latency(samples: list[float]) -> float:\n"
                "    total = sum(normalize_ms(s) for s in samples)\n"
                "    count = len(samples)\n"
                "    return total / count\n"
            ),
            "test_metrics.py": (
                "from metrics import average_latency\n\n"
                "def test_average_latency_non_empty():\n"
                "    assert average_latency([10.0, 20.0, 30.0]) == 20.0\n\n"
                "def test_average_latency_empty():\n"
                "    assert average_latency([]) == 0.0\n"
            ),
        },
    ),
    BenchmarkCase(
        case_id="missing_webhook_key",
        category="KeyError",
        expected_file="webhook.py",
        expected_symbol="extract_customer_id",
        files={
            "helpers.py": _NOISE_MODULE,
            "webhook.py": (
                "from typing import Any\n\n"
                "def extract_customer_id(payload: dict[str, Any]) -> str | None:\n"
                "    event_type = payload.get('type', 'unknown')\n"
                "    if event_type == 'ping':\n"
                "        return None\n"
                "    return payload['customer_id']\n"
            ),
            "test_webhook.py": (
                "from webhook import extract_customer_id\n\n"
                "def test_extract_present():\n"
                "    assert extract_customer_id({'type': 'invoice', 'customer_id': 'cus_123'}) == 'cus_123'\n\n"
                "def test_extract_missing_returns_none():\n"
                "    assert extract_customer_id({'type': 'invoice'}) is None\n"
            ),
        },
    ),
    BenchmarkCase(
        case_id="none_config_deref",
        category="AttributeError (NoneType)",
        expected_file="config.py",
        expected_symbol="normalize_endpoint",
        files={
            "helpers.py": _NOISE_MODULE,
            "config.py": (
                "def normalize_endpoint(raw_url: str | None) -> str | None:\n"
                "    cleaned = raw_url.strip()\n"
                "    return cleaned.rstrip('/')\n"
            ),
            "test_config.py": (
                "from config import normalize_endpoint\n\n"
                "def test_normalize_valid():\n"
                "    assert normalize_endpoint(' https://api.example.com/ ') == 'https://api.example.com'\n\n"
                "def test_normalize_none():\n"
                "    assert normalize_endpoint(None) is None\n"
            ),
        },
    ),
    BenchmarkCase(
        case_id="off_by_one_loop",
        category="IndexError (off-by-one)",
        expected_file="batcher.py",
        expected_symbol="collect_upper",
        files={
            "helpers.py": _NOISE_MODULE,
            "batcher.py": (
                "def collect_upper(items: list[str]) -> list[str]:\n"
                "    result: list[str] = []\n"
                "    for i in range(len(items) + 1):\n"
                "        result.append(items[i].upper())\n"
                "    return result\n"
            ),
            "test_batcher.py": (
                "from batcher import collect_upper\n\n"
                "def test_collect_upper():\n"
                "    assert collect_upper(['a', 'b', 'c']) == ['A', 'B', 'C']\n"
            ),
        },
    ),
    BenchmarkCase(
        case_id="git_diff_regression",
        category="Git-Diff Regression",
        expected_file="pricing.py",
        expected_symbol="apply_discount",
        git_initial_files={
            "helpers.py": _NOISE_MODULE,
            "pricing.py": (
                "def apply_discount(price: float, percent: float) -> float:\n"
                "    discount = price * (percent / 100.0)\n"
                "    return round(max(0.0, price - discount), 2)\n"
            ),
            "test_pricing.py": (
                "from pricing import apply_discount\n\n"
                "def test_apply_discount():\n"
                "    assert apply_discount(100.0, 15.0) == 85.0\n"
            ),
        },
        files={
            "helpers.py": _NOISE_MODULE,
            "pricing.py": (
                "def apply_discount(price: float, percent: float) -> float:\n"
                "    discount = price * (percent / 10.0)\n"
                "    return round(max(0.0, price - discount), 2)\n"
            ),
            "test_pricing.py": (
                "from pricing import apply_discount\n\n"
                "def test_apply_discount():\n"
                "    assert apply_discount(100.0, 15.0) == 85.0\n"
            ),
        },
    ),
]


def _init_git_repo(repo_dir: Path, initial_files: dict[str, str]) -> None:
    for rel, content in initial_files.items():
        path = repo_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "config", "user.email", "bench@tracepatch.dev"], cwd=repo_dir, check=True
    )
    subprocess.run(["git", "config", "user.name", "tracepatch-bench"], cwd=repo_dir, check=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Initial baseline"], cwd=repo_dir, check=True)


def run_benchmark_suite(
    provider_name: str = "heuristic",
    model: str | None = None,
) -> BenchmarkSummary:
    """Execute all built-in benchmark cases and aggregate metrics."""
    results: list[CaseResult] = []

    for case in BENCHMARK_CASES:
        with tempfile.TemporaryDirectory(prefix=f"tracepatch_eval_{case.case_id}_") as tmp:
            repo_dir = Path(tmp)
            if case.git_initial_files is not None:
                _init_git_repo(repo_dir, case.git_initial_files)

            for rel, content in case.files.items():
                path = repo_dir / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")

            start_t = time.perf_counter()
            _, output = run_test_command("pytest", repo_root=repo_dir)
            report = triage_traceback(
                traceback_text=output,
                repo_root=repo_dir,
                provider_name=provider_name,
                model=model,
                verification_command="pytest",
                verify=True,
            )
            elapsed_ms = (time.perf_counter() - start_t) * 1000.0

            pf = report.context_bundle.traceback.primary_frame
            localized = (
                pf is not None
                and pf.file_path == case.expected_file
                and case.expected_symbol in pf.function_name
            ) or (f"+++ b/{case.expected_file}" in report.proposed_patch)
            ver = report.verification
            results.append(
                CaseResult(
                    case_id=case.case_id,
                    category=case.category,
                    localized_correctly=localized,
                    patch_applied=bool(ver and ver.applied_cleanly),
                    tests_passed=bool(ver and ver.tests_passed),
                    total_repo_chars=report.context_bundle.total_repo_chars,
                    sliced_chars=report.context_bundle.sliced_chars,
                    compression_ratio=report.context_bundle.compression_ratio,
                    latency_ms=round(elapsed_ms, 1),
                )
            )

    n = max(len(results), 1)
    return BenchmarkSummary(
        provider=provider_name,
        total_cases=len(results),
        localization_accuracy=sum(1 for r in results if r.localized_correctly) / n,
        patch_pass_rate=sum(1 for r in results if r.tests_passed) / n,
        avg_compression_ratio=sum(r.compression_ratio for r in results) / n,
        avg_latency_ms=round(sum(r.latency_ms for r in results) / n, 1),
        results=results,
    )


def format_eval_results(summary: BenchmarkSummary, output_format: str = "terminal") -> str:
    """Format benchmark results as terminal text, Markdown table, or JSON."""
    if output_format == "json":
        return json.dumps(asdict(summary), indent=2)

    lines = [
        "| Case | Category | Localized | Patch Verified | AST Context Saved | Latency |",
        "| :--- | :--- | :---: | :---: | :---: | :---: |",
    ]
    for r in summary.results:
        loc = "PASS" if r.localized_correctly else "FAIL"
        ver = "PASS" if r.tests_passed else "FAIL"
        lines.append(
            f"| `{r.case_id}` | {r.category} | {loc} | {ver} | "
            f"{r.compression_ratio:.1%} ({r.sliced_chars}/{r.total_repo_chars} chars) | {r.latency_ms:.1f} ms |"
        )

    lines.extend(
        [
            "",
            f"**Summary (`{summary.provider}`):** "
            f"Localization `{summary.localization_accuracy:.0%}` | "
            f"Verified Patch Pass Rate `{summary.patch_pass_rate:.0%}` | "
            f"Avg Context Saved `{summary.avg_compression_ratio:.1%}` | "
            f"Avg Latency `{summary.avg_latency_ms:.1f} ms`",
        ]
    )
    return "\n".join(lines)
