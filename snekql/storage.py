"""Physical storage declarations and derived value codecs for table models."""

lazy import annotationlib
lazy import inspect
lazy import sys
lazy from collections.abc import Callable, Mapping
lazy from dataclasses import dataclass
lazy from datetime import UTC, date, datetime, timedelta
lazy from decimal import Decimal
lazy from json import JSONDecodeError, loads
lazy from math import isfinite
lazy from types import EllipsisType, UnionType
lazy from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ForwardRef,
    Literal,
    Never,
    TypeAliasType,
    TypeForm,
    TypeVar,
    Union,
    cast,
    evaluate_forward_ref,
    get_args,
    get_origin,
    overload,
)
lazy from uuid import UUID

lazy from pydantic import (
    AfterValidator,
    AwareDatetime,
    BeforeValidator,
    PlainSerializer,
    TypeAdapter,
    ValidationError,
)
lazy from pydantic import (
    Json as _PydanticJson,
)
lazy from pydantic_core import (
    PydanticSerializationError,
)

lazy from snekql._declaration_binding import _OnceBinding
lazy from snekql._json_wire import JsonWireCodec
lazy from snekql._output_label import _NullExtendedLabel
lazy from snekql._temporal import LocalDatetime, UtcDatetime, ZonedDatetime
lazy from snekql._value_expression import ExpressionMethods, ValueExpression
lazy from snekql.defaults import LiteralDefault
lazy from snekql.errors import (
    FrozenModelError,
    ModelDeclarationError,
    ModelValidationError,
    QueryConstructionError,
    SnekqlError,
)
lazy from snekql.expressions import (
    Aggregate,
    Assignment,
    Comparable,
    InsertedValue,
    JoinOn,
    LikePredicate,
    OrderBy,
    Predicate,
    _Aggregate,
    _Assignment,
    _JoinOn,
    _OrderBy,
)

type StorageClass = Literal["INTEGER", "REAL", "TEXT", "BLOB"]
type StorageBackend = Literal["mariadb", "sqlite"]

# Foreign-key referential actions. ``SET DEFAULT`` is intentionally omitted: SQLite
# honors it but InnoDB silently ignores it, so a portable model cannot rely on it.
type ReferentialAction = Literal["CASCADE", "RESTRICT", "SET NULL", "NO ACTION"]

# ``pydantic.Json`` is typed as a special form but is a real class at runtime;
# bind the runtime class for ``isinstance`` marker detection.
_JSON_MARKER_TYPE: type = cast("type", _PydanticJson)  # ty: ignore[disjoint-cast]

# Inclusive bounds of a signed 64-bit integer. SQLite INTEGER and MariaDB BIGINT
# both top out here; values outside the range cannot be persisted, so the codec
# rejects them with a domain error instead of letting the driver overflow.
_NATIVE_DATE_MIN_YEAR = 1000
"""Documented lower year for MariaDB native DATE and DATETIME storage."""

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


# Curated logical types. Each curated type keeps its validators, serializer,
# ``Annotated`` alias, and lexical-safety guard together in one block, preceded
# by the wire-form markers and marker-detection helpers they share.


class Canonical:
    """Marker claiming a text wire form has one representation per value.

    Attach this marker inside an `Annotated` logical type when `Text()` equality
    matches the value's logical equality.
    """


class OrderPreserving(Canonical):
    """Marker claiming a text wire form preserves logical ordering.

    Attach this marker inside an `Annotated` logical type when `Text()`
    comparison order matches the value's logical order.
    """


def _metadata_item_carries_marker(item: object, marker: type[Canonical]) -> bool:
    """Whether one annotation metadata item carries a marker claim.

    Annotated metadata often stores the marker class itself, not an instance, so
    marker detection must honor subclass relationships for both class objects and
    instances.
    """

    if item is marker or isinstance(item, marker):
        return True
    return isinstance(item, type) and issubclass(item, marker)


def _alias_origin(annotation: object) -> TypeAliasType | None:
    if isinstance(annotation, TypeAliasType):
        return annotation
    origin = get_origin(annotation)
    return origin if isinstance(origin, TypeAliasType) else None


def _substitute_type_parameters(
    value: object, bindings: dict[TypeVar, object]
) -> object:
    if isinstance(value, TypeVar):
        return bindings.get(value, value)
    if parameters := getattr(value, "__parameters__", ()):
        return cast("Any", value)[
            tuple(bindings.get(item, item) for item in parameters)
        ]
    return value


def _alias_bindings(
    alias: TypeAliasType, arguments: tuple[object, ...]
) -> dict[TypeVar, object] | None:
    parameters = alias.__type_params__
    if len(arguments) > len(parameters):
        return None
    bindings: dict[TypeVar, object] = {}
    for index, parameter in enumerate(parameters):
        if not isinstance(parameter, TypeVar):
            return None
        if index < len(arguments):
            bindings[parameter] = arguments[index]
        elif parameter.has_default():
            bindings[parameter] = _substitute_type_parameters(
                parameter.__default__, bindings
            )
        else:
            return None
    return bindings


def _scalar_alias_value(annotation: object, active: frozenset[int]) -> object:
    """Expand simple and fixed-arity aliases without erasing their metadata."""
    alias = _alias_origin(annotation)
    if alias is None or id(annotation) in active:
        return annotation
    try:
        bindings = _alias_bindings(alias, get_args(annotation))
        if bindings is None:
            return annotation
        value = alias.__value__
        if bindings:
            value = _substitute_type_parameters(value, bindings)
    except NameError, TypeError, RecursionError:
        return annotation
    else:
        return value


type _AliasApplication = tuple[int, tuple[int, ...]]


def _complete_alias_defaults(
    annotation: object,
    remaining: int = 64,
    active: frozenset[_AliasApplication] = frozenset(),
) -> object:
    """Normalize defaults through the field's scalar aliases and wrappers."""
    if remaining <= 0:
        return annotation
    origin = get_origin(annotation)
    if origin is Annotated:
        payload, *metadata = get_args(annotation)
        resolved = _complete_alias_defaults(payload, remaining - 1, active)
        return annotation if payload is resolved else Annotated[(resolved, *metadata)]
    if origin is UnionType:
        alternatives = get_args(annotation)
        resolved = tuple(
            _complete_alias_defaults(item, remaining - 1, active)
            for item in alternatives
        )
        if any(
            before is not after
            for before, after in zip(alternatives, resolved, strict=True)
        ):
            return Union[resolved]  # noqa: UP007 - union of a runtime tuple of types
        return annotation
    return _complete_named_alias(annotation, remaining, active)


def _complete_named_alias(
    annotation: object, remaining: int, active: frozenset[_AliasApplication]
) -> object:
    alias = _alias_origin(annotation)
    if alias is None:
        return annotation
    specialized = _specialize_defaulted_alias(annotation, alias)
    # Distinct applications of the same generic can legitimately nest. Use
    # identity for arguments because Annotated metadata need not be hashable.
    application = (id(alias), tuple(map(id, get_args(specialized))))
    if application in active:
        return specialized
    body = _scalar_alias_value(specialized, frozenset())
    if body is specialized:
        return specialized
    complete = _complete_alias_defaults(body, remaining - 1, active | {application})
    # Keep the alias identity unless Pydantic needs a rewritten body. In
    # particular, do not inline an unrelated recursive alias into its caller.
    return specialized if complete is body else complete


def _specialize_defaulted_alias(annotation: object, alias: TypeAliasType) -> object:
    arguments = get_args(annotation)
    if len(arguments) >= len(alias.__type_params__):
        return annotation
    try:
        bindings = _alias_bindings(alias, arguments)
        specialized = alias[tuple(bindings.values())] if bindings else annotation
    except NameError, TypeError, RecursionError:
        return annotation
    else:
        return specialized


def _carries_text_marker(
    annotation: object,
    marker: type[Canonical],
    remaining: int = 64,
    active: frozenset[int] = frozenset(),
) -> bool:
    if remaining <= 0:
        return False
    metadata = getattr(annotation, "__metadata__", None)
    if metadata and any(
        _metadata_item_carries_marker(item, marker) for item in metadata
    ):
        return True
    target = _scalar_alias_value(annotation, active)
    if target is not annotation:
        return _carries_text_marker(
            target, marker, remaining - 1, active | {id(annotation)}
        )
    return any(
        _carries_text_marker(argument, marker, remaining - 1, active)
        for argument in get_args(annotation)
    )


def _carries_canonical_marker(annotation: object) -> bool:
    """Whether an annotation self-certifies canonical text storage."""
    return _carries_text_marker(annotation, Canonical)


def _carries_order_preserving_marker(annotation: object) -> bool:
    """Whether an annotation self-certifies order-preserving text storage."""
    return _carries_text_marker(annotation, OrderPreserving)


def _text_column_logical(column: Attr[Any, Any, Any, Any, Any]) -> object | None:
    """Resolve a Text-storage column's logical annotation, or None if not applicable.

    ``None`` conflates "not Text storage" with "unresolvable" (unbound column, or
    resolution failing before the declaring scope is fully populated); every
    caller maps both to a ``False`` guard verdict, so the distinction carries no
    information here.
    """

    if column.storage_class != "TEXT" or column.storage_type_name not in {
        "Text",
        "LongText",
    }:
        return None
    owner = column.owner
    name = column.name
    if owner is None or name is None:
        return None
    try:
        annotation = _resolve_model_hint(owner, name)
        return _strip_json_marker(_extract_logical_type(annotation, name))
    except ModelDeclarationError, NameError, TypeError:
        return None


def _normalize_canonical_decimal(value: Decimal) -> Decimal:
    """Canonicalize without arithmetic that can round under the decimal context.

    Plain formatting and string construction are exact regardless of precision,
    exponent limits or rounding traps. Remove only fractional trailing zeros;
    zero is special-cased so negative zero has the same wire form as zero.
    """

    if value.is_zero():
        return Decimal(0)
    plain = format(value, "f")
    if "." in plain:
        plain = plain.rstrip("0").rstrip(".")
    return Decimal(plain)


def _serialize_canonical_decimal(value: Decimal) -> str:
    """Serialize decimals as minimal plain text, never exponent notation."""

    return format(_normalize_canonical_decimal(value), "f")


