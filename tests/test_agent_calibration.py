import json
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import assert_eq, test

from benchmarks.agent_eval.calibrate import calibration_blocks
from benchmarks.agent_eval.environment import stage_workspace
from benchmarks.agent_eval.pilot import (
    SUITES,
    Trial,
    _invoke_pi,
    prepare_trial,
    schedule,
    summarize,
)
from benchmarks.agent_eval.usage import CalibrationBudget


@test(mark="fast")
def contract_score_charges_all_attempts_and_separates_static_failure() -> None:
    rows = [
        {
            "task": "legacy_join",
            "stack": "snekql",
            "status": "submitted",
            "seconds": seconds,
            "saved_workspace_pass": True,
            "behavior_pass": True,
            "static_on_time_pass": valid,
            "usage": {"complete": True, "cost_usd": {"total": 0.1}},
        }
        for seconds, valid in ((2, False), (10, True))
    ]
    cell = summarize(rows, replicates=2)["by_task"]["legacy_join"]["snekql"]
    assert_eq(cell["behavior_passes"], 2)
    assert_eq(cell["contract_passes"], 1)
    assert_eq(cell["estimated_usd_per_contract_pass"], 0.2)
    assert_eq(cell["median_contract_success_seconds"], 10)
    assert_eq(cell["outcomes"], {"pass": 1, "typing": 1})


@test(mark="fast")
def calibration_is_balanced_and_followups_are_fresh_separate_attempts() -> None:
    blocks = calibration_blocks()
    trials = [trial for block in blocks for trial in block]
    assert_eq(len(trials), 32)
    assert_eq(len({t.id for t in trials}), 32)
    for block in blocks:
        for left, right in zip(block[::2], block[1::2], strict=True):
            assert_eq({left.stack, right.stack}, {"snekql", "sqlalchemy"})
            assert_eq((left.condition, left.task), (right.condition, right.task))
            if left.condition == "chained":
                assert_eq(block[0].task, "hold_maintenance")
    for condition in ("guided", "standard", "chained"):
        for task in {t.task for t in trials if t.condition == condition}:
            first = [
                t.stack
                for t in trials[::2]
                if t.condition == condition and t.task == task
            ]
            assert_eq(sorted(first), ["snekql", "sqlalchemy"])


@test(mark="medium")
def chained_maintenance_inherits_code_not_sessions_or_grader_state() -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        first = Trial("hold_maintenance", "snekql", 1)
        submission = root / first.id / "submission"
        submission.mkdir(parents=True)
        (submission / "app.py").write_text("import previous")
        (submission / "previous.py").write_text("VERSION = 1")
        (submission / "scratch.db").touch()
        (submission / "smoke.py").write_text("tampered")
        (submission / "outside.py").symlink_to(submission / "app.py")
        trial = Trial("hold_followup", "snekql", 1, "chained")
        workspace = root / "fresh"
        prepare_trial(root, workspace, trial)
        assert_eq((workspace / "app.py").read_text(), "import previous")
        assert_eq((workspace / "previous.py").read_text(), "VERSION = 1")
        assert_eq((workspace / "scratch.db").exists(), False)
        assert_eq((workspace / "outside.py").exists(), False)
        assert_eq((workspace / "smoke.py").read_text() == "tampered", False)


def _charge(price: float) -> bytes:
    usage = {
        "input": 1,
        "output": 0,
        "cacheRead": 0,
        "cacheWrite": 0,
        "totalTokens": 1,
        "cost": {
            "input": price,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "total": price,
        },
    }
    return (
        json.dumps(
            {"type": "message_end", "message": {"role": "assistant", "usage": usage}}
        ).encode()
        + b"\n"
    )


@test(mark="fast")
def timeouts_retain_headroom_for_the_unreported_call() -> None:
    budget = CalibrationBudget(limit=10, jobs=2)
    budget.interrupted()
    assert_eq(budget.stopped, True)
    assert_eq(budget.spent, 0)


@test(mark="medium")
def running_trial_terminates_on_budget_signal_not_wall_timeout() -> None:
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        budget = CalibrationBudget(limit=10, jobs=2)
        command = [
            sys.executable,
            "-c",
            f'import time; print({_charge(2).decode()!r}, end="", flush=True); time.sleep(20)',
        ]
        code, _, timeout = _invoke_pi(command, folder, folder, 5, budget)
        assert_eq(code < 0, True)
        assert_eq(timeout, False)
        assert_eq(budget.spent, 2)
        assert_eq(budget.stopped, True)


@test(mark="fast")
def calibration_stops_before_spending_the_inflight_reserve() -> None:
    budget = CalibrationBudget(limit=10, jobs=2)
    events = BytesIO(_charge(1) + _charge(1)[:-1])
    budget.observe(events)
    assert_eq(budget.spent, 1)
    assert_eq(budget.stopped, False)
    offset = events.tell()
    events.seek(0, 2)
    events.write(b"\n")
    events.seek(offset)
    budget.observe(events)
    assert_eq(budget.spent, 2)
    assert_eq(budget.stopped, True)


@test(mark="fast")
def calibration_stops_on_unknown_pricing_or_damaged_records() -> None:
    for event in (_charge(0), b"not json\n", _charge(-1)):
        budget = CalibrationBudget(limit=25, jobs=3)
        budget.observe(BytesIO(event))
        assert_eq(budget.stopped, True)


@test(mark="fast")
def every_task_gets_both_pair_orders_in_equal_numbers() -> None:
    for seed in range(5):
        tasks = tuple(dict.fromkeys(t for suite in SUITES.values() for t in suite))
        trials = schedule(seed, tasks, replicates=4)
        for task in tasks:
            pairs = [
                (a, b)
                for a, b in zip(trials[::2], trials[1::2], strict=True)
                if a.task == task
            ]
            assert_eq(sum(a.stack == "snekql" for a, _ in pairs), 2)
            for a, b in pairs:
                assert_eq((a.task, a.replicate), (b.task, b.replicate))
                assert_eq({a.stack, b.stack}, {"sqlalchemy", "snekql"})


@test(mark="medium")
def ledger_prompt_and_starter_explicitly_allow_core() -> None:
    with TemporaryDirectory() as tmp:
        workspace = Path(tmp) / "work"
        prompt = stage_workspace(workspace, "allocation_ledger", "sqlalchemy")
        assert_eq("Core" in prompt, True)
        assert_eq("Core" in (workspace / "STARTER.md").read_text(), True)
