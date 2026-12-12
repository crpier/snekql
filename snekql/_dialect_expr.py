"""Open-AST dialect expressions: the seam a Backend Namespace extends (ADR 0004).

A dialect-specific operator (e.g. MariaDB ``JSON_EXTRACT``) is added by the
Backend Namespace as an expression object that satisfies these *structural*
protocols, never as a new core AST node or ``kind`` branch. The core renders and
materializes it by calling the protocol methods, so it stays dialect-blind: it
never imports or names the leaf type.

Two seams, matching the two places an expression can appear:

* :class:`SqlCompilable` -- the operand-render seam, so the expression works as a
  predicate operand in ``WHERE``;
* :class:`DialectSelectable` -- the projection seam (operand render plus
  ``__decode__``), so it can be projected in ``SELECT`` and Materialized to a
  typed value.

:class:`CompileCtx` is the only thing the core hands an expression at compile
time: the Dialect facts it needs to render itself (placeholder, identifier
quoting) plus a column-reference renderer that already honours the enclosing
statement's qualification strategy.
"""

lazy from collections.abc import Callable
lazy from dataclasses import dataclass
lazy from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

lazy from snekql.errors import ParseMode

if TYPE_CHECKING:
    lazy from snekql.expressions import Predicate
    lazy from snekql.model import Table
    lazy from snekql.storage import StorageBackend


@dataclass(frozen=True)
class CompileCtx:
    """Dialect facts the core injects so an expression can render itself.

    This is the contract between the core compiler and a dialect expression:
    ``placeholder`` and ``quote_identifier`` are the backend's SQL facts, and
    ``render_column`` renders an owned column descriptor as the SQL reference the
    enclosing statement would use (bare or table-qualified), so an expression
    never reimplements column qualification.
    """

    placeholder: str
    quote_identifier: Callable[[str], str]
    render_column: Callable[[Any], str]
    char_length_function: str | None = None
    compile_predicate: (
        Callable[[Predicate[Any]], tuple[str, tuple[object, ...]]] | None
    ) = None


@runtime_checkable
class SqlCompilable(Protocol):
    """A dialect operand the core renders structurally, without naming the leaf.

    ``__owner_model__`` lets the core scope-check the operand (which table it
    belongs to) without knowing the concrete type. ``__compile_sql__`` returns
    its SQL and ordered bound values, keeping dialect-specific input out of SQL
    literals.
    """

    def __owner_model__(self) -> type[Table[Any]]: ...

    def __compile_sql__(self, ctx: CompileCtx) -> tuple[str, tuple[object, ...]]: ...


@runtime_checkable
class ReferencedColumns(Protocol):
    """Row-local expressions expose their input columns for grouping checks."""

    def __referenced_columns__(self) -> tuple[object, ...]: ...


@runtime_checkable
class DialectSelectable[OwnerT: "Table[Any]", T, CompareT = T](Protocol):
    """A dialect expression owned by one table and projectable as ``T``.

    Adds the projection seam to :class:`SqlCompilable`: ``__compile_select_sql__``
    renders it in a ``SELECT`` list and ``__decode__`` converts the raw driver
    value to ``T``. Both the owner and value flow into query types through the
    ``select`` overloads; the core materializes structurally and never names the
    leaf.
    """

    def __owner_model__(self) -> type[OwnerT]: ...

    def __compile_sql__(self, ctx: CompileCtx) -> tuple[str, tuple[object, ...]]: ...

    def __compile_select_sql__(
        self, ctx: CompileCtx
    ) -> tuple[str, tuple[object, ...]]: ...

    def __decode__(self, raw: object) -> T: ...

    def __column_owner_type__(self) -> OwnerT: ...

    def __column_value_type__(self) -> T: ...

    def __accepts_comparison__(self, value: CompareT, /) -> None: ...


@runtime_checkable
class PolicySelectable(Protocol):
    """A derived output that retains its source's column-validation policy."""

    def __decode_with_policy__(
        self, raw: object, *, backend: StorageBackend, parse: ParseMode
    ) -> object: ...


@runtime_checkable
class ComparisonEncoder(Protocol):
    """An expression or derived output with its own comparison wire policy."""

    def __encode_comparison__(self, value: object) -> object: ...


@runtime_checkable
class NumericAggregatePolicy(Protocol):
    """A derived output retains SUM normalization and comparison encoding."""

    def __decode_sum__(self, raw: object) -> object: ...

    def __encode_sum_comparison__(self, value: object) -> object: ...


@runtime_checkable
class NullExtendedSelectable(Protocol):
    """Describe SQL NULL extension independently of column decoding policy."""

    def __owner_model__(self) -> type[Table[Any]]: ...

    def __nullable_when_extended__(self) -> bool: ...
