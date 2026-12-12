"""Materialization-owned source payloads, presence witnesses, and joined spans.

Query Builder and Query Compilation consume the same source interpretation that
Execution Plans retain for decoding. No backend namespace or runtime is needed.
"""

lazy from collections.abc import Callable, Mapping, Sequence
lazy from dataclasses import dataclass
lazy from typing import Any

lazy from snekql._aliases import _AliasRelation
lazy from snekql._column_protocols import is_sql_compilable
lazy from snekql._cte import _CteOutput, _CtePresence, _CteRelation
lazy from snekql._dialect_expr import CompileCtx, NullExtendedSelectable
lazy from snekql._model_materialization import decode_model_row, decode_model_values
lazy from snekql._named_projection import NamedProjection
lazy from snekql._query_state import (
    JoinSpec,
    Selectable,
    SelectState,
    selectable_owner_model,
)
lazy from snekql._value_decode import resolve_projection_decoder
lazy from snekql.errors import ParseMode, QueryCompilationError, _InvalidValueError
lazy from snekql.expressions import (
    ColumnComparisonPredicate,
    ComparisonPredicate,
    CompoundPredicate,
    NullPredicate,
    Predicate,
)
lazy from snekql.model import Table, require_model_columns, require_model_table_name
lazy from snekql.storage import Attr, StorageBackend

type SourceDecoders = tuple[Callable[[object], object], ...]


def materialize_projection(
    row: Sequence[object],
    decoders: SourceDecoders,
    projection: NamedProjection | None,
    *,
    parse: ParseMode,
    witnesses: tuple[int | None, ...] = (),
) -> object:
    """Decode projection slots once, then apply any named destination contract."""
    if parse == "no":
        values = tuple(row[: len(witnesses)] if witnesses else row)
    else:
        if (len(witnesses) or len(row)) != len(decoders):
            msg = "database row width does not match projection"
            raise QueryCompilationError(msg)
        decoded: list[object] = []
        for index, decode in enumerate(decoders):
            try:
                witness = witnesses[index] if witnesses else None
                if witness is not None and row[witness] is None and row[index] is None:
                    decoded.append(None)
                else:
                    decoded.append(decode(row[index]))
            except Exception as error:
                slot = projection.labels[index] if projection is not None else index
                raise _InvalidValueError(error, slot) from None
        values = tuple(decoded)
    if projection is not None:
        return projection.materialize(values, parse=parse)
    return values[0] if len(values) == 1 else values


@dataclass(frozen=True, slots=True)
class _TablePresence:
    """A derived table's marker distinguishes a matched all-NULL payload."""

    source: type[Table[Any]]
    name: str

    def __owner_model__(self) -> type[Table[Any]]:
        return self.source

    def __compile_sql__(self, ctx: CompileCtx) -> tuple[str, tuple[object, ...]]:
        owner = ctx.quote_identifier(require_model_table_name(self.source))
        return f"{owner}.{ctx.quote_identifier(self.name)}", ()


