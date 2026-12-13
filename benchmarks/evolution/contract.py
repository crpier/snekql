"""The public types shared by the branch library applications."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

Layout = Literal[1, 2]


@dataclass(frozen=True)
class Notice:
    loan_id: int
    due_day: int
    member_name: str | None


class Application(Protocol):
    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]: ...

    async def check_in(
        self, path: Path, layout: Layout, branch: str, loan_id: int, day: int
    ) -> bool: ...
