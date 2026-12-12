"""Ordinary Python result contract for the site-scoped visit queue."""

from dataclasses import dataclass

from research.candidate_lab_643.core import IssueKind, QueryContractError, Row
from research.candidate_lab_643.filters import Priorities, Sort


@dataclass(frozen=True)
class QueueFilter:
    site_id: int
    status: str | None = None
    priorities: Priorities | None = None
    sort: Sort = Sort.ASC


@dataclass(frozen=True)
class PriorityChange:
    site_id: int
    visit_id: int
    priority: int


@dataclass(frozen=True)
class VisitSummary:
    visit_id: int
    reviewer: str | None


def decode_summary(row: Row) -> VisitSummary:
    if row.keys() != {"visit_id", "reviewer"}:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "result",
            "visit_id and reviewer labels",
            "Alias the projected columns.",
        )
    visit_id, reviewer = row["visit_id"], row["reviewer"]
    if type(visit_id) is not int:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "result.visit_id",
            "an integer",
            "Inspect the storage or use an explicit codec.",
        )
    if reviewer is not None and type(reviewer) is not str:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "result.reviewer",
            "text or NULL",
            "Inspect the storage or use an explicit codec.",
        )
    return VisitSummary(visit_id, reviewer)
