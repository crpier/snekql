"""Private typed execution plans between Query Compilation and Query Runtime.

A plan lowers one built query into the complete instruction the runtime needs:
backend identity, SQL, parameters, result cardinality, and materialization policy.
The runtime executes that instruction without naming Query Builder classes.
"""

lazy from collections.abc import Sequence
lazy from dataclasses import dataclass, field
lazy from typing import Literal, cast

lazy from snekql._query_compile import (
    compile_select_sql_for_dialect,
    compile_select_sql_with_cardinality_limit,
    compile_write_sql_for_dialect,
)
lazy from snekql._query_dialect import QueryDialect
lazy from snekql._query_materialize import (
    SelectMaterialization,
    materialize_write_returning_rows_for_backend,
)
lazy from snekql._query_state import (
    DeleteState,
    InsertState,
    SelectState,
    UpdateState,
    WriteState,
)
lazy from snekql._telemetry import QueryDiagnostics
lazy from snekql.errors import (
    MultipleResultsError,
    NoResultError,
    ParseMode,
    QueryCompilationError,
    QueryConstructionError,
    ResultCardinalityError,
    ResultOperation,
    _InvalidValueError,
)
lazy from snekql.model import BackendFamily, require_model_backend
lazy from snekql.query import SelectValueQuery

type SelectCardinality = Literal["one", "one_or_none", "many"]
type WriteCardinality = Literal["none", "rowcount", "one", "many"]

_CARDINALITY_LIMIT = 2


@dataclass(frozen=True)
class SelectPlan[ResultT]:
    """One compiled select plus its row decoding and consumption policy."""

    sql: str
    params: tuple[object, ...]
    backend: BackendFamily
    cardinality: SelectCardinality
    _materialization: SelectMaterialization = field(repr=False)
    _identity_sql: str | None = field(default=None, repr=False)

    @property
    def requires_write_transaction(self) -> bool:
        """Expose execution policy without making runtime inspect builder state."""
        return self._materialization.state.lock_wait is not None

    @property
    def diagnostics(self) -> QueryDiagnostics:
        """Builder selects retain their existing SQL and parameter diagnostics."""

        return QueryDiagnostics(
            "select failed", self.params, self.sql, identity_sql=self._identity_sql
        )

    @property
    def fetch_limit(self) -> int | None:
        """Rows needed to distinguish zero, one, and excess results."""

        return None if self.cardinality == "many" else _CARDINALITY_LIMIT

    def materialize(self, rows: Sequence[Sequence[object]]) -> ResultT | None:
        """Materialize a capped result; many-row reads use `materialize_row`."""

        if not rows:
            if self.cardinality == "one_or_none":
                return None
            msg = "fetch_one found no row"
            raise NoResultError(msg)
        if len(rows) > 1:
            msg = f"fetch_{self.cardinality} found more than one row"
            raise MultipleResultsError(msg)
        operation = "fetch_one" if self.cardinality == "one" else "fetch_one_or_none"
        return self.materialize_row(rows[0], operation=operation)

    def materialize_row(
        self,
        row: Sequence[object],
        *,
        operation: ResultOperation = "fetch_all",
        row_index: int = 0,
    ) -> ResultT:
        """Attach execution context outside the validator exception chain."""
        try:
            return cast("ResultT", self._materialization.materialize(row))
        except _InvalidValueError as error:
            failure = error.public(operation, self._materialization.parse, row_index)
        raise failure


@dataclass(frozen=True)
class WritePlan[ResultT]:
    """One compiled write plus its result cardinality and materialization policy."""

    sql: str | None
    params: tuple[object, ...]
    backend: BackendFamily
    cardinality: WriteCardinality
    _state: WriteState = field(repr=False)
    _parse: ParseMode = field(repr=False)

    @property
    def diagnostics(self) -> QueryDiagnostics:
        """Builder writes retain their existing SQL and parameter diagnostics."""

        return QueryDiagnostics("write failed", self.params, self.sql or "")

    @property
    def fetch_limit(self) -> int | None:
        """Collect RETURNING rows; skip fetching for commands without rows."""

        return None if self.returns_rows else 0

    @property
    def returns_rows(self) -> bool:
        """Whether execution must collect RETURNING rows."""

        return self.cardinality in ("one", "many")

    def materialize(
        self,
        *,
        rowcount: int,
        rows: Sequence[Sequence[object]],
    ) -> ResultT:
        """Turn driver output into the result promised by this write plan."""

        if self.cardinality == "none":
            return cast("ResultT", None)
        if self.cardinality == "rowcount":
            return cast("ResultT", rowcount)
        if self.cardinality == "one" and len(rows) != 1:
            msg = f"single-row RETURNING expected exactly one row; received {len(rows)}"
            raise ResultCardinalityError(msg)
        materialized = materialize_write_returning_rows_for_backend(
            self._state,
            rows,
            backend=self.backend,
            parse=self._parse,
        )
        if self.cardinality == "many":
            return cast("ResultT", materialized)
        return cast("ResultT", materialized[0])


