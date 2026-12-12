import json
import sqlite3
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from snektest import assert_eq, test

from benchmarks.agent_eval.activity import measure_activity
from benchmarks.agent_eval.allocation_ledger import evaluate_allocation_ledger
from benchmarks.agent_eval.code_grade import build_packet, validate_grade
from benchmarks.agent_eval.environment import Sandbox
from benchmarks.agent_eval.export_reconciliation import evaluate_export
from benchmarks.agent_eval.grade import Call, Result, grade_order_feed
from benchmarks.agent_eval.hold_maintenance import evaluate_maintenance
from benchmarks.agent_eval.manifest import evaluate_manifest
from benchmarks.agent_eval.pilot import SEED, SUITES, schedule, summarize
from benchmarks.agent_eval.session_report import evaluate_sessions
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
def activity_reports_observed_standalone_smoke_not_compound_commands() -> None:
    def start(id_: str, command: str) -> dict[str, Any]:
        return {
            "type": "tool_execution_start",
            "toolName": "bash",
            "toolCallId": id_,
            "args": {"command": command},
        }

    def result(id_: str, timestamp: int, *, failed: bool = False) -> dict[str, Any]:
        return {
            "type": "message_end",
            "message": {
                "role": "toolResult",
                "toolName": "bash",
                "toolCallId": id_,
                "isError": failed,
                "timestamp": timestamp,
            },
        }

    failure = result("failure", 1200, failed=True)
    activity = measure_activity(
        _events(
            {"type": "message_end", "message": {"role": "user", "timestamp": 1000}},
            {"type": "message_end", "message": {"role": "assistant"}},
            start("compound", "python smoke.py || true"),
            result("compound", 1100),
            start("failure", "python smoke.py"),
            failure,
            failure,
            start("ok", " python smoke.py \n"),
            result("ok", 1500),
            start("unfinished", "python smoke.py"),
        )
    )
    assert_eq(activity.assistant_messages, 1)
    assert_eq(activity.bash_calls_completed, 3)
    assert_eq(activity.bash_calls_failed, 1)
    assert_eq(activity.bash_calls_unfinished, 1)
    assert_eq(activity.first_standalone_smoke_success_seconds, 0.5)


@test(mark="medium")
def code_grade_cites_frozen_source_and_rejects_fabricated_line() -> None:
    with TemporaryDirectory() as temp:
        workspace = Path(temp)
        (workspace / "app.py").write_text(
            "from sqlalchemy import update\nupdate(Lot.__table__)\n"
        )
        (workspace / "outside.py").symlink_to(workspace / "app.py")
        packet = build_packet(workspace)
    assert_eq(
        packet.files,
        {"app.py": "from sqlalchemy import update\nupdate(Lot.__table__)\n"},
    )
    assert_eq(packet.omitted, ("outside.py",))
    answer = {
        "verdict": "compliant",
        "evidence": [
            {
                "path": "app.py",
                "line": 2,
                "kind": "stack_use",
                "detail": "Targets a Core table through SQLAlchemy.",
            }
        ],
    }
    result = validate_grade(json.dumps(answer), packet)
    assert_eq(result.verdict, "compliant")
    assert_eq(result.evidence[0].line, 2)
    answer["evidence"][0]["line"] = 3
    try:
        validate_grade(json.dumps(answer), packet)
    except ValueError:
        return
    message = "A fabricated line qualified as a source-backed finding"
    raise AssertionError(message)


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


@test(mark="medium")
def empty_export_cannot_pass_valid_rows_or_duplicate_metadata() -> None:
    def always_empty(_db: str, *calls: Call) -> list[Result]:
        return [{"result": {"lines": [], "error": None}} for _ in calls]

    with TemporaryDirectory() as temp:
        checks = evaluate_export(always_empty, Path(temp))
    groups = {check.name: check.passed for check in checks}
    assert_eq(groups["binding_and_valid_reads"], False)
    assert_eq(groups["empty_duplicate_aliases"], False)


