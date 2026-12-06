"""Demo module with an intentional edge-case bug for trying `tracepatch`."""

from __future__ import annotations


def sanitize_latency(value_ms: float) -> float:
    return max(0.0, round(value_ms, 2))


def compute_average_latency(samples: list[float]) -> float:
    """Return average latency in milliseconds across samples."""
    total = sum(sanitize_latency(v) for v in samples)
    count = len(samples)
    return total / count
