import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from snektest import assert_eq, test

from benchmarks.agent_eval.allocation_ledger import evaluate_allocation_ledger
from benchmarks.agent_eval.grade import Call, Result, grade_order_feed
from benchmarks.agent_eval.pilot import SEED, SUITES, schedule
from benchmarks.agent_eval.status_upgrade import evaluate_status_upgrade
from benchmarks.agent_eval.usage import measure_usage


def _events(*records: dict[str, Any]) -> BytesIO:
    return BytesIO(b"".join(json.dumps(record).encode() + b"\n" for record in records))


def _usage(amount: int) -> dict[str, Any]:
    return {
        "input": amount,
        "output": amount * 2,
        "cacheRead": 0,
        "cacheWrite": 0,
        "reasoning": amount,
        "totalTokens": amount * 3,
        "cost": {
            "input": 0.1,
            "output": 0.2,
            "cacheRead": 0,
            "cacheWrite": 0,
            "total": 0.3,
        },
    }


@test(mark="fast")
def usage_counts_completed_calls_once_and_includes_compaction() -> None:
    message = {
        "role": "assistant",
        "provider": "openai",
        "model": "gpt-6.1-terra",
        "usage": _usage(2),
    }
    report = measure_usage(
        _events(
            {"type": "message_update", "usage": _usage(1)},
            {"type": "message_end", "message": message},
            {"type": "turn_end", "message": message},
            {"type": "agent_end", "messages": [message]},
            {"type": "compaction_end", "result": {"usage": _usage(1)}},
            {"type": "agent_settled", "aborted": False},
        ),
        completed=True,
    )
    assert_eq(
        report.tokens,
        {
            "input": 3,
            "output": 6,
            "cacheRead": 0,
            "cacheWrite": 0,
            "reasoning": 3,
            "totalTokens": 9,
        },
    )
    assert_eq(report.cost_usd["total"], 0.6)
    assert_eq(report.complete, True)
    assert_eq(report.assistant_models, ("openai/gpt-6.1-terra",))


@test(mark="fast")
def timeout_keeps_completed_usage_but_marks_it_incomplete() -> None:
    report = measure_usage(
        _events(
            {
                "type": "message_end",
                "message": {"role": "assistant", "usage": _usage(2)},
            }
        ),
        completed=False,
    )
    assert_eq(report.tokens["totalTokens"], 6)
    assert_eq(report.complete, False)


@test(mark="fast")
def zero_pricing_for_positive_usage_is_unknown() -> None:
    usage = _usage(2)
    usage["cost"] = dict.fromkeys(usage["cost"], 0)
    report = measure_usage(
        _events(
            {"type": "message_end", "message": {"role": "assistant", "usage": usage}}
        ),
        completed=True,
    )
    assert_eq(report.cost_usd["total"], None)
    assert_eq(report.tokens["totalTokens"], 6)


@test(mark="fast")
def constant_empty_feed_does_not_pass_real_fixtures() -> None:
    def always_empty(_db: str, *calls: Call) -> list[Result]:
        return [{"result": 200 if call[0] == "create_order" else []} for call in calls]

    report = grade_order_feed(
        always_empty, lambda _name: None, lambda _name: ((), (), ())
    )
    groups = {case.name: case.passed for case in report}
    assert_eq(groups["unknown_tenant"], True)
    assert_eq(groups["aggregation_and_isolation"], False)
    assert_eq(groups["keyset_pagination"], False)


@test(mark="fast")
def status_upgrade_rejects_success_without_a_durable_projection() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_status_upgrade(no_op, Path(temp))
    groups = {case.name: case for case in report}
    assert_eq(groups["upgrade_preserves_legacy"].passed, False)
    assert_eq("status_head" in groups["upgrade_preserves_legacy"].detail, True)
    assert_eq(groups["freeze_snapshot_across_writes"].passed, False)


@test(mark="fast")
def greenfield_rejects_an_implementation_without_a_durable_ledger() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_allocation_ledger(no_op, Path(temp))
    groups = {case.name: case for case in report}
    assert_eq(groups["relational_constraints"].passed, False)
    assert_eq(groups["late_storage_failure_is_atomic"].passed, False)


@test(mark="fast")
def scalable_greenfield_does_not_accept_missing_database_measurements() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_allocation_ledger(no_op, Path(temp), bounded=True)
    groups = {case.name: case for case in report}
    assert_eq(groups["bounded_mixed_batch"].passed, False)
    assert_eq(groups["bounded_history_and_journal"].passed, False)


@test(mark="fast")
def skewed_greenfield_rejects_missing_working_set_measurements() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_allocation_ledger(
            no_op, Path(temp), bounded=True, skewed=True
        )
    groups = {case.name: case for case in report}
    assert_eq(groups["bounded_working_set"].passed, False)


@test(mark="fast")
def scalable_greenfield_schedules_each_library_first_at_least_once() -> None:
    trials = schedule(SEED, SUITES["greenfield-scale"])
    assert_eq({t.stack for t in trials[::2]}, {"snekql", "sqlalchemy"})
