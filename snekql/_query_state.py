"""Query state: the immutable description a Query Builder produces.

This module is the seam shared by the Query Builder (which produces state),
Query Compilation (which lowers state to backend Dialect SQL), and
Materialization (which decodes rows into the result shape). It owns the state
dataclasses plus the ownership and shape accessors that interpret and guard
their contents, so none of the three layers needs to import another. Scope
policy -- which tables an operand may reference -- lives in
:mod:`snekql._query_scope`, which imports downward into this module.
"""

lazy from dataclasses import dataclass, replace
lazy from typing import Any, Literal, cast

lazy from snekql._dialect_expr import SqlCompilable
lazy from snekql._named_projection import NamedProjection
lazy from snekql.errors import (
    ModelDeclarationError,
    QueryConstructionError,
)
lazy from snekql.expressions import (
    DoNothing,
    DoUpdate,
    _Aggregate,
    _Assignment,
    _OrderBy,
    _PredicateNode,
    _Scalar,
)
lazy from snekql.model import (
    Model,
    Table,
    require_model_columns,
)
lazy from snekql.storage import Attr, FKAttr, _DeferredFKAttr

# A projectable expression: a column, an aggregate over a column, a scalar
# subquery standing in for a single value, or an open-AST dialect expression
# (e.g. a MariaDB JSON path operator) the core renders/decodes structurally.
type Selectable = (
    Attr[Any, Any, Any, Any, Any]
    | _Aggregate[Any, Any]
    | _Scalar[Any, Any, Any]
    | SqlCompilable
)


type JoinType = Literal["INNER", "LEFT"]
type LockWait = Literal["block", "nowait", "skip_locked"]


@dataclass(frozen=True)
class JoinSpec:
    """One joined table and the ON predicate that brings it into scope."""

    model: type[Table[Any]]
    join_type: JoinType
    predicate: _PredicateNode[Any]


@dataclass(frozen=True)
class SelectState:
    model: type[Table[Any]]
    fields: tuple[Selectable, ...]
    named_projection: NamedProjection | None = None
    returns_model: bool = False
    distinct: bool = False
    lock_wait: LockWait | None = None
    predicates: tuple[_PredicateNode[Any], ...] = ()
    groupings: tuple[Attr[Any, Any, Any, Any, Any] | SqlCompilable, ...] = ()
    having: tuple[_PredicateNode[Any], ...] = ()
    orderings: tuple[_OrderBy[Any], ...] = ()
    limit_value: int | None = None
    offset_value: int | None = None
    joins: tuple[JoinSpec, ...] = ()
    compound: CompoundSpec | None = None

    def result_models(self) -> tuple[type[Table[Any]], ...]:
        """Return the base model followed by each joined model, in join order."""

        return (self.model, *(join.model for join in self.joins))


@dataclass(frozen=True)
class CompoundSpec:
    """A binary set operation retaining SQL expression-tree grouping."""

    left: SelectState
    right: SelectState
    operator: Literal["UNION", "UNION ALL"]


@dataclass(frozen=True)
class UpdateState:
    model: type[Table[Any]]
    assignments: tuple[_Assignment[Any], ...] = ()
    explicit_all: bool = False
    predicates: tuple[_PredicateNode[Any], ...] = ()
    named_projection: NamedProjection | None = None
    returning: bool = False
    returning_fields: tuple[Selectable, ...] = ()


@dataclass(frozen=True)
class DeleteState:
    model: type[Table[Any]]
    explicit_all: bool = False
    predicates: tuple[_PredicateNode[Any], ...] = ()
    named_projection: NamedProjection | None = None
    returning: bool = False
    returning_fields: tuple[Selectable, ...] = ()


@dataclass(frozen=True, repr=False)
class _InsertValues:
    """Validated statement inputs. Never a result model or a pending instance."""

    model: type[Table[Any]]
    fields: frozendict[str, object]


