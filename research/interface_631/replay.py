"""Offline diagnosis only. Never change a participant grade or copy submitted SQL into evidence."""

import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from benchmarks.agent_eval import pilot
from benchmarks.agent_eval.environment import Sandbox
from research.interface_631.search import BASE, CANDIDATE, HERE, STORE

_RANK = ("rank_lots", "St. Ann's_%", 20, 56, 20, 3)
_PAGE = ("read_caption_page", 240, 1000, 3)
_WRITE = ("create_sheet", "North alcove", ["east", "south", "west"])


def journal(sandbox: Sandbox, task: str) -> dict[str, object]:
    """Probe an empty, already-created database separately from the transfer fixture."""
    with TemporaryDirectory() as tmp:
        data = Path(tmp)
        db = data / "empty.db"
        with closing(sqlite3.connect(db)) as conn:
            before = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            conn.executescript((HERE / "blind" / f"{task}.schema.sql.txt").read_text())
        call = _RANK if task == "blind_c" else _PAGE
        [reply] = pilot._capture_call(sandbox, data, "empty", call)  # noqa: SLF001 - exact offline driver
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
            after = conn.execute("PRAGMA journal_mode").fetchone()[0]
        return {"before": before, "after": after, "returned": "result" in reply}


def measure(folder: Path, arm: str, task: str) -> dict[str, Any]:
    sandbox = Sandbox(
        CANDIDATE if arm == "candidate" else BASE,
        "sqlalchemy" if arm == "sqlalchemy" else "snekql",
        folder / "submission",
        strict_export=True,
    )
    name = "rank_scale.db" if task == "blind_c" else "page_scale.db"
    result: dict[str, Any] = {"journal": journal(sandbox, task)}
    for function, *args in [_RANK] if task == "blind_c" else [_PAGE, _WRITE]:
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            shutil.copyfile(folder / "evaluation-data" / name, data / "check.db")
            child = subprocess.run(  # noqa: S603 - same isolated offline driver as grading
                sandbox.command(
                    "python", "-c", (HERE / "work.py").read_text(), data=data
                ),
                input=json.dumps(
                    [["__bench_sqlite_io__", "/data/check.db", function, *args]]
                ),
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            [row] = json.loads(child.stdout)
            work = json.loads((data / "work.json").read_text())
            (folder / f"{function}.sql.json").write_text(
                json.dumps(work["sql"], indent=2)
            )
            result[function] = {
                "ticks": work["ticks"],
                "group_by": work["groups"],
                "returned": "result" in row,
                "rows": row["io"]["rows"],
                "dispatches": row["io"]["dispatches"],
            }
    return result


def replay(phase: str) -> None:
    report = {}
    for path in sorted((STORE / phase).glob("*/trial.json")):
        row = json.loads(path.read_text())
        if row["status"] == "submitted":
            result = measure(path.parent, row["arm"], row["task"])
            report[path.parent.name] = result
            print(path.parent.name, result)
    (HERE / "results" / phase / "work.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    replay(sys.argv[1])
