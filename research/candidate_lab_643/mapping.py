"""Application-provided query facts, neither DDL nor a live catalog witness."""

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Final, Literal

from research.candidate_lab_643.core import Binding, IssueKind, QueryContractError, Row

NAME: Final = r"[a-z][a-z0-9_]*"
type Scalar = Literal["integer", "text"]
type Span = tuple[int, int]


def require_name(name: str) -> None:
    if re.fullmatch(NAME, name) is None:
        raise QueryContractError(
            IssueKind.INVALID,
            "identifier",
            "a simple lowercase identifier",
            "Use an unquoted ASCII name.",
        )


@dataclass(frozen=True)
class ColumnRef:
    alias: str
    name: str

    @property
    def sql(self) -> str:
        return f"{self.alias}.{self.name}"


@dataclass(frozen=True)
class Field:
    name: str
    scalar: Scalar
    nullable: bool = False

    def __post_init__(self) -> None:
        require_name(self.name)

    def bind(
        self,
        value: object,
        location: str,
        *,
        allow_null: bool = False,
        span: Span | None = None,
    ) -> Binding:
        if value is None and self.nullable and allow_null:
            return None
        if self.scalar == "integer" and type(value) is int:
            return value
        if self.scalar == "text" and type(value) is str:
            return value
        raise QueryContractError(
            IssueKind.INVALID,
            location,
            f"a {self.scalar} binding",
            "Pass a matching value; equality does not bind NULL.",
            span=span,
        )


@dataclass(frozen=True)
class Table:
    name: str
    alias: str
    fields: tuple[Field, ...]
    read_scope: tuple[str, ...] = ()
    write_scope: tuple[str, ...] = ()
    writable: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        require_name(self.name)
        require_name(self.alias)
        names = {field.name for field in self.fields}
        if len(names) != len(self.fields):
            raise QueryContractError(
                IssueKind.INVALID,
                "table fields",
                "unique names",
                "Remove the duplicate declaration.",
            )
        for declared in (self.read_scope, self.write_scope, self.writable):
            if not names.issuperset(declared) or len(set(declared)) != len(declared):
                raise QueryContractError(
                    IssueKind.INVALID,
                    "table policy",
                    "unique declared fields",
                    "Correct the field names in the policy.",
                )
        if set(self.writable).intersection(self.read_scope + self.write_scope):
            raise QueryContractError(
                IssueKind.INVALID,
                "table policy",
                "immutable scope fields",
                "Remove scope fields from writable.",
            )

    def col(self, name: str) -> ColumnRef:
        return ColumnRef(self.alias, name)

    def field(self, name: str, location: str, *, span: Span | None = None) -> Field:
        for field in self.fields:
            if field.name == name:
                return field
        raise QueryContractError(
            IssueKind.INVALID,
            location,
            "a declared visible column",
            "Correct the column or its source.",
            span=span,
        )

    def require_scope(
        self, guards: Collection[str], *, write: bool, span: Span | None = None
    ) -> None:
        if not write and set(self.read_scope).issubset(guards):
            return
        if (
            write
            and self.write_scope
            and len(guards) == len(self.write_scope)
            and set(guards) == set(self.write_scope)
        ):
            return
        if write and not self.write_scope:
            raise QueryContractError(
                IssueKind.UNSUPPORTED,
                "write.scope",
                "a declared update scope",
                "Declare a scope before enabling updates.",
                span=span,
            )
        required = self.write_scope if write else self.read_scope
        raise QueryContractError(
            IssueKind.INVALID,
            "write.scope" if write else "read.scope",
            "bound equality guards for " + ", ".join(required),
            "Supply the required predicates"
            + (
                " exactly once and no other guards." if write else " on the base table."
            ),
            span=span,
        )

    def writable_field(self, name: str, *, span: Span | None = None) -> Field:
        if name not in self.writable:
            raise QueryContractError(
                IssueKind.INVALID,
                "write.target",
                "a declared writable field",
                "Choose a writable non-scope column.",
                span=span,
            )
        return self.field(name, "write.target", span=span)


@dataclass(frozen=True)
class LeftJoin:
    right: Table
    pairs: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class QueryMapping:
    root: Table
    join: LeftJoin | None = None

    def __post_init__(self) -> None:
        if self.join is None:
            return
        if (
            self.join.right.alias == self.root.alias
            or not self.join.pairs
            or len(set(self.join.pairs)) != len(self.join.pairs)
        ):
            raise QueryContractError(
                IssueKind.INVALID,
                "join declaration",
                "a distinct alias and unique join pairs",
                "Declare a separate alias and a complete equality relationship.",
            )
        for left, right in self.join.pairs:
            if (
                self.root.field(left, "join declaration").scalar
                != self.join.right.field(right, "join declaration").scalar
            ):
                raise QueryContractError(
                    IssueKind.INVALID,
                    "join declaration",
                    "matching scalar kinds",
                    "Use corresponding fields of the same kind.",
                )

    def resolve(
        self,
        column: ColumnRef,
        location: str,
        *,
        joined: bool,
        span: Span | None = None,
    ) -> Field:
        if column.alias == self.root.alias:
            return self.root.field(column.name, location, span=span)
        if joined and self.join is not None and column.alias == self.join.right.alias:
            return self.join.right.field(column.name, location, span=span)
        raise QueryContractError(
            IssueKind.INVALID,
            location,
            "a declared visible column",
            "Correct the alias or add the declared LEFT JOIN.",
            span=span,
        )

    def require_join(self, *, span: Span | None = None) -> LeftJoin:
        if self.join is None:
            raise QueryContractError(
                IssueKind.UNSUPPORTED,
                "LEFT JOIN",
                "a declared relationship",
                "Declare the relationship or remove the join.",
                span=span,
            )
        return self.join


@dataclass(frozen=True)
class Output:
    label: str
    field: Field
    outer_side: bool
    span: Span | None = None

    def __post_init__(self) -> None:
        require_name(self.label)


def require_unique_outputs(outputs: tuple[Output, ...]) -> None:
    seen: set[str] = set()
    for output in outputs:
        if output.label in seen:
            raise QueryContractError(
                IssueKind.INVALID,
                "projection",
                "unique output labels",
                "Use distinct AS labels.",
                span=output.span,
            )
        seen.add(output.label)


@dataclass(frozen=True)
class ResultContract[T]:
    fields: tuple[Field, ...]
    decode: Callable[[Row], T]

    def verify(self, outputs: tuple[Output, ...]) -> None:
        expected = {field.name: field for field in self.fields}
        if set(expected) != {output.label for output in outputs} or len(
            expected
        ) != len(self.fields):
            raise QueryContractError(
                IssueKind.INVALID,
                "projection",
                "the declared result labels",
                "Align the AS labels and the result contract.",
            )
        for output in outputs:
            field = expected[output.label]
            if output.field.scalar != field.scalar:
                raise QueryContractError(
                    IssueKind.INVALID,
                    field.name,
                    field.scalar,
                    "Change the projection or use another result contract.",
                    span=output.span,
                )
            if not field.nullable and (output.field.nullable or output.outer_side):
                cause = (
                    "LEFT JOIN widens the optional side."
                    if output.outer_side
                    else "The selected field permits NULL."
                )
                raise QueryContractError(
                    IssueKind.INVALID,
                    field.name,
                    f"a non-null {field.scalar}",
                    f"Use a non-null field or widen the result. {cause}",
                    span=output.span,
                )
