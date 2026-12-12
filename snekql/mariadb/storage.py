"""MariaDB storage declarations for table models."""

lazy from collections.abc import Callable
lazy from dataclasses import dataclass
lazy from decimal import Decimal as DecimalValue
lazy from types import EllipsisType
lazy from typing import TYPE_CHECKING, Any, Literal, Never, cast, overload

lazy from snekql._output_label import _NullExtendedLabel
lazy from snekql._query_state import require_column_model
lazy from snekql.errors import ModelDeclarationError, ModelValidationError
lazy from snekql.expressions import Comparable
lazy from snekql.storage import (
    _NO_SERVER_DEFAULT,
    PENDING_GENERATION,
    Attr,
    CurrentTimestamp,
    FKAttr,
    ForeignKey,
    _UnboundOwner,
)

if TYPE_CHECKING:
    lazy from snekql._dialect_expr import CompileCtx


_DECIMAL_MAX_PRECISION = 65
_DECIMAL_MAX_SCALE = 30
_MAX_TEXT_LENGTH = 16383
"""utf8mb4 VARCHAR character ceiling; actual row and index limits still apply."""


@dataclass(frozen=True)
class _JsonExtractInt[OwnerT](
    Comparable[OwnerT, int, "int | None", Literal["mariadb"]]
):
    """``JSON_EXTRACT(col, path)`` typed as ``int | None`` (ADR 0004 open-AST seam).

    The first dialect-specific operator: it lives entirely in the MariaDB
    namespace and reaches the core only through the structural protocols.

    * ``Comparable[OwnerT, int, int | None]`` gives it the comparison surface
      (``.gt(18)``) typed to ``int``, so it works as a ``WHERE`` operand.
    * ``__owner_model__`` / ``__compile_sql__`` satisfy ``SqlCompilable`` (the
      operand-render seam).
    * ``__compile_select_sql__`` / ``__decode__`` additionally satisfy
      ``DialectSelectable[OwnerT, int | None]`` (the projection seam), so it can
      be
      projected and Materialized without the core naming this class.

    The result is optional because ``JSON_EXTRACT`` returns SQL ``NULL`` whenever
    the path is absent -- the common case for a sparse document. A value that is
    present but not an integer is a declaration mismatch and raises rather than
    silently coercing.
    """

    column: Attr[Any, Any, Any, Any, Any]
    path: str

    def label(
        self, name: str
    ) -> _NullExtendedLabel[OwnerT, int | None, int, Literal["mariadb"]]:
        """Name the decoded optional integer without losing native JSON policy."""
        return _NullExtendedLabel[OwnerT, int | None, int, Literal["mariadb"]](
            name=name, operand=self
        )

    def __column_owner_type__(self) -> OwnerT:
        """Typing-only witness for singleton-select owner inference."""

        raise NotImplementedError

    def __column_value_type__(self) -> int | None:
        """Typing-only witness for singleton-select result inference."""

        raise NotImplementedError

    def __owner_model__(self) -> type[OwnerT]:
        return cast("type[OwnerT]", require_column_model(self.column))

    def __referenced_columns__(self) -> tuple[object, ...]:
        """JSON extraction remains a read of its source document for GROUP BY."""
        return (self.column,)

    def __compile_sql__(self, ctx: CompileCtx) -> tuple[str, tuple[object, ...]]:
        sql = f"JSON_EXTRACT({ctx.render_column(self.column)}, {ctx.placeholder})"
        return sql, (self.path,)

    def __compile_select_sql__(self, ctx: CompileCtx) -> tuple[str, tuple[object, ...]]:
        return self.__compile_sql__(ctx)

    def __decode__(self, raw: object) -> int | None:
        # A missing JSON path reaches the driver as SQL NULL -> None; the type is
        # optional precisely so this normal sparse-document case is not a crash.
        if raw is None:
            return None
        # MariaDB returns JSON scalars as text (or bytes from the driver); the
        # leaf owns this raw->typed conversion.
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode()
        try:
            return int(cast("str | int | float", raw))
        except TypeError, ValueError:
            msg = "json_extract_int expected an integer at the path"
            raise ModelValidationError(msg) from None