@test(mark="medium")
def status_upgrade_rejects_success_without_a_durable_projection() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_status_upgrade(no_op, Path(temp))
    groups = {case.name: case for case in report}
    assert_eq(groups["upgrade_preserves_legacy"].passed, False)
    assert_eq("status_head" in groups["upgrade_preserves_legacy"].detail, True)
    assert_eq(groups["freeze_snapshot_across_writes"].passed, False)


@test(mark="medium")
def receiving_manifest_requires_database_enforced_schema() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_manifest(no_op, Path(temp))
    groups = {case.name: case for case in report}
    assert_eq(groups["database_enforced_relationships"].passed, False)
    assert_eq(groups["named_totals"].passed, False)


@test(mark="medium")
def conference_report_rejects_constant_empty_results_against_independent_facts() -> (
    None
):
    def no_report(db: str, *calls: Call) -> list[Result]:
        results = []
        for call in calls:
            if call[0] == "initialize":
                with closing(sqlite3.connect(folder / f"{db}.db")) as conn:
                    conn.executescript("""
                        CREATE TABLE IF NOT EXISTS talk (id, event, code);
                        CREATE TABLE IF NOT EXISTS visit (id, event, code, tick);
                        CREATE TABLE IF NOT EXISTS feedback (id, event, code, tick, rating);
                    """)
                results.append({"result": None})
            else:
                results.append({"result": []})
        return results

    with TemporaryDirectory() as temp:
        folder = Path(temp)
        checks = evaluate_sessions(no_report, folder, bounded=True)
    results = {case.name: case for case in checks}
    assert_eq(results["independent_child_totals"].passed, False)
    assert_eq("visits" in results["independent_child_totals"].detail, True)
    assert_eq(results["bounded_fact_transfers"].passed, False)
    assert_eq(
        "12 SQLite rows, got None" in results["bounded_fact_transfers"].detail, True
    )


@test(mark="medium")
def greenfield_rejects_an_implementation_without_a_durable_ledger() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_allocation_ledger(no_op, Path(temp))
    groups = {case.name: case for case in report}
    assert_eq(groups["relational_constraints"].passed, False)
    assert_eq(groups["late_storage_failure_is_atomic"].passed, False)


@test(mark="medium")
def scalable_greenfield_does_not_accept_missing_database_measurements() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_allocation_ledger(no_op, Path(temp), bounded=True)
    groups = {case.name: case for case in report}
    assert_eq(groups["bounded_mixed_batch"].passed, False)
    assert_eq(groups["bounded_history_and_journal"].passed, False)


