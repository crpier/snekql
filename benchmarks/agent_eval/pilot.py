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
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any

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
    ROOT,
    STACKS,
    TASKS,
    Sandbox,
    isolated_pi,
    run,
    stage,
    stage_workspace,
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
from benchmarks.agent_eval.status_upgrade import (
    TASK as STATUS_UPGRADE,
)
from benchmarks.agent_eval.status_upgrade import (
    evaluate_status_upgrade,
    install_reference,
    stage_status_workspace,
)
from benchmarks.agent_eval.usage import measure_usage

MODEL = "openai/gpt-6.1-terra"
THINKING = "low"
DEFAULT_LIMIT = 240
MAX_LIMIT = 3600
REPLICATES = 3
SEED = 617
SUITES = {
    "pilot": TASKS,
    "hard": (STATUS_UPGRADE,),
    "greenfield": (ALLOCATION_LEDGER,),
    "greenfield-scale": (ALLOCATION_SCALE,),
    "greenfield-skew": (ALLOCATION_SKEW,),
}
_SCALED_TASKS = (ALLOCATION_SCALE, ALLOCATION_SKEW)
_LEDGER_TASKS = (ALLOCATION_LEDGER, *_SCALED_TASKS)
_WRITER_START_DELAY_SECONDS = 0.65
type Report = dict[str, Any]


@dataclass(frozen=True)
class Trial:
    task: str
    stack: str
    replicate: int

    @property
    def id(self) -> str:
        return f"{self.task}-{self.replicate}-{self.stack}"


def schedule(seed: int, tasks: tuple[str, ...] = TASKS) -> list[Trial]:
    randomizer = random.Random(seed)
    pairs = [
        (task, replicate) for task in tasks for replicate in range(1, REPLICATES + 1)
    ]
    randomizer.shuffle(pairs)
    trials: list[Trial] = []
    for task, replicate in pairs:
        arms = list(STACKS)
        randomizer.shuffle(arms)
        trials.extend(Trial(task, stack, replicate) for stack in arms)
    if (
        tasks in ((ALLOCATION_SCALE,), (ALLOCATION_SKEW,))
        and len({trial.stack for trial in trials[::2]}) == 1
    ):
        middle = len(trials) // 4 * 2
        trials[middle : middle + 2] = reversed(trials[middle : middle + 2])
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
    if task == STATUS_UPGRADE:
        return evaluate_status_upgrade(client, data)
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
    if trial.task in _SCALED_TASKS:
        return stage_scale_workspace(
            workspace, trial.stack, skewed=trial.task == ALLOCATION_SKEW
        )
    if trial.task == STATUS_UPGRADE:
        return stage_status_workspace(workspace, trial.stack)
    return stage_workspace(workspace, trial.task, trial.stack)


def _reference(workspace: Path, trial: Trial, *, mutant: bool) -> None:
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
                for mutant in (False, True):
                    trial = Trial(task, stack, 1)
                    name = f"{task}-{stack}-{'mutant' if mutant else 'reference'}"
                    workspace = folder / name
                    _prepare(workspace, trial)
                    _reference(workspace, trial, mutant=mutant)
                    # A valid submission may log on stdout, including at import time.
                    with (workspace / "app.py").open("a") as source:
                        source.write('\nprint("application log")\n')
                    checks = evaluate(
                        Sandbox(target, stack, workspace), task, folder / f"{name}-db"
                    )
                    print(
                        name, [(case.name, case.passed) for case in checks], flush=True
                    )
                    expected = expected_mutant_failures[task]
                    failed = {case.name for case in checks if not case.passed}
                    if (not mutant and failed) or (mutant and failed != expected):
                        message = f"Unexpected evaluator outcome: {name}: {checks}"
                        raise ValueError(message)


def _invoke_pi(
    command: list[str], workspace: Path, folder: Path, limit: float
) -> tuple[int, float, bool]:
    timed_out = False
    with (
        (folder / "events.jsonl").open("wb") as out,
        (folder / "pi.stderr").open("wb") as err,
    ):
        started = time.monotonic()
        with subprocess.Popen(  # noqa: S603 - fixed Pi executable and argv, no shell
            command,
            cwd=workspace,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        ) as process:
            try:
                code = process.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(process.pid, signal.SIGKILL)
                code = process.wait()
        elapsed = time.monotonic() - started
    return code, elapsed, timed_out


