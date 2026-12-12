"""Issue #617: fixed SQLite v2 calibration. No provider calls without --execute."""

import argparse
import json
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from pathlib import Path

from benchmarks.agent_eval import hold_maintenance, legacy_join
from benchmarks.agent_eval.environment import ROOT, run
from benchmarks.agent_eval.pilot import (
    DEFAULT_LIMIT,
    MAINTENANCE,
    MODEL,
    SEED,
    SUITES,
    THINKING,
    Campaign,
    Report,
    Trial,
    _attempt,
    _suite_provenance,
    _write_json,
    schedule,
    summarize,
)
from benchmarks.agent_eval.usage import CalibrationBudget

SUITE = "sqlite-v2"
MODELS = {"terra": MODEL, "sol": "openai/gpt-6.2-sol"}
JOBS = 3
REPEATS = 2
MAX_USD = 25.0


def calibration_blocks() -> list[list[Trial]]:
    """Keep serial arms together; only transfer code within a maintenance block."""
    trials = schedule(SEED, SUITES[SUITE], replicates=REPEATS)
    blocks = []
    for first, second in zip(trials[::2], trials[1::2], strict=True):
        block = [first, second]
        if first.task == MAINTENANCE:
            block += [
                replace(t, task=hold_maintenance.NEXT, condition="chained")
                for t in (second, first)
            ]
        if first.task == legacy_join.TASK:
            guided = [replace(t, condition="guided") for t in (second, first)]
            block = guided + block if first.replicate == 1 else block + guided
        blocks.append(block)
    return blocks


def _summary(rows: list[Report]) -> Report:
    return {
        condition: summarize(
            [r for r in rows if r["condition"] == condition], replicates=REPEATS
        )
        for condition in sorted({r["condition"] for r in rows})
    }


def _pair_block(
    campaign: Campaign, trials: list[Trial], paths: tuple[Path, Path, Path]
) -> None:
    target, output, credentials = paths
    budget = campaign.budget
    if budget is None:
        msg = "Missing shared calibration budget"
        raise ValueError(msg)
    for trial in trials:
        if budget.stopped:
            return
        row = _attempt(target, output, trial, credentials, campaign)
        if row["status"] == "infrastructure_error" or (
            row["status"] == "submitted" and not row["usage"]["complete"]
        ):
            budget.stopped = True
            return


def calibrate(
    target: Path, output: Path, credentials: Path, *, execute: bool, limit: float
) -> None:
    blocks = calibration_blocks()
    budget = CalibrationBudget(limit=limit, jobs=JOBS)
    output.mkdir(mode=0o700)
    inputs = _suite_provenance(target, SUITE)
    manifest = {
        "suite": SUITE,
        "models": MODELS,
        "thinking": THINKING,
        "retry": False,
        "limit_seconds": DEFAULT_LIMIT,
        "schedule_seed": SEED,
        "replicates_per_arm": REPEATS,
        "max_estimated_usd": limit,
        "reserve_per_worker_usd": budget.reserve,
        "parallel_blocks": JOBS,
        "plan_only": not execute,
        "pi": run(["pi", "--version"], capture_output=True, text=True).stdout.strip(),
        "python": sys.version,
        "sqlite": sqlite3.sqlite_version,
        "revision": run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
        ).stdout.strip(),
        "blocks": [[{**asdict(t), "id": t.id} for t in block] for block in blocks],
        **inputs,
    }
    _write_json(output / "manifest.json", manifest)
    if not execute:
        return
    for name in MODELS:
        (output / name).mkdir()
    with ThreadPoolExecutor(max_workers=JOBS) as pool:
        jobs = [
            pool.submit(
                _pair_block,
                Campaign(
                    DEFAULT_LIMIT, JOBS, SUITE, model, replicates=REPEATS, budget=budget
                ),
                block,
                (target, output / name, credentials),
            )
            for block in blocks
            for name, model in MODELS.items()
        ]
        for job in as_completed(jobs):
            try:
                job.result()
            except BaseException:
                budget.stopped = True
                raise
    for name in MODELS:
        folder = output / name
        paths = [folder / t.id / "trial.json" for block in blocks for t in block]
        rows = [json.loads(path.read_text()) for path in paths if path.is_file()]
        _write_json(
            folder / "results.json", {"summary": _summary(rows), "trials": rows}
        )
    print(
        f"Combined Pi estimate recorded: ${budget.spent:.7f}; stopped={budget.stopped}"
    )
    if budget.stopped:
        msg = "Calibration stopped early; inspect raw trials before spending more."
        raise SystemExit(msg)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--execute", action="store_true", help="Start paid Terra and Sol trials"
    )
    parser.add_argument("--max-usd", type=float, default=MAX_USD)
    args = parser.parse_args()
    if not JOBS * CalibrationBudget.reserve < args.max_usd <= MAX_USD:
        parser.error("Budget must exceed the in-flight reserve and be at most $25")
    credentials = Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home() / ".pi/agent"))
    calibrate(
        args.target.resolve(),
        args.output.resolve(),
        credentials.resolve(),
        execute=args.execute,
        limit=args.max_usd,
    )


if __name__ == "__main__":
    main()