CanonicalDecimal = Annotated[
    Decimal,
    AfterValidator(_normalize_canonical_decimal),
    PlainSerializer(_serialize_canonical_decimal, return_type=str, when_used="json"),
    Canonical,
]


def column_lacks_canonical_decimal(
    column: Attr[Any, Any, Any, Any, Any],
) -> bool:
    """Whether a Text decimal column lacks equality-safe text encoding."""

    logical = _text_column_logical(column)
    if logical is None or _carries_canonical_marker(logical):
        return False
    return any(core_type is Decimal for core_type in _annotation_core_types(logical))


def _decode_duration_milliseconds(value: object) -> object:
    """Decode integer wire values as milliseconds before timedelta validation."""

    if type(value) is int:
        return timedelta(milliseconds=value)
    return value


def _normalize_duration_milliseconds(value: timedelta) -> timedelta:
    """Canonicalize durations by truncating to whole milliseconds."""

    return value - timedelta(microseconds=value.microseconds % 1000)


def _serialize_duration_milliseconds(value: timedelta | int) -> int:
    """Serialize canonical durations as signed integer milliseconds."""

    if type(value) is int:
        return value
    duration = cast("timedelta", value)
    return duration // timedelta(milliseconds=1)


Duration = Annotated[
    timedelta,
    BeforeValidator(_decode_duration_milliseconds),
    AfterValidator(_normalize_duration_milliseconds),
    PlainSerializer(
        _serialize_duration_milliseconds, return_type=int, when_used="json"
    ),
]


def column_lacks_order_preserving_duration(
    column: Attr[Any, Any, Any, Any, Any],
) -> bool:
    """Whether a Text duration column lacks order-safe integer storage."""

    logical = _text_column_logical(column)
    if logical is None or _carries_order_preserving_marker(logical):
        return False
    return any(core_type is timedelta for core_type in _annotation_core_types(logical))


@dataclass(frozen=True, kw_only=True)
class _BackendCodec:
    """The small set of wire-format decisions that vary between backends.

    Everything else about value encoding -- Boolean as ``0``/``1``, Json through
    the column's pydantic adapter, scalar pass-through -- is backend-independent
    and lives once on :class:`Attr`. Only these points differ, so they are the
    whole per-backend surface. This stays private: promote it to a public seam
    only when a third backend needs materially different wire semantics.
    """

    decode_datetime: Callable[[object, str], datetime]
    json_accepts_bytes: bool
    # Length ceilings for the variable-width text/binary storage families, or
    # ``None`` when the backend imposes no practical limit. Encoding rejects
    # oversized values with a domain error rather than letting the driver
    # silently truncate (MariaDB non-strict mode) or raise a raw error.
    max_text_chars: int | None
    max_blob_bytes: int | None


WriteOwnerT = TypeVar("WriteOwnerT")
LoadedOwnerT = TypeVar("LoadedOwnerT")
OwnerT = TypeVar("OwnerT")
WriteT = TypeVar("WriteT")
ReadValueT = TypeVar("ReadValueT")


class _UnboundOwner:
    """Static owner marker for descriptors not yet accessed through a model."""


PENDING_GENERATION = sentinel("PENDING_GENERATION")
"""A generated field omitted from Pending input until the database supplies it."""


# Startup schema verification behavior: strict raises on drift, warn logs and
# continues. TypeAliasType currently exposes a read-only generic __doc__.
type SchemaPolicy = Literal["strict", "warn"]


# Storage declarations infer FK targets from FKCol annotations. Without that
# context, Never avoids an unknown target and grants no target relationship.
@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: type[CurrentTimestamp] | LiteralDefault[T],
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: None,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: T,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Integer(  # noqa: N802, PLR0913
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
) -> Any:
    """SQLite INTEGER storage primitive for table model fields.

    The Python value type is the field annotation, not the constructor: an
    ``Integer()`` column may hold an ``int`` or any pydantic type that encodes to
    an integer (a ``bool`` as ``0``/``1``, a custom epoch ``datetime``).

    >>> from typing import ClassVar
    >>> from snekql import sqlite
    >>> class User[S = sqlite.Pending](sqlite.Model[S]):
    ...     __row_type__: ClassVar[sqlite.ReadType[User[sqlite.Row]]]
    ...     id: sqlite.GenCol[int] = sqlite.Integer(primary_key=True, default=sqlite.PENDING_GENERATION)
    """
    return FKAttr[Any, Any, Any, Any, Any, Any](
        auto_increment=auto_increment,
        default=default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="INTEGER",
        storage_type_name="Integer",
    )


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: type[CurrentTimestamp] | LiteralDefault[T],
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: None,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: T,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Real(  # noqa: N802, PLR0913
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
) -> Any:
    """SQLite REAL storage primitive for float-like model values.

    >>> from typing import ClassVar
    >>> from snekql import sqlite
    >>> class Reading[S = sqlite.Pending](sqlite.Model[S]):
    ...     __row_type__: ClassVar[sqlite.ReadType[Reading[sqlite.Row]]]
    ...     value: sqlite.Col[float] = sqlite.Real()
    """
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="REAL",
        storage_type_name="Real",
    )


@overload
def Text[T, Target = Never](
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: type[CurrentTimestamp] | LiteralDefault[T],
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: None,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: T,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Text(  # noqa: N802, PLR0913
    *,
    collation: Literal["BINARY", "NOCASE", "RTRIM"] = "BINARY",
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
) -> Any:
    """SQLite TEXT storage primitive for string-encoded model values.

    The Python value type is the annotation: ``Text()`` may hold a ``str``, a
    ``datetime`` (ISO text), a ``uuid.UUID`` (its string form), or a
    ``pydantic.Json[T]`` payload (serialized JSON text).
    `collation` selects BINARY, NOCASE, or RTRIM without normalizing Python values.

    >>> from typing import ClassVar
    >>> from snekql import sqlite
    >>> class User[S = sqlite.Pending](sqlite.Model[S]):
    ...     __row_type__: ClassVar[sqlite.ReadType[User[sqlite.Row]]]
    ...     email: sqlite.Col[str] = sqlite.Text()
    """
    if type(collation) is not str or collation not in ("BINARY", "NOCASE", "RTRIM"):
        msg = "SQLite Text collation must be BINARY, NOCASE, or RTRIM"
        raise ModelDeclarationError(msg)
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="TEXT",
        storage_type_name="Text",
        text_collation=collation,
    )


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: type[CurrentTimestamp] | LiteralDefault[T],
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: None,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: T,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Blob(  # noqa: N802, PLR0913
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
) -> Any:
    """SQLite BLOB storage primitive for bytes-encoded model values.

    >>> from typing import ClassVar
    >>> from snekql import sqlite
    >>> class File[S = sqlite.Pending](sqlite.Model[S]):
    ...     __row_type__: ClassVar[sqlite.ReadType[File[sqlite.Row]]]
    ...     content: sqlite.Col[bytes] = sqlite.Blob()
    """
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="BLOB",
        storage_type_name="Blob",
    )


class CurrentTimestamp:
    """Server default marker for database-filled UTC timestamps.

    Used as a bare class object, not an instance: pass ``CurrentTimestamp`` itself
    as a column's ``default``. The database computes the value, so the column must
    be a Generated Column and is omittable at construction until filled.
    Pairs with any column whose logical type decodes the backend's timestamp text;
    on SQLite that is a ``GenCol[datetime]`` stored as ``Text()``.

    >>> _ = Text(default=CurrentTimestamp)

    Also accepted by ``column.to(CurrentTimestamp)`` in an update assignment to
    refresh a column to the server clock on update (rendered inline, no bound
    parameter), the on-update counterpart to filling it on insert.
    """


@overload
def ForeignKey[Target, T](
    references: Attr[Any, Any, Target, Any, T]
    | Callable[[], Attr[Any, Any, Target, Any, T]],
    *,
    primary_key: bool = False,
    nullable: Literal[True],
    unique: bool = False,
    index: bool = False,
    on_delete: ReferentialAction | None = None,
    on_update: ReferentialAction | None = None,
    default: T,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target, T | None]: ...


@overload
def ForeignKey[Target, T](
    references: Attr[Any, Any, Target, Any, T]
    | Callable[[], Attr[Any, Any, Target, Any, T]],
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    on_delete: ReferentialAction | None = None,
    on_update: ReferentialAction | None = None,
    default: T,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target, T]: ...


@overload
def ForeignKey[Target, T](
    references: Attr[Any, Any, Target, Any, T],
    *,
    primary_key: bool = False,
    nullable: Literal[True],
    unique: bool = False,
    index: bool = False,
    on_delete: ReferentialAction | None = None,
    on_update: ReferentialAction | None = None,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target, T | None]: ...


@overload
def ForeignKey[Target, T](
    references: Attr[Any, Any, Target, Any, T]
    | Callable[[], Attr[Any, Any, Target, Any, T]],
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    on_delete: ReferentialAction | None = None,
    on_update: ReferentialAction | None = None,
    default: None,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target, T | None]: ...


