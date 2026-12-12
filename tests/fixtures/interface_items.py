"""The two backend declarations imported by the worked query consumer (#603)."""

from typing import ClassVar

from pydantic import Json

from snekql import mariadb, sqlite


class Item[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Item[sqlite.Row]]]
    id: sqlite.GenCol[int] = sqlite.Integer(
        primary_key=True, auto_increment=True, default=sqlite.PENDING_GENERATION
    )
    payload: sqlite.Col[Json[dict[str, int]]] = sqlite.Text(nullable=False)
    active: sqlite.Col[bool] = sqlite.Integer(
        nullable=False, default=True, server_default=False
    )
    note: sqlite.Col[str | None] = sqlite.Text(default=None)


class NativeItem[S = mariadb.Pending](mariadb.Model[S]):
    __row_type__: ClassVar[mariadb.ReadType[NativeItem[mariadb.Row]]]
    id: mariadb.GenCol[int] = mariadb.Integer(
        primary_key=True, auto_increment=True, default=mariadb.PENDING_GENERATION
    )
    payload: mariadb.Col[Json[dict[str, int]]] = mariadb.Json(nullable=False)
    active: mariadb.Col[bool] = mariadb.Boolean(
        nullable=False, default=True, server_default=False
    )
    note: mariadb.Col[str | None] = mariadb.Text(default=None)