def _attempt(
    target: Path, root: Path, trial: Trial, credentials: Path, limit: float
) -> Report:
    folder = root / trial.id
    folder.mkdir()
    workspace = folder / "submission"
    prompt = _prepare(workspace, trial)
    (folder / "prompt.md").write_text(prompt)
    sandbox = Sandbox(target, trial.stack, workspace)
    pi_files = folder / "pi-host"
    command = isolated_pi(sandbox, pi_files, credentials)
    try:
        code, elapsed, timed_out = _invoke_pi(
            [*command, "--model", MODEL, "--thinking", THINKING, prompt],
            workspace,
            folder,
            limit,
        )
    finally:
        shutil.rmtree(pi_files)
    with (folder / "events.jsonl").open("rb") as events:
        usage = measure_usage(events, completed=not timed_out and code == 0)
    status = "submitted"
    if timed_out:
        status = "timeout"
    elif (
        code
        or not usage.settled
        or usage.assistant_error
        or usage.assistant_models != (MODEL,)
    ):
        status = "infrastructure_error"
    checks = (
        evaluate(sandbox, trial.task, folder / "evaluation-data")
        if status != "infrastructure_error"
        else []
    )
    report = {
        **asdict(trial),
        "status": status,
        "seconds": elapsed,
        "pi_exit": code,
        "usage": asdict(usage),
        "groups": [asdict(check) for check in checks],
        "behavior_pass": status == "submitted" and all(c.passed for c in checks),
    }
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


def summarize(reports: list[Report]) -> Report:
    by_stack = {}
    for stack in STACKS:
        rows = [report for report in reports if report["stack"] == stack]
        passes = sum(row["behavior_pass"] for row in rows)
        spends = [row["usage"]["cost_usd"]["total"] for row in rows]
        cost = (
            sum(spends)
            if rows
            and None not in spends
            and all(row["usage"]["complete"] for row in rows)
            else None
        )
        by_stack[stack] = {
            "attempts": len(rows),
            "behavior_passes": passes,
            "pi_estimated_usd": cost,
            "estimated_usd_per_behavior_pass": cost / passes
            if cost is not None and passes
            else None,
            "median_seconds": median(row["seconds"] for row in rows) if rows else None,
        }
    extremes = {}
    for task in dict.fromkeys(row["task"] for row in reports):
        for stack in STACKS:
            rows = [
                row for row in reports if row["task"] == task and row["stack"] == stack
            ]
            if len(rows) == REPLICATES and all(
                row["status"] == "submitted" for row in rows
            ):
                passes = sum(row["behavior_pass"] for row in rows)
                if passes in (0, REPLICATES):
                    extremes[f"{task}/{stack}"] = (
                        "ceiling candidate" if passes else "floor candidate"
                    )
    return {"by_stack": by_stack, "calibration_flags": extremes}


@dataclass(frozen=True)
class Campaign:
    limit: float
    jobs: int
    suite: str


def pilot(target: Path, output: Path, credentials: Path, campaign: Campaign) -> None:
    output.mkdir(mode=0o700)
    trials = schedule(SEED, SUITES[campaign.suite])
    _write_json(
        output / "manifest.json",
        {
            "model": MODEL,
            "thinking": THINKING,
            "retry": False,
            "limit_seconds": campaign.limit,
            "schedule_seed": SEED,
            "suite": campaign.suite,
            "pi": run(
                ["pi", "--version"], capture_output=True, text=True
            ).stdout.strip(),
            "python": sys.version,
            "sqlite": sqlite3.sqlite_version,
            "revision": run(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
            ).stdout.strip(),
            "schedule": [asdict(trial) for trial in trials],
            "parallel_pairs": campaign.jobs,
        },
    )

    def paired(first: Trial, second: Trial) -> list[Report]:
        return [
            _attempt(target, output, trial, credentials, campaign.limit)
            for trial in (first, second)
        ]

    completed: dict[tuple[str, str, int], Report] = {}
    with ThreadPoolExecutor(max_workers=campaign.jobs) as pool:
        pairs = [
            pool.submit(paired, a, b)
            for a, b in zip(trials[::2], trials[1::2], strict=True)
        ]
        for pair in as_completed(pairs):
            for report in pair.result():
                completed[report["task"], report["stack"], report["replicate"]] = report
            keys = [(trial.task, trial.stack, trial.replicate) for trial in trials]
            reports = [completed[key] for key in keys if key in completed]
            _write_json(
                output / "results.json",
                {"summary": summarize(reports), "trials": reports},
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
        pilot(
            target,
            args.output.resolve(),
            args.credentials.resolve(),
            Campaign(args.limit_seconds, args.jobs, args.suite),
        )


if __name__ == "__main__":
    main()
