"""Public application contract for the dispatch desk benchmark."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

SCHEMA: str = """
CREATE TABLE jobs (
    depot TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    route TEXT,
    due INTEGER,
    PRIMARY KEY (depot, job_id)
);
CREATE TABLE scans (
    depot TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    reader TEXT NOT NULL,
    score INTEGER NOT NULL,
    PRIMARY KEY (depot, job_id, seq, reader)
);
CREATE TABLE events (
    depot TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    job_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    reader TEXT NOT NULL,
    PRIMARY KEY (depot, event_id)
);
CREATE TABLE capacity (
    depot TEXT NOT NULL PRIMARY KEY,
    free INTEGER NOT NULL CHECK (free >= 0)
);
CREATE TABLE leases (
    depot TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    token TEXT NOT NULL,
    PRIMARY KEY (depot, job_id),
    UNIQUE (depot, token)
);
"""


@dataclass(frozen=True)
class Cursor:
    due: int | None
    job_id: int


@dataclass(frozen=True)
class Ticket:
    job_id: int
    route: str | None
    due: int | None


@dataclass(frozen=True)
class Event:
    event_id: int
    score: int | None


@dataclass(frozen=True)
class Leader:
    job_id: int
    score: int


class Application(Protocol):
    async def queue(
        self,
        path: Path,
        depot: str,
        excluded: tuple[str | None, ...],
        after: Cursor | None,
        limit: int,
    ) -> list[Ticket]: ...

    async def history(self, path: Path, depot: str, job_id: int) -> list[Event]: ...

    async def leaders(self, path: Path, depot: str, limit: int) -> list[Leader]: ...

    async def claim(self, path: Path, depot: str, job_id: int, token: str) -> bool: ...
