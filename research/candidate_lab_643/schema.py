"""Finite declared query mapping, not live schema or historical evidence."""

from enum import Enum
from typing import Literal

from research.candidate_lab_643.core import IssueKind, QueryContractError

type Scalar = Literal["integer", "text"]
type Span = tuple[int, int]


class Column(Enum):
    VISIT_ID = ("v.visit_id", "integer", "required")
    STATUS = ("v.status", "text", "required")
    PRIORITY = ("v.priority", "integer", "nullable")
    REVIEWER_ID = ("r.reviewer_id", "integer", "required")
    REVIEWER_NAME = ("r.display_name", "text", "required")

    def __init__(
        self, sql: str, scalar: Scalar, presence: Literal["required", "nullable"]
    ) -> None:
        self.sql = sql
        self.scalar = scalar
        self.nullable = presence == "nullable"

    @property
    def from_reviewer(self) -> bool:
        return self.sql.startswith("r.")


def require_output(
    column: Column,
    label: Literal["visit_id", "reviewer"],
    *,
    joined: bool,
    span: Span | None = None,
) -> None:
    if not isinstance(column, Column) or (column.from_reviewer and not joined):
        raise QueryContractError(
            IssueKind.INVALID,
            label,
            "a column in scope",
            "Project a visible column or add the reviewer join.",
            span=span,
        )
    expected: Scalar = "integer" if label == "visit_id" else "text"
    if column.scalar != expected:
        raise QueryContractError(
            IssueKind.INVALID,
            label,
            expected,
            "Change the projection or use a different result contract.",
            span=span,
        )
    if label == "visit_id" and (column.nullable or column.from_reviewer):
        detail = (
            "LEFT JOIN widens reviewer fields."
            if column.from_reviewer
            else "The selected column permits NULL."
        )
        raise QueryContractError(
            IssueKind.INVALID,
            label,
            "a non-null integer",
            f"Use a non-null visit column. {detail}",
            span=span,
        )


def require_integer(value: object, location: str) -> int:
    if type(value) is not int:
        raise QueryContractError(
            IssueKind.INVALID,
            location,
            "an integer binding",
            "Pass an integer, not NULL or bool.",
        )
    return value


REVIEWER_JOIN = (
    " LEFT JOIN reviewer r ON r.site_id = v.site_id AND r.reviewer_id = v.reviewer_id"
)
