"""Run the SQLite coding-agent pilot or verify its evaluator without model calls."""

import argparse
import json
import os
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import asdict, dataclass
from functools import partial
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any

from benchmarks.agent_eval import hold_maintenance, legacy_join, library_port
from benchmarks.agent_eval.activity import measure_activity
from benchmarks.agent_eval.allocation_ledger import SCALE_TASK as ALLOCATION_SCALE
from benchmarks.agent_eval.allocation_ledger import SKEW_TASK as ALLOCATION_SKEW
from benchmarks.agent_eval.allocation_ledger import TASK as ALLOCATION_LEDGER
from benchmarks.agent_eval.allocation_ledger import (
    evaluate_allocation_ledger,
    stage_scale_workspace,
)
from benchmarks.agent_eval.allocation_ledger import (
    install_reference as install_allocation_reference,
)
from benchmarks.agent_eval.environment import (
    ASSETS,
    QUICKSTART_PATH,
    ROOT,
    STACKS,
    TASKS,
    Sandbox,
    isolated_pi,
    run,
    stage,
    stage_workspace,
)
from benchmarks.agent_eval.export_reconciliation import TASK as EXPORT
from benchmarks.agent_eval.export_reconciliation import (
    evaluate_export,
    evaluate_export_types,
)
from benchmarks.agent_eval.grade import (
    FEED_LINES,
    FEED_ORDERS,
    Call,
    Check,
    Result,
    grade_order_feed,
    grade_reservations,
)
from benchmarks.agent_eval.hold_maintenance import SUITE as MAINTENANCE_SUITE
from benchmarks.agent_eval.hold_maintenance import TASK as MAINTENANCE
from benchmarks.agent_eval.hold_maintenance import evaluate_maintenance
from benchmarks.agent_eval.manifest import TASK as MANIFEST
from benchmarks.agent_eval.manifest import evaluate_manifest
from benchmarks.agent_eval.session_report import SCALE_TASK as SESSION_SCALE
from benchmarks.agent_eval.session_report import TASK as SESSION_REPORT
from benchmarks.agent_eval.session_report import evaluate_sessions
from benchmarks.agent_eval.status_upgrade import (
    TASK as STATUS_UPGRADE,
)
from benchmarks.agent_eval.status_upgrade import (
    evaluate_status_upgrade,
    install_reference,
    stage_status_workspace,
)
from benchmarks.agent_eval.usage import CalibrationBudget, measure_usage

