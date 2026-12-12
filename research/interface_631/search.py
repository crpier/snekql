"""Finite #631 experiments using the #629 participant protocol; plan-only by default."""

# ruff: noqa: SLF001 - reuse the original pilot's private sandbox and evaluator seams.
import argparse
import fcntl
import json
import math
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from functools import partial
from importlib import import_module
from pathlib import Path
from types import ModuleType

from benchmarks.agent_eval import pilot
from benchmarks.agent_eval.activity import measure_activity
from benchmarks.agent_eval.environment import Sandbox, isolated_pi
from benchmarks.agent_eval.usage import CalibrationBudget, measure_usage
from research.interface_631 import development

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STORE = ROOT / ".git" / "search-631"
BASE = ROOT / ".git" / "v2-stage"
CANDIDATE = ROOT / ".git" / "631-stage"
ARMS = ("current", "guided", "candidate", "sqlalchemy")
# $0.9565734 recorded in #629 plus one overload at the full $4 reserve, rounded up.
LIMIT = 50.0 - 5.0
JOBS = 4
MODELS = {"terra": "openai/gpt-6.1-terra", "sol": "openai/gpt-6.2-sol"}
type Slot = tuple[str, int, str]


def remaining(root: Path) -> float:
    """One ledger across phases. An unknown price or interrupted grade blocks continuation."""
    left = LIMIT
    for folder in root.glob("*/*"):
        if not folder.is_dir():
            continue
        report = folder / "trial.json"
        if not report.is_file():
            msg = f"Unsettled slot: {folder}"
            raise ValueError(msg)
        row = json.loads(report.read_text())
        price = row["usage"]["cost_usd"]["total"]
        if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
            msg = f"Missing or damaged price: {report}"
            raise ValueError(msg)
        left -= float(price)
        if not row["usage"]["complete"] or row["status"] != "submitted":
            left -= CalibrationBudget.reserve
    return left


def schedule(tasks: tuple[str, ...], repeats: int) -> list[Slot]:
    slots: list[Slot] = []
    for i in range(repeats):
        for j, task in enumerate(tasks):
            offset = (i + j) % len(ARMS)
            slots.extend((task, i + 1, arm) for arm in ARMS[offset:] + ARMS[:offset])
    return slots


def suite(task: str) -> ModuleType:
    if task in development.TASKS:
        return development
    return import_module("research.interface_631.blind")


def prepare(workspace: Path, slot: Slot) -> str:
    task, _, arm = slot
    stack = "sqlalchemy" if arm == "sqlalchemy" else "snekql"
    name = "snekql" if stack == "snekql" else "async SQLAlchemy"
    prompt = (
        str(suite(task).prepare(workspace, task, stack))
        + f"\nYour assigned stack is {name}. Work order restrictions take precedence over the reference. See STARTER.md.\n"
    )
    prompt += (
        "\nCheck your implementation as well as the public interface; avoid Any, casts or typing suppressions. "
        "Run `ty check --extra-search-path /packages --extra-search-path /export-contract app.py`.\n"
    )
    if arm == "current":
        note = (HERE / "current.md.txt").read_text()
    else:
        shutil.copyfile(HERE / f"{arm}.py.txt", workspace / "guide.py")
        shutil.copyfile(HERE / "demo.py.txt", workspace / "demo.py")
        note = "Optional example: run `python demo.py` on a disposable fixture. Never import or modify the example. Offline docs at /docs. "
        if arm != "sqlalchemy":
            note += "Model only columns you use. `tx.fetch_one` requires exactly one row. Catch q.ExecutionError outside the transaction for database failures. "
            if arm == "candidate":
                note += "Use Table.insert, not the constructor. Existing Model syntax in /docs also works. "
        else:
            note += "Map only columns you use. `result.one()` requires exactly one row. Catch sqlalchemy.exc.SQLAlchemyError outside the transaction for database failures. "
        note += "\n```python\n" + (workspace / "guide.py").read_text() + "```\n"
    (workspace / "STARTER.md").write_text(note)
    return prompt + "\nLibrary quick reference (also in STARTER.md):\n" + note