@overload
def ForeignKey[Target, T](
    references: Attr[Any, Any, Target, Any, T],
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    on_delete: ReferentialAction | None = None,
    on_update: ReferentialAction | None = None,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def ForeignKey[Target, T](  # noqa: N802, PLR0913
    references: Attr[Any, Any, Target, Any, T]
    | Callable[[], Attr[Any, Any, Target, Any, T]],
    *,
    primary_key: bool = False,
    nullable: bool | None = None,
    unique: bool = False,
    index: bool = False,
    on_delete: ReferentialAction | None = None,
    on_update: ReferentialAction | None = None,
    default: object = ...,
) -> Any:
    """Foreign-key column declaration that names its target column.

    The scalar storage-deriving declaration: the target column is passed as a
    value (`ForeignKey(User.email)`), and the precise `FKAttr[..., T, T, Target]`
    return cross-checks it against the field's `FKCol[Target, T]` annotation at
    declaration time. Storage is *derived* from the target column rather than
    restated, so an FK to a `TEXT` column is itself `TEXT`. PK targets are named
    explicitly like any other (`ForeignKey(User.id)`).

    A zero-argument callback may name a self target after class creation:
    `ForeignKey(lambda: Account.id, default=None)`. This form requires an
    explicit Python default and an `FKCol` annotation. Target-dependent model
    checks run once on first metadata use, with cached success or failure.
    Callbacks must be synchronous and side-effect-free.

    Marking two or more foreign keys `primary_key=True` declares a composite
    (multi-column) primary key, the natural shape for a pure join table whose
    identity *is* the referenced column pair.

    >>> from typing import ClassVar
    >>> from snekql import sqlite
    >>> class User[S = sqlite.Pending](sqlite.Model[S]):
    ...     __row_type__: ClassVar[sqlite.ReadType[User[sqlite.Row]]]
    ...     email: sqlite.Col[str] = sqlite.Text(unique=True)
    >>> class Order[S = sqlite.Pending](sqlite.Model[S]):
    ...     __row_type__: ClassVar[sqlite.ReadType[Order[sqlite.Row]]]
    ...     owner_email: sqlite.FKCol[User, str] = sqlite.ForeignKey(User.email)
    """
    if not isinstance(references, Attr):
        if not callable(references):
            msg = "foreign key targets must be columns or synchronous callbacks"
            raise ModelDeclarationError(msg)
        if (
            isinstance(default, EllipsisType | LiteralDefault)
            or default is CurrentTimestamp
            or default is PENDING_GENERATION
        ):
            msg = "callable foreign keys require an explicit Python default"
            raise ModelDeclarationError(msg)
        if inspect.iscoroutinefunction(references) or inspect.isasyncgenfunction(
            references
        ):
            msg = "foreign key target callbacks must be synchronous"
            raise ModelDeclarationError(msg)
        return _DeferredFKAttr(
            references,
            default=default,
            nullable=nullable,
            on_delete=on_delete,
            on_update=on_update,
            primary_key=primary_key,
            index=index,
            unique=unique,
        )
    target_column = cast("Attr[Any, Any, Any, Any, Any]", references)
    if not target_column.keyable:
        msg = "target column storage does not support foreign keys"
        raise ModelDeclarationError(msg)
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        foreign_key_target=target_column,
        nullable=nullable,
        on_delete=on_delete,
        on_update=on_update,
        primary_key=primary_key,
        storage_class=target_column.storage_class,
        storage_type_name=target_column.storage_type_name,
        datetime_precision=target_column.datetime_precision,
        decimal_precision=target_column.decimal_precision,
        decimal_scale=target_column.decimal_scale,
        text_length=target_column.text_length,
        text_collation=target_column.text_collation,
        index=index,
        unique=unique,
    )


def _contains_forward_ref(annotation: object) -> bool:
    """Whether an evaluated annotation still contains an unresolved name."""

    if isinstance(annotation, ForwardRef):
        return True
    return any(_contains_forward_ref(argument) for argument in get_args(annotation))


def _resolve_model_hint(owner: type[object], name: str) -> object | None:
    """Resolve and cache one model annotation without evaluating its siblings.

    The logical type a column validates against lives only in its annotation
    (`Col[T]` / `GenCol[T]` / `FKCol[Target, T]`), which carries no runtime
    value. Resolving it needs the names visible where the model was declared --
    the captured declaring-scope locals plus the model's own name for
    self-referential annotations. Each field is evaluated independently so one
    unresolved forward reference cannot suppress checks on a resolvable sibling.
    """

    cached = cast("dict[str, object] | None", vars(owner).get("__snekql_hints__"))
    if cached is not None and name in cached:
        return cached[name]
    annotations = annotationlib.get_annotations(
        owner,
        format=annotationlib.Format.STRING,
    )
    annotation = annotations.get(name)
    if annotation is None:
        return None
    captured_localns = cast(
        "dict[str, Any] | None",
        getattr(owner, "__snekql_localns__", None),
    )
    localns: dict[str, Any] = {**(captured_localns or {}), owner.__name__: owner}
    resolved = evaluate_forward_ref(
        ForwardRef(annotation),
        owner=owner,
        globals=vars(sys.modules[owner.__module__]),
        locals=localns,
        format=annotationlib.Format.FORWARDREF,
    )
    contains_forward_ref = _contains_forward_ref(resolved)
    if contains_forward_ref and "<locals>" in owner.__qualname__:
        msg = (
            f"function-local type for column {name!r} must be defined before the model"
        )
        raise ModelDeclarationError(msg)
    if not contains_forward_ref:
        if cached is None:
            cached = {}
            cast("Any", owner).__snekql_hints__ = cached
        cached[name] = resolved
    return resolved


def _extract_logical_type(annotation: object, name: str) -> object:
    """Pull the validated value type out of a column annotation.

    Every public column alias puts its Logical Type last. Earlier arguments
    carry the declaring model and, for `FKCol`, the referenced model.
    """

    alias_name = getattr(get_origin(annotation), "__name__", None)
    arguments = get_args(annotation)
    if alias_name in {"Col", "FKCol", "GenCol", "JsonCol"} and arguments:
        return arguments[-1]
    msg = f"cannot determine validated type for column {name!r}"
    raise ModelDeclarationError(msg)


def _json_payload_annotation(annotation: object) -> tuple[bool, object]:
    """Resolve a field-level JSON marker through Annotated and optional wrappers.

    A marker owns its entire payload: nested containers and nested Json payloads
    are not rewritten. Metadata other than the wire marker keeps its order.
    Mixed marked/unmarked union alternatives cannot choose one field wire codec.
    """

    if get_origin(annotation) is Annotated:
        payload, *metadata = get_args(annotation)
        retained = tuple(
            item
            for item in metadata
            if item is not _PydanticJson and not isinstance(item, _JSON_MARKER_TYPE)
        )
        if len(retained) != len(metadata):
            return True, Annotated[(payload, *retained)] if retained else payload
        marked, normalized = _json_payload_annotation(payload)
        if marked:
            return True, Annotated[(normalized, *metadata)]
        return False, annotation
    if get_origin(annotation) is UnionType:
        alternatives = get_args(annotation)
        resolved = tuple(_json_payload_annotation(item) for item in alternatives)
        if any(marked for marked, _ in resolved):
            non_null = [item for item in alternatives if item is not type(None)]
            if len(non_null) != 1:
                msg = "a field-level Json union may only add None; wrap the entire union in Json[...]"
                raise ModelDeclarationError(msg)
            payload = next(payload for marked, payload in resolved if marked)
            return True, cast("Any", payload) | None
    return False, annotation


def _strip_json_marker(annotation: object) -> object:
    """Expose the logical payload without changing unrelated annotation metadata."""

    return _json_payload_annotation(annotation)[1]


def _unwrap_annotated(annotation: object) -> object:
    """Drop any ``Annotated[...]`` metadata, exposing the underlying type."""

    if getattr(annotation, "__metadata__", None) is not None:
        return cast("Any", annotation).__origin__
    return annotation


def _alias_admits_none(
    alias: TypeAliasType,
    arguments: tuple[object, ...],
    bindings: dict[TypeVar, bool | None],
    active: frozenset[int],
    remaining: int,
) -> bool | None:
    """Bind nullability facts before inspecting an alias, retaining caller scope."""

    if id(alias) in active or len(arguments) > len(alias.__type_params__):
        return None
    specialized = dict(bindings)
    try:
        for index, parameter in enumerate(alias.__type_params__):
            if not isinstance(parameter, TypeVar):
                return None
            if index < len(arguments):
                specialized[parameter] = _annotation_admits_none(
                    arguments[index], bindings, active, remaining, alias_scope=True
                )
            elif parameter.has_default():
                specialized[parameter] = _annotation_admits_none(
                    parameter.__default__,
                    specialized,
                    active,
                    remaining,
                    alias_scope=True,
                )
            elif arguments:
                return None
            else:
                specialized[parameter] = None
        value = alias.__value__
    except NameError, TypeError, RecursionError:
        return None
    return _annotation_admits_none(
        value, specialized, active | {id(alias)}, remaining, alias_scope=True
    )


def _annotation_admits_none(
    annotation: object,
    bindings: dict[TypeVar, bool | None] | None = None,
    active: frozenset[int] = frozenset(),
    remaining: int = 64,
    *,
    alias_scope: bool = False,
) -> bool | None:
    """Inspect field-level nullability without running logical validators.

    Alias parameters carry nullability facts, not rewritten annotations. Containers
    stop traversal: optional elements do not make the container itself nullable.
    Indeterminate alias paths stay unknown rather than implying NOT NULL.
    """

    if remaining <= 0:
        return None
    bindings = bindings if bindings is not None else {}
    annotation = _unwrap_annotated(annotation)
    if annotation is None or annotation is type(None):
        return True
    if isinstance(annotation, TypeVar | str | ForwardRef):
        # Preserve direct partial-hint deferral. Only unresolved alias facts
        # opt into the unknown policy rather than inferring NOT NULL.
        return (
            (bindings.get(annotation) if isinstance(annotation, TypeVar) else None)
            if alias_scope
            else False
        )
    origin = get_origin(annotation)
    if origin is UnionType:
        outcomes = [
            _annotation_admits_none(
                member, bindings, active, remaining - 1, alias_scope=alias_scope
            )
            for member in get_args(annotation)
        ]
        return True if True in outcomes else None if None in outcomes else False
    alias = origin if isinstance(origin, TypeAliasType) else annotation
    if isinstance(alias, TypeAliasType):
        return _alias_admits_none(
            alias, get_args(annotation), bindings, active, remaining - 1
        )
    return False


def _annotation_core_types(
    annotation: object,
    remaining: int = 64,
    active: frozenset[int] = frozenset(),
) -> list[object]:
    """Non-null field types, not arguments of a container or unknown alias."""
    annotation = _unwrap_annotated(annotation)
    if remaining <= 0:
        return [annotation]
    target = _scalar_alias_value(annotation, active)
    if target is not annotation:
        return _annotation_core_types(target, remaining - 1, active | {id(annotation)})
    if get_origin(annotation) is UnionType:
        types: list[object] = []
        for member in get_args(annotation):
            for kind in _annotation_core_types(member, remaining - 1, active):
                if kind not in types:
                    types.append(kind)
        return types
    return [] if annotation is None or annotation is type(None) else [annotation]