@test(mark="medium")
def skewed_greenfield_rejects_missing_working_set_measurements() -> None:
    def no_op(_db: str, *calls: Call) -> list[Result]:
        return [{"result": None} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_allocation_ledger(
            no_op, Path(temp), bounded=True, skewed=True
        )
    groups = {case.name: case for case in report}
    assert_eq(groups["bounded_working_set"].passed, False)


@test(mark="medium")
def purported_empty_result_does_not_hide_attempted_hold_writes() -> None:
    def rolled_back(_db: str, *calls: Call) -> list[Result]:
        return [{"result": [], "hold_actions": ["update"]} for _ in calls]

    with TemporaryDirectory() as temp:
        report = evaluate_maintenance(rolled_back, Path(temp))
    groups = {case.name: case for case in report}
    assert_eq(groups["empty_batch_no_write"].passed, False)
    assert_eq("update" in groups["empty_batch_no_write"].detail, True)


@test(mark="fast")
def maintenance_campaign_counterbalances_four_matched_pairs() -> None:
    trials = schedule(SEED, SUITES["guarded-maintenance"], replicates=4)
    assert_eq([trial.stack for trial in trials[::2]].count("snekql"), 2)
    assert_eq([trial.stack for trial in trials[::2]].count("sqlalchemy"), 2)


@test(mark="fast")
def scalable_greenfield_schedules_each_library_first_at_least_once() -> None:
    trials = schedule(SEED, SUITES["greenfield-scale"])
    assert_eq({t.stack for t in trials[::2]}, {"snekql", "sqlalchemy"})


@test(mark="fast")
def docs_experiment_pairs_the_same_runtime_and_balances_arm_order() -> None:
    tasks = SUITES["greenfield-skew"] + SUITES["hard"]
    trials = schedule(SEED, tasks, replicates=4, docs_experiment=True)
    assert_eq(len(trials), 16)
    assert_eq(len({trial.id for trial in trials}), 16)
    for first, second in zip(trials[::2], trials[1::2], strict=True):
        assert_eq(first.stack, "snekql")
        assert_eq(second.stack, "snekql")
        assert_eq((first.task, first.replicate), (second.task, second.replicate))
        assert_eq(
            {first.condition, second.condition}, {"docs-baseline", "docs-quickstart"}
        )
    for task in tasks:
        assert_eq(
            sum(
                first.task == task and first.condition == "docs-quickstart"
                for first in trials[::2]
            ),
            2,
        )


@test(mark="medium")
def candidate_guide_is_mounted_read_only_only_in_the_agent_tool() -> None:
    base = Path("/stage")
    work = Path("/workdir")
    guide = Path("/candidate.md")
    baseline = Sandbox(base, "snekql", work)
    treatment = Sandbox(base, "snekql", work, quickstart=guide)
    assert_eq("/quickstart.md" in baseline.command("bash"), False)
    command = treatment.command("bash")
    index = command.index("/quickstart.md")
    assert_eq(
        command[index - 2 : index + 1], ["--ro-bind", str(guide), "/quickstart.md"]
    )
    assert_eq(
        "/quickstart.md" in treatment.command("python", data=Path("/grading")), False
    )


@test(mark="fast")
def expanded_suite_keeps_per_task_outcomes_distinct_from_pooled_outcomes() -> None:
    def outcome(task: str, *, passed: bool) -> dict[str, Any]:
        return {
            "task": task,
            "stack": "snekql",
            "replicate": 1,
            "status": "submitted",
            "seconds": 10.0,
            "saved_workspace_pass": passed,
            "behavior_pass": passed,
            "usage": {"cost_usd": {"total": 0.125}, "complete": True},
        }

    report = summarize(
        [
            outcome("receiving_manifest", passed=True),
            outcome("session_report", passed=False),
        ]
    )
    assert_eq(report["by_stack"]["snekql"]["behavior_passes"], 1)
    cells = report["by_task"]
    assert_eq(cells["receiving_manifest"]["snekql"]["behavior_passes"], 1)
    assert_eq(cells["session_report"]["snekql"]["behavior_passes"], 0)


@test(mark="fast")
def comparison_separates_same_stack_arms_and_preserves_partial_cost() -> None:
    def outcome(condition: str, *, timeout: bool) -> dict[str, Any]:
        return {
            "task": "allocation_skew",
            "stack": "snekql",
            "replicate": 1,
            "condition": condition,
            "status": "timeout" if timeout else "submitted",
            "seconds": 240 if timeout else 80,
            "saved_workspace_pass": True,
            "behavior_pass": not timeout,
            "usage": {"cost_usd": {"total": 0.125}, "complete": not timeout},
        }

    report = summarize(
        [
            outcome("docs-baseline", timeout=True),
            outcome("docs-quickstart", timeout=False),
        ]
    )
    arms = report["by_condition"]
    assert_eq(arms["docs-baseline"]["behavior_passes"], 0)
    assert_eq(arms["docs-baseline"]["saved_workspace_passes"], 1)
    assert_eq(arms["docs-baseline"]["recorded_pi_estimated_usd"], 0.125)
    assert_eq(arms["docs-baseline"]["pi_estimated_usd"], None)
    assert_eq(arms["docs-quickstart"]["estimated_usd_per_behavior_pass"], 0.125)
    assert_eq(
        report["docs_pairs"],
        [
            {
                "task": "allocation_skew",
                "replicate": 1,
                "on_time_pass_delta": 1,
                "elapsed_delta_seconds_both_passed": None,
                "pi_estimated_usd_delta": None,
            }
        ],
    )