def attempt(path: Path, slot: Slot, model: str, budget: CalibrationBudget) -> str:
    task, rep, arm = slot
    stack = "sqlalchemy" if arm == "sqlalchemy" else "snekql"
    folder = path / "{}-{}-{}".format(*slot)
    folder.mkdir()
    workspace = folder / "submission"
    prompt = prepare(workspace, slot)
    (folder / "prompt.md").write_text(prompt)
    initial = {
        str(f.relative_to(workspace)): pilot._sha256(f)
        for f in workspace.rglob("*")
        if f.is_file()
    }
    sandbox = Sandbox(
        CANDIDATE if arm == "candidate" else BASE, stack, workspace, strict_export=True
    )
    host = folder / "pi-host"
    command = isolated_pi(sandbox, host, Path.home() / ".pi" / "agent")
    try:
        code, elapsed, timeout = pilot._invoke_pi(
            [*command, "--model", model, "--thinking", "low", prompt],
            workspace,
            folder,
            240,
            budget,
        )
    finally:
        shutil.rmtree(host)
    with (folder / "events.jsonl").open("rb") as events:
        usage = measure_usage(events, completed=not timeout and code == 0)
        events.seek(0)
        activity = measure_activity(events)
    status = "submitted"
    if timeout:
        status = "timeout"
    elif budget.stopped and code:
        status = "budget_stop"
    elif (
        code
        or not usage.complete
        or usage.assistant_error
        or not usage.settled
        or usage.assistant_models != (model,)
        or not usage.cost_usd["total"]
    ):
        status = "infrastructure_error"
    checks, static = [], []
    if status in {"submitted", "timeout"}:
        data = folder / "evaluation-data"
        data.mkdir()
        checks = suite(task).evaluate(
            partial(pilot._capture_call, sandbox, data), data, task
        )
        static = suite(task).evaluate_types(sandbox, data, task)
    row = {
        "task": task,
        "replicate": rep,
        "arm": arm,
        "status": status,
        "pi_exit": code,
        "seconds": elapsed,
        "prompt_sha256": pilot._sha256(folder / "prompt.md"),
        "starter_sha256": initial,
        "groups": list(map(asdict, checks)),
        "static_groups": list(map(asdict, static)),
        "behavior_pass": status == "submitted"
        and bool(checks)
        and all(c.passed for c in checks),
        "static_on_time_pass": status == "submitted"
        and (task == "blind_b" or bool(static))
        and all(c.passed for c in static),
        "activity": asdict(activity),
        "usage": asdict(usage),
    }
    pilot._write_json(folder / "trial.json", row)
    print(
        folder.name,
        pilot.outcome(row),
        round(elapsed, 1),
        usage.cost_usd["total"],
        flush=True,
    )
    return status


def run() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["development", "confirm", "sol"])
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    model = MODELS["sol" if args.phase == "sol" else "terra"]
    confirmation = args.phase != "development"
    tasks = (
        import_module("research.interface_631.blind").TASKS
        if confirmation
        else development.TASKS
    )
    slots = schedule(tasks, 3 if args.phase == "confirm" else 2)
    STORE.mkdir(exist_ok=True, mode=0o700)
    with (STORE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        left = remaining(STORE)
        budget = CalibrationBudget(limit=left, jobs=JOBS)
        if budget.stopped:
            msg = "Insufficient reserve"
            raise ValueError(msg)
        path = STORE / args.phase
        suite_path = HERE / ("blind" if confirmation else "development")
        manifest = {
            "slots": slots,
            "model": model,
            "jobs": JOBS,
            "limit": 240,
            "thinking": "low",
            "remaining": left,
            "revision": subprocess.check_output(
                ["/usr/bin/git", "rev-parse", "HEAD"], text=True
            ).strip(),
            "baseline": pilot._suite_provenance(BASE, "sqlite-v2"),
            "candidate": pilot._stage_provenance(CANDIDATE),
            "files": {p.name: pilot._sha256(p) for p in HERE.iterdir() if p.is_file()},
            "task_files": {
                p.name: pilot._sha256(p) for p in suite_path.iterdir() if p.is_file()
            },
        }
        if confirmation:
            frozen = json.loads(
                (HERE / "results/development/manifest.json").read_text()
            )
            if any(
                manifest[key] != frozen[key] for key in ("baseline", "candidate")
            ) or any(
                pilot._sha256(HERE / file) != digest
                for file, digest in frozen["files"].items()
                if file.endswith(".txt")
            ):
                msg = "assessment stage or guide changed since selection"
                raise ValueError(msg)
        if not args.execute:
            print(json.dumps(manifest, indent=2))
            return
        path.mkdir()
        pilot._write_json(path / "manifest.json", manifest)
        with ThreadPoolExecutor(max_workers=JOBS) as pool:
            for i in range(0, len(slots), JOBS):
                if budget.stopped:
                    break
                futures = [
                    pool.submit(attempt, path, slot, model, budget)
                    for slot in slots[i : i + JOBS]
                ]
                statuses = [f.result() for f in futures]
                if any(s not in {"submitted", "timeout"} for s in statuses):
                    break
        print("Observed USD:", budget.spent)


if __name__ == "__main__":
    run()
