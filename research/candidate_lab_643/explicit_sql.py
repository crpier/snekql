"""Literal native SQL plus an explicit record decoder; no schema proof."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Final, LiteralString

from research.candidate_lab_643.core import (
    Binding,
    Dialect,
    IssueKind,
    QueryContractError,
    Read,
    Row,
    Write,
    raw_read,
    require_integer,
)
from research.candidate_lab_643.filters import Sort, membership, split_members
from research.candidate_lab_643.visits import (
    PriorityChange,
    QueueFilter,
    VisitSummary,
    decode_summary,
)

_BASE: Final = (
    "SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
    "LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id WHERE v.site_id = "
)


def _filters(
    dialect: Dialect, options: QueueFilter
) -> tuple[LiteralString, tuple[Binding, ...]]:
    suffix: LiteralString = ""
    params: tuple[Binding, ...] = (require_integer(options.site_id, "site_id"),)
    if options.status is not None:
        suffix = " AND v.status = " + dialect.marker
        params += (options.status,)
    if options.priorities is not None:
        values, include_null = split_members(options.priorities)
        suffix += " AND " + membership(
            dialect, "v.priority", values, include_null=include_null
        )
        params += values
    match options.sort:
        case Sort.ASC:
            return suffix + " ORDER BY v.visit_id ASC", params
        case Sort.DESC:
            return suffix + " ORDER BY v.visit_id DESC", params
        case _:
            raise QueryContractError(
                IssueKind.INVALID,
                "sort",
                "a Sort member",
                "Choose Sort.ASC or Sort.DESC.",
            )


def queue(dialect: Dialect, options: QueueFilter) -> Read[VisitSummary]:
    suffix, params = _filters(dialect, options)
    return raw_read(dialect, _BASE + dialect.marker + suffix, params, decode_summary)


def queue_cte(dialect: Dialect, site_id: int) -> Read[VisitSummary]:
    marker = dialect.marker
    sql = (
        "WITH scoped AS (SELECT site_id, visit_id, reviewer_id FROM visit WHERE site_id = "  # noqa: S608 - fixed dialect marker
        + marker
        + ") SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM scoped v "
        "LEFT JOIN reviewer r ON r.site_id = v.site_id AND r.reviewer_id = v.reviewer_id ORDER BY v.visit_id ASC"
    )
    return raw_read(
        dialect, sql, (require_integer(site_id, "site_id"),), decode_summary
    )


def change_priority(dialect: Dialect, change: PriorityChange) -> Write:
    # Scope comes from these reviewed, fixed literals; there is no query checker.
    params = (
        require_integer(change.priority, "write.priority"),
        require_integer(change.site_id, "write.site_id"),
        require_integer(change.visit_id, "write.visit_id"),
    )
    sql = (
        "UPDATE visit SET priority = ? WHERE site_id = ? AND visit_id = ?"
        if dialect is Dialect.SQLITE
        else "UPDATE visit SET priority = %s WHERE site_id = %s AND visit_id = %s"
    )
    return Write(dialect, sql, params)


@dataclass(frozen=True)
class VisitLoad:
    reviewer: str | None
    visit_count: int
    priority_sum: int | None


def _sum_as_integer(dialect: Dialect, value: object) -> int | None:
    if value is None:
        return None
    if dialect is Dialect.SQLITE and type(value) is int:
        return value
    if (
        dialect is Dialect.MARIADB
        and type(value) is Decimal
        and value.is_finite()
        and value == value.to_integral_value()
    ):
        return int(value)
    raise QueryContractError(
        IssueKind.RUNTIME,
        "result.priority_sum",
        "an exact integral sum or NULL",
        "Check stored priorities and the backend aggregate representation.",
    )


def _decode_load(dialect: Dialect, row: Row) -> VisitLoad:
    if row.keys() != {"reviewer", "visit_count", "priority_sum"}:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "report shape",
            "the declared report labels",
            "Check the projection aliases.",
        )
    reviewer, count = row["reviewer"], row["visit_count"]
    if reviewer is not None and type(reviewer) is not str:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "result.reviewer",
            "text or NULL",
            "Check the actual reviewer representation.",
        )
    if type(count) is not int:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "result.visit_count",
            "an integer count",
            "Check the actual driver representation.",
        )
    return VisitLoad(reviewer, count, _sum_as_integer(dialect, row["priority_sum"]))


def queue_load(dialect: Dialect, site_id: int, status: str) -> Read[VisitLoad]:
    marker = dialect.marker
    sql = (
        "WITH scoped AS (SELECT site_id, reviewer_id, priority FROM visit WHERE site_id = "  # noqa: S608 - fixed dialect markers
        + marker
        + " AND status = "
        + marker
        + ") SELECT r.display_name AS reviewer, COUNT(*) AS visit_count, SUM(v.priority) AS priority_sum "
        "FROM scoped v LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        "GROUP BY r.reviewer_id, r.display_name ORDER BY r.reviewer_id ASC"
    )
    return raw_read(
        dialect,
        sql,
        (require_integer(site_id, "site_id"), status),
        lambda row: _decode_load(dialect, row),
    )
