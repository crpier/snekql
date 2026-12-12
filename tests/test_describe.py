"""Read the bound declaration without running application code or accessing a database."""

from dataclasses import FrozenInstanceError
from decimal import Decimal
from typing import ClassVar

from pydantic import Json
from snektest import assert_eq, assert_is, assert_not_in, assert_raises, test

from snekql import mariadb, sqlite


@test(mark="fast")
def inspect_ordinary_and_generated_columns() -> None:
    """Python omission, SQL fallback and storage constraints remain independent."""

    def forbidden() -> dict[str, int]:
        msg = "inspection called the factory"
        raise AssertionError(msg)

    class Item[S = sqlite.Pending](sqlite.Model[S]):
        __tablename__ = "warehouse"
        __row_type__: ClassVar[sqlite.ReadType[Item[sqlite.Row]]]
        id: sqlite.GenCol[int] = sqlite.Integer(
            primary_key=True, auto_increment=True, default=sqlite.PENDING_GENERATION
        )
        payload: sqlite.Col[Json[dict[str, int]]] = sqlite.Text(
            default_factory=forbidden
        )
        active: sqlite.Col[bool] = sqlite.Integer(
            nullable=False, default=True, server_default=False
        )
        name: sqlite.Col[str] = sqlite.Text(server_default="secret-default")
        note: sqlite.Col[str | None] = sqlite.Text(default=None, server_default=None)

    info = sqlite.describe(Item)
    assert_eq(info.table_name, "warehouse")
    assert_eq(tuple(info.columns), ("id", "payload", "active", "name", "note"))
    key, payload, active, name, note = info.columns.values()
    assert_eq(
        (key.primary_key, key.auto_increment, key.nullable, key.default_kind),
        (True, True, False, "pending"),
    )
    assert_eq(
        (payload.default_kind, payload.server_default_kind), ("factory", "absent")
    )
    assert_eq(payload.annotation, Json[dict[str, int]])
    assert_eq(
        (active.required, active.nullable, active.default_kind), (False, False, "value")
    )
    assert_is(active.server_default, False)
    assert_eq((name.python_name, name.sql_name, name.storage), ("name", "name", "Text"))
    assert_eq(
        (name.required, name.nullable, name.default_kind, name.server_default_kind),
        (True, True, "absent", "literal"),
    )
    assert_eq(name.server_default, "secret-default")
    assert_eq(
        (note.default_kind, note.server_default_kind, note.server_default),
        ("value", "null", None),
    )
    assert_not_in("secret-default", repr(info))
    with assert_raises(FrozenInstanceError):
        setattr(note, "nullable", False)  # noqa: B010 - exercise the runtime contract
    assert_is(type(info.columns), frozendict)


@test(mark="fast")
def native_options_and_server_clock_are_independent_of_application_defaults() -> None:
    """A server clock need not imply generated input or a Python default."""

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        at: mariadb.Col[mariadb.UtcDatetime] = mariadb.DateTime(
            precision=4, server_default=mariadb.CurrentTimestamp
        )
        price: mariadb.Col[Decimal] = mariadb.Decimal(10, 0)
        label: mariadb.Col[str] = mariadb.Text(length=80, unique=True)

    at, price, label = mariadb.describe(Entry).columns.values()
    assert_eq(
        (at.required, at.generated, at.server_default_kind),
        (True, False, "current_timestamp"),
    )
    assert_is(at.server_default, mariadb.CurrentTimestamp)
    assert_eq(at.options, {"precision": 4})
    assert_eq(price.options, {"precision": 10, "scale": 0})
    assert_eq((label.unique, label.options["length"]), (True, 80))