@dataclass(frozen=True, slots=True)
class SourceRowShape:
    """One source's visible payload and optional hidden presence witness.

    Presence is separate from the payload: a real all-NULL row remains a row,
    and adding its witness cannot change model field names or named bindings.
    """

    # SQL payload and presence precede the decoded row contract.
    payload: tuple[Selectable, ...]
    presence: _TablePresence | _CtePresence | None
    column_names: tuple[str, ...]
    projection: NamedProjection | None
    row_model: type[Table[Any]] | None
    model_columns: Mapping[str, Attr[Any, Any, Any, Any, Any]] | None
    inherited: ProjectionPresence | None = None

    @classmethod
    def for_source(
        cls, source: type[Table[Any]], *, presence: bool = False
    ) -> SourceRowShape:
        """Resolve source policy once, including aliases and query-only rows."""
        if issubclass(source, _CteRelation):
            projection = source.definition.state.named_projection
            if projection is None:
                msg = "CTE row requires a named result contract"
                raise QueryCompilationError(msg)
            payload = tuple(
                _CteOutput[Any, Any, Any](position=position, relation=source)
                for position in range(len(source.definition.layout.slots))
            )
            return cls(
                payload=payload,
                inherited=ProjectionPresence.for_fields(payload, ()),
                presence=_CtePresence(source) if presence else None,
                column_names=(),
                row_model=None,
                model_columns=None,
                projection=projection,
            )
        columns = require_model_columns(source)
        marker: _TablePresence | None = None
        if presence:
            names = {name.casefold() for name in columns}
            marker_name = "__snekql_present"
            while marker_name.casefold() in names:
                marker_name += "_"
            marker = _TablePresence(source, marker_name)
        row_model = (
            source.source_model if issubclass(source, _AliasRelation) else source
        )
        model_columns = (
            require_model_columns(row_model) if row_model is not source else columns
        )
        # A reordered alias retains the general name-based materialization path.
        if row_model is not source and tuple(model_columns) != tuple(columns):
            model_columns = None
        return cls(
            payload=tuple(columns.values()),
            presence=marker,
            column_names=tuple(columns),
            row_model=row_model,
            model_columns=model_columns,
            projection=None,
        )

    @property
    def fields(self) -> tuple[Selectable, ...]:
        """SQL fields include the witness only after the visible payload."""
        fields = self.payload
        if self.inherited:
            fields = (*fields, *self.inherited.hidden)
        return (*fields, self.presence) if self.presence is not None else fields

    @property
    def presence_name(self) -> str | None:
        """Only physical sources need an extra derived-table SELECT."""
        return self.presence.name if isinstance(self.presence, _TablePresence) else None

    @property
    def width(self) -> int:
        """The witness contributes one SQL field, never a decoded field."""
        return (
            len(self.payload)
            + (len(self.inherited.hidden) if self.inherited else 0)
            + int(self.presence is not None)
        )

    def materialize(
        self,
        row: Sequence[object],
        *,
        backend: StorageBackend,
        parse: ParseMode,
        presence_index: int | None = None,
        decoders: SourceDecoders = (),
    ) -> object:
        """Decode exactly this source's span, never exposing its witness."""
        if presence_index is not None and row[presence_index] is None:
            return None
        payload = row[: len(self.payload)]
        if self.projection is not None:
            return materialize_projection(
                row[: self.width - int(self.presence is not None)],
                decoders,
                self.projection,
                parse=parse,
                witnesses=self.inherited.witnesses if self.inherited else (),
            )
        if self.row_model is None:
            msg = "source row lost its model contract"
            raise QueryCompilationError(msg)
        if self.model_columns is not None:
            return decode_model_values(
                self.row_model,
                self.model_columns,
                payload,
                backend=backend,
                parse=parse,
            )
        return decode_model_row(
            self.row_model,
            dict(zip(self.column_names, payload, strict=True)),
            backend=backend,
            parse=parse,
        )


def _required_operands(predicate: Predicate[Any]) -> tuple[object, ...]:
    """Only proof from a required conjunct survives arbitrary schema drift."""
    if isinstance(predicate, ColumnComparisonPredicate):
        return predicate.operand, predicate.other
    if isinstance(predicate, ComparisonPredicate) or (
        isinstance(predicate, NullPredicate) and predicate.negated
    ):
        return (predicate.operand,)
    if isinstance(predicate, CompoundPredicate) and predicate.operator == "AND":
        return tuple(
            operand
            for child in predicate.children
            for operand in _required_operands(child)
        )
    return ()


def comparison_witness(join: JoinSpec, fields: tuple[Selectable, ...]) -> int | None:
    """A direct SQL comparison cannot match a NULL operand, even under drift."""
    operands = _required_operands(join.predicate)
    for index, field in enumerate(fields):
        if (
            isinstance(field, Attr)
            and selectable_owner_model(field) is join.model
            and not is_sql_compilable(field)
            and any(field is operand for operand in operands)
        ):
            return index
    return None


def _hidden_witness(join: JoinSpec) -> tuple[Selectable, SourceRowShape | None]:
    """Reuse an unselected comparison key before deriving a physical marker."""
    if not issubclass(join.model, _CteRelation):
        columns = tuple(require_model_columns(join.model).values())
        index = comparison_witness(join, columns)
        if index is not None:
            return columns[index], None
    shape = SourceRowShape.for_source(join.model, presence=True)
    if shape.presence is None:
        msg = "nullable source lost its presence witness"
        raise QueryCompilationError(msg)
    return shape.presence, shape