MODEL = "openai/gpt-6.1-terra"
THINKING = "low"
DEFAULT_LIMIT = 240
MAX_LIMIT = 3600
REPLICATES = 3
MAX_REPLICATES = 100
SEED = 617
DOCS_BASELINE = "docs-baseline"
DOCS_QUICKSTART = "docs-quickstart"
_EXTENSIONS = {
    legacy_join.TASK: legacy_join,
    library_port.TASK: library_port,
    hold_maintenance.NEXT: hold_maintenance,
}
_TYPED = (EXPORT, legacy_join.TASK)
SUITES = {
    "sqlite-v2": (ALLOCATION_SKEW, EXPORT, MAINTENANCE, *_EXTENSIONS),
    "legacy-join": (legacy_join.TASK,),
    "library-port": (library_port.TASK,),
    "hold-followup": (hold_maintenance.NEXT,),
    "pilot": TASKS,
    "hard": (STATUS_UPGRADE,),
    "greenfield": (ALLOCATION_LEDGER,),
    "greenfield-scale": (ALLOCATION_SCALE,),
    "greenfield-skew": (ALLOCATION_SKEW,),
    "greenfield-schema": (MANIFEST,),
    "greenfield-report": (SESSION_REPORT,),
    "greenfield-report-scale": (SESSION_SCALE,),
    "greenfield-expanded": (MANIFEST, SESSION_REPORT),
    "strict-export": (EXPORT,),
    MAINTENANCE_SUITE: (MAINTENANCE,),
}
_EXTRA_CONTROLS = {
    **{task: module.CONTROLS for task, module in _EXTENSIONS.items()},
    MAINTENANCE: hold_maintenance.MAINTENANCE_CONTROLS,
    EXPORT: (
        ("zero_index", {"late_invalid_rows", "exact_settlement"}),
        ("float_total", {"exact_settlement"}),
        ("coerce", {"strict_values_and_shape"}),
        ("drop_extra", {"strict_values_and_shape"}),
        ("ignore_empty_duplicates", {"empty_duplicate_aliases"}),
        ("split_chunk", {"streaming_failure_and_cleanup", "late_invalid_rows"}),
        ("eager_stream", {"streaming_failure_and_cleanup"}),
        ("leak_diagnostic", {"redacted_diagnostics"}),
        ("type_erased", {"exact_consumer_types", "reject_wrong_consumer_types"}),
    ),
    SESSION_SCALE: (("python_full_facts", {"bounded_fact_transfers"}),),
    MANIFEST: (
        ("missing_fk", {"database_enforced_relationships"}),
        ("separate_commit", {"atomic_rejection_and_retry"}),
        ("wrong_site_report", {"named_totals"}),
    ),
    SESSION_REPORT: (
        ("join_fanout", {"independent_child_totals", "half_open_windows"}),
        (
            "null_to_zero",
            {"population_and_isolation", "nullable_rating_total", "half_open_windows"},
        ),
    ),
}
_SCALED_TASKS = (ALLOCATION_SCALE, ALLOCATION_SKEW)
_LEDGER_TASKS = (ALLOCATION_LEDGER, *_SCALED_TASKS)
_FIXTURE_GRADERS = {
    **{task: module.evaluate for task, module in _EXTENSIONS.items()},
    STATUS_UPGRADE: evaluate_status_upgrade,
    MANIFEST: evaluate_manifest,
    SESSION_REPORT: evaluate_sessions,
    SESSION_SCALE: partial(evaluate_sessions, bounded=True),
    EXPORT: evaluate_export,
    MAINTENANCE: evaluate_maintenance,
}
_WRITER_START_DELAY_SECONDS = 0.65
type Report = dict[str, Any]


@dataclass(frozen=True)
class Trial:
    task: str
    stack: str
    replicate: int
    condition: str = "standard"

    @property
    def id(self) -> str:
        id_ = f"{self.task}-{self.replicate}-{self.stack}"
        return id_ if self.condition == "standard" else f"{id_}-{self.condition}"


def schedule(
    seed: int,
    tasks: tuple[str, ...] = TASKS,
    *,
    replicates: int = REPLICATES,
    docs_experiment: bool = False,
) -> list[Trial]:
    randomizer = random.Random(seed)
    pairs = [
        (task, replicate) for task in tasks for replicate in range(1, replicates + 1)
    ]
    randomizer.shuffle(pairs)
    if docs_experiment:
        return _docs_schedule(randomizer, pairs, tasks, replicates)
    first = {task: randomizer.randrange(2) for task in tasks}
    trials: list[Trial] = []
    for task, replicate in pairs:
        arms = STACKS if first[task] == 0 else STACKS[::-1]
        trials.extend(Trial(task, stack, replicate) for stack in arms)
        first[task] ^= 1
    return trials


