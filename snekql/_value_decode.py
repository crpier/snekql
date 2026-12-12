"""Decode SQL output values without constructing intermediate result models."""

lazy from collections.abc import Callable
lazy from decimal import Decimal
lazy from functools import cache, partial
lazy from typing import Any, cast

lazy from pydantic import TypeAdapter

lazy from snekql._column_protocols import is_dialect_selectable, is_policy_selectable
lazy from snekql._cte import _CteOutput
lazy from snekql._dialect_expr import (
    DialectSelectable,
    NullExtendedSelectable,
    NumericAggregatePolicy,
    PolicySelectable,
)
lazy from snekql._literal import _IntegerLiteral
lazy from snekql._query_state import (
    Selectable,
    require_column_model,
    require_field,
    require_single_column_subquery,
)
lazy from snekql._value_expression import ValueExpression
lazy from snekql.errors import ParseMode, QueryCompilationError
lazy from snekql.expressions import _Aggregate, _Scalar
lazy from snekql.storage import Attr, StorageBackend, _annotation_core_types

type _ScalarDomain = int | float | Decimal | str | bytes | bool


@cache
def _scalar_adapter(domain: type[_ScalarDomain]) -> TypeAdapter[_ScalarDomain]:
    """Only the fixed SQL scalar domains are shared across executions."""
    return TypeAdapter(domain)


def _scalar_decoder(
    domain: type[_ScalarDomain], parse: ParseMode
) -> Callable[[object], object]:
    adapter = _scalar_adapter(domain)
    strict = True if parse == "strict" else None

    def decode(value: object) -> object:
        return adapter.validate_python(value, strict=strict)

    return decode


def _sum_domain(
    source: Attr[Any, Any, Any, Any, Any] | type[int | float],
) -> type[int | float | Decimal]:
    """Use the logical number, without the input column's value constraints."""
    if not isinstance(source, Attr):
        return source
    kinds = _annotation_core_types(source._resolved_logical_type())  # noqa: SLF001
    if Decimal in kinds:
        return Decimal
    if float in kinds:
        return float
    return int


def _normalize_sum(column: Attr[Any, Any, Any, Any, Any], value: object) -> object:
    """Decode a standalone derived numeric total."""
    return _scalar_decoder(_sum_domain(column), "default")(value)


def _extremum_decoder(
    source: object, *, backend: StorageBackend, parse: ParseMode
) -> Callable[[object], object] | None:
    """Use an extremum's scalar result domain, not the input field's constraints.

    Keep custom expression policies, JSON and non-scalar wire representations
    on their own decoding paths, including through derived references.
    """
    while type(source) is _CteOutput:
        slot = source.__output_slot__()
        if slot.backend != backend or (
            type(slot.source) is not _CteOutput and is_dialect_selectable(slot.source)
        ):
            return None
        source = slot.source
    if (
        not isinstance(source, Attr)
        or is_policy_selectable(source)
        or source._is_json_column()  # noqa: SLF001
    ):
        return None
    kinds = _annotation_core_types(source._resolved_logical_type())  # noqa: SLF001
    for domain in (int, float, Decimal, bool, str, bytes):
        if kinds == [domain]:
            return _scalar_decoder(domain, parse)
    return None


def _decode_aggregate(
    aggregate: _Aggregate[Any, Any],
    value: object,
    *,
    backend: StorageBackend,
    parse: ParseMode,
) -> object:
    """Decode an aggregate value, normalizing across backends.

    COUNT is always an int; AVG is a float; SUM normalizes native numeric
    results. MIN/MAX use the result domain and the caller's parse mode.
    NULL over an empty set decodes to None for everything but COUNT.
    """

    if value is None and aggregate.func != "COUNT":
        return None
    if aggregate.func in ("COUNT", "AVG"):
        return _scalar_decoder(int if aggregate.func == "COUNT" else float, parse)(
            value
        )
    if aggregate.func == "SUM":
        return _decode_sum(aggregate.column, value, parse=parse)
    decode = _extremum_decoder(aggregate.column, backend=backend, parse=parse)
    if decode is not None:
        return decode(value)
    if isinstance(aggregate.column, PolicySelectable):
        return aggregate.column.__decode_with_policy__(
            value, backend=backend, parse=parse
        )
    # Nonstandard representations still require their declared decoder.
    return require_field(aggregate.column).decode(value, backend=backend, parse=parse)