class Attr[
    WriteOwnerT,
    LoadedOwnerT,
    OwnerT,
    WriteT,
    ReadValueT,
    SetValueT = WriteT,
    CompareT = Any,
    FamilyT = Any,
](
    Comparable[OwnerT, CompareT, ReadValueT, FamilyT],
    ExpressionMethods[OwnerT, ReadValueT, FamilyT],
):
    """Typed model column descriptor used for fields and query construction.

    The descriptor exposes pending-state write values on application-created
    models, fetched-state read values on runtime materialized models, and query
    helper methods on the model class.
    """

    def label(
        self, name: str
    ) -> _NullExtendedLabel[OwnerT, ReadValueT, CompareT, FamilyT]:
        """Name this column for a named projection without changing its codec."""
        return _NullExtendedLabel(name=name, operand=self)

    def __init__(  # noqa: PLR0913
        self,
        *,
        storage_class: StorageClass | None,
        storage_type_name: str | None,
        auto_increment: bool = False,
        default: object = ...,
        default_factory: Callable[[], object] | EllipsisType = ...,
        datetime_precision: int | None = None,
        decimal_precision: int | None = None,
        decimal_scale: int | None = None,
        text_length: int | None = None,
        text_collation: str | None = None,
        foreign_key_target: Attr[Any, Any, Any, Any, Any] | None = None,
        index: bool = False,
        keyable: bool = True,
        nullable: bool | None = None,
        on_delete: ReferentialAction | None = None,
        on_update: ReferentialAction | None = None,
        primary_key: bool = False,
        unique: bool = False,
    ) -> None:
        for action in (on_delete, on_update):
            if action is not None and (
                type(action) is not str
                or action not in ("CASCADE", "RESTRICT", "SET NULL", "NO ACTION")
            ):
                msg = "unsupported foreign-key referential action"
                raise ModelDeclarationError(msg)
        if not isinstance(default, EllipsisType) and not isinstance(
            default_factory, EllipsisType
        ):
            msg = "default and default_factory are mutually exclusive"
            raise ModelDeclarationError(msg)
        self.auto_increment: bool = auto_increment
        self.default: object = default
        self.default_factory: Callable[[], object] | EllipsisType = default_factory
        self.datetime_precision: int | None = datetime_precision
        self.decimal_precision: int | None = decimal_precision
        self.decimal_scale: int | None = decimal_scale
        self.text_length: int | None = text_length
        self.text_collation: str | None = text_collation
        self.foreign_key_target: Attr[Any, Any, Any, Any, Any] | None = (
            foreign_key_target
        )
        self.index: bool = index
        self.keyable: bool = keyable
        self.nullable_declared: bool | None = nullable
        self.on_delete: ReferentialAction | None = on_delete
        self.on_update: ReferentialAction | None = on_update
        self.is_generated: bool = False
        self.name: str | None = None
        self.owner: type[object] | None = None
        # An unset ``nullable=`` (the constructor default ``None``) means NOT
        # NULL: the column's non-optional read type promises a non-``None`` value,
        # so the physical column must reject NULL and decoding must never yield
        # ``None``. Normalizing to a concrete ``bool`` here closes the silent
        # mismatch where an unset column was emitted nullable yet typed
        # non-optional (#203 F9), and keeps the normalization independent of
        # whether the declaration-time annotation cross-check can resolve hints.
        self.nullable: bool = nullable is True
        self.primary_key: bool = primary_key
        # Set post-construction during model-body processing when a
        # CurrentTimestamp marker replaces the declared default.
        self.server_default: object | None = None
        if storage_class is None or storage_type_name is None:
            if not isinstance(self, _DeferredFKAttr):
                msg = "concrete columns require storage metadata"
                raise ModelDeclarationError(msg)
        else:
            self.storage_class: StorageClass = storage_class
            self.storage_type_name: str = storage_type_name
        self.unique: bool = unique
        self._logical_adapter_cache: TypeAdapter[Any] | None = None
        self._json_wire_codec_cache: JsonWireCodec | None = None
        self._is_json_cache: bool | None = None
        self._resolved_logical_type_cache: tuple[object, bool | None] | None = None
        self._temporal_type_cache: (
            tuple[type[UtcDatetime | LocalDatetime | ZonedDatetime] | None] | None
        ) = None
        self._snekql_metadata_frozen: bool = False

    def __setattr__(self, name: str, value: object) -> None:
        self._require_mutable_metadata(name)
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        self._require_mutable_metadata(name)
        object.__delattr__(self, name)

    def __set_name__(self, owner: type[object], name: str) -> None:
        if self.owner is not None and (self.owner is not owner or self.name != name):
            msg = (
                f"column descriptor is already bound to "
                f"{self.owner.__name__}.{self.name}; create a new descriptor for "
                f"{owner.__name__}.{name}"
            )
            raise ModelDeclarationError(msg)
        self.name = name
        self.owner = owner

    @overload
    def __get__[AccessOwner, NonNullT](
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            NonNullT | None,
            SetValueT,
            Any,
            FamilyT,
        ],
        instance: None,
        owner: type[AccessOwner],
    ) -> Attr[
        WriteOwnerT,
        LoadedOwnerT,
        AccessOwner,
        WriteT,
        NonNullT | None,
        SetValueT,
        NonNullT,
        FamilyT,
    ]: ...
    @overload
    def __get__[AccessOwner](
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            ReadValueT,
            SetValueT,
            Any,
            FamilyT,
        ],
        instance: None,
        owner: type[AccessOwner],
    ) -> Attr[
        WriteOwnerT,
        LoadedOwnerT,
        AccessOwner,
        WriteT,
        ReadValueT,
        SetValueT,
        ReadValueT,
        FamilyT,
    ]: ...
    @overload
    def __get__(self, instance: WriteOwnerT, owner: type[Any]) -> WriteT: ...
    @overload
    def __get__(self, instance: LoadedOwnerT, owner: type[Any]) -> ReadValueT: ...
    def __get__(self, instance: object | None, owner: type[Any]) -> object:
        if instance is None:
            return self
        storage = cast(
            "dict[str, object]",
            object.__getattribute__(instance, "__dict__"),
        )
        return storage[self._require_name()]

    def __set__(self, instance: object, value: SetValueT) -> None:
        if getattr(instance, "_snekql_frozen", False):
            msg = "table models are immutable"
            raise FrozenModelError(msg)
        storage = cast(
            "dict[str, object]",
            object.__getattribute__(instance, "__dict__"),
        )
        storage[self._require_name()] = value

    def build_default(self) -> object:
        if not isinstance(self.default_factory, EllipsisType):
            return self.default_factory()
        return self.default

    def decode(
        self,
        value: object,
        *,
        backend: StorageBackend,
        validate: bool = True,
    ) -> object:
        """Decode a database value through this column's backend storage codec.

        JSON columns and the MariaDB native ``Boolean`` / ``DateTime`` types keep
        their dedicated wire codecs; every other column delegates the
        wire-to-logical conversion to pydantic. Fetch decoding is **lax** -- the
        driver hands back a primitive (`str`/`int`) that must coerce up to the
        logical type (`str -> datetime`, `1 -> bool`, `str -> UUID`), which strict
        validation rejects. ``validate=False`` is the raw escape hatch.
        """

        codec = _BACKEND_CODECS[backend]
        try:
            if self._is_json_column():
                return self._decode_json(value, codec=codec, validate=validate)
            if self.storage_type_name == "Boolean":
                decoded: object = None if value is None else self._decode_boolean(value)
            elif self.storage_type_name == "DateTime":
                decoded = (
                    None
                    if value is None
                    else self._decode_native_datetime(value, codec)
                )
            else:
                if value is None:
                    if validate:
                        self._coerce_null_value()
                    return None
                if not validate:
                    return value
                return self._decode_primitive(value)
            if not validate:
                return decoded
            return self._validate_logical_value(decoded, fetched=True)
        except SnekqlError:
            raise
        except Exception as error:
            msg = f"invalid database value for {self._require_name()!r}"
            raise ModelValidationError(
                msg,
            ) from error

    def encode(
        self,
        value: object,
        *,
        backend: StorageBackend,
        integer_sum: bool = False,
        write: bool = False,
    ) -> object:
        """Encode a logical Python value through this column's backend codec.

        Encoding performs only Layer 1 wire conversion (including the UTC and
        millisecond canonicalization for timestamps); logical type validation
        happens when the Pending Model is constructed, not here. Serialization
        type mismatches fail without value-bearing warnings; this does not
        reapply application value constraints to comparison bounds.
        `integer_sum` widens only MariaDB Integer aggregate bounds; serialization
        remains unchanged and SQLite keeps its signed-64-bit parameter limit.
        """

        binding = getattr(self.owner, "__snekql_binding__", None)
        if isinstance(binding, _OnceBinding):
            # Declaration checks may encode literals after storage has resolved.
            binding.get(allow_reentry=True)
        try:
            if value is PENDING_GENERATION:
                return PENDING_GENERATION
            return self._encode_value(
                value,
                codec=_BACKEND_CODECS[backend],
                integer_sum=integer_sum and backend == "mariadb",
                write=write,
            )
        except SnekqlError:
            raise
        except PydanticSerializationError:
            msg = f"invalid model value for {self._require_name()!r}"
            raise ModelValidationError(msg) from None
        except Exception as error:
            msg = f"invalid model value for {self._require_name()!r}"
            raise ModelValidationError(
                msg,
            ) from error

    def validate_model_value(self, value: object) -> object:
        """Validate a pending model value against its declared logical type."""

        try:
            return self._validate_logical_value(value, fetched=False)
        except SnekqlError:
            raise
        except Exception as error:
            msg = f"invalid model value for {self._require_name()!r}"
            raise ModelValidationError(
                msg,
            ) from error

    def _require_name(self) -> str:
        if self.name is None:
            msg = "column descriptor is not bound"
            raise ModelDeclarationError(msg)
        return self.name

    def _require_mutable_metadata(self, name: str) -> None:
        """Allow only private codec caches after model declaration finishes."""

        frozen = getattr(self, "_snekql_metadata_frozen", False)
        if not frozen or name in (
            "_logical_adapter_cache",
            "_json_wire_codec_cache",
            "_is_json_cache",
            "_resolved_logical_type_cache",
            "_temporal_type_cache",
        ):
            return
        owner = self.owner
        owner_name = owner.__name__ if owner is not None else "<unbound>"
        column_name = self.name or "<unnamed>"
        msg = f"column metadata for {owner_name}.{column_name} is immutable: {name}"
        raise FrozenModelError(msg)

    def _validate_logical_value(self, value: object, *, fetched: bool) -> object:
        if value is PENDING_GENERATION:
            return self._coerce_pending_generation(fetched=fetched)
        if value is None:
            return self._coerce_null_value()
        value = self._coerce_int_column_bool(value)
        try:
            return self._logical_adapter().validate_python(value, strict=True)
        except ValidationError:
            msg = f"{self._require_name()!r} failed type validation"
            raise ModelValidationError(msg) from None

    def _logical_adapter(self) -> TypeAdapter[Any]:
        cached = self._logical_adapter_cache
        if cached is not None:
            return cached
        name = self._require_name()
        owner = self.owner
        if owner is None:
            msg = "column descriptor is not bound"
            raise ModelDeclarationError(msg)
        annotation = _resolve_model_hint(owner, name)
        # The pydantic ``Json`` marker only selects the JSON wire codec; the
        # adapter validates and serializes the inner payload type, the same way
        # the MariaDB native ``Json`` column (a plain ``Col[T]`` annotation) does.
        validated_type = _complete_alias_defaults(
            _strip_json_marker(_extract_logical_type(annotation, name))
        )
        adapter: TypeAdapter[Any] = TypeAdapter(cast("TypeForm[Any]", validated_type))
        self._logical_adapter_cache = adapter
        return adapter

    def _is_json_column(self) -> bool:
        """Whether this column uses the JSON wire codec.

        True for the MariaDB native ``Json`` storage type and for any column
        whose annotation carries the ``pydantic.Json`` marker (how a SQLite
        ``Text()`` column opts into JSON without a native JSON storage class).
        """

        cached = self._is_json_cache
        if cached is not None:
            return cached
        if self.storage_type_name == "Json":
            self._is_json_cache = True
            return True
        owner = self.owner
        if owner is None:
            return False
        annotation = _resolve_model_hint(owner, self._require_name())
        try:
            logical = _extract_logical_type(annotation, self._require_name())
        except ModelDeclarationError:
            logical = None
        result, _ = _json_payload_annotation(logical)
        self._is_json_cache = result
        return result

    def _coerce_pending_generation(self, *, fetched: bool) -> PENDING_GENERATION:
        if self.is_generated and not fetched:
            return PENDING_GENERATION
        msg = f"pending generated value for {self._require_name()!r}"
        raise ModelValidationError(msg)

    def _coerce_null_value(self) -> None:
        if self.nullable is False:
            msg = f"{self._require_name()!r} cannot be null"
            raise ModelValidationError(msg)

    def _decode_json(
        self,
        value: object,
        *,
        codec: _BackendCodec,
        validate: bool,
    ) -> object:
        """Decode a Json column value, symmetric with :meth:`_encode_json`.

        With ``validate`` the wire text is parsed *and* validated by the column's
        logical adapter in one pass (``validate_json``), so rich annotated types
        round-trip. With ``validate`` disabled the escape hatch keeps its meaning
        -- a raw ``json.loads`` value, no type coercion.
        """

        if value is None:
            if validate:
                self._coerce_null_value()
            return None
        text = self._json_text(value, json_accepts_bytes=codec.json_accepts_bytes)
        if not validate:
            try:
                return loads(text)
            except JSONDecodeError as error:
                msg = f"{self._require_name()!r} database value is not valid JSON"
                raise ModelValidationError(msg) from error
        try:
            return self._json_wire_codec().decode(text)
        except ValidationError:
            msg = f"{self._require_name()!r} failed type validation"
            raise ModelValidationError(msg) from None

    def _json_text(self, value: object, *, json_accepts_bytes: bool) -> str:
        """Extract raw JSON text from a backend value, before parsing.

        SQLite returns JSON columns as ``str``; the MariaDB driver may hand them
        back as ``bytes``. Backends that tolerate ``bytes`` decode it to text.
        """

        if json_accepts_bytes and isinstance(value, bytes | bytearray):
            return value.decode()
        if isinstance(value, str):
            return value
        msg = f"{self._require_name()!r} database value must be JSON text"
        raise ModelValidationError(msg)

    def _decode_primitive(self, value: object) -> object:
        """Lax-decode a primitive-storage value into its logical type via pydantic.

        The driver returns a storage primitive (`str`/`int`/`float`/`bytes`); lax
        validation coerces it up to the annotated type (`str -> datetime`,
        `str -> UUID`, `1 -> bool`). BLOB values may arrive as ``memoryview`` /
        ``bytearray`` and are normalized to ``bytes`` first.
        """

        if self.storage_class == "BLOB" and isinstance(value, memoryview | bytearray):
            value = bytes(cast("Any", value))
        adapter = self._logical_adapter()
        try:
            decoded = adapter.validate_python(value)
        except ValidationError:
            msg = f"{self._require_name()!r} failed type validation"
            raise ModelValidationError(msg) from None
        if (
            type(decoded) is date
            and self.storage_type_name in ("Text", "LongText")
            and value != adapter.dump_python(decoded, mode="json")
        ):
            msg = "noncanonical date text; migrate the stored representation"
            raise ModelValidationError(msg)
        return decoded

    def _temporal_type(
        self,
    ) -> type[UtcDatetime | LocalDatetime | ZonedDatetime] | None:
        """Retain resolved temporal meaning, including a known non-temporal result.

        This descriptor-local cache follows annotation binding, not storage or
        backend identity. Unbound and partially resolved declarations are never
        cached; aliases may copy the result because they retain the source type.
        """
        cached = self._temporal_type_cache
        if cached is not None:
            return cached[0]
        if self.owner is None or self.name is None:
            return None
        logical = _extract_logical_type(
            _resolve_model_hint(self.owner, self.name), self.name
        )
        types = _annotation_core_types(logical)
        result = next(
            (
                kind
                for kind in (UtcDatetime, LocalDatetime, ZonedDatetime)
                if kind in types
            ),
            None,
        )
        # A module-level forward reference can resolve after declaration.
        # Unknown is not a negative classification; retry it on the next use.
        if not _contains_forward_ref(logical) and not any(
            _alias_origin(kind) is not None or isinstance(kind, ForwardRef | str)
            for kind in types
        ):
            self._temporal_type_cache = (result,)
        return result

    def validate_temporal_declaration(self, backend: StorageBackend) -> None:
        """Reject ambiguous temporal storage before it can claim a query contract."""
        logical = self._resolved_logical_type()
        if logical is None:
            return
        is_json = self._is_json_column()
        if self.storage_type_name in ("Date", "DateTime") and (
            backend != "mariadb" or is_json
        ):
            msg = "native temporal storage requires MariaDB and a non-JSON logical type"
            raise ModelDeclarationError(msg)
        if self.server_default is CurrentTimestamp and (
            error := self._timestamp_declaration_error()
        ):
            raise ModelDeclarationError(error)
        if not is_json:
            self._validate_scalar_temporal_declaration(logical)

    def _validate_scalar_temporal_declaration(self, logical: object) -> None:
        types = _annotation_core_types(logical)
        temporal = self._temporal_type()
        if temporal is not None and types != [temporal]:
            msg = "a temporal column requires one meaning, optionally nullable"
            raise ModelDeclarationError(msg)
        if self.storage_type_name == "DateTime" and temporal not in (
            UtcDatetime,
            LocalDatetime,
        ):
            msg = "DateTime requires UtcDatetime or LocalDatetime"
            raise ModelDeclarationError(msg)
        if self.storage_type_name == "Date" and types != [date]:
            msg = "Date requires the date logical type"
            raise ModelDeclarationError(msg)
        if (
            self.storage_type_name in ("Text", "LongText")
            and any(item is datetime or item is AwareDatetime for item in types)
            and not _carries_order_preserving_marker(logical)
        ):
            msg = "datetime text requires UtcDatetime or LocalDatetime, or an explicit order-preserving codec"
            raise ModelDeclarationError(msg)
        if temporal is not None and self.storage_type_name not in (
            "Text",
            "LongText",
            "DateTime",
        ):
            msg = "datetime values require canonical text or compatible native DateTime storage"
            raise ModelDeclarationError(msg)

    def _timestamp_declaration_error(self) -> str | None:
        if self._is_json_column():
            return "CurrentTimestamp cannot generate a JSON column value"
        if self._temporal_type() is not UtcDatetime:
            return "CurrentTimestamp requires a UtcDatetime column"
        return None

    def require_current_timestamp(self) -> None:
        """A server clock supplies an instant, never civil fields or a timezone identity."""
        if error := self._timestamp_declaration_error():
            raise QueryConstructionError(error)

    def _decode_native_datetime(self, value: object, codec: _BackendCodec) -> object:
        """A native DATETIME carries fields; the annotation supplies their meaning."""
        decoded = codec.decode_datetime(value, self._require_name())
        if self._temporal_type() is LocalDatetime:
            return LocalDatetime(decoded.replace(tzinfo=None))
        return UtcDatetime(decoded)

    def _decode_boolean(self, value: object) -> bool:
        if value == 0:
            return False
        if value == 1:
            return True
        msg = f"{self._require_name()!r} database value must be 0 or 1"
        raise ModelValidationError(msg)

    def _encode_value(
        self,
        value: object,
        *,
        codec: _BackendCodec,
        integer_sum: bool = False,
        write: bool = False,
    ) -> object:
        """Wire-encode a logical value (Layer 1) for a backend.

        Json and Boolean encoding are backend-independent; only the ``DateTime``
        text format and trailing suffix vary, supplied by ``codec``.
        """

        if value is None:
            return None
        if self._is_json_column():
            return self._encode_json(value)
        temporal = self._temporal_type()
        if temporal is not None and not isinstance(value, temporal):
            msg = "comparison or assignment value has an incompatible temporal meaning"
            raise ModelValidationError(msg)
        if self.storage_type_name == "Boolean":
            return 1 if value else 0
        if self.storage_type_name == "Decimal":
            return self._encode_decimal(value)
        if self.storage_type_name in ("Date", "DateTime"):
            return self._encode_native_temporal(value, write=write)
        return self._encode_primitive(value, codec=codec, integer_sum=integer_sum)

    def _encode_native_temporal(self, value: object, *, write: bool) -> str:
        """Enforce native bounds and exact writes without quantizing predicates."""
        if self.storage_type_name == "Date":
            if type(value) is not date or value.year < _NATIVE_DATE_MIN_YEAR:
                msg = "Date requires a calendar date in the native range 1000 through 9999"
                raise ModelValidationError(msg)
            return value.isoformat()
        if not isinstance(value, UtcDatetime | LocalDatetime):
            msg = "DateTime requires a UtcDatetime or LocalDatetime value"
            raise ModelValidationError(msg)
        if value.datetime.year < _NATIVE_DATE_MIN_YEAR:
            msg = "DateTime requires a year in the native range 1000 through 9999"
            raise ModelValidationError(msg)
        precision = self.datetime_precision
        if precision is None:
            msg = "DateTime lost its precision metadata"
            raise ModelValidationError(msg)
        if write and value.datetime.microsecond % (10 ** (6 - precision)):
            msg = f"DateTime({precision}) cannot store this value without losing precision"
            raise ModelValidationError(msg)
        return value.datetime.replace(tzinfo=None).isoformat(
            sep=" ", timespec="microseconds"
        )

    def _encode_decimal(self, value: object) -> Decimal:
        """Reject DECIMAL values that cannot be stored without numeric change."""

        decimal_value = cast("Decimal", value)
        precision = self.decimal_precision
        scale = self.decimal_scale
        if precision is None or scale is None:
            msg = f"{self._require_name()!r} is missing decimal precision metadata"
            raise ModelValidationError(msg)
        if not decimal_value.is_finite():
            msg = f"{self._require_name()!r} non-finite decimal values cannot be stored"
            raise ModelValidationError(msg)
        if decimal_value == 0:
            return decimal_value
        decimal_tuple = decimal_value.as_tuple()
        exponent = decimal_tuple.exponent
        if not isinstance(exponent, int):
            msg = f"{self._require_name()!r} non-finite decimal values cannot be stored"
            raise ModelValidationError(msg)
        integer_digits = max(decimal_value.adjusted() + 1, 0)
        # Trailing coefficient zeros do not require fractional storage. Count
        # them without normalize(), which can discard nonzero digits by rounding.
        significant_digits = len(decimal_tuple.digits)
        while decimal_tuple.digits[significant_digits - 1] == 0:
            significant_digits -= 1
            exponent += 1
        fractional_digits = max(-exponent, 0)
        if integer_digits > precision - scale or fractional_digits > scale:
            msg = (
                f"{self._require_name()!r} decimal value does not fit "
                f"DECIMAL({precision}, {scale})"
            )
            raise ModelValidationError(msg)
        return decimal_value

    def _encode_primitive(
        self,
        value: object,
        *,
        codec: _BackendCodec,
        integer_sum: bool = False,
    ) -> object:
        """Wire-encode a primitive-storage value through pydantic serialization.

        ``mode="json"`` turns datetimes/UUIDs into bare strings and passes
        ints/floats/bools through; BLOB storage uses ``mode="python"`` because
        json-mode would base64- or utf-8-mangle raw bytes.
        """

        adapter = self._logical_adapter()
        if self.storage_class == "BLOB":
            encoded = adapter.dump_python(value, mode="python", warnings="error")
            if isinstance(encoded, UUID):
                encoded = encoded.bytes
            if (
                codec.max_blob_bytes is not None
                and isinstance(encoded, bytes | bytearray)
                and len(encoded) > codec.max_blob_bytes
            ):
                msg = (
                    f"{self._require_name()!r} binary value exceeds the "
                    f"{codec.max_blob_bytes}-byte limit for this backend"
                )
                raise ModelValidationError(msg)
            return encoded
        # pydantic serializes a datetime's UTC offset only to whole-minute
        # resolution; a sub-minute offset (historical LMT zones, e.g. +03:06:52)
        # would be truncated and silently shift the stored instant. Refuse it
        # rather than corrupt it -- whole-minute offsets and naive values pass.
        if isinstance(value, datetime):
            offset = value.utcoffset()
            if offset is not None and offset % timedelta(minutes=1):
                msg = (
                    f"{self._require_name()!r} datetime has a sub-minute UTC "
                    f"offset ({offset}) that ISO-text serialization cannot store "
                    f"without shifting the instant"
                )
                raise ModelValidationError(msg)
        encoded = adapter.dump_python(value, mode="json", warnings="error")
        # Reject values no backend can store losslessly before they reach the
        # driver: non-finite floats (``nan`` silently becomes ``NULL`` in SQLite
        # and MariaDB DOUBLE refuses them outright) and integers outside the
        # signed 64-bit range (the SQLite driver raises a raw ``OverflowError``).
        if isinstance(encoded, float) and not isfinite(encoded):
            msg = f"{self._require_name()!r} non-finite float values cannot be stored"
            raise ModelValidationError(msg)
        if (
            self.storage_type_name == "Integer"
            and type(encoded) is int
            and not integer_sum
            and not (_INT64_MIN <= encoded <= _INT64_MAX)
        ):
            msg = f"{self._require_name()!r} integer value exceeds the 64-bit range"
            raise ModelValidationError(msg)
        # Preserve the legacy Text codec ceiling. Explicit larger VARCHAR
        # capacities and LongText use the server's strict-mode storage checks;
        # neither is constrained by the old 255-character VARCHAR default.
        if (
            self.storage_type_name == "Text"
            and codec.max_text_chars is not None
            and (self.text_length is None or self.text_length <= codec.max_text_chars)
            and isinstance(encoded, str)
            and len(encoded) > codec.max_text_chars
        ):
            msg = (
                f"{self._require_name()!r} text value exceeds the "
                f"{codec.max_text_chars}-character limit for this backend"
            )
            raise ModelValidationError(msg)
        return encoded

    def _encode_json(self, value: object) -> str:
        """Serialize a Json column value through its logical pydantic adapter.

        Using the same ``TypeAdapter(T)`` that drives validation makes the codec
        symmetric: any annotation pydantic can validate it can also serialize
        (``datetime``, pydantic models, ``list[Model]``, ...), and native
        ``dict``/``list``/primitive payloads still emit the compact, byte-stable
        text the stdlib ``json`` writer produced before. Use round-trip mode
        only for nested ``Json``; it otherwise changes persisted payloads by
        omitting computed fields and altering custom serializer behavior.
        """

        try:
            return self._json_wire_codec().encode(value)
        except PydanticSerializationError:
            msg = f"{self._require_name()!r} is not JSON serializable"
            raise ModelValidationError(msg) from None

    def _json_wire_codec(self) -> JsonWireCodec:
        codec = self._json_wire_codec_cache
        if codec is None:
            codec = JsonWireCodec.from_adapter(self._logical_adapter())
            self._json_wire_codec_cache = codec
        return codec

    @overload
    def like(
        self: Attr[
            WriteOwnerT, LoadedOwnerT, OwnerT, WriteT, str, SetValueT, Any, FamilyT
        ],
        pattern: str,
    ) -> Predicate[OwnerT, FamilyT]: ...

    @overload
    def like(
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            str | None,
            SetValueT,
            Any,
            FamilyT,
        ],
        pattern: str,
    ) -> Predicate[OwnerT, FamilyT]: ...

    def like(self, pattern: str) -> Predicate[OwnerT, FamilyT]:
        if not self._is_str_logical():
            msg = "like() is only valid for text columns"
            raise QueryConstructionError(msg)
        return LikePredicate(operand=self, pattern=pattern, negated=False)

    @overload
    def not_like(
        self: Attr[
            WriteOwnerT, LoadedOwnerT, OwnerT, WriteT, str, SetValueT, Any, FamilyT
        ],
        pattern: str,
    ) -> Predicate[OwnerT, FamilyT]: ...

    @overload
    def not_like(
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            str | None,
            SetValueT,
            Any,
            FamilyT,
        ],
        pattern: str,
    ) -> Predicate[OwnerT, FamilyT]: ...

    def not_like(self, pattern: str) -> Predicate[OwnerT, FamilyT]:
        if not self._is_str_logical():
            msg = "not_like() is only valid for text columns"
            raise QueryConstructionError(msg)
        return LikePredicate(operand=self, pattern=pattern, negated=True)

    def _is_str_logical(self) -> bool:
        """Whether the column's logical type is ``str`` (gates ``like``).

        Keyed on the logical type rather than TEXT storage, so a
        ``Col[uuid.UUID] = Text()`` or ``Col[datetime] = Text()`` column does not
        expose string pattern matching.
        """

        owner = self.owner
        if owner is None:
            return False
        annotation = _resolve_model_hint(owner, self._require_name())
        try:
            logical = _strip_json_marker(
                _extract_logical_type(annotation, self._require_name())
            )
        except ModelDeclarationError:
            return False
        metadata = getattr(logical, "__metadata__", None)
        if metadata is not None:
            logical = cast("Any", logical).__origin__
        non_none = [arg for arg in get_args(logical) if arg is not type(None)]
        if len(non_none) == 1:
            logical = non_none[0]
        return isinstance(logical, type) and issubclass(logical, str)

    def _resolved_logical_type(self) -> object | None:
        """Resolve this column's logical (annotation) type, or ``None`` if unknown.

        Mirrors :meth:`_logical_adapter`'s resolution but returns the type object
        (with the ``pydantic.Json`` marker stripped) rather than a validator, so
        the nullability/numeric gates can inspect it. Resolution can legitimately
        fail before a model's declaring scope is fully populated (forward refs);
        callers treat ``None`` as "unknown" and stay permissive. Fully resolved
        types are retained per descriptor, like the logical validator; unresolved
        references and resolution failures must be retried. Query aliases retain
        their source annotation and may share the resolved type object.
        The second cache item retains numeric classification when first needed;
        sharing this cache avoids another descriptor dictionary key.
        """

        cached = self._resolved_logical_type_cache
        if cached is not None:
            return cached[0]
        owner = self.owner
        if owner is None:
            return None
        try:
            annotation = _resolve_model_hint(owner, self._require_name())
            logical = _strip_json_marker(
                _extract_logical_type(annotation, self._require_name())
            )
        except ModelDeclarationError, NameError, TypeError:
            return None
        if not _contains_forward_ref(logical):
            self._resolved_logical_type_cache = (logical, None)
        return logical

    def _require_ordering(self) -> None:
        logical = self._resolved_logical_type()
        if logical is not None and ZonedDatetime in _annotation_core_types(logical):
            msg = "ZonedDatetime columns do not support ordering or range predicates"
            raise QueryConstructionError(msg)

    def __value_operand__(
        self,
    ) -> ValueExpression[OwnerT, ReadValueT, ReadValueT, FamilyT]:
        """Only expose operations whose wire values match the logical domain."""
        if self._is_json_column():
            msg = "native value expressions do not support JSON-encoded columns"
            raise QueryConstructionError(msg)
        logical = self._resolved_logical_type()
        cores = _annotation_core_types(logical) if logical is not None else []
        if cores == [int] and self.storage_class == "INTEGER":
            value_type = int
        elif cores == [float] and self.storage_class == "REAL":
            value_type = float
        elif cores == [str] and self.storage_class == "TEXT":
            value_type = str
        else:
            msg = "expressions require native integer, real, or text storage with matching logical types"
            raise QueryConstructionError(msg)
        owner = getattr(self, "_query_relation", self.owner)
        if owner is None:
            msg = "arithmetic requires a bound column"
            raise QueryConstructionError(msg)
        # Bound descriptor metadata erases the owner generic retained by Attr.
        return ValueExpression(
            column=self,
            owner=cast("type[OwnerT]", owner),
            nullable=self.nullable,
            value_type=value_type,
        )

    def _logical_is_numeric(self) -> bool | None:
        """Whether the logical type is numeric (``int``/``float``, not ``bool``).

        ``None`` when the type cannot be resolved. ``bool`` is excluded even though
        it subclasses ``int``: summing/averaging a boolean column is not a boolean.
        """

        cached = self._resolved_logical_type_cache
        if cached is not None and cached[1] is not None:
            return cached[1]
        logical = self._resolved_logical_type()
        if logical is None:
            return None
        cores = _annotation_core_types(logical)
        result = bool(cores) and all(
            isinstance(core, type)
            and issubclass(core, (Decimal, int, float))
            and not issubclass(core, bool)
            for core in cores
        )
        # Only the resolved annotation cache proves this answer is stable.
        # Unbound/forward declarations must retry; aliases retain source meaning.
        if self._resolved_logical_type_cache is not None:
            self._resolved_logical_type_cache = (logical, result)
        return result

    def _coerce_int_column_bool(self, value: object) -> object:
        """Coerce a ``bool`` to ``int`` for an integer-logical column.

        ``bool`` is a structural subtype of ``int``, so a boolean type-checks
        where an ``int`` column is expected; pydantic strict-``int`` validation
        then rejects it. Coercing here makes the runtime accept what the type
        already admits, for ``int``-logical columns only (a ``Col[bool]`` keeps a
        ``bool`` logical type and is left untouched).
        """

        if type(value) is not bool:
            return value
        logical = self._resolved_logical_type()
        if logical is None:
            return value
        if _annotation_core_types(logical) == [int]:
            return int(value)
        return value

    def count(self) -> Aggregate[OwnerT, int, int, FamilyT]:
        """Aggregate this column as ``COUNT(col)`` (counts non-NULL values)."""

        return cast(
            "Aggregate[OwnerT, int, int, FamilyT]",
            _Aggregate(func="COUNT", column=self, owner=self.owner),
        )

    def sum(self) -> Aggregate[OwnerT, ReadValueT | None, CompareT, FamilyT]:
        """Aggregate this column as ``SUM(col)`` (``None`` over an empty set).

        Rejected on non-numeric columns: ``SUM``/``AVG`` over text coerces to
        ``0.0`` in SQLite, so the column's logical read type would not describe
        the float the database returns.
        """

        self._require_numeric_aggregate("sum")
        return cast(
            "Aggregate[OwnerT, ReadValueT | None, CompareT, FamilyT]",
            _Aggregate(func="SUM", column=self, owner=self.owner),
        )

    def avg(self) -> Aggregate[OwnerT, float | None, float, FamilyT]:
        """Aggregate this column as ``AVG(col)`` (``float``, ``None`` if empty)."""

        self._require_numeric_aggregate("avg")
        return cast(
            "Aggregate[OwnerT, float | None, float, FamilyT]",
            _Aggregate(func="AVG", column=self, owner=self.owner),
        )

    def _require_numeric_aggregate(self, func: str) -> None:
        if self._logical_is_numeric() is False:
            msg = f"{func}() is only valid for numeric columns"
            raise QueryConstructionError(msg)

    def min(self) -> Aggregate[OwnerT, ReadValueT | None, CompareT, FamilyT]:
        """Aggregate this column as ``MIN(col)`` (``None`` over an empty set)."""

        self._require_ordering()
        return cast(
            "Aggregate[OwnerT, ReadValueT | None, CompareT, FamilyT]",
            _Aggregate(func="MIN", column=self, owner=self.owner),
        )

    def max(self) -> Aggregate[OwnerT, ReadValueT | None, CompareT, FamilyT]:
        """Aggregate this column as ``MAX(col)`` (``None`` over an empty set)."""

        self._require_ordering()
        return cast(
            "Aggregate[OwnerT, ReadValueT | None, CompareT, FamilyT]",
            _Aggregate(func="MAX", column=self, owner=self.owner),
        )

    def asc(self) -> OrderBy[OwnerT]:
        self._require_ordering()
        return _OrderBy(column=self, direction="ASC")

    def desc(self) -> OrderBy[OwnerT]:
        self._require_ordering()
        return _OrderBy(column=self, direction="DESC")

    @overload
    def to(self, value: type[CurrentTimestamp]) -> Assignment[OwnerT]: ...
    @overload
    def to(self, value: ReadValueT) -> Assignment[OwnerT]: ...
    def to(self, value: ReadValueT | type[CurrentTimestamp]) -> Assignment[OwnerT]:
        """Assign a Python value, or ``CurrentTimestamp`` for the server clock.

        Literal values are validated against the column's Logical Type before
        the assignment is built, matching Pending Model construction.

        Passing ``CurrentTimestamp`` renders the backend's current-timestamp SQL
        inline in the ``UPDATE`` (no bound parameter), so a column refreshes to
        the database clock on each update the way ``server_default`` fills it on
        insert. SQLite has no native ``ON UPDATE``; this keeps the refresh
        explicit at the call site and identical across backends.
        """

        assigned_value = (
            value if value is CurrentTimestamp else self.validate_model_value(value)
        )
        return _Assignment(column=self, value=assigned_value)

    @overload
    def to_expr(
        self: Attr[
            WriteOwnerT, LoadedOwnerT, OwnerT, WriteT, int, SetValueT, CompareT, FamilyT
        ],
        expression: ExpressionMethods[OwnerT, int, FamilyT],
    ) -> Assignment[OwnerT]: ...

    @overload
    def to_expr(
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            int | None,
            SetValueT,
            CompareT,
            FamilyT,
        ],
        expression: ExpressionMethods[OwnerT, int, FamilyT]
        | ExpressionMethods[OwnerT, int | None, FamilyT],
    ) -> Assignment[OwnerT]: ...

    @overload
    def to_expr(
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            float,
            SetValueT,
            CompareT,
            FamilyT,
        ],
        expression: ExpressionMethods[OwnerT, float, FamilyT],
    ) -> Assignment[OwnerT]: ...

    @overload
    def to_expr(
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            float | None,
            SetValueT,
            CompareT,
            FamilyT,
        ],
        expression: ExpressionMethods[OwnerT, float, FamilyT]
        | ExpressionMethods[OwnerT, float | None, FamilyT],
    ) -> Assignment[OwnerT]: ...

    @overload
    def to_expr(
        self: Attr[
            WriteOwnerT, LoadedOwnerT, OwnerT, WriteT, str, SetValueT, CompareT, FamilyT
        ],
        expression: ExpressionMethods[OwnerT, str, FamilyT],
    ) -> Assignment[OwnerT]: ...

    @overload
    def to_expr(
        self: Attr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            WriteT,
            str | None,
            SetValueT,
            CompareT,
            FamilyT,
        ],
        expression: ExpressionMethods[OwnerT, str, FamilyT]
        | ExpressionMethods[OwnerT, str | None, FamilyT],
    ) -> Assignment[OwnerT]: ...

    def to_expr(self, expression: object) -> Assignment[OwnerT]:
        """Assign a database-computed value instead of validating a Python literal."""
        target = self.__value_operand__()
        if not isinstance(expression, ExpressionMethods):
            msg = "to_expr() requires a native value column or expression"
            raise QueryConstructionError(msg)
        operand = expression.__value_operand__()
        if operand.owner is not target.owner:
            msg = "expression assignment must reference the target model"
            raise QueryConstructionError(msg)
        if operand.value_type is not target.value_type:
            msg = "expression assignment requires matching value domains"
            raise QueryConstructionError(msg)
        if operand.nullable and not target.nullable:
            msg = "nullable expression cannot target a non-null column"
            raise QueryConstructionError(msg)
        return _Assignment(column=self, value=operand)

    def to_inserted(self) -> Assignment[OwnerT]:
        """Assign this column's value from the row whose insert conflicted."""

        return _Assignment(column=self, value=InsertedValue)

    def __column_value_type__(self) -> ReadValueT:
        """Typing-only witness of this column's read value type.

        Lets a column satisfy the ``_ColumnRef`` protocol the comparison surface
        uses to type ``column.eq_col(other_column)`` without importing storage
        into the expressions layer. Never called at runtime.
        """

        raise NotImplementedError

    def __grouping_column__(self) -> None:
        """Typing witness for a readonly GROUP BY column reference."""

    def __column_owner_type__(self) -> OwnerT:
        """Typing-only witness of this column's model owner."""

        raise NotImplementedError


