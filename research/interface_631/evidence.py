"""Export only aggregate and allowlisted per-slot measurements from private runs."""

import json
import re
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import median
from typing import Any

from benchmarks.agent_eval import pilot
from research.interface_631.search import ARMS, HERE, STORE

type Report = dict[str, Any]


def summarize(rows: list[Report]) -> Report:
    passed = [r for r in rows if r["outcome"] == "pass"]
    clean = [r for r in passed if r["implementation_clean"]]
    prices = [r["usage"]["cost_usd"]["total"] for r in rows]
    complete = all(r["usage"]["complete"] for r in rows) and all(
        p is not None and p > 0 for p in prices
    )
    observed = sum(p for p in prices if p is not None)
    return {
        "attempted": len(rows),
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "passes": len(passed),
        "implementation_clean_passes": len(clean),
        "observed_usd": round(observed, 9),
        "complete": complete,
        "cost_per_pass": round(observed / len(passed), 9)
        if complete and passed
        else None,
        "cost_per_clean_pass": round(observed / len(clean), 9)
        if complete and clean
        else None,
        "median_pass_seconds": median(r["seconds"] for r in passed) if passed else None,
        "tokens": dict(
            sum((Counter(r["usage"].get("tokens", {})) for r in rows), Counter())
        ),
    }


def sanitized(path: Path) -> Report:
    row = json.loads(path.read_text())
    folder = path.parent
    row["outcome"] = pilot.outcome(row)
    for key in ("groups", "static_groups"):
        row[key] = {check["name"]: check["passed"] for check in row[key]}
    if (folder / "history.json").exists():
        row["history_replay"] = json.loads((folder / "history.json").read_text())
    if (folder / "trace.json").exists():
        row["transaction_replay"] = json.loads((folder / "trace.json").read_text())
    row["implementation_clean"] = None
    if row["status"] == "submitted":
        diagnostics = json.loads((folder / "diagnostics.json").read_text())
        row["implementation_clean"] = not diagnostics
        row["diagnostic_codes"] = re.findall(
            r"error\[([a-z-]+)\]", "\n".join(diagnostics)
        )
    sources = [
        p
        for p in sorted((folder / "submission").glob("*.py"))
        if p.name not in {"smoke.py", "demo.py", "guide.py"} and not p.is_symlink()
    ]
    row["python_sha256"] = {p.name: sha256(p.read_bytes()).hexdigest() for p in sources}
    source = "\n".join(p.read_text() for p in sources)
    row["code_lines"] = sum(
        bool(line.strip()) and not line.lstrip().startswith("#")
        for line in source.splitlines()
    )
    row["lookup_calls"] = 0
    for line in (folder / "events.jsonl").read_bytes().splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("type") == "tool_execution_start":
            command = record["args"].get("command", "")
            row["lookup_calls"] += int("/docs" in command or "/packages/" in command)
    return row


def export(phase: str) -> None:
    root = STORE / phase
    manifest = json.loads((root / "manifest.json").read_text())
    rows = [sanitized(p) for p in sorted(root.glob("*/trial.json"))]
    started = [[r["task"], r["replicate"], r["arm"]] for r in rows]
    unstarted = [s for s in manifest["slots"] if s not in started]
    if sorted(started + unstarted) != sorted(manifest["slots"]):
        msg = "attempted slots do not match frozen schedule"
        raise ValueError(msg)
    results = HERE / "results" / phase
    results.mkdir(parents=True, exist_ok=True)
    aggregates = {}
    for task in ["all", *sorted({r["task"] for r in rows})]:
        for arm in ARMS:
            matches = [
                r for r in rows if r["arm"] == arm and task in ("all", r["task"])
            ]
            if not matches:
                continue
            summary = summarize(matches)
            summary["lookup_calls"] = sum(r["lookup_calls"] for r in matches)
            summary["median_lines"] = median(r["code_lines"] for r in matches)
            aggregates[f"{task}/{arm}"] = summary
            print(
                phase,
                task,
                arm,
                *(
                    summary[k]
                    for k in (
                        "passes",
                        "implementation_clean_passes",
                        "cost_per_pass",
                        "median_pass_seconds",
                        "lookup_calls",
                        "median_lines",
                    )
                ),
            )
    for name, value in (
        ("manifest", manifest),
        ("results", rows),
        ("summary", {"unstarted": unstarted, "groups": aggregates}),
    ):
        (results / f"{name}.json").write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n"
        )


if __name__ == "__main__":
    for name in sys.argv[1:]:
        export(name)
