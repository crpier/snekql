"""Predictable relational operations over an application-provided mapping."""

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
    Members,
    Sort,
    membership,
    range_bound,
    split_members,
)
from research.candidate_lab_643.mapping import (
    ColumnRef,
    Output,
    QueryMapping,
    ResultContract,
    Table,
)


@dataclass(frozen=True)
class Select:
    mapping: QueryMapping
    outputs: tuple[tuple[str, ColumnRef], ...]
    joined: bool = False
    equalities: tuple[tuple[ColumnRef, Binding], ...] = ()
    memberships: tuple[tuple[ColumnRef, Members], ...] = ()
    order: tuple[ColumnRef, Sort] | None = None
    upper_bounds: tuple[tuple[ColumnRef, int], ...] = ()

    def left_join(self) -> Self:
        self.mapping.require_join()
        return replace(self, joined=True)

    def where_eq(self, column: ColumnRef, value: Binding) -> Self:
        return replace(self, equalities=(*self.equalities, (column, value)))

    def where_in(self, column: ColumnRef, values: Members) -> Self:
        return replace(self, memberships=(*self.memberships, (column, values)))

    def where_lt(self, column: ColumnRef, bound: int) -> Self:
        return replace(self, upper_bounds=(*self.upper_bounds, (column, bound)))

    def order_by(self, column: ColumnRef, sort: Sort) -> Self:
        if not isinstance(sort, Sort):
            raise QueryContractError(
                IssueKind.INVALID,
                "sort",
                "a Sort member",
                "Choose Sort.ASC or Sort.DESC.",
            )
        return replace(self, order=(column, sort))

    def _from(self) -> str:
        root = self.mapping.root
        source = f" FROM {root.name} {root.alias}"
        if not self.joined:
            return source
        join = self.mapping.require_join()
        pairs = " AND ".join(
            f"{root.alias}.{left} = {join.right.alias}.{right}"
            for left, right in join.pairs
        )
        return f"{source} LEFT JOIN {join.right.name} {join.right.alias} ON {pairs}"

    def _where(self, dialect: Dialect) -> tuple[str, tuple[Binding, ...]]:
        root = self.mapping.root
        root_guards = tuple(
            column.name for column, _ in self.equalities if column.alias == root.alias
        )
        root.require_scope(root_guards, write=False)
        conditions: list[str] = []
        params: list[Binding] = []
        for column, value in self.equalities:
            field = self.mapping.resolve(column, "WHERE column", joined=self.joined)
            params.append(field.bind(value, field.name))
            conditions.append(f"{column.sql} = {dialect.marker}")
        for column, items in self.memberships:
            field = self.mapping.resolve(column, "membership", joined=self.joined)
            if field.scalar != "integer":
                raise QueryContractError(
                    IssueKind.INVALID,
                    "membership",
                    "a declared integer field",
                    "Choose an integer column.",
                )
            values, include_null = split_members(items)
            conditions.append(
                membership(dialect, column.sql, values, include_null=include_null)
            )
            params.extend(values)
        for column, bound in self.upper_bounds:
            field = self.mapping.resolve(column, "range", joined=self.joined)
            params.append(range_bound(field, bound))
            conditions.append(f"{column.sql} < {dialect.marker}")
        return (" WHERE " + " AND ".join(conditions) if conditions else ""), tuple(
            params
        )

    def compile[T](self, dialect: Dialect, result: ResultContract[T]) -> Read[T]:
        root = self.mapping.root
        result.verify(
            tuple(
                Output(
                    label,
                    self.mapping.resolve(ref, label, joined=self.joined),
                    ref.alias != root.alias,
                )
                for label, ref in self.outputs
            )
        )
        order = ""
        if self.order is not None:
            column, direction = self.order
            self.mapping.resolve(column, "ORDER BY", joined=self.joined)
            order = f" ORDER BY {column.sql} {direction.value}"
        projection = ", ".join(
            f"{column.sql} AS {label}" for label, column in self.outputs
        )
        where, params = self._where(dialect)
        sql = f"SELECT {projection}{self._from()}{where}{order}"
        return Read(dialect, sql, params, result.decode)


def select(mapping: QueryMapping, /, **outputs: ColumnRef) -> Select:
    if not outputs:
        raise QueryContractError(
            IssueKind.UNSUPPORTED,
            "projection",
            "at least one named output",
            "Select a column with a label.",
        )
    return Select(mapping, tuple(outputs.items()))


@dataclass(frozen=True)
class Update:
    table: Table
    target: str
    value: Binding
    guards: tuple[tuple[str, Binding], ...] = ()

    def where_eq(self, field: str, value: Binding) -> Self:
        return replace(self, guards=(*self.guards, (field, value)))

    def compile(self, dialect: Dialect) -> Write:
        marker = dialect.marker
        field = self.table.writable_field(self.target)
        self.table.require_scope(tuple(name for name, _ in self.guards), write=True)
        assignment = field.bind(self.value, "write.target", allow_null=True)
        guards = " AND ".join(f"{name} = {marker}" for name, _ in self.guards)
        params = tuple(
            self.table.field(name, "write.scope").bind(value, name)
            for name, value in self.guards
        )
        sql = f"UPDATE {self.table.name} SET {field.name} = {marker} WHERE {guards}"  # noqa: S608 - declared identifiers
        return Write(dialect, sql, (assignment, *params))


def update(table: Table, target: str, value: Binding) -> Update:
    return Update(table, target, value)