class FKAttr[
    WriteOwnerT,
    LoadedOwnerT,
    OwnerT,
    WriteT,
    ReadValueT,
    TargetOwnerT,
    SetValueT = WriteT,
    CompareT = Any,
    FamilyT = Any,
](
    Attr[
        WriteOwnerT,
        LoadedOwnerT,
        OwnerT,
        WriteT,
        ReadValueT,
        SetValueT,
        CompareT,
        FamilyT,
    ],
):
    """Foreign-key column descriptor that declares the model it references.

    `references` only accepts a column of the referenced model whose read type
    matches this column's, so a join condition is provably between related
    tables of compatible key type. Every runtime column is an `FKAttr`; only
    columns annotated as `FKCol[Target, T]` expose `references` to the
    type checker, which is what makes `.references` on a plain column a typing
    error while still resolving at runtime.
    """

    if TYPE_CHECKING:
        # Class access must keep the FKAttr type (not widen to Attr) so `references`
        # stays visible; the value overloads mirror the base descriptor protocol.
        @overload
        def __get__[AccessOwner, NonNullT](
            self: FKAttr[
                WriteOwnerT,
                LoadedOwnerT,
                OwnerT,
                WriteT,
                NonNullT | None,
                TargetOwnerT,
                SetValueT,
                Any,
                FamilyT,
            ],
            instance: None,
            owner: type[AccessOwner],
        ) -> FKAttr[
            WriteOwnerT,
            LoadedOwnerT,
            AccessOwner,
            WriteT,
            NonNullT | None,
            TargetOwnerT,
            SetValueT,
            NonNullT,
            FamilyT,
        ]: ...
        @overload
        def __get__[AccessOwner](
            self: FKAttr[
                WriteOwnerT,
                LoadedOwnerT,
                OwnerT,
                WriteT,
                ReadValueT,
                TargetOwnerT,
                SetValueT,
                Any,
                FamilyT,
            ],
            instance: None,
            owner: type[AccessOwner],
        ) -> FKAttr[
            WriteOwnerT,
            LoadedOwnerT,
            AccessOwner,
            WriteT,
            ReadValueT,
            TargetOwnerT,
            SetValueT,
            ReadValueT,
            FamilyT,
        ]: ...
        @overload
        def __get__(self, instance: WriteOwnerT, owner: type[Any]) -> WriteT: ...
        @overload
        def __get__(self, instance: LoadedOwnerT, owner: type[Any]) -> ReadValueT: ...
        def __get__(  # ty: ignore[invalid-method-override]
            self,
            instance: object | None,
            owner: type[Any],
        ) -> object:
            return cast("object", super().__get__(cast("Any", instance), owner))

    @overload
    def references[KeyT](
        self: FKAttr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            KeyT,
            KeyT,
            TargetOwnerT,
            SetValueT,
            Any,
            FamilyT,
        ],
        other: Attr[Any, Any, TargetOwnerT, Any, KeyT],
    ) -> JoinOn[OwnerT, TargetOwnerT]: ...

    @overload
    def references[KeyT](
        self: FKAttr[
            WriteOwnerT,
            LoadedOwnerT,
            OwnerT,
            KeyT | None,
            KeyT | None,
            TargetOwnerT,
            SetValueT,
            Any,
            FamilyT,
        ],
        other: Attr[Any, Any, TargetOwnerT, Any, KeyT],
    ) -> JoinOn[OwnerT, TargetOwnerT]: ...

    def references(
        self,
        other: Attr[Any, Any, TargetOwnerT, Any, Any],
    ) -> JoinOn[OwnerT, TargetOwnerT]:
        """Build a join condition between this FK column and its target."""

        return _JoinOn(left_column=self, right_column=other)


