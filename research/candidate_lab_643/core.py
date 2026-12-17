"""Execution inputs shared by the prototypes; these are not proof tokens."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import LiteralString, Self

type Binding = int | str | None
type Row = Mapping[str, object]


class IssueKind(StrEnum):
    INVALID = "invalid"
    UNSUPPORTED = "unsupported"
    RUNTIME = "runtime"


class QueryContractError(ValueError):
    """The message must contain only library-authored descriptions, never values."""

    def __init__(
        self,
        kind: IssueKind,
        location: str,
        expectation: str,
        repair: str,
        *,
        span: tuple[int, int] | None = None,
    ) -> None:
        self.kind = kind
        self.location = location
        self.expectation = expectation
        self.repair = repair
        self.span = span
        super().__init__(f"{kind} at {location}: expected {expectation}. {repair}")


class Dialect(Enum):
    SQLITE = "?"
    MARIADB = "%s"

    @property
    def marker(self) -> LiteralString:
        return "?" if self is Dialect.SQLITE else "%s"

    def require(self, expected: Self) -> None:
        if self is not expected:
            raise QueryContractError(
                IssueKind.INVALID,
                "dispatch",
                "the transaction backend",
                "Compile for this backend.",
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


@dataclass(frozen=True)
class Read[T]:
    dialect: Dialect
    sql: str
    params: tuple[Binding, ...] = field(repr=False)
    decode: Callable[[Row], T]


@dataclass(frozen=True)
class Write:
    dialect: Dialect
    sql: str
    params: tuple[Binding, ...] = field(repr=False)


def raw_read[T](
    dialect: Dialect,
    sql: LiteralString,
    params: tuple[Binding, ...],
    decode: Callable[[Row], T],
) -> Read[T]:
    """Trust authored SQL; leave shape and values to the decoder and binding to the driver."""
    return Read(dialect, sql, params, decode)