@dataclass(frozen=True)
class InsertState:
    """Immutable insert-statement state shared by every insert query variant.

    ``rows`` holds the pending model instances to persist (one for a single
    insert, many for a bulk insert). ``conflict_targets`` and ``conflict_action``
    describe optional atomic handling for a unique-key collision. ``returning``
    records whether the write should yield rows via ``RETURNING``;
    ``returning_fields`` records an explicit column projection for that clause
    (empty means project every column and decode each row into a Row model).
    ``multi`` records whether the builder was created from a sequence, so an
    empty bulk batch stays typed and executable as a no-op even though it carries
    no rows to read a model from. `destination` retains the model supplied to
    an explicit batch, including its backend and projection checks.
    """

    rows: tuple[Table[Any] | _InsertValues, ...]
    destination: type[Table[Any]] | None = None
    conflict_action: DoUpdate[Any] | type[DoNothing] | None = None
    conflict_targets: tuple[Attr[Any, Any, Any, Any, Any], ...] = ()
    named_projection: NamedProjection | None = None
    returning: bool = False
    returning_fields: tuple[Selectable, ...] = ()
    multi: bool = False

    def model(self) -> type[Table[Any]] | None:
        """Keep an explicit destination even when an insert batch is empty."""

        if self.destination is not None:
            return self.destination
        if not self.rows:
            return None
        first = self.rows[0]
        return first.model if isinstance(first, _InsertValues) else type(first)


type WriteState = InsertState | UpdateState | DeleteState


def replace_query_state[StateT: SelectState | WriteState](
    state: StateT, **changes: Any
) -> StateT:
    """Copy owned plain records without generic dataclass field discovery.

    These exact record classes contain only ordinary constructor fields. Merge
    into a fresh mapping, retaining every field (including future additions),
    then run the normal constructor. Subclasses keep dataclasses.replace's
    handling of slots, InitVars and non-init fields. Never mutate the source
    mapping: other query branches may still hold it.
    """
    if type(state) not in (SelectState, InsertState, UpdateState, DeleteState):
        return replace(state, **changes)
    return type(state)(**(vars(state) | changes))


def require_field(value: object) -> Attr[Any, Any, Any, Any, Any]:
    if not isinstance(value, Attr):
        msg = "select requires a model or field"
        raise QueryConstructionError(msg)
    return cast("Attr[Any, Any, Any, Any, Any]", value)


def require_selectable(value: object) -> Selectable:
    # Plain columns are the overwhelmingly common selectable; test the concrete
    # ``Attr`` first so the hot path never reaches the structural
    # ``SqlCompilable`` protocol check (a runtime-checkable ``isinstance`` that
    # walks the operand's attributes). Dialect leaves -- the only ``SqlCompilable``
    # values -- are disjoint from ``Attr``/``Aggregate``/``Scalar``, so the
    # reordering selects the same branch for every value.
    if isinstance(value, Attr):
        return cast("Attr[Any, Any, Any, Any, Any]", value)
    if isinstance(value, _Aggregate):
        return cast("_Aggregate[Any, Any]", value)
    if isinstance(value, _Scalar):
        return cast("_Scalar[Any, Any, Any]", value)
    if isinstance(value, SqlCompilable):
        return value
    return require_field(value)


def require_subquery_state(subquery: object) -> SelectState:
    """Return a nested query's compiled state, rejecting non-select operands."""

    state = getattr(subquery, "state", None)
    if not isinstance(state, SelectState):
        msg = "a subquery requires a select query"
        raise QueryConstructionError(msg)
    return state


def require_single_column_subquery(subquery: object) -> SelectState:
    """Return a nested query's state, requiring it to project exactly one column.

    ``IN (subquery)`` and scalar subqueries are only meaningful against a
    single-column select; a model select (every column) or a multi-column tuple
    select is rejected at construction.
    """

    state = require_subquery_state(subquery)
    if (
        state.returns_model
        or state.named_projection is not None
        or len(state.fields) != 1
    ):
        msg = "a subquery value set must select exactly one column"
        raise QueryConstructionError(msg)
    return state


def require_column_name(column: Attr[Any, Any, Any, Any, Any]) -> str:
    if column.name is None:
        msg = "field is not bound to a model"
        raise QueryConstructionError(msg)
    return column.name


def require_column_model(column: Attr[Any, Any, Any, Any, Any]) -> type[Table[Any]]:
    owner = getattr(column, "_query_relation", column.owner)
    if owner is None:
        msg = "field is not bound to a model"
        raise QueryConstructionError(msg)
    model = cast("type[Table[Any]]", owner)
    try:
        _ = require_model_columns(model)
    except ModelDeclarationError as error:
        msg = "field is not bound to a table model"
        raise QueryConstructionError(msg) from error
    return model