@dataclass(frozen=True, kw_only=True)
class _ResolvedForeignKey:
    """An immutable physical target and the complete storage derived from it."""

    datetime_precision: int | None
    decimal_precision: int | None
    decimal_scale: int | None
    foreign_key_target: Attr[Any, Any, Any, Any, Any]
    keyable: bool
    storage_class: StorageClass
    storage_type_name: str
    text_collation: str | None
    text_length: int | None


class _DeferredFKAttr(FKAttr[Any, Any, Any, Any, Any, Any]):
    """Keep descriptor identity stable while binding its immutable storage once."""

    def __init__(  # noqa: PLR0913
        self,
        target: Callable[[], object],
        *,
        default: object,
        nullable: bool | None,
        on_delete: ReferentialAction | None,
        on_update: ReferentialAction | None,
        primary_key: bool,
        index: bool,
        unique: bool,
    ) -> None:
        self._target_callback: Callable[[], object] = target
        self._expected_target: type[object] | None = None
        self._model_binding: _OnceBinding[None] | None = None
        self._storage_binding: _OnceBinding[_ResolvedForeignKey] = _OnceBinding(
            "foreign key target", self._resolve_storage
        )
        super().__init__(
            storage_class=None,
            storage_type_name=None,
            default=default,
            nullable=nullable,
            on_delete=on_delete,
            on_update=on_update,
            primary_key=primary_key,
            index=index,
            unique=unique,
        )

    def __getattribute__(self, name: str) -> object:
        if name in _ResolvedForeignKey.__dataclass_fields__:
            # This private slot is fixed before the descriptor is frozen.
            binding = cast(
                "_OnceBinding[None] | None",
                object.__getattribute__(self, "_model_binding"),
            )
            if binding is None:
                msg = "deferred foreign key storage is unavailable during declaration"
                raise ModelDeclarationError(msg)
            binding.get(allow_reentry=True)
            storage = cast(
                "_OnceBinding[_ResolvedForeignKey]",
                object.__getattribute__(self, "_storage_binding"),
            )
            return getattr(storage.get(), name)
        return super().__getattribute__(name)

    def bind_target(self, expected: type[object], binding: _OnceBinding[None]) -> None:
        """Attach a captured target contract before declaration metadata is frozen."""
        if self._model_binding is not None or self.owner is None:
            msg = "deferred target must be bound exactly once to its declaring model"
            raise ModelDeclarationError(msg)
        self._expected_target = expected
        self._model_binding = binding

    def _resolve_storage(self) -> _ResolvedForeignKey:
        """Evaluate normally, then reject forged, redirected or cross-family targets."""
        target = self._target_callback()
        if not isinstance(target, Attr):
            if inspect.iscoroutine(target):
                target.close()
            msg = "foreign key target callback must return a column"
            raise ModelDeclarationError(msg)
        owner = target.owner
        columns = getattr(owner, "__snekql_columns__", {})
        if owner is not self._expected_target or not any(
            target is column for column in columns.values()
        ):
            msg = "foreign key callback target differs from its annotated model"
            raise ModelDeclarationError(msg)
        if getattr(owner, "__snekql_backend__", None) != getattr(
            self.owner,
            "__snekql_backend__",
            None,
        ):
            msg = "foreign key backend mismatch"
            raise ModelDeclarationError(msg)
        if not target.keyable:
            msg = "target column storage does not support foreign keys"
            raise ModelDeclarationError(msg)
        return _ResolvedForeignKey(
            foreign_key_target=target,
            keyable=target.keyable,
            storage_class=target.storage_class,
            storage_type_name=target.storage_type_name,
            text_length=target.text_length,
            text_collation=target.text_collation,
            datetime_precision=target.datetime_precision,
            decimal_precision=target.decimal_precision,
            decimal_scale=target.decimal_scale,
        )


