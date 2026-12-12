"""Validate and lower bounded literal server defaults."""

lazy from dataclasses import dataclass
lazy from decimal import Decimal
lazy from json import loads
lazy from re import fullmatch
lazy from typing import Any, Literal

lazy from snekql._check_catalog import parse_default_literal
lazy from snekql.defaults import LiteralDefault
lazy from snekql.errors import ModelDeclarationError
lazy from snekql.storage import Attr, CurrentTimestamp, StorageBackend

_UTC_TEXT_LENGTH = len("2000-01-01T00:00:00.000000Z")


@dataclass(frozen=True)
class ClockDefaultShape:
    """A recognized clock expression, never an arbitrary catalog string."""

    expression: str


@dataclass(frozen=True)
class LiteralDefaultShape:
    """An encoded literal with the catalog grammar that can verify it."""

    backend: StorageBackend
    value: object


def validate_server_default(
    column: Attr[Any, Any, Any, Any, Any], backend: StorageBackend
) -> None:
    """Check physical storage only; SQL literals are never application inputs."""
    declaration = column.server_default
    if (
        declaration is CurrentTimestamp
        and column.text_length is not None
        and column.text_length < _UTC_TEXT_LENGTH
    ):
        msg = "server_default clock exceeds the declared UTC text length"
        raise ModelDeclarationError(msg)
    if not isinstance(declaration, LiteralDefault):
        return
    value = declaration.value
    if value is None:
        if not column.nullable or column.primary_key:
            msg = "server_default=None requires a nullable non-primary-key column"
            raise ModelDeclarationError(msg)
        return
    if (
        backend == "mariadb"
        and column.storage_type_name == "Boolean"
        and type(value) is bool
    ):
        return
    if column.storage_type_name == "Integer" and (
        type(value) is int or (backend == "sqlite" and type(value) is bool)
    ):
        if not -(2**63) <= value < 2**63:
            msg = "server_default must fit a signed 64-bit integer"
            raise ModelDeclarationError(msg)
        return
    if (
        backend == "mariadb"
        and column.storage_type_name == "Decimal"
        and type(value) is Decimal
    ):
        _check_decimal(value, column.decimal_precision, column.decimal_scale)
        return
    if type(value) is str and (
        column.storage_type_name in ("Text", "LongText")
        or (backend == "mariadb" and column.storage_type_name == "Json")
    ):
        _check_text(value, column.text_length, json=column.storage_type_name == "Json")
        return
    msg = f"Unsupported server_default for {backend} {column.storage_type_name}"
    raise ModelDeclarationError(msg)


def _check_text(value: str, length: int | None, *, json: bool) -> None:
    if json:
        _check_json(value)
    if length is not None and len(value) > length:
        msg = "server_default exceeds the declared text length"
        raise ModelDeclarationError(msg)
    try:
        value.encode("utf-8")
    except UnicodeError:
        msg = "server_default requires UTF-8 text"
        raise ModelDeclarationError(msg) from None


def _check_json(value: str) -> None:
    """Check syntax without interpreting numbers or rewriting the document."""

    def reject_constant(_name: str) -> None:
        raise ValueError

    try:
        loads(value, parse_constant=reject_constant, parse_int=str, parse_float=str)
    except ValueError, RecursionError:
        msg = "server_default must be valid JSON text"
        raise ModelDeclarationError(msg) from None


def _check_decimal(value: Decimal, precision: int | None, scale: int | None) -> None:
    """Count places from the leading digit, independent of the decimal context."""
    if value.is_finite() and precision is not None and scale is not None:
        if value.is_zero():
            return
        places = value.adjusted() + 1
        if places <= precision - scale and not any(
            value.as_tuple().digits[max(0, places + scale) :]
        ):
            return
    msg = "server_default must fit the declared decimal precision and scale exactly"
    raise ModelDeclarationError(msg)


def render_literal_default(
    default: LiteralDefault[object], backend: StorageBackend
) -> str:
    """Quote complete DDL constants without SQL-mode-dependent backslash escaping."""
    value = default.value
    if value is None:
        return "NULL"
    if isinstance(value, Decimal):
        literal = "0" if value.is_zero() else format(value, "f")
        return literal.rstrip("0").rstrip(".") if "." in literal else literal
    if isinstance(value, str):
        if backend == "mariadb":
            return f"(CONVERT(X'{value.encode('utf-8').hex()}' USING utf8mb4))"
        if "\0" in value:
            return f"(CAST(X'{value.encode('utf-8').hex()}' AS TEXT))"
        return "'" + value.replace("'", "''") + "'"
    return str(int(value)) if isinstance(value, bool) else str(value)


def compare_literal_default(
    expected: LiteralDefaultShape, actual: object, *, nullable: bool
) -> tuple[Literal["matched", "drift", "unchecked"], str]:
    """Compare bounded constants without certifying unknown server expressions."""
    if actual is None:
        matches = expected.backend == "mariadb" and expected.value is None and nullable
    elif isinstance(actual, ClockDefaultShape):
        matches = False
    elif isinstance(actual, str):
        if isinstance(expected.value, Decimal) and fullmatch(
            r"[+-]?[0-9]+(?:\.[0-9]+)?", actual
        ):
            parsed = LiteralDefault(Decimal(actual))
        else:
            parsed = parse_default_literal(
                actual, mariadb=expected.backend == "mariadb"
            )
        if parsed is None:
            return (
                "unchecked",
                "Server default expression is outside the supported literal grammar",
            )
        # Both backends report Boolean literals as integer zero/one.
        matches = expected.value == parsed.value
    else:
        return "unchecked", "Server default metadata is unavailable"
    return (
        "matched" if matches else "drift"
    ), f"server default expected {expected.value!r}, found {actual!r}"