def validate_select_consumption(
    query: object, *, cardinality: SelectCardinality
) -> None:
    """Reject an optional scalar read whose SQL NULL could mean an absent row."""

    if cardinality == "one_or_none" and isinstance(query, SelectValueQuery):
        msg = (
            "fetch_one_or_none cannot disambiguate a missing row from a SQL "
            "NULL value for a single-value select; use fetch_one, or "
            "fetch_all / a tuple select including a non-nullable column"
        )
        raise QueryConstructionError(msg)


def select_query_backend(query: object) -> BackendFamily:
    """Check select shape and family without compiling SQL or opening a cursor."""

    state = getattr(query, "state", None)
    if not isinstance(state, SelectState):
        msg = "fetch requires a select query"
        raise QueryCompilationError(msg)
    return require_model_backend(state.model)


def compile_select_plan_for_dialect(
    query: object,
    dialect: QueryDialect,
    *,
    cardinality: SelectCardinality,
    parse: ParseMode = "default",
    allow_buffered_limit: bool = False,
) -> SelectPlan[object]:
    """Lower one select shape into a typed execution plan."""

    validate_select_consumption(query, cardinality=cardinality)
    state = getattr(query, "state", None)
    if not isinstance(state, SelectState):
        msg = "fetch requires a select query"
        raise QueryCompilationError(msg)
    backend = require_model_backend(state.model)
    materialization = SelectMaterialization.for_state(
        state, backend=backend, parse=parse
    )
    identity_sql = None
    if (
        allow_buffered_limit
        and dialect.buffers_select_on_execute
        and cardinality != "many"
        and state.lock_wait is None
        and (state.limit_value is None or state.limit_value > _CARDINALITY_LIMIT)
    ):
        # A fetchmany(2) cap is too late for backends that buffer on execute.
        sql, params, identity_sql = compile_select_sql_with_cardinality_limit(
            state,
            dialect,
            limit=_CARDINALITY_LIMIT,
            joined_shape=materialization.joined,
        )
    else:
        sql, params = compile_select_sql_for_dialect(
            state, dialect, joined_shape=materialization.joined
        )
    return SelectPlan(
        sql=sql,
        params=params,
        backend=backend,
        cardinality=cardinality,
        _materialization=materialization,
        _identity_sql=identity_sql,
    )


def compile_write_plan_for_dialect(
    query: object,
    dialect: QueryDialect,
    *,
    parse: ParseMode = "default",
) -> WritePlan[object]:
    """Lower one write shape into a typed execution plan.

    Empty batches execute no SQL and retain their declared destination's backend.
    """

    state = getattr(query, "state", None)
    if not isinstance(state, InsertState | UpdateState | DeleteState):
        msg = "execute requires a write query"
        raise QueryCompilationError(msg)
    if isinstance(state, InsertState):
        model = state.model()
        if model is None:
            msg = "insert plan lost its model"
            raise QueryCompilationError(msg)
        backend = require_model_backend(model)
        cardinality: WriteCardinality = (
            ("many" if state.multi else "one") if state.returning else "none"
        )
        if not state.rows:
            return WritePlan(
                sql=None,
                params=(),
                backend=backend,
                cardinality=cardinality,
                _state=state,
                _parse=parse,
            )
    else:
        backend = require_model_backend(state.model)
        cardinality = "many" if state.returning else "rowcount"
    sql, params = compile_write_sql_for_dialect(query, dialect)
    return WritePlan(
        sql=sql,
        params=params,
        backend=backend,
        cardinality=cardinality,
        _state=state,
        _parse=parse,
    )