def _finalize_model_columns(
    columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
) -> None:
    """Freeze bound column metadata before model declaration callbacks run."""

    for column in columns.values():
        object.__setattr__(column, "_snekql_metadata_frozen", True)


def column_admits_none(column: Attr[Any, Any, Any, Any, Any]) -> bool | None:
    """Whether a column's logical annotation includes ``None``; ``None`` if unknown.

    Public seam for model declaration validation, which lives in a different
    module. Resolution can legitimately fail before a model's declaring scope is
    fully populated (forward refs); callers treat ``None`` as "unknown".
    """

    owner = column.owner
    name = column.name
    if owner is None or name is None:
        return None
    try:
        annotation = _resolve_model_hint(owner, name)
        logical = _strip_json_marker(_extract_logical_type(annotation, name))
    except ModelDeclarationError, NameError, TypeError:
        return None
    return _annotation_admits_none(logical)


def _decode_unreachable_sqlite_datetime(_value: object, name: str) -> datetime:
    """SQLite has no DateTime storage type; this codec path is unreachable."""

    msg = f"SQLite has no DateTime storage type for {name!r}"
    raise ModelValidationError(msg)


def _decode_mariadb_datetime(value: object, name: str) -> datetime:
    """The MariaDB driver returns DATETIME columns as ``datetime`` (or text).

    UTC is an intermediate tag for timezone-free driver fields. The column's
    logical annotation then selects a UTC instant or unchanged local civil fields;
    native storage alone does not establish their meaning.
    """

    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value
    if not isinstance(value, str):
        msg = f"{name!r} database value must be a datetime"
        raise ModelValidationError(msg)
    try:
        parsed = datetime.fromisoformat(value.replace(" ", "T"))
    except ValueError:
        msg = f"{name!r} timestamp is not valid MariaDB text"
        raise ModelValidationError(msg) from None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


_SQLITE_CODEC = _BackendCodec(
    decode_datetime=_decode_unreachable_sqlite_datetime,
    json_accepts_bytes=False,
    # SQLite TEXT/BLOB share a single ~1 GB limit far above any practical row;
    # treat them as unbounded here.
    max_text_chars=None,
    max_blob_bytes=None,
)
_MARIADB_CODEC = _BackendCodec(
    decode_datetime=_decode_mariadb_datetime,
    json_accepts_bytes=True,
    # Legacy Text defaults to VARCHAR(255); explicit larger capacities bypass
    # this ceiling. LongText/JSON have server-enforced limits; Blob is 65535 bytes.
    max_text_chars=255,
    max_blob_bytes=65535,
)
_BACKEND_CODECS: dict[StorageBackend, _BackendCodec] = {
    "sqlite": _SQLITE_CODEC,
    "mariadb": _MARIADB_CODEC,
}
