"""Secondary check of the implementation, separate from benchmark consumer typing."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.agent_eval import pilot
from benchmarks.agent_eval.environment import Sandbox
from research.interface_631.search import BASE, HERE, ROOT, STORE


def diagnostics(folder: Path, arm: str, candidate: Path) -> list[str]:
    stack = "sqlalchemy" if arm == "sqlalchemy" else "snekql"
    stage = candidate if arm == "candidate" else BASE
    sandbox = Sandbox(stage, stack, folder / "submission", strict_export=True)
    files = sorted(
        f"/work/{file.name}"
        for file in sandbox.workspace.glob("*.py")
        if file.name not in {"smoke.py", "demo.py", "guide.py"}
    )
    if not files:
        return ["no source"]
    with TemporaryDirectory() as tmp:
        result = subprocess.run(  # noqa: S603 - fixed sandbox executable
            sandbox.command(
                "ty",
                "check",
                "--config-file",
                "/export-contract/ty.toml",
                "--python-version",
                "3.15",
                "--python",
                "/python/bin/python3.15",
                "--extra-search-path",
                "/work",
                "--extra-search-path",
                "/packages",
                "--extra-search-path",
                "/export-contract",
                "--output-format",
                "concise",
                *files,
                data=Path(tmp),
            ),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    if result.returncode == 0:
        return []
    return (result.stdout + result.stderr).splitlines()


def seed_readings(path: Path, depth: int) -> list[dict[str, object]]:
    channels = [f"line-{i}" for i in range(8)]
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript((HERE / "development/blind_a.schema.sql.txt").read_text())
        db.executemany(
            "INSERT INTO readings VALUES ('S', ?, ?, 'stable')",
            [(c, t) for c in channels for t in range(128 - depth, 128)],
        )
    return [{"channel": c, "tick": 127, "state": "stable"} for c in channels]


def history(folder: Path, arm: str, candidate: Path) -> None:
    stack = "sqlalchemy" if arm == "sqlalchemy" else "snekql"
    stage = candidate if arm == "candidate" else BASE
    sandbox = Sandbox(stage, stack, folder / "submission", strict_export=True)
    results = {}
    with TemporaryDirectory() as tmp:
        for depth in (1, 128):
            name = f"readings{depth}"
            expected = seed_readings(Path(tmp) / f"{name}.db", depth)
            [row] = pilot._capture_call(  # noqa: SLF001 - reuse the pilot's exact row accounting
                sandbox,
                Path(tmp),
                name,
                ("__bench_sqlite_io__", "latest_readings", "S", 0, 128),
            )
            if row.get("result") != expected:
                msg = f"unexpected readings in {folder.name}"
                raise ValueError(msg)
            results[name] = row["io"]
    print(folder.name, results)
    (folder / "history.json").write_text(json.dumps(results, indent=2))


def trace(folder: Path, arm: str, candidate: Path) -> None:
    stack = "sqlalchemy" if arm == "sqlalchemy" else "snekql"
    stage = candidate if arm == "candidate" else BASE
    sandbox = Sandbox(stage, stack, folder / "submission", strict_export=True)
    with TemporaryDirectory() as tmp:
        data = Path(tmp)
        (data / "schema.sql").write_bytes(
            (HERE / "development/blind_b.schema.sql.txt").read_bytes()
        )
        result = subprocess.run(  # noqa: S603 - replay inside the isolated sandbox
            sandbox.command("python", "-c", (HERE / "trace.py").read_text(), data=data),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if result.returncode:
            print("Replay needs review:", folder.name, result.stderr[-350:])
            return
        detail = json.loads(result.stdout)
        print("Shared transaction", folder.name, detail["shared"])
        (folder / "trace.json").write_text(json.dumps(detail, indent=2))


def audit(phase: str, candidate: Path) -> None:
    for path in sorted((STORE / phase).glob("*/trial.json")):
        row = json.loads(path.read_text())
        if row["status"] != "submitted":
            continue
        if row["task"] == "blind_a" and row["behavior_pass"]:
            history(path.parent, row["arm"], candidate)
        if row["task"] == "blind_b" and row["behavior_pass"]:
            trace(path.parent, row["arm"], candidate)
        messages = diagnostics(path.parent, row["arm"], candidate)
        print(
            path.parent.name, pilot.outcome(row), row["usage"]["tokens"], len(messages)
        )
        (path.parent / "diagnostics.json").write_text(json.dumps(messages, indent=2))
        for line in messages[:3]:
            print(" ", line[:240])


if __name__ == "__main__":
    audit(sys.argv[1], ROOT / ".git" / sys.argv[2])
