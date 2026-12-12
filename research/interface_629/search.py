"""Finite #629 experiments. Run from this research checkout; defaults to plan only."""

# ruff: noqa: SLF001 - deliberately reuse the frozen pilot's private sandbox and grader seams.
import argparse
import fcntl
import json
import math
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from functools import partial
from pathlib import Path

from benchmarks.agent_eval import pilot
from benchmarks.agent_eval.activity import measure_activity
from benchmarks.agent_eval.environment import Sandbox, isolated_pi
from benchmarks.agent_eval.usage import CalibrationBudget, measure_usage
from research.interface_629 import holdout

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STORE = ROOT / ".git" / "search-629"
BASE = ROOT / ".git" / "v2-stage"
ARMS = ("current", "candidate", "sqlalchemy")
LIMIT = 50.0
JOBS = 3
MODELS = {"terra": "openai/gpt-6.1-terra", "sol": "openai/gpt-6.2-sol"}
DEV = ("legacy_join", "reconciliation_export")
type Slot = tuple[str, int, str]


def remaining(root: Path) -> float:
    """All previous phases charge the same ledger. A missing final report blocks resumption."""
    left = LIMIT
    for phase in root.iterdir():
        if not phase.is_dir():
            continue
        for folder in phase.iterdir():
            if not folder.is_dir():
                continue
            report = folder / "trial.json"
            if not report.is_file():
                msg = f"Unsettled slot: {folder}"
                raise ValueError(msg)
            row = json.loads(report.read_text())
            price = row["usage"]["cost_usd"]["total"]
            if (
                type(price) not in (int, float)
                or not math.isfinite(price)
                or price <= 0
            ):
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


def prepare(workspace: Path, slot: Slot) -> str:
    task, rep, arm = slot
    stack = "sqlalchemy" if arm == "sqlalchemy" else "snekql"
    trial = pilot.Trial(task, stack, rep)
    if task in holdout.TASKS:
        name = "snekql" if stack == "snekql" else "async SQLAlchemy Core"
        prompt = (
            holdout.prepare(workspace, task, stack)
            + f"\nYour assigned stack is {name}. Work order restrictions take precedence over the general reference. See STARTER.md.\n"
        )
    else:
        prompt = pilot.prepare_trial(workspace.parent, workspace, trial)
    version = {"screen": "", "scope": "v2-"}.get(workspace.parents[1].name, "v3-")
    if task == pilot.MAINTENANCE and arm == "candidate":
        app = workspace / "app.py"
        source = app.read_text()
        prefix, rest = source.split("class Hold[", 1)
        suffix = rest[rest.index("async def release_selected") :]
        prefix = prefix.replace(
            "from pathlib import Path\nfrom typing import ClassVar\n", ""
        )
        app.write_text(
            prefix + (HERE / "maintenance.py.txt").read_text() + "\n\n" + suffix
        )
    note = (HERE / f"{version}{arm}.md.txt").read_text()
    if version:
        prompt += (
            "\nCheck your implementation as well as the public interface; avoid Any, casts or typing suppressions. "
            "Run `ty check --extra-search-path /packages --extra-search-path /export-contract app.py`.\n"
        )
    (workspace / "STARTER.md").write_text(note)
    return prompt + "\nLibrary quick reference (also in STARTER.md):\n" + note


def attempt(
    stage: Path, folder: Path, slot: Slot, model: str, budget: CalibrationBudget
) -> str:
    task, rep, arm = slot
    stack = "sqlalchemy" if arm == "sqlalchemy" else "snekql"
    folder.mkdir()
    workspace = folder / "submission"
    prompt = prepare(workspace, slot)
    (folder / "prompt.md").write_text(prompt)
    initial = {
        str(f.relative_to(workspace)): pilot._sha256(f)
        for f in workspace.rglob("*")
        if f.is_file()
    }
    sandbox = Sandbox(stage, stack, workspace, strict_export=True)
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
    ):
        status = "infrastructure_error"
    checks, static = [], []
    if status in {"submitted", "timeout"}:
        data = folder / "evaluation-data"
        if task in holdout.TASKS:
            data.mkdir()
            checks = holdout.evaluate(
                partial(pilot._capture_call, sandbox, data), data, task
            )
            static = holdout.evaluate_types(sandbox, data, task)
        else:
            checks = pilot.evaluate(sandbox, task, data)
            if task in DEV:
                static = pilot._types(task, sandbox, folder / "evaluation-typing")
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
        and (task in (pilot.MAINTENANCE, "blind_b") or bool(static))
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
    parser.add_argument(
        "phase", choices=["screen", "scope", "fields", "confirm", "sol"]
    )
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    model = MODELS["sol" if args.phase == "sol" else "terra"]
    jobs = JOBS
    tasks = (*DEV, pilot.MAINTENANCE) if args.phase == "fields" else DEV
    confirmation = args.phase in ("confirm", "sol")
    if confirmation:
        tasks = holdout.TASKS
    slots = schedule(tasks, 2 if args.phase in ("screen", "sol") else 3)
    stage = {"screen": "stage", "scope": "scope"}.get(args.phase, "fields")
    candidate = ROOT / ".git" / f"629-{stage}"
    STORE.mkdir(exist_ok=True, mode=0o700)
    with (STORE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        left = remaining(STORE)
        budget = CalibrationBudget(limit=left, jobs=jobs)
        if budget.stopped:
            msg = "Insufficient reserve"
            raise ValueError(msg)
        path = STORE / args.phase
        manifest = {
            "slots": slots,
            "model": model,
            "jobs": jobs,
            "limit": 240,
            "thinking": "low",
            "remaining": left,
            "revision": subprocess.check_output(
                ["/usr/bin/git", "rev-parse", "HEAD"], text=True
            ).strip(),
            "baseline": pilot._suite_provenance(BASE, "sqlite-v2"),
            "candidate": pilot._stage_provenance(candidate),
            "files": {p.name: pilot._sha256(p) for p in HERE.iterdir() if p.is_file()},
        }
        if confirmation:
            frozen = json.loads((HERE / "results/fields/manifest.json").read_text())
            if any(
                manifest[key] != frozen[key] for key in ("baseline", "candidate")
            ) or any(
                pilot._sha256(HERE / f"v3-{arm}.md.txt")
                != frozen["files"][f"v3-{arm}.md"]
                for arm in ARMS
            ):
                msg = "assessment stage or card changed since selection"
                raise ValueError(msg)
            manifest["holdout_sha256"] = {
                p.name: pilot._sha256(p)
                for p in (HERE / "holdout").iterdir()
                if p.is_file()
            }
        if not args.execute:
            print(json.dumps(manifest, indent=2))
            return
        path.mkdir()
        pilot._write_json(path / "manifest.json", manifest)
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for i in range(0, len(slots), jobs):
                if budget.stopped:
                    break
                futures = [
                    pool.submit(
                        attempt,
                        candidate if s[2] == "candidate" else BASE,
                        path / "{}-{}-{}".format(*s),
                        s,
                        model,
                        budget,
                    )
                    for s in slots[i : i + jobs]
                ]
                statuses = [f.result() for f in futures]
                if any(s not in {"submitted", "timeout"} for s in statuses):
                    break
        print("Observed USD:", budget.spent)


if __name__ == "__main__":
    run()
