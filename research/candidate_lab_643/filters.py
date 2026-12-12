"""Finite list-filter semantics, not an authoring IR."""

from enum import Enum
from typing import Final, LiteralString

from research.candidate_lab_643.core import Dialect, IssueKind, QueryContractError
from research.candidate_lab_643.schema import Span, require_integer

MAX_PRIORITIES: Final = 16
type Priorities = tuple[int | None, ...]


class Sort(Enum):
    ASC = "ASC"
    DESC = "DESC"


def order_by(sort: Sort) -> LiteralString:
    match sort:
        case Sort.ASC:
            return " ORDER BY v.visit_id ASC"
        case Sort.DESC:
            return " ORDER BY v.visit_id DESC"
        case _:
            raise QueryContractError(
                IssueKind.INVALID,
                "sort",
                "a Sort member",
                "Choose Sort.ASC or Sort.DESC.",
            )


def split_priorities(values: Priorities) -> tuple[tuple[int, ...], bool]:
    return tuple(
        require_integer(value, "priorities") for value in values if value is not None
    ), None in values


def priority_clause(
    dialect: Dialect,
    values: tuple[int, ...],
    *,
    include_null: bool,
    span: Span | None = None,
) -> tuple[LiteralString, tuple[int, ...]]:
    if len(values) > MAX_PRIORITIES:
        raise QueryContractError(
            IssueKind.UNSUPPORTED,
            "priorities",
            "at most 16 numeric bindings",
            "Reduce the list.",
            span=span,
        )
    predicate: LiteralString = "1 = 0"
    if values:
        predicate = "v.priority IN (" + ", ".join(dialect.marker for _ in values) + ")"
    null_clause = " OR v.priority IS NULL" if include_null else ""
    return " AND (" + predicate + null_clause + ")", values