@dataclass(frozen=True, slots=True)
class ProjectionPresence:
    """SQL evidence for nullable slots, shared by compilation and decoding."""

    witnesses: tuple[int | None, ...] = ()
    hidden: tuple[Selectable, ...] = ()
    sources: tuple[tuple[type[Table[Any]], SourceRowShape], ...] = ()

    @classmethod
    def for_state(cls, state: SelectState) -> ProjectionPresence:
        if state.returns_model:
            return cls()
        return cls.for_fields(state.fields, state.joins)

    @classmethod
    def for_fields(
        cls, fields: tuple[Selectable, ...], joins: tuple[JoinSpec, ...]
    ) -> ProjectionPresence:
        witnesses: list[int | None] = [None] * len(fields)
        hidden: list[Selectable] = []
        sources: list[tuple[type[Table[Any]], SourceRowShape]] = []
        for position, field in enumerate(fields):
            if isinstance(field, _CteOutput):
                name = field.relation.definition.layout.witness_names[field.position]
                if name is not None:
                    # An outer LEFT join also nulls this inherited marker.
                    witnesses[position] = len(fields) + len(hidden)
                    hidden.append(_TablePresence(field.relation, name))
        for join in joins:
            if join.join_type != "LEFT":
                continue
            index = comparison_witness(join, fields)
            for position, field in enumerate(fields):
                if (
                    witnesses[position] is not None
                    or not (
                        isinstance(field, Attr)
                        or (
                            isinstance(field, NullExtendedSelectable)
                            and field.__nullable_when_extended__()
                        )
                    )
                    or selectable_owner_model(field) is not join.model
                ):
                    continue
                if index is None:
                    marker, shape = _hidden_witness(join)
                    index = len(fields) + len(hidden)
                    hidden.append(marker)
                    if shape is not None:
                        sources.append((join.model, shape))
                witnesses[position] = index
        return cls(tuple(witnesses), tuple(hidden), tuple(sources))


@dataclass(frozen=True, slots=True)
class _RowSpan:
    """A source's fixed position and null-extension policy in one joined row."""

    presence_index: int | None
    offset: int
    shape: SourceRowShape


@dataclass(frozen=True, slots=True)
class JoinedRowShape:
    """The ordered fields and spans shared by SQL emission and row decoding."""

    fields: tuple[Selectable, ...]
    spans: tuple[_RowSpan, ...]

    @property
    def sql_fields(self) -> tuple[Selectable, ...]:
        """Only SQL and the materializer see additional presence fields."""
        return tuple(field for span in self.spans for field in span.shape.fields)

    @property
    def inherited_indices(self) -> tuple[int, ...]:
        """Slot evidence is not part of a joined row's DISTINCT identity.

        A whole source's own row marker is different: absence and a present
        model containing only NULLs are different public joined results.
        """
        return tuple(
            span.offset + len(span.shape.payload) + position
            for span in self.spans
            if span.shape.inherited is not None
            for position in range(len(span.shape.inherited.hidden))
        )

    @classmethod
    def for_sources(
        cls, model: type[Table[Any]], joins: tuple[JoinSpec, ...]
    ) -> JoinedRowShape:
        """Concentrate expansion, hidden fields, and offsets in one interpretation."""
        fields: list[Selectable] = []
        spans: list[_RowSpan] = []
        offset = 0
        for join in (None, *joins):
            source = model if join is None else join.model
            shape = SourceRowShape.for_source(source)
            index = None
            if join is not None and join.join_type == "LEFT":
                index = comparison_witness(join, shape.payload)
                if index is None:
                    shape = SourceRowShape.for_source(source, presence=True)
                    index = shape.width - 1
            spans.append(_RowSpan(shape=shape, offset=offset, presence_index=index))
            fields.extend(shape.payload)
            offset += shape.width
        return cls(fields=tuple(fields), spans=tuple(spans))

    def resolve_decoders(
        self, *, backend: StorageBackend, parse: ParseMode
    ) -> tuple[SourceDecoders, ...]:
        """Bind named-source wire decoders without changing SQL spans or presence."""
        if parse == "no" or not any(
            span.shape.projection is not None for span in self.spans
        ):
            return ()
        return tuple(
            tuple(
                resolve_projection_decoder(
                    field,
                    nullable_models=frozenset(),
                    backend=backend,
                    parse=parse,
                )
                for field in span.shape.payload
            )
            if span.shape.projection is not None
            else ()
            for span in self.spans
        )

    def materialize(
        self,
        row: Sequence[object],
        *,
        backend: StorageBackend,
        parse: ParseMode,
        decoders: tuple[SourceDecoders, ...] = (),
    ) -> tuple[object, ...]:
        """Split joined rows using the same spans that expanded the SQL fields."""
        results: list[object] = []
        for index, span in enumerate(self.spans):
            try:
                result = span.shape.materialize(
                    row[span.offset : span.offset + span.shape.width],
                    backend=backend,
                    parse=parse,
                    presence_index=span.presence_index,
                    decoders=decoders[index] if decoders else (),
                )
            except _InvalidValueError as error:
                error.path = (index, *error.path)
                raise
            results.append(result)
        return tuple(results)
