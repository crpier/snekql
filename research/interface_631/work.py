"""Post-selection SQLite work probe. Run *inside* the isolated driver sandbox."""

import json
import re
import runpy
import sqlite3
import sqlite3.dbapi2
from pathlib import Path
from typing import Any
from unittest.mock import patch


class Work:
    """One tick per ~1,000 virtual machine instructions, not elapsed time or disk reads."""

    def __init__(self) -> None:
        self.ticks = 0
        self.groups = 0
        self.statements: list[str] = []

    def watch(self, db: sqlite3.Connection) -> None:
        def progress() -> int:
            self.ticks += 1
            return 0

        def observe(statement: str) -> None:
            if re.match(
                r"^\s*(?:with|select|insert|delete|update)\b", statement, re.IGNORECASE
            ):
                self.groups += len(
                    re.findall(r"\bgroup\s+by\b", statement, re.IGNORECASE)
                )
                self.statements.append(statement)

        db.set_progress_handler(progress, 1000)
        db.set_trace_callback(observe)


def run() -> None:
    work = Work()
    connect = sqlite3.connect

    def watched(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        db = connect(*args, **kwargs)
        if not isinstance(db, sqlite3.Connection):
            msg = "expected native connection"
            raise TypeError(msg)
        work.watch(db)
        return db

    with (
        patch.object(sqlite3, "connect", watched),
        patch.object(sqlite3.dbapi2, "connect", watched),
    ):
        runpy.run_path("/driver.py", run_name="__main__")
    report = {"ticks": work.ticks, "groups": work.groups, "sql": work.statements}
    Path("/data/work.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run()
