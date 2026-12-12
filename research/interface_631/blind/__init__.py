"""Private blind tasks for the SQLite interface assessment."""

from pathlib import Path

from benchmarks.agent_eval.grade import Check, Client

from . import _c, _d
from ._selfcheck import selfcheck as selfcheck
from ._support import TASKS as TASKS
from ._support import evaluate_types as evaluate_types
from ._support import prepare as prepare


def evaluate(client: Client, data: Path, task: str) -> list[Check]:
    return {"blind_c": _c.evaluate, "blind_d": _d.evaluate}[task](client, data)
