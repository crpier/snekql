"""Typed grouped SELECT relations for SQLite."""

lazy from dataclasses import dataclass
lazy from typing import Any, Literal, cast

lazy from pydantic import BaseModel, ConfigDict

lazy from snekql._cte import _Cte, _CteOutput, _CteOwner
lazy from snekql.errors import QueryConstructionError
lazy from snekql.expressions import Aggregate, Predicate, _Aggregate
lazy from snekql.query import _DeclarationSource
lazy from snekql.sqlite.model import Model
lazy from snekql.sqlite.verbs import select
lazy from snekql.storage import Attr

type _SQLite = Literal["sqlite"]


class GroupedRow[K, V](BaseModel):
    """The decoded grouping key and aggregate value for a present group.

    Type parameters describe the source domains statically; rows are instances
    of the unspecialized holder at runtime.
    """

    model_config = ConfigDict(frozen=True)

    key: K
    value: V


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class _Grouped[SourceT: Model[Any], RoleT, K, KC, V, VC](
    _Cte[_SQLite, SourceT, GroupedRow[K, V], RoleT, SourceT]
):
    key: _CteOutput[_CteOwner[_SQLite, SourceT, RoleT], K, KC, _SQLite]
    value: _CteOutput[_CteOwner[_SQLite, SourceT, RoleT], V, VC, _SQLite]


def grouped[SourceT: Model[Any], ReadT: Model[Any], RoleT, K, KC, V, VC](  # noqa: PLR0913 - keep the source, role and clauses explicit
    source: _DeclarationSource[_SQLite, SourceT, ReadT],
    /,
    *,
    by: Attr[Any, Any, SourceT, Any, K, Any, KC, _SQLite],
    value: Aggregate[SourceT, V, VC, _SQLite],
    role: type[RoleT],
    name: str,
    where: Predicate[SourceT, _SQLite] | None = None,
) -> _Grouped[SourceT, RoleT, K, KC, V, VC]:
    """Group a SQLite table by one column and expose one aggregate as a CTE.

    `where` filters input rows before grouping. Use `key` and `value` to join,
    filter, or select individual outputs, or select the relation for grouped
    rows. As with other CTEs, give different references distinct marker roles.

    For example, `grouped(Book, by=Book.category, value=Book.price.max(),
    role=Peaks, name="peaks")` exposes the category and its maximum price.
    """
    if not isinstance(source, type) or not issubclass(source, Model):
        msg = "grouped() requires a SQLite model declaration"
        raise QueryConstructionError(msg)
    if not isinstance(by, Attr) or not isinstance(value, _Aggregate):
        msg = "grouped() requires a grouping column and a native aggregate"
        raise QueryConstructionError(msg)

    query = select(source)
    if where is not None:
        query = query.where(where)
    key_label = by.label("key")
    value_label = value.label("value")
    # The result is a holder for values already decoded against the source
    # contracts. Leave Pydantic's parameters unspecialized at runtime so the
    # holder does not coerce values or rerun user validators.
    result_type = cast("type[GroupedRow[K, V]]", GroupedRow)
    relation = (
        query.project(result_type, key=key_label, value=value_label)
        .group_by(by)
        .cte(role, name=name)
    )
    return _Grouped(
        relation.__query_source__(),
        relation.column(key_label),
        relation.column(value_label),
    )