def _docs_schedule(
    randomizer: random.Random,
    pairs: list[tuple[str, int]],
    tasks: tuple[str, ...],
    replicates: int,
) -> list[Trial]:
    first_arms = {}
    for task in tasks:
        arms = [DOCS_BASELINE, DOCS_QUICKSTART] * (replicates // 2)
        if replicates % 2:
            arms.append(randomizer.choice((DOCS_BASELINE, DOCS_QUICKSTART)))
        randomizer.shuffle(arms)
        first_arms[task] = arms
    trials = []
    for task, replicate in pairs:
        first = first_arms[task][replicate - 1]
        second = DOCS_QUICKSTART if first == DOCS_BASELINE else DOCS_BASELINE
        trials.extend(Trial(task, "snekql", replicate, arm) for arm in (first, second))
    return trials


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def _capture_call(
    sandbox: Sandbox, data: Path, db: str, *calls: Call, gate: float | None = None
) -> list[Result]:
    if len(calls) > 1:
        # Independent interpreters: a process-local lock cannot stand in for DB concurrency.
        with ThreadPoolExecutor(max_workers=len(calls)) as executor:
            futures = [
                executor.submit(_capture_call, sandbox, data, db, call, gate=gate)
                for call in calls
            ]
            return [future.result()[0] for future in futures]
    requests = [[name, f"/data/{db}.db", *args] for name, *args in calls]
    start = [str(gate)] if gate is not None else []
    try:
        process = subprocess.run(  # noqa: S603
            sandbox.command("python", "/driver.py", *start, data=data),
            input=json.dumps(requests),
            capture_output=True,
            timeout=16,
            text=True,
            check=False,
        )
        if process.returncode:
            return [
                {"error": "ProcessError", "detail": process.stderr[-700:]}
                for _ in calls
            ]
        results = json.loads(process.stdout)
        if (
            not isinstance(results, list)
            or len(results) != len(calls)
            or not all(isinstance(item, dict) for item in results)
        ):
            return [{"error": "BadProtocol"} for _ in calls]
    except (ValueError, subprocess.TimeoutExpired) as exc:
        return [{"error": type(exc).__name__, "detail": str(exc)[:700]} for _ in calls]
    if sandbox.strict_export:
        for result in results:
            if (
                isinstance(result.get("result"), dict)
                and "diagnostics" in result["result"]
            ):
                result["result"]["diagnostics"] += process.stderr
    return results


def evaluate(sandbox: Sandbox, task: str, data: Path) -> list[Check]:
    data.mkdir()

    def client(db: str, *calls: Call) -> list[Result]:
        gate = (
            time.monotonic() + _WRITER_START_DELAY_SECONDS
            if task in (STATUS_UPGRADE, *_LEDGER_TASKS) and len(calls) > 1
            else None
        )
        return _capture_call(sandbox, data, db, *calls, gate=gate)

    if task in _LEDGER_TASKS:
        return evaluate_allocation_ledger(
            client, data, bounded=task in _SCALED_TASKS, skewed=task == ALLOCATION_SKEW
        )
    fixture_grader = _FIXTURE_GRADERS.get(task)
    if fixture_grader is not None:
        return fixture_grader(client, data)
    if task == "reservations":
        return grade_reservations(client)

    def seed(db: str) -> None:
        with closing(sqlite3.connect(data / f"{db}.db")) as conn, conn:
            conn.executescript((ASSETS / "schema.sql").read_text())
            conn.executemany("INSERT INTO orders VALUES (?, ?, ?)", FEED_ORDERS)
            conn.executemany("INSERT INTO order_lines VALUES (?, ?, ?, ?)", FEED_LINES)

    def snapshot(
        db: str,
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        path = data / f"{db}.db"
        if path.is_symlink() or not path.is_file():
            return [], [], []
        try:
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
                schema = conn.execute(
                    "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
                ).fetchall()
                return (
                    conn.execute("SELECT * FROM orders ORDER BY id").fetchall(),
                    conn.execute("SELECT * FROM order_lines ORDER BY id").fetchall(),
                    schema,
                )
        except sqlite3.DatabaseError:
            return [], [], []

    return grade_order_feed(client, seed, snapshot)


def _prepare(workspace: Path, trial: Trial) -> str:
    if trial.task in _EXTENSIONS:
        return _EXTENSIONS[trial.task].prepare(workspace, trial.stack)
    if trial.task == SESSION_SCALE:
        base = stage_workspace(workspace, SESSION_REPORT, trial.stack)
        return base + "\n" + (ASSETS / f"{SESSION_SCALE}.md").read_text()
    if trial.task in _SCALED_TASKS:
        return stage_scale_workspace(
            workspace, trial.stack, skewed=trial.task == ALLOCATION_SKEW
        )
    if trial.task == STATUS_UPGRADE:
        return stage_status_workspace(workspace, trial.stack)
    return stage_workspace(workspace, trial.task, trial.stack)


def _reference(workspace: Path, trial: Trial, *, mutant: bool, fault: str = "") -> None:
    if trial.task in _EXTENSIONS:
        _EXTENSIONS[trial.task].reference(workspace, trial.stack, fault)
        return
    if trial.task == MAINTENANCE:
        if fault != "starter":
            app = workspace / "app.py"
            start = app.read_text().split("\nasync def expire_holds", maxsplit=1)[0]
            body = (
                ASSETS / f"reference-{MAINTENANCE}-{trial.stack}.py.txt"
            ).read_text()
            app.write_text(f"{start}\n\n_FAULT = {fault!r}\n\n{body}")
        return
    if trial.task in _EXTRA_CONTROLS:
        source = SESSION_REPORT if trial.task == SESSION_SCALE else trial.task
        shared = (ASSETS / f"reference-{source}-common.py.txt").read_text()
        stack = (ASSETS / f"reference-{source}-{trial.stack}.py.txt").read_text()
        if trial.task == EXPORT and fault == "zero_index":
            stack = stack.replace("_bad_row(exc.row_index,", "_bad_row(0,", 1).replace(
                "_bad_row(index,", "_bad_row(0 if start == 0 else index,", 1
            )
        if trial.task == EXPORT and fault == "type_erased":
            stack = stack.replace(
                "account: str) -> list[Line]:", "account: str) -> Any:"
            )
        with (workspace / "app.py").open(
            "w" if trial.task == EXPORT else "a"
        ) as stream:
            stream.write(f"\n\n_FAULT = {fault!r}\n\n{shared}\n\n{stack}")
        return
    if trial.task in _LEDGER_TASKS:
        install_allocation_reference(
            workspace,
            trial.stack,
            mutant=mutant,
            bounded=trial.task in _SCALED_TASKS,
            skewed=trial.task == ALLOCATION_SKEW,
        )
        return
    if trial.task == STATUS_UPGRADE:
        install_reference(workspace, trial.stack, mutant=mutant)
        return
    _pilot_reference(workspace, trial, mutant=mutant)


def _pilot_reference(workspace: Path, trial: Trial, *, mutant: bool) -> None:
    app = workspace / "app.py"
    start = app.read_text()
    body = (ASSETS / f"reference-{trial.task}-{trial.stack}.py.txt").read_text()
    if trial.task == "order_feed":
        marker = (
            "Order.created_at.lt(ts) | (Order.created_at.eq(ts) & Order.id.lt(id_))"
            if trial.stack == "snekql"
            else "(Order.created_at < ts) | ((Order.created_at == ts) & (Order.id < id_))"
        )
        if mutant:
            body = body.replace(
                marker,
                "Order.created_at.lt(ts)"
                if trial.stack == "snekql"
                else "Order.created_at < ts",
            )
        app.write_text(start.split("async def list_orders", maxsplit=1)[0] + body)
    else:
        if mutant:
            body = body.replace(
                "raise OutOfStock",
                "return dict(tenant=tenant, key=key, lines=canonical)",
            )
        app.write_text(
            start.split("async def initialize", maxsplit=1)[0]
            + body.replace("from app import Conflict, OutOfStock\n", "")
        )


def selfcheck(target: Path, tasks: tuple[str, ...] = TASKS) -> None:
    expected_mutant_failures = {
        "order_feed": {"keyset_pagination", "value_boundary_and_newer_insert"},
        "reservations": {"atomic_failure_and_key_reuse", "concurrent_last_unit"},
        STATUS_UPGRADE: {"freeze_snapshot_across_writes"},
        ALLOCATION_SCALE: {"bounded_mixed_batch", "bounded_history_and_journal"},
        ALLOCATION_SKEW: {"bounded_working_set"},
        ALLOCATION_LEDGER: {
            "clock_expiry_and_durable_replay",
            "history_is_replayable_mid_batch",
        },
    }
    with TemporaryDirectory(prefix="agent-eval-selfcheck-") as temp:
        folder = Path(temp)
        for task in tasks:
            for stack in STACKS:
                variants: list[tuple[str, set[str]]] = [("reference", set())]
                if task in _EXTRA_CONTROLS:
                    variants.extend(_EXTRA_CONTROLS[task])
                else:
                    variants.append(("mutant", expected_mutant_failures[task]))
                for variant, expected in variants:
                    trial = Trial(task, stack, 1)
                    name = f"{task}-{stack}-{variant}"
                    workspace = folder / name
                    _prepare(workspace, trial)
                    _reference(
                        workspace,
                        trial,
                        mutant=variant != "reference",
                        fault=variant if variant != "reference" else "",
                    )
                    # A valid submission may log on stdout, including at import time.
                    with (workspace / "app.py").open("a") as source:
                        source.write('\nprint("application log")\n')
                    sandbox = Sandbox(
                        target, stack, workspace, strict_export=task in _TYPED
                    )
                    checks = evaluate(sandbox, task, folder / f"{name}-db")
                    if task in _TYPED and variant in ("reference", "type_erased"):
                        static = _types(task, sandbox, folder / f"{name}-typing")
                        print(
                            name,
                            [(case.name, case.passed) for case in static],
                            flush=True,
                        )
                        checks.extend(static)
                    print(
                        name, [(case.name, case.passed) for case in checks], flush=True
                    )
                    failed = {case.name for case in checks if not case.passed}
                    if failed != expected:
                        message = f"Unexpected evaluator outcome: {name}: {checks}"
                        raise ValueError(message)


def _types(task: str, sandbox: Sandbox, data: Path) -> list[Check]:
    if task == legacy_join.TASK:
        return legacy_join.evaluate_types(sandbox, data)
    return evaluate_export_types(sandbox, data)


def _invoke_pi(
    command: list[str],
    workspace: Path,
    folder: Path,
    limit: float,
    budget: CalibrationBudget | None = None,
) -> tuple[int, float, bool]:
    timed_out = False
    with (
        (folder / "events.jsonl").open("wb") as out,
        (folder / "pi.stderr").open("wb") as err,
    ):
        started = time.monotonic()
        with (
            subprocess.Popen(  # noqa: S603 - fixed Pi executable and argv, no shell
                command,
                cwd=workspace,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            ) as process,
            (folder / "events.jsonl").open("rb") as events,
        ):
            while True:
                remaining = limit - (time.monotonic() - started)
                if budget:
                    budget.observe(events)
                if remaining <= 0 or (budget and budget.stopped):
                    timed_out = remaining <= 0
                    os.killpg(process.pid, signal.SIGKILL)
                    code = process.wait()
                    break
                try:
                    code = process.wait(
                        timeout=min(remaining, 0.25) if budget else remaining
                    )
                except subprocess.TimeoutExpired:
                    continue
                break
            if budget:
                budget.observe(events)
                if timed_out:
                    budget.interrupted()
        elapsed = time.monotonic() - started
    return code, elapsed, timed_out


def prepare_trial(root: Path, workspace: Path, trial: Trial) -> str:
    prompt = _prepare(workspace, trial)
    if trial.condition == "chained":
        previous = Trial(MAINTENANCE, trial.stack, trial.replicate)
        source = root / previous.id / "submission"
        # Never silently fall back to the human solution after an unfinished attempt.
        (workspace / "app.py").unlink()
        for path in source.rglob("*.py"):
            if path.is_symlink() or not path.is_file() or path.name == "smoke.py":
                continue
            destination = workspace / path.relative_to(source)
            destination.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(path, destination)
    if trial.condition == "guided":
        prompt += f"\nBefore coding, read the assigned library introduction at {QUICKSTART_PATH}.\n"
    return prompt


def _attempt(
    target: Path,
    root: Path,
    trial: Trial,
    credentials: Path,
    campaign: Campaign,
) -> Report:
    folder = root / trial.id
    folder.mkdir()
    workspace = folder / "submission"
    prompt = prepare_trial(root, workspace, trial)
    quickstart = (
        ASSETS / f"guide-{trial.stack}.md" if trial.condition == "guided" else None
    )
    if trial.condition in (DOCS_BASELINE, DOCS_QUICKSTART):
        prompt += "\nRun the provided `python smoke.py` as a standalone command at least once; add other checks as needed.\n"
    if trial.condition == DOCS_QUICKSTART:
        quickstart = root / "quickstart.md"
        prompt += f"\nBefore coding, read the runnable snekql quickstart at {QUICKSTART_PATH}.\n"
    (folder / "prompt.md").write_text(prompt)
    starter_sha256 = {
        file.relative_to(workspace).as_posix(): _sha256(file)
        for file in sorted(workspace.rglob("*"))
        if file.is_file()
    }
    sandbox = Sandbox(
        target,
        trial.stack,
        workspace,
        quickstart=quickstart,
        strict_export=trial.task in _TYPED,
    )
    pi_files = folder / "pi-host"
    command = isolated_pi(sandbox, pi_files, credentials)
    try:
        code, elapsed, timed_out = _invoke_pi(
            [*command, "--model", campaign.model, "--thinking", THINKING, prompt],
            workspace,
            folder,
            campaign.limit,
            campaign.budget,
        )
    finally:
        shutil.rmtree(pi_files)
    with (folder / "events.jsonl").open("rb") as events:
        usage = measure_usage(events, completed=not timed_out and code == 0)
        events.seek(0)
        activity = measure_activity(events)
    status = "submitted"
    if campaign.budget and campaign.budget.stopped and code:
        status = "budget_stop"
    elif timed_out:
        status = "timeout"
    elif (
        code
        or not usage.settled
        or usage.assistant_error
        or usage.assistant_models != (campaign.model,)
    ):
        status = "infrastructure_error"
    checks = (
        evaluate(sandbox, trial.task, folder / "evaluation-data")
        if status not in ("infrastructure_error", "budget_stop")
        else []
    )
    saved_workspace_pass = bool(checks) and all(check.passed for check in checks)
    report = {
        **asdict(trial),
        "status": status,
        "seconds": elapsed,
        "pi_exit": code,
        "prompt_sha256": _sha256(folder / "prompt.md"),
        "starter_sha256": starter_sha256,
        "usage": asdict(usage),
        "activity": asdict(activity),
        "groups": [asdict(check) for check in checks],
        "saved_workspace_pass": saved_workspace_pass,
        "behavior_pass": status == "submitted" and saved_workspace_pass,
    }
    if trial.task in _TYPED:
        static = (
            _types(trial.task, sandbox, folder / "evaluation-typing") if checks else []
        )
        static_pass = bool(static) and all(check.passed for check in static)
        report.update(
            static_groups=[asdict(check) for check in static],
            static_workspace_pass=static_pass,
            static_on_time_pass=status == "submitted" and static_pass,
        )
    _write_json(folder / "trial.json", report)
    print(
        trial.id,
        status,
        f"{elapsed:.1f}s",
        f"{sum(check.passed for check in checks)}/{len(checks)}",
        usage.cost_usd["total"],
        flush=True,
    )
    return report


def _sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _stage_provenance(target: Path) -> Report:
    def docs_digest(root: Path) -> str:
        files = sorted(path for path in root.rglob("*") if path.is_file())
        manifest = {str(path.relative_to(root)): _sha256(path) for path in files}
        return sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()

    return {
        "driver_sha256": _sha256(ASSETS / "driver.py.txt"),
        "wheel_sha256": {
            file.name: _sha256(file) for file in (target / "wheels").glob("*.whl")
        },
        "installed_distributions": {
            stack: sorted(
                file.name.removesuffix(".dist-info")
                for file in (target / stack).glob("*.dist-info")
            )
            for stack in STACKS
        },
        "offline_docs_sha256": {
            stack: docs_digest(Sandbox(target, stack, target).docs) for stack in STACKS
        },
    }


def _suite_provenance(target: Path, suite: str) -> Report:
    inputs = _stage_provenance(target)
    files = sorted([*ASSETS.glob("*"), *ASSETS.parent.glob("*.py")])
    inputs["evaluator_sha256"] = {
        str(f.relative_to(ASSETS.parent)): _sha256(f) for f in files if f.is_file()
    }
    if set(SUITES[suite]).intersection(_TYPED):
        inputs["checker_sha256"] = _sha256(Path(sys.executable).with_name("ty"))
    return {"inputs": inputs}


def outcome(row: Report) -> str:
    if row["status"] != "submitted":
        return str(row["status"])
    if not row["behavior_pass"]:
        if any(
            "NotImplementedError" in group["detail"] for group in row.get("groups", [])
        ):
            return "stub_observed"
        return "behavior"
    return "pass" if row.get("static_on_time_pass", True) else "typing"


def _summarize_arm(rows: list[Report]) -> Report:
    passes = sum(row["behavior_pass"] for row in rows)
    spends = [row["usage"]["cost_usd"]["total"] for row in rows]
    recorded = [spend for spend in spends if spend is not None]
    cost = (
        sum(recorded)
        if rows
        and len(recorded) == len(rows)
        and all(row["usage"]["complete"] for row in rows)
        else None
    )
    outcomes = Counter(outcome(row) for row in rows)
    successful = [row["seconds"] for row in rows if outcome(row) == "pass"]
    return {
        "outcomes": dict(outcomes),
        "contract_passes": len(successful),
        "estimated_usd_per_contract_pass": cost / len(successful)
        if cost is not None and successful
        else None,
        "median_contract_success_seconds": median(successful) if successful else None,
        "attempts": len(rows),
        "behavior_passes": passes,
        "saved_workspace_passes": sum(row["saved_workspace_pass"] for row in rows),
        "timeouts": sum(row["status"] == "timeout" for row in rows),
        "infrastructure_errors": sum(
            row["status"] == "infrastructure_error" for row in rows
        ),
        "recorded_pi_estimated_usd": sum(recorded) if recorded else None,
        "pi_estimated_usd": cost,
        "estimated_usd_per_behavior_pass": cost / passes
        if cost is not None and passes
        else None,
        "median_seconds": median(row["seconds"] for row in rows) if rows else None,
    }


def _docs_pair_deltas(reports: list[Report]) -> list[Report]:
    pairs: dict[tuple[str, int], dict[str, Report]] = {}
    for row in reports:
        pairs.setdefault((row["task"], row["replicate"]), {})[row["condition"]] = row
    result: list[Report] = []
    for (task, replicate), arms in pairs.items():
        if DOCS_BASELINE not in arms or DOCS_QUICKSTART not in arms:
            continue
        baseline, quickstart = arms[DOCS_BASELINE], arms[DOCS_QUICKSTART]
        baseline_pass, quickstart_pass = (
            baseline["behavior_pass"],
            quickstart["behavior_pass"],
        )
        valid = all(row["status"] != "infrastructure_error" for row in arms.values())
        base_cost, guide_cost = (
            row["usage"]["cost_usd"]["total"] if row["usage"]["complete"] else None
            for row in (baseline, quickstart)
        )
        result.append(
            {
                "task": task,
                "replicate": replicate,
                "on_time_pass_delta": int(quickstart_pass) - int(baseline_pass)
                if valid
                else None,
                "elapsed_delta_seconds_both_passed": quickstart["seconds"]
                - baseline["seconds"]
                if baseline_pass and quickstart_pass
                else None,
                "pi_estimated_usd_delta": guide_cost - base_cost
                if valid and guide_cost is not None and base_cost is not None
                else None,
            }
        )
    return result


def summarize(reports: list[Report], *, replicates: int = REPLICATES) -> Report:
    docs_experiment = any(
        row.get("condition") in (DOCS_BASELINE, DOCS_QUICKSTART) for row in reports
    )
    key, arms = (
        ("condition", (DOCS_BASELINE, DOCS_QUICKSTART))
        if docs_experiment
        else ("stack", STACKS)
    )
    by_arm = {}
    by_task: dict[str, dict[str, Report]] = {}
    extremes = {}
    tasks = tuple(dict.fromkeys(row["task"] for row in reports))
    for arm in arms:
        arm_rows = [row for row in reports if row[key] == arm]
        by_arm[arm] = _summarize_arm(arm_rows)
        for task in tasks:
            rows = [row for row in arm_rows if row["task"] == task]
            by_task.setdefault(task, {})[arm] = _summarize_arm(rows)
            if len(rows) == replicates and all(
                row["status"] == "submitted" for row in rows
            ):
                passes = by_task[task][arm]["contract_passes"]
                if passes in (0, replicates):
                    extremes[f"{task}/{arm}"] = (
                        "ceiling candidate" if passes else "floor candidate"
                    )
    result = {f"by_{key}": by_arm, "by_task": by_task, "calibration_flags": extremes}
    if docs_experiment:
        result["docs_pairs"] = _docs_pair_deltas(reports)
    return result


@dataclass(frozen=True)
class Campaign:
    limit: float
    jobs: int
    suite: str
    model: str
    seed: int = SEED
    replicates: int = REPLICATES
    quickstart: Path | None = None
    plan_only: bool = False
    budget: CalibrationBudget | None = None


def pilot(target: Path, output: Path, credentials: Path, campaign: Campaign) -> None:
    output.mkdir(mode=0o700)
    trials = schedule(
        campaign.seed,
        SUITES[campaign.suite],
        replicates=campaign.replicates,
        docs_experiment=campaign.quickstart is not None,
    )
    guide_sha256 = None
    if campaign.quickstart is not None:
        frozen_guide = output / "quickstart.md"
        shutil.copyfile(campaign.quickstart, frozen_guide)
        guide_sha256 = _sha256(frozen_guide)
    _write_json(
        output / "manifest.json",
        {
            "model": campaign.model,
            "thinking": THINKING,
            "retry": False,
            "limit_seconds": campaign.limit,
            "schedule_seed": campaign.seed,
            "replicates_per_arm": campaign.replicates,
            "quickstart_sha256": guide_sha256,
            "plan_only": campaign.plan_only,
            "suite": campaign.suite,
            "pi": run(
                ["pi", "--version"], capture_output=True, text=True
            ).stdout.strip(),
            "python": sys.version,
            "sqlite": sqlite3.sqlite_version,
            "revision": run(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
            ).stdout.strip(),
            "schedule": [{**asdict(trial), "id": trial.id} for trial in trials],
            "parallel_pairs": campaign.jobs,
            **_suite_provenance(target, campaign.suite),
        },
    )
    if campaign.plan_only:
        return

    def paired(first: Trial, second: Trial) -> list[tuple[str, Report]]:
        return [
            (trial.id, _attempt(target, output, trial, credentials, campaign))
            for trial in (first, second)
        ]

    completed: dict[str, Report] = {}
    with ThreadPoolExecutor(max_workers=campaign.jobs) as pool:
        pairs = [
            pool.submit(paired, a, b)
            for a, b in zip(trials[::2], trials[1::2], strict=True)
        ]
        for pair in as_completed(pairs):
            completed.update(pair.result())
            reports = [completed[trial.id] for trial in trials if trial.id in completed]
            _write_json(
                output / "results.json",
                {
                    "summary": summarize(reports, replicates=campaign.replicates),
                    "trials": reports,
                },
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage")
    staging.add_argument("target", type=Path)
    staging.add_argument("--sqlalchemy-docs", type=Path, required=True)
    checking = commands.add_parser("selfcheck")
    checking.add_argument("target", type=Path)
    checking.add_argument("--suite", choices=SUITES, default="pilot")
    running = commands.add_parser("run")
    running.add_argument("target", type=Path)
    running.add_argument("output", type=Path)
    running.add_argument("--suite", choices=SUITES, default="pilot")
    running.add_argument("--limit-seconds", type=float, default=DEFAULT_LIMIT)
    running.add_argument("--model", default=MODEL, help="Pi provider/model ID")
    running.add_argument("--replicates", type=int, default=REPLICATES)
    running.add_argument("--seed", type=int, default=SEED)
    running.add_argument(
        "--docs-experiment",
        type=Path,
        help="pair standard snekql docs with the same docs plus this guide",
    )
    running.add_argument(
        "--plan-only",
        action="store_true",
        help="freeze the schedule, without starting agent sessions",
    )
    running.add_argument(
        "--jobs",
        type=int,
        choices=range(1, 4),
        default=1,
        help="parallel matched pairs; arms within a pair remain serial",
    )
    running.add_argument(
        "--credentials",
        type=Path,
        default=Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home() / ".pi/agent")),
    )
    args = parser.parse_args()
    target = args.target.resolve()
    if args.command == "stage":
        stage(target, args.sqlalchemy_docs.resolve())
    elif args.command == "selfcheck":
        selfcheck(target, SUITES[args.suite])
    else:
        if not 0 < args.limit_seconds <= MAX_LIMIT:
            parser.error("--limit-seconds must be positive and no more than 3600")
        if not 1 <= args.replicates <= MAX_REPLICATES:
            parser.error(f"--replicates must be between 1 and {MAX_REPLICATES}")
        if "/" not in args.model:
            parser.error("--model must be a Pi provider/model ID")
        quickstart = args.docs_experiment.resolve() if args.docs_experiment else None
        if quickstart is not None and not quickstart.is_file():
            parser.error("--docs-experiment must point to a readable guide file")
        pilot(
            target,
            args.output.resolve(),
            args.credentials.resolve(),
            Campaign(
                args.limit_seconds,
                args.jobs,
                args.suite,
                args.model,
                args.seed,
                args.replicates,
                quickstart,
                args.plan_only,
            ),
        )


if __name__ == "__main__":
    main()
