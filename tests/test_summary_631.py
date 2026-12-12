"""A failure is paid for even when there is no success to divide by."""

from snektest import assert_eq, test

from research.interface_631.evidence import Report, summarize


@test(mark="fast")
def failed_and_interrupted_attempts_are_visible_in_the_denominator() -> None:
    rows: list[Report] = [
        {
            "outcome": result,
            "seconds": seconds,
            "implementation_clean": clean,
            "usage": {"cost_usd": {"total": cost}, "complete": True},
        }
        for result, seconds, cost, clean in (
            ("pass", 9, 0.1, True),
            ("behavior", 5, 0.2, True),
            ("pass", 7, 0.1, False),
        )
    ]
    summary = summarize(rows)
    assert_eq(summary["cost_per_pass"], 0.2)
    assert_eq(summary["cost_per_clean_pass"], 0.4)
    assert_eq(summary["median_pass_seconds"], 8)
    assert_eq(summarize(rows[1:2])["cost_per_pass"], None)
    rows.append(
        {
            "outcome": "timeout",
            "seconds": 240,
            "implementation_clean": None,
            "usage": {"cost_usd": {"total": 0.01}, "complete": False},
        }
    )
    assert_eq(summarize(rows)["cost_per_pass"], None)
    rows[-1] = {
        "outcome": "infrastructure_error",
        "seconds": 2,
        "implementation_clean": None,
        "usage": {"cost_usd": {"total": 0}, "complete": True},
    }
    assert_eq(summarize(rows)["cost_per_pass"], None)