def _decode_sum(column: object, value: object, *, parse: ParseMode) -> object:
    """Normalize totals according to their physical or derived output domain."""
    if isinstance(column, NumericAggregatePolicy):
        return column.__decode_sum__(value)
    return _scalar_decoder(_sum_domain(require_field(column)), parse)(value)


def _decode_selectable(
    field: Selectable,
    value: object,
    *,
    backend: StorageBackend,
    parse: ParseMode,
) -> object:
    if isinstance(field, _Scalar):
        # A scalar subquery evaluates to SQL NULL on an empty/no-match result
        # set, even over a NOT NULL inner column, so a NULL decodes to None
        # rather than through the inner column's null rejection (#203 F10).
        if value is None:
            return None
        # Otherwise decode through its single projected selectable, so an inner
        # SUM/COUNT/column normalizes exactly as it would standalone.
        inner = require_single_column_subquery(field.subquery)
        return _decode_selectable(
            inner.fields[0],
            value,
            backend=backend,
            parse=parse,
        )
    if isinstance(field, _Aggregate):
        return _decode_aggregate(field, value, backend=backend, parse=parse)
    if isinstance(field, PolicySelectable):
        return field.__decode_with_policy__(value, backend=backend, parse=parse)
    if isinstance(field, DialectSelectable):
        # Open-AST dialect expression: decode through the leaf's own seam, so the
        # raw driver value becomes the typed value the projection promised without
        # the core knowing the leaf. The decoded type is the leaf's `T`; this seam
        # is type-erased (the result shape flows through the `select` overloads).
        return cast("object", field.__decode__(value))
    if isinstance(field, Attr):
        return field.decode(value, backend=backend, parse=parse)
    msg = "a non-projectable operand cannot be materialized"
    raise QueryCompilationError(msg)


def _decode_projection_field(
    column: Selectable,
    value: object,
    *,
    nullable_models: frozenset[type[object]],
    backend: StorageBackend,
    parse: ParseMode,
) -> object:
    """Decode one projected column, tolerating a left-join's unmatched NULLs.

    A column projected from the nullable side of a LEFT join is ``None`` for an
    unmatched row even when the column is itself ``NOT NULL``; decoding that
    through the column's codec would wrongly enforce its NOT NULL constraint and
    raise. Such a ``None`` is yielded as ``None`` (the documented projection
    nullability gap) rather than crashing the fetch.
    """

    if (
        value is None
        and isinstance(column, Attr)
        and require_column_model(column) in nullable_models
    ):
        return None
    if (
        value is None
        and isinstance(column, NullExtendedSelectable)
        and column.__owner_model__() in nullable_models
        and column.__nullable_when_extended__()
    ):
        return None
    return _decode_selectable(column, value, backend=backend, parse=parse)


def resolve_projection_decoder(
    column: Selectable,
    *,
    nullable_models: frozenset[type[object]],
    backend: StorageBackend,
    parse: ParseMode,
) -> Callable[[object], object]:
    """Resolve ordinary columns and built-in derived chains for this execution.

    Structural extension seams take precedence even on Attr subclasses. Keep
    those and non-column expressions on the general decoder; never cache by
    class or globally, since ownership and validation belong to the execution.
    """
    # Built-in derived references only forward to their definition's wire
    # source. Resolve that chain with each definition's own NULL-extension
    # context; never validate its intermediate application result model.
    if type(cast("object", column)) is _CteOutput:
        reference = cast("_CteOutput[Any, Any, Any]", column)
        slot = reference.__output_slot__()
        if backend == slot.backend:
            decode = resolve_projection_decoder(
                slot.source,
                nullable_models=slot.nullable_models,
                backend=slot.backend,
                parse=parse,
            )
            if reference.relation in nullable_models:

                def decode_derived_nullable(raw: object) -> object:
                    return None if raw is None else decode(raw)

                return decode_derived_nullable
            return decode
        # Preserve the existing error boundary: an incompatible slot fails
        # when decoded, not while resolving an empty or NULL-extended read.
    if (
        isinstance(column, Attr)
        and not is_policy_selectable(column)
        and not is_dialect_selectable(column)
    ):
        decode = partial(column.decode, backend=backend, parse=parse)
        if nullable_models and require_column_model(column) in nullable_models:

            def decode_nullable(raw: object) -> object:
                return None if raw is None else decode(raw)

            return decode_nullable
        return decode
    return _resolve_expression_decoder(
        column, nullable_models=nullable_models, backend=backend, parse=parse
    )


