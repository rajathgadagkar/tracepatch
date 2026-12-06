"""Demo test suite for `tracepatch run --repo examples/demo_bug --verify`."""

from metrics import compute_average_latency


def test_average_latency_normal() -> None:
    assert compute_average_latency([12.0, 18.0, 30.0]) == 20.0


def test_average_latency_empty_window() -> None:
    assert compute_average_latency([]) == 0.0
