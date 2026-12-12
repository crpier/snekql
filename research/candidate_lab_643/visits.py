"""Ordinary Python result contract for the site-scoped visit queue."""

from dataclasses import dataclass
from string.templatelib import Template

from research.candidate_lab_643 import builder, template_sql
from research.candidate_lab_643.core import (
    Dialect,
    IssueKind,
    QueryContractError,
    Read,
    Row,
    Write,
)
from research.candidate_lab_643.filters import Members, Sort, split_members
from research.candidate_lab_643.mapping import (
    Field,
    LeftJoin,
    QueryMapping,
    ResultContract,
    Table,
)

VISIT = Table(
    "visit",
    "v",
    (
        Field("site_id", "integer"),
        Field("visit_id", "integer"),
        Field("status", "text"),
        Field("priority", "integer", nullable=True),
        Field("reviewer_id", "integer", nullable=True),
    ),
    read_scope=("site_id",),
    write_scope=("site_id", "visit_id"),
    writable=("priority",),
)
REVIEWER = Table(
    "reviewer",
    "r",
    (
        Field("site_id", "integer"),
        Field("reviewer_id", "integer"),
        Field("display_name", "text"),
    ),
)
MAPPING = QueryMapping(
    VISIT, LeftJoin(REVIEWER, (("site_id", "site_id"), ("reviewer_id", "reviewer_id")))
)


@dataclass(frozen=True)
class QueueFilter:
    site_id: int
    status: str | None = None
    priorities: Members | None = None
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


SUMMARY = ResultContract(
    (Field("visit_id", "integer"), Field("reviewer", "text", nullable=True)),
    decode_summary,
)


def _narrow(query: builder.Select, options: QueueFilter) -> builder.Select:
    if options.status is not None:
        query = query.where_eq(VISIT.col("status"), options.status)
    if options.priorities is not None:
        query = query.where_in(VISIT.col("priority"), options.priorities)
    return query.order_by(VISIT.col("visit_id"), options.sort)


def build_queue(dialect: Dialect, options: QueueFilter) -> Read[VisitSummary]:
    base = builder.select(
        MAPPING, visit_id=VISIT.col("visit_id"), reviewer=REVIEWER.col("display_name")
    )
    base = base.left_join().where_eq(VISIT.col("site_id"), options.site_id)
    return _narrow(base, options).compile(dialect, SUMMARY)


def build_change(dialect: Dialect, change: PriorityChange) -> Write:
    return (
        builder.update(VISIT, "priority", change.priority)
        .where_eq("site_id", change.site_id)
        .where_eq("visit_id", change.visit_id)
        .compile(dialect)
    )


def _filters(options: QueueFilter) -> Template:
    result = t""
    if options.status is not None:
        result += t" AND v.status = {options.status}"
    if options.priorities is not None:
        values, include_null = split_members(options.priorities)
        if include_null:
            result += t" AND (v.priority IN ({values}) OR v.priority IS NULL)"
        else:
            result += t" AND (v.priority IN ({values}))"
    return result


def checked_queue(dialect: Dialect, options: QueueFilter) -> template_sql.CheckedSelect:
    base = (
        t"SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        t"LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        t"WHERE v.site_id = {options.site_id}"
    )
    match options.sort:
        case Sort.ASC:
            order = t" ORDER BY v.visit_id ASC"
        case Sort.DESC:
            order = t" ORDER BY v.visit_id DESC"
        case _:
            raise QueryContractError(
                IssueKind.INVALID,
                "sort",
                "a Sort member",
                "Choose Sort.ASC or Sort.DESC.",
            )
    return template_sql.check_select(dialect, MAPPING, base + _filters(options) + order)


def check_queue(dialect: Dialect, options: QueueFilter) -> Read[VisitSummary]:
    return checked_queue(dialect, options).into(SUMMARY)


def check_change(dialect: Dialect, change: PriorityChange) -> Write:
    return template_sql.check_update(
        dialect,
        VISIT,
        t"UPDATE visit SET priority = {change.priority} WHERE site_id = {change.site_id} AND visit_id = {change.visit_id}",
    )
