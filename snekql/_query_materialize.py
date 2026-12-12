"""Materialization: decode database rows into a select query's result shape.

The read-side counterpart to Query Compilation. Every function here operates on
query state plus a backend tag; like compilation, it depends only on the shared
query state, never on the Query Builder classes.
"""

lazy from collections.abc import Callable, Sequence
lazy from dataclasses import dataclass

lazy from snekql._materialization_shape import (
    JoinedRowShape,
    ProjectionPresence,
    SourceDecoders,
    SourceRowShape,
    materialize_projection,
)
lazy from snekql._model_materialization import decode_model_values
lazy from snekql._query_state import (
    InsertState,
    SelectState,
    WriteState,
)
lazy from snekql._value_decode import resolve_projection_decoder
lazy from snekql.errors import ParseMode, QueryCompilationError, _InvalidValueError
lazy from snekql.model import require_model_columns
lazy from snekql.storage import StorageBackend


@dataclass(frozen=True, slots=True)
class SelectMaterialization:
    """Capture a select's source shape and validation policy once per plan.

    Row spans, projection decoders and nullable owners are execution-local
    facts, not work to repeat for every buffered or streamed row.
    """

    # Consumption facts followed by source shape facts.
    backend: StorageBackend
    state: SelectState
    parse: ParseMode
    joined: JoinedRowShape | None
    presence: ProjectionPresence
    width: int
    decoders: tuple[Callable[[object], object], ...]
    source: SourceRowShape | None
    joined_decoders: tuple[SourceDecoders, ...]

    @classmethod
    def for_state(
        cls, state: SelectState, *, backend: StorageBackend, parse: ParseMode
    ) -> SelectMaterialization:
        """Resolve whole-source shapes separately from fixed projections."""
        joined = (
            JoinedRowShape.for_sources(state.model, state.joins)
            if state.returns_model and state.joins
            else None
        )
        source = (
            SourceRowShape.for_source(state.model)
            if state.returns_model and not state.joins
            else None
        )
        presence = ProjectionPresence.for_state(state)
        decoders = (
            tuple(
                resolve_projection_decoder(
                    column,
                    nullable_models=frozenset(),
                    backend=backend,
                    parse=parse,
                )
                for column in state.fields
            )
            if parse != "no"
            and (
                not state.returns_model
                or (source is not None and source.projection is not None)
            )
            else ()
        )
        return cls(
            state=state,
            backend=backend,
            parse=parse,
            joined=joined,
            presence=presence,
            width=len(joined.sql_fields)
            if joined
            else len(state.fields) + len(presence.hidden),
            joined_decoders=joined.resolve_decoders(backend=backend, parse=parse)
            if joined is not None
            else (),
            source=source,
            decoders=decoders,
        )

    def materialize(self, row: Sequence[object]) -> object:
        """Decode the result without reconstructing source widths or presence."""
        if len(row) != self.width:
            msg = "database row shape did not match select query"
            raise QueryCompilationError(msg)
        if self.joined is not None:
            return self.joined.materialize(
                row,
                backend=self.backend,
                parse=self.parse,
                decoders=self.joined_decoders,
            )
        if self.source is not None:
            return self.source.materialize(
                row, backend=self.backend, parse=self.parse, decoders=self.decoders
            )
        return materialize_projection(
            row,
            self.decoders,
            self.state.named_projection,
            parse=self.parse,
            witnesses=self.presence.witnesses,
        )


def materialize_select_row_for_backend(
    state: SelectState,
    row: Sequence[object],
    *,
    backend: StorageBackend,
    parse: ParseMode = "default",
) -> object:
    """Decode a standalone row; execution plans retain the resolved decoder."""
    return SelectMaterialization.for_state(
        state, backend=backend, parse=parse
    ).materialize(row)


def materialize_write_returning_rows_for_backend(
    state: WriteState,
    rows: Sequence[Sequence[object]],
    *,
    backend: StorageBackend,
    parse: ParseMode = "default",
) -> list[object]:
    """Materialize ``RETURNING`` rows from a write into the query result shape.

    A whole-row ``returning()`` projects every column in model declaration order,
    so each database row decodes through the full model exactly like a model
    select. An explicit projection mirrors a projection select.
    """

    model_class = state.model() if isinstance(state, InsertState) else state.model
    returning_fields = state.returning_fields
    if model_class is None:
        return []
    columns = require_model_columns(model_class)
    decoders = (
        tuple(
            resolve_projection_decoder(
                field, nullable_models=frozenset(), backend=backend, parse=parse
            )
            for field in returning_fields
        )
        if parse != "no"
        else ()
    )
    width = len(returning_fields or columns)
    materialized: list[object] = []
    for index, row in enumerate(rows):
        if len(row) != width:
            msg = "returning row shape did not match the projection"
            raise QueryCompilationError(msg)
        try:
            if returning_fields:
                result = materialize_projection(
                    row, decoders, state.named_projection, parse=parse
                )
            else:
                result = decode_model_values(
                    model_class, columns, row, backend=backend, parse=parse
                )
        except _InvalidValueError as error:
            failure = error.public("execute", parse, index)
        else:
            materialized.append(result)
            continue
        raise failure
    return materialized
