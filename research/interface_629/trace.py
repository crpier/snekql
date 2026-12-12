"""Post-selection sensitivity check. Executed inside the same offline sandbox."""

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import patch


class Timeline:
    """Record transaction evidence without retaining SQL or bindings."""

    def __init__(self) -> None:
        self.events: list[tuple[str, int, int, bool]] = []
        self.connections = 0

    def watch(self, conn: sqlite3.Connection) -> None:
        self.connections += 1
        identity = self.connections
        generation = 0

        def observe(sql: str) -> None:
            nonlocal generation
            lower = sql.strip().lower()
            verb = lower.split(maxsplit=1)[0]
            if verb in {"begin", "commit", "end", "rollback"}:
                generation += 1
            elif verb in {"select", "with"} and "staff" in lower:
                verb = "eligibility"
            elif (
                verb not in {"insert", "delete", "update"}
                or "crew_members" not in lower
            ):
                return
            self.events.append((verb, identity, generation, conn.in_transaction))

        conn.set_trace_callback(observe)

    def shared(self) -> bool:
        work = [
            (verb, connection, epoch, active)
            for verb, connection, epoch, active in self.events
            if verb in {"eligibility", "insert", "delete", "update"}
        ]
        if not {"eligibility", "insert"}.issubset({event[0] for event in work}):
            return False
        return (
            all(event[3] for event in work) and len({event[1:3] for event in work}) == 1
        )


async def replay(schema: str) -> None:
    connect = sqlite3.connect
    path = "/data/check.db"
    with closing(connect(path)) as db:
        db.executescript(schema)
        db.executescript(
            "INSERT INTO staff VALUES ('S','a',1),('S','b',1); INSERT INTO crew_members VALUES ('S','C','a','old');"
        )
    timeline = Timeline()

    def watched(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = connect(*args, **kwargs)
        if not isinstance(conn, sqlite3.Connection):
            msg = "expected a native SQLite connection"
            raise TypeError(msg)
        timeline.watch(conn)
        return conn

    with patch.object(sqlite3, "connect", watched):
        replace: Callable[..., Awaitable[object]] = import_module("app").replace_roster
        result = await replace(path, "S", "C", ["b"])
    with closing(connect(path)) as db:
        state = db.execute("SELECT * FROM crew_members").fetchall()
    if (
        result != {"added": 1, "removed": 1}
        or state != [("S", "C", "b", "")]
        or not {"eligibility", "delete", "insert"}.issubset(
            {e[0] for e in timeline.events}
        )
    ):
        msg = "Unrecognized workload; inspect before scoring"
        raise ValueError(msg)
    print(json.dumps({"events": timeline.events, "shared": timeline.shared()}))


if __name__ == "__main__":
    asyncio.run(replay(Path("/data/schema.sql").read_text()))
