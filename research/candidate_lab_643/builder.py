"""Predictable relational operations over the declared visit mapping."""

from dataclasses import dataclass, replace
from typing import Self

from research.candidate_lab_643.core import (
    Binding,
    Dialect,
    IssueKind,
    QueryContractError,
    Read,
    Write,
)
from research.candidate_lab_643.filters import (
    Priorities,
    Sort,
    order_by,
    priority_clause,
    split_priorities,
)
from research.candidate_lab_643.schema import (
    REVIEWER_JOIN,
    Column,
    require_integer,
    require_output,
)
from research.candidate_lab_643.visits import (
    PriorityChange,
    QueueFilter,
    VisitSummary,
    decode_summary,
)


@dataclass(frozen=True)
class VisitSelect:
    visit_id: Column
    reviewer: Column
    joined: bool = False
    site_id: int | None = None
    status: str | None = None
    priorities: Priorities | None = None
    sort: Sort = Sort.ASC

    def left_join_reviewer(self) -> Self:
        return replace(self, joined=True)

    def for_site(self, site_id: int) -> Self:
        return replace(self, site_id=require_integer(site_id, "site_id"))

    def where_status(self, status: str) -> Self:
        return replace(self, status=status)

    def where_priorities(self, priorities: Priorities) -> Self:
        return replace(self, priorities=priorities)

    def order_by(self, sort: Sort) -> Self:
        return replace(self, sort=sort)

    def compile(self, dialect: Dialect) -> Read[VisitSummary]:
        require_output(self.visit_id, "visit_id", joined=self.joined)
        require_output(self.reviewer, "reviewer", joined=self.joined)
        site_id = require_integer(self.site_id, "site_id")
        join = REVIEWER_JOIN if self.joined else ""
        marker = dialect.marker
        # Only declared columns, dialect markers and fixed syntax.
        sql = (
            f"SELECT {self.visit_id.sql} AS visit_id, {self.reviewer.sql} AS reviewer FROM visit v"  # noqa: S608
            f"{join} WHERE v.site_id = {marker}"
        )
        params: tuple[Binding, ...] = (site_id,)
        if self.status is not None:
            if type(self.status) is not str:
                raise QueryContractError(
                    IssueKind.INVALID, "status", "a text binding", "Pass a string."
                )
            sql += f" AND v.status = {marker}"
            params += (self.status,)
        if self.priorities is not None:
            values, include_null = split_priorities(self.priorities)
            clause, more_params = priority_clause(
                dialect, values, include_null=include_null
            )
            sql += clause
            params += more_params
        return Read(dialect, sql + order_by(self.sort), params, decode_summary)


def select_visit(*, visit_id: Column, reviewer: Column) -> VisitSelect:
    return VisitSelect(visit_id, reviewer)


@dataclass(frozen=True)
class VisitUpdate:
    priority: int
    site_id: int | None = None
    visit_id: int | None = None

    def for_site(self, site_id: int) -> Self:
        return replace(self, site_id=require_integer(site_id, "write.site_id"))

    def for_visit(self, visit_id: int) -> Self:
        return replace(self, visit_id=require_integer(visit_id, "write.visit_id"))

    def compile(self, dialect: Dialect) -> Write:
        if self.site_id is None or self.visit_id is None:
            raise QueryContractError(
                IssueKind.INVALID,
                "write.scope",
                "both site_id and visit_id",
                "Call for_site and for_visit.",
            )
        marker = dialect.marker
        params = (
            require_integer(self.priority, "write.priority"),
            require_integer(self.site_id, "write.site_id"),
            require_integer(self.visit_id, "write.visit_id"),
        )
        sql = f"UPDATE visit SET priority = {marker} WHERE site_id = {marker} AND visit_id = {marker}"  # noqa: S608 - fixed dialect markers
        return Write(dialect, sql, params)


def update_priority(priority: int) -> VisitUpdate:
    return VisitUpdate(priority)


def _narrow(query: VisitSelect, options: QueueFilter) -> VisitSelect:
    if options.status is not None:
        query = query.where_status(options.status)
    if options.priorities is not None:
        query = query.where_priorities(options.priorities)
    return query.order_by(options.sort)


def queue(dialect: Dialect, options: QueueFilter) -> Read[VisitSummary]:
    select = select_visit(visit_id=Column.VISIT_ID, reviewer=Column.REVIEWER_NAME)
    base = select.left_join_reviewer().for_site(options.site_id)
    return _narrow(base, options).compile(dialect)


def change_priority(dialect: Dialect, change: PriorityChange) -> Write:
    return (
        update_priority(change.priority)
        .for_site(change.site_id)
        .for_visit(change.visit_id)
        .compile(dialect)
    )
