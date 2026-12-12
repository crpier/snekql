"""Shared private assessment utilities."""

import re
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection

from benchmarks.agent_eval.environment import STACKS, Sandbox
from benchmarks.agent_eval.grade import API, Check, sqlite_fixture

TASKS = ("blind_c", "blind_d")
HERE = Path(__file__).resolve().parent


def asset(task: str, suffix: str) -> Path:
    if task not in TASKS:
        message = f"Unknown blind task: {task}"
        raise ValueError(message)
    return HERE / f"{task}.{suffix}.txt"


def prepare(workspace: Path, task: str, stack: str) -> str:
    prompt = asset(task, "prompt").read_text()
    if stack not in STACKS:
        message = f"Unknown stack: {stack}"
        raise ValueError(message)
    workspace.mkdir(parents=True, exist_ok=True)
    for name in ("app.py", "schema.sql"):
        shutil.copyfile(asset(task, name), workspace / name)
    return prompt


@contextmanager
def seeded(data: Path, api: API, task: str) -> Iterator[Connection]:
    with sqlite_fixture(data, api.db) as con:
        con.executescript(asset(task, "schema.sql").read_text())
        con.execute("BEGIN")
        yield con
        con.commit()


def dump(data: Path, api: API) -> list[str]:
    with sqlite_fixture(data, api.db) as con:
        return list(con.iterdump())


def evaluate_types(sandbox: Sandbox, data: Path, task: str) -> list[Check]:
    data.mkdir(parents=True, exist_ok=True)

    def check(kind: str) -> tuple[int, str, list[tuple[str, str]]]:
        source = asset(task, f"{kind}.py").read_text()
        filename = f"blind_consumer_{kind}.py"
        (data / filename).write_text(source)
        expected = [
            (str(number), line.rsplit("# reject: ", 1)[1])
            for number, line in enumerate(source.splitlines(), 1)
            if "# reject: " in line
        ]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed checker command
                sandbox.command(
                    "ty",
                    "check",
                    "--config-file",
                    "/export-contract/ty.toml",
                    "--python",
                    "/python/bin/python3.15",
                    "--python-version",
                    "3.15",
                    "--extra-search-path",
                    "/work",
                    "--extra-search-path",
                    "/packages",
                    "--output-format",
                    "concise",
                    f"/data/{filename}",
                    data=data,
                ),
                capture_output=True,
                text=True,
                timeout=16,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return -1, "ty did not finish", expected
        return proc.returncode, proc.stdout + proc.stderr, expected

    pos_status, positive, _ = check("positive")
    neg_status, negative, expected = check("negative")
    diagnostics = r": (?:error|warning)\["
    positive_ok = pos_status == 0 and not re.search(diagnostics, positive)
    actual = re.findall(
        r"^(?:.*/)?blind_consumer_negative\.py:(\d+):\d+: error\[([^\]]+)\]",
        negative,
        re.MULTILINE,
    )
    negative_ok = (
        neg_status == 1
        and bool(expected)
        and sorted(actual) == sorted(expected)
        and len(re.findall(diagnostics, negative)) == len(expected)
    )
    return [
        Check(
            "exact_consumer_types", positive_ok, "" if positive_ok else positive[:1500]
        ),
        Check(
            "reject_wrong_consumer_types",
            negative_ok,
            "" if negative_ok else f"Expected {expected!r}; got {negative}"[:1500],
        ),
    ]
