"""Aggregate Pi 1.7 JSON-mode usage without double-counting streamed snapshots."""

import json
import math
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, BinaryIO

_REQUIRED_TOKENS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens")
_COST_FIELDS = ("input", "output", "cacheRead", "cacheWrite", "total")


@dataclass(frozen=True)
class UsageReport:
    tokens: dict[str, int]
    cost_usd: dict[str, float | None]
    complete: bool
    assistant_models: tuple[str, ...]
    response_models: tuple[str, ...]
    assistant_error: bool
    settled: bool


@dataclass
class _Totals:
    tokens: dict[str, int] = field(default_factory=dict)
    cost: dict[str, float] = field(
        default_factory=lambda: dict.fromkeys(_COST_FIELDS, 0.0)
    )
    complete: bool = True
    priced: bool = True
    count: int = 0

    def add(self, usage: dict[str, Any]) -> None:
        self.count += 1
        if not all(type(usage.get(key)) is int for key in _REQUIRED_TOKENS):
            self.complete = False
        for key, value in usage.items():
            if type(value) is int:
                self.tokens[key] = self.tokens.get(key, 0) + value
        breakdown = usage.get("cost", {})
        if not all(
            type(breakdown.get(key)) in (int, float) for key in _COST_FIELDS
        ) or (usage.get("totalTokens") and not breakdown["total"]):
            # Pi can emit zero even with billable usage when no tariff is configured.
            self.priced = False
        else:
            for key in _COST_FIELDS:
                self.cost[key] += breakdown[key]


def _contributor(record: dict[str, Any]) -> dict[str, Any] | None:
    match record:
        case {"type": "message_end", "message": {"role": "assistant"} as message}:
            return message
        case {
            "type": "message_end",
            "message": {"role": "toolResult", "usage": _} as message,
        }:
            return message
        case {"type": "compaction_end", "result": dict() as result}:
            return result
        case {"type": "entry_appended", "entry": {"type": "usage"} as entry}:
            return entry
        case _:
            return None


class CalibrationBudget:
    """One shared Pi estimate, with room for one unreported call per worker.

    At the frozen Terra/Sol rates, even 272k input + 128k output at the
    higher Sol tier costs less than $4. Keep that allowance for timeouts too.
    """

    reserve = 4.0

    def __init__(self, *, limit: float, jobs: int) -> None:
        self._lock = Lock()
        self._threshold = limit - self.reserve * jobs
        self.spent = 0.0
        self.stopped = self._threshold <= 0

    def interrupted(self) -> None:
        with self._lock:
            self._threshold -= self.reserve
            self.stopped |= self.spent >= self._threshold

    def observe(self, events: BinaryIO) -> None:
        """Charge new, complete JSONL records only, retaining the partial tail."""
        while True:
            offset = events.tell()
            line = events.readline()
            if not line.endswith(b"\n"):
                events.seek(offset)
                return
            try:
                record = json.loads(line)
            except ValueError:
                self.stopped = True
                return
            item = _contributor(record)
            if item is None:
                continue
            usage = item.get("usage", {})
            price = usage.get("cost", {}).get("total")
            with self._lock:
                if (
                    type(price) not in (int, float)
                    or not math.isfinite(price)
                    or price < 0
                    or (not price and usage.get("totalTokens") != 0)
                ):
                    self.stopped = True
                    return
                self.spent += price
                self.stopped |= self.spent >= self._threshold


def measure_usage(events: BinaryIO, *, completed: bool) -> UsageReport:
    totals = _Totals(complete=completed)
    assistant_models: set[str] = set()
    response_models: set[str] = set()
    assistant_error = False
    settled = False
    for line in events:
        try:
            record = json.loads(line)
        except ValueError, UnicodeError:
            totals.complete = False
            continue
        if record.get("type") == "agent_settled":
            settled = not record.get("aborted", False)
        contributor = _contributor(record)
        if contributor is None:
            continue
        if contributor.get("role") == "assistant":
            if "model" in contributor and "provider" in contributor:
                assistant_models.add(
                    f"{contributor['provider']}/{contributor['model']}"
                )
            if contributor.get("responseModel"):
                response_models.add(contributor["responseModel"])
            assistant_error = contributor.get("stopReason") in (
                "error",
                "aborted",
                "deferred",
            )
        totals.add(contributor.get("usage", {}))
    return UsageReport(
        totals.tokens,
        {
            key: value if totals.count and totals.priced else None
            for key, value in totals.cost.items()
        },
        totals.complete and totals.count > 0,
        tuple(sorted(assistant_models)),
        tuple(sorted(response_models)),
        assistant_error,
        settled,
    )