def selectable_owner_model(field: Selectable) -> type[Table[Any]]:
    """Return the table model owning a selectable (column or aggregate).

    An aggregate carries its owner directly (the wrapped column's table, or the
    model for ``COUNT(*)``), so the scope check can treat columns and aggregates
    uniformly. A scalar subquery has no single owning table -- it correlates to
    whatever enclosing scope it references -- so it is not a valid argument here;
    callers handle scalar fields before reaching this seam.
    """

    # A bound column is the common case; resolve it before the structural
    # ``SqlCompilable`` protocol check (an attribute-walking runtime-checkable
    # ``isinstance``). ``Attr`` is disjoint from the other selectable kinds, so
    # the fast path never changes which branch a value takes.
    if isinstance(field, Attr):
        return require_column_model(field)
    if isinstance(field, _Scalar):
        msg = "a scalar subquery has no single owning table"
        raise QueryConstructionError(msg)
    if isinstance(field, SqlCompilable):
        # A dialect expression names its own owning table; the core scope-checks
        # it through this seam without knowing the concrete leaf type.
        return field.__owner_model__()
    # Only an aggregate remains: it carries its owning table directly.
    if isinstance(field.column, Attr):
        return require_column_model(field.column)
    if isinstance(field.column, SqlCompilable):
        return field.column.__owner_model__()
    owner = field.owner
    if owner is None:
        msg = "aggregate is not bound to a table model"
        raise QueryConstructionError(msg)
    model = cast("type[Table[Any]]", owner)
    try:
        _ = require_model_columns(model)
    except ModelDeclarationError as error:
        msg = "aggregate is not bound to a table model"
        raise QueryConstructionError(msg) from error
    return model


def model_projection_uses_checked_anchor(state: SelectState, model_meta: type) -> bool:
    """Whether a whole-model projection repeats the checked anchor's facts.

    Call only after build_select has validated the anchor metadata and the
    namespace has checked its backend. Exact builtin descriptors cannot run
    extension hooks while resolving ownership; every field must still name
    that same anchor (including alias relation identity). Other expressions,
    custom descriptor subclasses and custom metaclasses retain general dispatch.
    Nothing is cached across calls or across query branches.
    """
    if type(state.model) is not model_meta and type(state.model) is not type:
        return False
    return all(
        (type(field) is FKAttr or type(field) is Attr or type(field) is _DeferredFKAttr)
        and getattr(field, "_query_relation", field.owner) is state.model
        for field in state.fields
    )


def require_model_returning_fields(
    model_class: type[Table[Any]] | None,
    fields: tuple[object, ...],
) -> tuple[Selectable, ...]:
    """Validate an explicit ``returning()`` projection against a written model.

    Each field must be a plain column bound to a table model; when the model is
    known it must be a column of that model. Explicit batch destinations preserve
    this ownership check even when there are no rows to insert.
    """

    columns = require_model_columns(model_class) if model_class is not None else None
    selectables: list[Selectable] = []
    for field in fields:
        column = require_field(field)
        name = require_column_name(column)
        owner = require_column_model(column)
        if columns is not None and (name not in columns or owner is not model_class):
            msg = "returning() column must belong to the written model"
            raise QueryConstructionError(msg)
        selectables.append(column)
    return tuple(selectables)


def require_returning_fields(
    state: InsertState,
    fields: tuple[object, ...],
) -> tuple[Selectable, ...]:
    """Validate an insert ``returning()`` projection against inserted rows."""

    return require_model_returning_fields(state.model(), fields)


def require_insert_model(row: object) -> type[Table[Any]]:
    if not isinstance(row, Model):
        msg = "insert requires a snekql model instance"
        raise QueryConstructionError(msg)
    model_row = cast("Model[Any]", row)
    if model_row._snekql_state_name() != "Pending":  # noqa: SLF001
        msg = "insert requires a Pending model instance"
        raise QueryConstructionError(msg)
    return cast("type[Table[Any]]", model_row.__class__)
