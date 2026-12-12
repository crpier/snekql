"""Independent field defaults at the constructor and transaction boundaries."""

from typing import Annotated, ClassVar, assert_type

from pydantic import PlainSerializer, PositiveInt
from snektest import assert_eq, assert_in, assert_raises, test

from snekql import sqlite as db
from tests.runtime.test_independent_defaults_603_models import (
    Item,
    Required,
    RequiredGenerated,
)


@test(mark="fast")
def sql_default_does_not_change_constructor() -> None:
    item = assert_type(Item(), Item[db.Pending])
    assert_eq(assert_type(item.active, bool), True)
    column = db.describe(Item).columns["active"]
    assert_eq(
        (column.required, column.default_kind, column.server_default_kind),
        (False, "value", "literal"),
    )
    assert column.server_default is False
    assert db.describe(Required).columns["active"].required
    assert_eq(Item(active=False).active, False)
    assert_eq(Required(active=True).active, True)
    with assert_raises(db.ModelValidationError):
        Required()  # ty: ignore[missing-argument]


@test(mark="medium")
async def sqlite_python_and_independent_writers() -> None:
    class PythonOnly[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[PythonOnly[db.Row]]]
        __tablename__ = "item"
        active: db.Col[bool] = db.Integer(nullable=False, default=False)

    assert_eq(db.insert(Item()).compile().params, (True,))
    assert_in('"active" INTEGER NOT NULL DEFAULT 0', db.scaffold([Item]))
    async with await db.Database.initialize(db.Config(database=":memory:")) as database:
        await database.migrate(
            {"001": "CREATE TABLE item (active INTEGER NOT NULL DEFAULT 0) STRICT"}
        )
        await database.verify([Item])
        drift = await database.verify([PythonOnly], policy="warn")
        assert_eq(
            [
                fact.status
                for fact in drift.facts
                if fact.kind == "column.server_default"
            ],
            ["drift"],
        )
        async with database.transaction() as tx:
            await tx.execute(db.insert(Item()))
            assert_eq(await tx.fetch_one(db.select(Item.active)), True)
            await tx.execute(db.raw("INSERT INTO item DEFAULT VALUES"))
            assert_eq(
                await tx.fetch_one(db.select(Item.active).where(Item.active.eq(False))),
                False,
            )


Count = Annotated[PositiveInt, PlainSerializer(lambda x: x + 1, return_type=int)]


@test(mark="fast")
def schema_defaults_ignore_application_constraints_and_serializers() -> None:
    class Counter[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Counter[db.Row]]]
        count: db.Col[Count] = db.Integer(
            nullable=False, default=3, server_default=False
        )

    assert_in('"count" INTEGER NOT NULL DEFAULT 0', db.scaffold([Counter]))
    assert_eq(db.insert(Counter()).compile().params, (4,))


@test(mark="medium")
async def explicit_null_is_a_schema_fact_even_for_nonoptional_annotations() -> None:
    class Sample[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Sample[db.Row]]]
        reading: db.Col[float] = db.Real(server_default=None)
        opaque: db.Col[bytes] = db.Blob(server_default=None)

    ddl = db.scaffold([Sample])
    assert_eq(ddl.count("DEFAULT NULL"), 2)
    async with await db.Database.initialize(db.Config(database=":memory:")) as database:
        await database.migrate(
            {
                "001": "CREATE TABLE sample (reading REAL, opaque BLOB DEFAULT NULL) STRICT"
            }
        )
        report = await database.verify([Sample], policy="warn")
        assert_eq(
            sorted(
                fact.status
                for fact in report.facts
                if fact.kind == "column.server_default"
            ),
            ["drift", "matched"],
        )


@test(mark="fast")
def derived_foreign_key_storage_checks_its_own_sql_default() -> None:
    class Parent[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Parent[db.Row]]]
        id: db.Col[int] = db.Integer(primary_key=True)

    class Child[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Child[db.Row]]]
        parent: db.FKCol[Parent, int] = db.ForeignKey(
            Parent.id, default_factory=int, server_default=1
        )
        backup: db.FKCol[Parent, int | None] = db.ForeignKey(
            lambda: Parent.id, default=None, server_default=2
        )

    ddl = db.scaffold([Parent, Child])
    assert_in('"parent" INTEGER DEFAULT 1', ddl)
    assert_in('"backup" INTEGER DEFAULT 2', ddl)
    child = Child()
    assert_eq((child.parent, child.backup), (0, None))


@test(mark="medium")
async def factories_run_only_on_omission_and_do_not_supply_schema_values() -> None:
    calls: list[str] = []

    def make_value() -> str:
        calls.append("called")
        return "constructed"

    class Message[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Message[db.Row]]]
        value: db.Col[str] = db.Text(
            default_factory=make_value, server_default="CURRENT_TIMESTAMP"
        )
        source: db.GenCol[str] = db.Text(
            default=db.PENDING_GENERATION, server_default="server"
        )

    async with await db.Database.initialize(db.Config(database=":memory:")) as database:
        await database.migrate({"001": db.scaffold([Message])})
        await database.verify([Message])
        assert_eq(db.describe(Message).columns["value"].default_kind, "factory")
        assert_eq(Message(value="override").value, "override")
        assert_eq(calls, [])
        message = Message()
        assert_eq(message.value, "constructed")
        async with database.transaction() as tx:
            created = await tx.execute(db.insert(message).returning())
            assert_eq((created.value, created.source), ("constructed", "server"))
            assert_eq(message.source, db.PENDING_GENERATION)
            await tx.execute(db.raw("INSERT INTO message DEFAULT VALUES"))
            assert_eq(
                await tx.fetch_one(
                    db.select(Message.source).where(
                        Message.value.eq("CURRENT_TIMESTAMP")
                    )
                ),
                "server",
            )
        assert_eq(calls, ["called"])


@test(mark="fast")
def generated_sql_default_still_requires_a_python_argument() -> None:
    with assert_raises(db.ModelValidationError):
        RequiredGenerated()  # ty: ignore[missing-argument]
    pending = RequiredGenerated(value=db.PENDING_GENERATION)
    assert_eq(
        assert_type(pending.value, str | db.PENDING_GENERATION), db.PENDING_GENERATION
    )
    assert_eq(db.insert(pending).compile().params, ())
    assert_eq(
        db.insert(RequiredGenerated(value="override")).compile().params, ("override",)
    )


@test(mark="medium")
async def sqlite_bare_word_is_not_a_utc_clock() -> None:
    class Event[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Event[db.Row]]]
        created: db.Col[db.UtcDatetime] = db.Text(server_default=db.CurrentTimestamp)

    async with await db.Database.initialize(db.Config(database=":memory:")) as database:
        await database.migrate(
            {"001": "CREATE TABLE event (created TEXT DEFAULT CurrentTimestamp) STRICT"}
        )
        report = await database.verify([Event], policy="warn")
        assert_eq(
            [
                fact.status
                for fact in report.facts
                if fact.kind == "column.server_default"
            ],
            ["drift"],
        )


@test(mark="medium")
async def sqlite_utc_clock_supplies_only_a_pending_field() -> None:
    class Event[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Event[db.Row]]]
        created: db.GenCol[db.UtcDatetime] = db.Text(
            default=db.PENDING_GENERATION, server_default=db.CurrentTimestamp
        )

    async with await db.Database.initialize(db.Config(database=":memory:")) as database:
        await database.migrate({"001": db.scaffold([Event])})
        await database.verify([Event])
        async with database.transaction() as tx:
            event = await tx.execute(db.insert(Event()).returning())
            assert isinstance(event.created, db.UtcDatetime)
