"""Models imported by consumers of the #603 field specifiers."""

from typing import ClassVar

from snekql import sqlite as db


class Item[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Item[db.Row]]]
    active: db.Col[bool] = db.Integer(
        nullable=False, default=True, server_default=False
    )


class Required[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Required[db.Row]]]
    active: db.Col[bool] = db.Integer(nullable=False, server_default=False)


class RequiredGenerated[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[RequiredGenerated[db.Row]]]
    value: db.GenCol[str] = db.Text(server_default="fallback")