class JsonAttr[
    WriteOwnerT,
    LoadedOwnerT,
    OwnerT,
    WriteT,
    ReadValueT,
    SetValueT = WriteT,
    CompareT = Any,
](
    FKAttr[
        WriteOwnerT,
        LoadedOwnerT,
        OwnerT,
        WriteT,
        ReadValueT,
        Any,
        SetValueT,
        CompareT,
        Literal["mariadb"],
    ],
):
    """MariaDB JSON column descriptor carrying the JSON path operators.

    A field declared ``profile: JsonCol[...]`` resolves to this subtype, so
    ``json_extract_int`` is visible on JSON columns and nowhere else. Attaching
    the operator to the column subtype -- rather than the core ``Attr`` -- is the
    type-safety lever (ADR 0003 per-namespace columns + ADR 0004 open AST): the
    operator scopes to exactly the columns that support it.
    """

    # The specialization is static; runtime access uses the base descriptor.
    if TYPE_CHECKING:

        @overload
        def __get__[AccessOwner, NonNullT](
            self: JsonAttr[
                WriteOwnerT,
                LoadedOwnerT,
                OwnerT,
                WriteT,
                NonNullT | None,
                SetValueT,
                Any,
            ],
            instance: None,
            owner: type[AccessOwner],
        ) -> JsonAttr[
            WriteOwnerT,
            LoadedOwnerT,
            AccessOwner,
            WriteT,
            NonNullT | None,
            SetValueT,
            NonNullT,
        ]: ...

        @overload
        def __get__[AccessOwner](
            self: JsonAttr[
                WriteOwnerT,
                LoadedOwnerT,
                OwnerT,
                WriteT,
                ReadValueT,
                SetValueT,
                Any,
            ],
            instance: None,
            owner: type[AccessOwner],
        ) -> JsonAttr[
            WriteOwnerT,
            LoadedOwnerT,
            AccessOwner,
            WriteT,
            ReadValueT,
            SetValueT,
            ReadValueT,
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

    def json_extract_int(self, path: str) -> _JsonExtractInt[OwnerT]:
        """Extract an integer at ``path`` from this JSON column.

        Returns a dialect expression usable as a ``WHERE`` operand
        (``profile.json_extract_int("$.age").gt(18)``) and as a typed ``int``
        ``SELECT`` projection.
        """

        return _JsonExtractInt(column=self, path=path)


# Storage declarations infer FK targets from FKCol annotations. Without that
# context, Never avoids an unknown target and grants no target relationship.
@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: int | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: int | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: int | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: int | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: int | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Integer[T, Target = Never](
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: int | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Integer(  # noqa: N802, PLR0913
    *,
    primary_key: bool = False,
    auto_increment: bool = False,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB integer column declaration for table model fields.

    >>> from typing import ClassVar
    >>> from snekql import mariadb
    >>> class User[S = mariadb.Pending](mariadb.Model[S]):
    ...     __row_type__: ClassVar[mariadb.ReadType[User[mariadb.Row]]]
    ...     id: mariadb.GenCol[int] = mariadb.Integer(primary_key=True, default=mariadb.PENDING_GENERATION)
    """
    return FKAttr[Any, Any, Any, Any, Any, Any](
        auto_increment=auto_increment,
        default=default,
        server_default=server_default,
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
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Real[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Real(  # noqa: N802, PLR0913
    *,
    primary_key: bool = False,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB real-number column declaration for float-like model values."""
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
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
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    length: int = 255,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    length: int = 255,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    length: int = 255,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    length: int = 255,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    length: int = 255,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Text[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    length: int = 255,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Text(  # noqa: N802, PLR0913
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    length: int = 255,
    primary_key: bool = False,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """Declare utf8mb4 VARCHAR storage, defaulting to 255 characters.

    `Text(length=512)` describes SQL capacity, not Python value truncation or
    validation. Server row and index limits can further restrict usable sizes.
    `collation` selects utf8mb4_bin, utf8mb4_general_ci, or utf8mb4_unicode_ci.
    """
    if type(length) is not int or not 1 <= length <= _MAX_TEXT_LENGTH:
        msg = "MariaDB Text length must be an integer from 1 to 16383"
        raise ModelDeclarationError(msg)
    if type(collation) is not str or collation not in (
        "utf8mb4_bin",
        "utf8mb4_general_ci",
        "utf8mb4_unicode_ci",
    ):
        msg = "MariaDB text collation must be utf8mb4_bin, utf8mb4_general_ci, or utf8mb4_unicode_ci"
        raise ModelDeclarationError(msg)
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="TEXT",
        storage_type_name="Text",
        text_collation=collation,
        text_length=length,
    )


@overload
def LongText[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    nullable: bool = ...,
    default: PENDING_GENERATION,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def LongText[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    nullable: bool = ...,
    default: None,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def LongText[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    nullable: bool = ...,
    default: T,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def LongText[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    nullable: bool = ...,
    default_factory: Callable[[], None],
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def LongText[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    nullable: bool = ...,
    default_factory: Callable[[], T],
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def LongText[T, Target = Never](
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    nullable: bool = ...,
    server_default: str | type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def LongText(  # noqa: N802
    *,
    collation: Literal[
        "utf8mb4_bin", "utf8mb4_general_ci", "utf8mb4_unicode_ci"
    ] = "utf8mb4_bin",
    nullable: bool | EllipsisType = ...,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """Declare native LONGTEXT with the ordinary Text value codecs.

    `body: Col[str] = LongText()` defaults to utf8mb4_bin. `collation` also
    accepts utf8mb4_general_ci and utf8mb4_unicode_ci. Length options, keys,
    uniqueness, and index flags are not supported by this declaration. Table-level
    `Index` declarations can use explicit character prefixes.
    """
    if type(collation) is not str or collation not in (
        "utf8mb4_bin",
        "utf8mb4_general_ci",
        "utf8mb4_unicode_ci",
    ):
        msg = "MariaDB text collation must be utf8mb4_bin, utf8mb4_general_ci, or utf8mb4_unicode_ci"
        raise ModelDeclarationError(msg)
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        storage_class="TEXT",
        storage_type_name="LongText",
        text_collation=collation,
        keyable=False,
    )


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Blob[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Blob(  # noqa: N802, PLR0913
    *,
    primary_key: bool = False,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB blob column declaration for bytes model values."""
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="BLOB",
        storage_type_name="Blob",
    )


@overload
def Decimal[T, Target = Never](
    precision: int,
    scale: int,
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: DecimalValue | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Decimal[T, Target = Never](
    precision: int,
    scale: int,
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: DecimalValue | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Decimal[T, Target = Never](
    precision: int,
    scale: int,
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: DecimalValue | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Decimal[T, Target = Never](
    precision: int,
    scale: int,
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: DecimalValue | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Decimal[T, Target = Never](
    precision: int,
    scale: int,
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: DecimalValue | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Decimal[T, Target = Never](
    precision: int,
    scale: int,
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: DecimalValue | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Decimal(  # noqa: N802, PLR0913
    precision: int,
    scale: int,
    *,
    primary_key: bool = False,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB native fixed-point decimal column declaration.

    The logical type is the field annotation, usually ``decimal.Decimal``; the
    constructor declares the native ``DECIMAL(precision, scale)`` storage shape.
    """
    if not (
        type(precision) is int
        and type(scale) is int
        and 1 <= precision <= _DECIMAL_MAX_PRECISION
        and 0 <= scale <= min(_DECIMAL_MAX_SCALE, precision)
    ):
        msg = (
            "Decimal precision/scale must be native integers satisfying "
            "1 <= precision <= 65 and "
            "0 <= scale <= min(30, precision)"
        )
        raise ModelDeclarationError(msg)
    return FKAttr[Any, Any, Any, Any, Any, Any](
        decimal_precision=precision,
        decimal_scale=scale,
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="TEXT",
        storage_type_name="Decimal",
    )


@overload
def Json[T](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: str | None = ...,
) -> JsonAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T]: ...


@overload
def Json[T](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: str | None = ...,
) -> JsonAttr[Any, Any, _UnboundOwner, T | None, T | None, T | None]: ...


@overload
def Json[T](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: str | None = ...,
) -> JsonAttr[Any, Any, _UnboundOwner, T, T]: ...


@overload
def Json[T](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: str | None = ...,
) -> JsonAttr[Any, Any, _UnboundOwner, T, T]: ...


@overload
def Json[T](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: str | None = ...,
) -> JsonAttr[Any, Any, _UnboundOwner, T, T]: ...


def Json(  # noqa: N802, PLR0913
    *,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB JSON column declaration for JSON-compatible model values.

    Builds a :class:`JsonAttr` so the runtime descriptor carries the JSON path
    operators; a field annotated ``JsonCol[...]`` makes them visible to the
    type checker on JSON columns only.
    """
    return JsonAttr[Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        index=index,
        unique=unique,
        storage_class="TEXT",
        storage_type_name="Json",
    )


@overload
def Boolean[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: bool | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Boolean[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: bool | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Boolean[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: bool | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Boolean[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: bool | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Boolean[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: bool | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Boolean[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: bool | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Boolean(  # noqa: N802, PLR0913
    *,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB boolean column declaration for bool model values."""
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        index=index,
        unique=unique,
        storage_class="INTEGER",
        storage_type_name="Boolean",
    )


@overload
def Date[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Date[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Date[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Date[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Date[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Date[T, Target = Never](
    *,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Date(  # noqa: N802, PLR0913
    *,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB DATE column declaration for calendar dates."""
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        index=index,
        unique=unique,
        storage_class="TEXT",
        storage_type_name="Date",
    )


@overload
def DateTime[T, Target = Never](
    *,
    precision: int = 6,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def DateTime[T, Target = Never](
    *,
    precision: int = 6,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def DateTime[T, Target = Never](
    *,
    precision: int = 6,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def DateTime[T, Target = Never](
    *,
    precision: int = 6,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def DateTime[T, Target = Never](
    *,
    precision: int = 6,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def DateTime[T, Target = Never](
    *,
    precision: int = 6,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: type[CurrentTimestamp] | None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def DateTime(  # noqa: N802, PLR0913
    *,
    precision: int = 6,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """Native DATETIME storage for UTC or local civil values, without rounding."""
    if type(precision) is not int or precision not in range(7):
        msg = "DateTime precision must be an integer from 0 through 6"
        raise ModelDeclarationError(msg)
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        index=index,
        unique=unique,
        storage_class="TEXT",
        storage_type_name="DateTime",
        datetime_precision=precision,
    )


@overload
def Uuid[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: PENDING_GENERATION,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | PENDING_GENERATION, T, Target]: ...


@overload
def Uuid[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: None,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Uuid[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default: T,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Uuid[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], None],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T | None, T | None, Target]: ...


@overload
def Uuid[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    default_factory: Callable[[], T],
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


@overload
def Uuid[T, Target = Never](
    *,
    primary_key: bool = False,
    nullable: bool = ...,
    unique: bool = False,
    index: bool = False,
    server_default: None = ...,
) -> FKAttr[Any, Any, _UnboundOwner, T, T, Target]: ...


def Uuid(  # noqa: N802, PLR0913
    *,
    primary_key: bool = False,
    nullable: bool | EllipsisType = ...,
    unique: bool = False,
    index: bool = False,
    default: object = ...,
    default_factory: Callable[[], object] | EllipsisType = ...,
    server_default: object = _NO_SERVER_DEFAULT,
) -> Any:
    """MariaDB native ``UUID`` column declaration for ``uuid.UUID`` values.

    The native storage primitive for UUIDs (MariaDB 10.7+); the logical type is
    the field annotation (``Col[uuid.UUID]``). The driver exchanges UUID values
    as their string form, so encoding/decoding runs through the shared pydantic
    scalar codec -- no dedicated native codec. To store a UUID as raw bytes
    instead, use ``Blob()`` with a ``Col[uuid.UUID]`` annotation.

    >>> from typing import ClassVar
    >>> from snekql import mariadb
    >>> from uuid import UUID, uuid4
    >>> class User[S = mariadb.Pending](mariadb.Model[S]):
    ...     __row_type__: ClassVar[mariadb.ReadType[User[mariadb.Row]]]
    ...     id: mariadb.Col[UUID] = mariadb.Uuid(primary_key=True, default_factory=uuid4)
    """
    return FKAttr[Any, Any, Any, Any, Any, Any](
        default=default,
        server_default=server_default,
        default_factory=default_factory,
        nullable=nullable,
        primary_key=primary_key,
        index=index,
        unique=unique,
        storage_class="TEXT",
        storage_type_name="Uuid",
    )


__all__ = [
    "Blob",
    "Boolean",
    "CurrentTimestamp",
    "Date",
    "DateTime",
    "Decimal",
    "ForeignKey",
    "Integer",
    "Json",
    "JsonAttr",
    "LongText",
    "Real",
    "Text",
    "Uuid",
]