def _resolve_expression_decoder(
    column: Selectable,
    *,
    nullable_models: frozenset[type[object]],
    backend: StorageBackend,
    parse: ParseMode,
) -> Callable[[object], object]:
    """Resolve built-in expressions off the ordinary-column dispatch path."""
    if type(column) is ValueExpression:
        decode = column.__decode__
        if nullable_models and column.owner in nullable_models:

            def decode_value_nullable(raw: object) -> object:
                # Keep NULL-extension evaluation at the original value boundary:
                # CASE/COALESCE may produce a value even without their owner row.
                if raw is None and column.__nullable_when_extended__():
                    return None
                return decode(raw)

            return decode_value_nullable
        return decode
    if type(column) is _IntegerLiteral:
        # UNION/recursive rows may differ from the declared constant. Retain the
        # policy's per-value backend/type checks, not a cached literal value.
        return partial(column.__decode_with_policy__, backend=backend, parse=parse)
    if type(column) is _Scalar:
        inner = require_single_column_subquery(column.subquery)
        decode = resolve_projection_decoder(
            inner.fields[0],
            nullable_models=frozenset(),
            backend=backend,
            parse=parse,
        )

        def decode_scalar(raw: object) -> object:
            # SQL NULL from an empty scalar bypasses even a NOT NULL source
            # codec, just as it does on the general selectable path.
            return None if raw is None else decode(raw)

        return decode_scalar
    if type(column) is _Aggregate:
        aggregate_decoder = _resolve_column_aggregate_decoder(
            column, backend=backend, parse=parse
        )
        if aggregate_decoder is not None:
            return aggregate_decoder
    return partial(
        _decode_projection_field,
        column,
        nullable_models=nullable_models,
        backend=backend,
        parse=parse,
    )


def _resolve_column_aggregate_decoder(
    aggregate: _Aggregate[Any, Any], *, backend: StorageBackend, parse: ParseMode
) -> Callable[[object], object] | None:
    """Bind aggregate codecs, retaining distinct fixed and source-policy domains."""
    source = aggregate.column
    if aggregate.func == "COUNT":
        return _scalar_decoder(int, parse)
    if aggregate.func == "AVG":
        decode = _scalar_decoder(float, parse)
    elif aggregate.func == "SUM" and type(source) is _CteOutput:
        numeric = source.__output_slot__().provenance.require_numeric_source()
        decode = _scalar_decoder(_sum_domain(numeric), parse)
    elif (
        aggregate.func in ("MIN", "MAX")
        and (scalar := _extremum_decoder(source, backend=backend, parse=parse))
        is not None
    ):
        decode = scalar
    elif aggregate.func in ("MIN", "MAX") and type(source) is _CteOutput:
        # Derived extrema adopt the definition's projection policy (including
        # dialect hooks), unlike extrema directly over a physical column.
        # Resolve through the reference to retain deferred backend failures.
        decode = resolve_projection_decoder(
            source, nullable_models=frozenset(), backend=backend, parse=parse
        )
    elif not isinstance(source, Attr):
        return None
    elif aggregate.func in ("MIN", "MAX") and not is_policy_selectable(source):
        # Extrema do not adopt dialect-only projection hooks.
        decode = partial(source.decode, backend=backend, parse=parse)
    elif aggregate.func == "SUM" and not isinstance(source, NumericAggregatePolicy):
        # SUM normalizes its SQL numeric domain, not the column's logical type.
        decode = _scalar_decoder(_sum_domain(source), parse)
    else:
        return None

    def decode_nullable(raw: object) -> object:
        return None if raw is None else decode(raw)

    return decode_nullable
