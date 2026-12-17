"""Small filter rules shared without an authoring IR."""

from enum import Enum
from typing import Final, LiteralString, overload

from research.candidate_lab_643.core import (
    Dialect,
    IssueKind,
    QueryContractError,
    require_integer,
)
from research.candidate_lab_643.mapping import Field, Span

MAX_MEMBERS: Final = 16
type Members = tuple[int | None, ...]


class Sort(Enum):
    ASC = "ASC"
    DESC = "DESC"


def split_members(values: Members) -> tuple[tuple[int, ...], bool]:
    return tuple(
        require_integer(value, "membership") for value in values if value is not None
    ), None in values


def range_bound(field: Field, value: object, *, span: Span | None = None) -> int:
    if field.scalar != "integer":
        raise QueryContractError(
            IssueKind.INVALID,
            "range",
            "a declared integer field",
            "Choose an integer column.",
            span=span,
        )
    if type(value) is not int:
        raise QueryContractError(
            IssueKind.INVALID,
            "range",
            "a non-null integer bound",
            "Pass an integer, not NULL, bool, or a coerced value.",
            span=span,
        )
    return value


@overload
def membership(
    dialect: Dialect,
    column: LiteralString,
    values: tuple[int, ...],
    *,
    include_null: bool,
    span: Span | None = None,
) -> LiteralString: ...


@overload
def membership(
    dialect: Dialect,
    column: str,
    values: tuple[int, ...],
    *,
    include_null: bool,
    span: Span | None = None,
) -> str: ...


def membership(
    dialect: Dialect,
    column: str,
    values: tuple[int, ...],
    *,
    include_null: bool,
    span: Span | None = None,
) -> str:
    """Lower a resolved identifier (or a trusted literal); this does not validate names."""
    if len(values) > MAX_MEMBERS:
        raise QueryContractError(
            IssueKind.UNSUPPORTED,
            "membership",
            "at most 16 numeric bindings",
            "Reduce the list.",
            span=span,
        )
    predicate = "1 = 0"
    if values:
        predicate = column + " IN (" + ", ".join(dialect.marker for _ in values) + ")"
    null_clause = " OR " + column + " IS NULL" if include_null else ""
    return "(" + predicate + null_clause + ")"
