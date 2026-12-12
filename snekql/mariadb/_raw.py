"""Native mariadb SQL declarations."""

lazy from collections.abc import Mapping, Sequence
lazy from typing import Literal, TypeForm, overload

lazy from snekql._raw import RawStatement as _RawStatement
lazy from snekql._raw import RowMode, build_raw

type RawStatement[RowT, TypedT: bool = Literal[True]] = _RawStatement[
    Literal["mariadb"], RowT, TypedT
]


@overload
def raw(
    sql: str,
    *,
    params: Mapping[str, object] | Sequence[object] | None = None,
    result: None = None,
    row_mode: Literal["mapping"] = "mapping",
) -> RawStatement[dict[str, object], Literal[False]]: ...


@overload
def raw(
    sql: str,
    *,
    params: Mapping[str, object] | Sequence[object] | None = None,
    result: None = None,
    row_mode: Literal["tuple"],
) -> RawStatement[tuple[object, ...], Literal[False]]: ...


@overload
def raw(
    sql: str,
    *,
    params: Mapping[str, object] | Sequence[object] | None = None,
    result: None = None,
    row_mode: RowMode,
) -> RawStatement[dict[str, object] | tuple[object, ...], Literal[False]]: ...


@overload
def raw[RowT](
    sql: str,
    *,
    params: Mapping[str, object] | Sequence[object] | None = None,
    result: TypeForm[RowT],
    row_mode: RowMode = "mapping",
) -> RawStatement[RowT]: ...


def raw(
    sql: str,
    *,
    params: Mapping[str, object] | Sequence[object] | None = None,
    result: object = None,
    row_mode: RowMode = "mapping",
) -> RawStatement[object, bool]:
    """Declare trusted SQL with native parameters, without database IO.

    Values belong in parameters, never interpolated into SQL. Each Transaction
    call executes anew. Omitted parameters differ from supplied empty containers.
    Transaction-control SQL and changes to runtime session settings are unsupported.
    Non-None result contracts require Python context_aware_warnings=1 at startup.

    >>> raw("SELECT 1 AS answer").sql
    'SELECT 1 AS answer'
    """

    return build_raw("mariadb", sql, params=params, result=result, row_mode=row_mode)
