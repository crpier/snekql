"""Direct and omitted writes on a disposable MariaDB server."""

from datetime import date
from decimal import Decimal
from typing import Any, ClassVar, assert_type
from uuid import UUID

from pydantic import Json
from snektest import Param, assert_eq, assert_in, assert_raises, load_fixture, test

from snekql import mariadb as db
from tests.helpers import provide_mariadb_server


@test(mark="slow")
async def mariadb_python_and_independent_writers() -> None:
    class Item[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Item[db.Row]]]
        active: db.Col[bool] = db.Boolean(
            nullable=False, default=True, server_default=False
        )

    class PythonOnly[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[PythonOnly[db.Row]]]
        __tablename__ = "item"
        active: db.Col[bool] = db.Boolean(nullable=False, default=False)

    assert_eq(assert_type(Item().active, bool), True)
    assert_eq(Item(active=False).active, False)
    assert_in("NOT NULL DEFAULT 0", db.scaffold([Item]))
    server = await load_fixture(provide_mariadb_server())
    async with await db.Database.initialize(server.config()) as database:
        await database.migrate(
            {
                "001": "CREATE TABLE item (active BOOLEAN NOT NULL DEFAULT 0) ENGINE=InnoDB"
            }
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
            await tx.execute(db.raw("INSERT INTO item () VALUES ()"))
            assert_eq(
                await tx.fetch_one(db.select(Item.active).where(Item.active.eq(False))),
                False,
            )


@test(mark="slow")
async def sql_null_is_independent_of_literal_storage_support() -> None:
    class Sample[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Sample[db.Row]]]
        reading: db.Col[float] = db.Real(server_default=None)
        opaque: db.Col[bytes] = db.Blob(server_default=None)
        amount: db.Col[Decimal] = db.Decimal(5, 2, server_default=None)
        doc: db.Col[Json[dict[str, int]]] = db.Json(server_default=None)
        day: db.Col[date] = db.Date(server_default=None)
        instant: db.Col[db.UtcDatetime] = db.DateTime(server_default=None)
        token: db.Col[UUID] = db.Uuid(server_default=None)

    ddl = db.scaffold([Sample])
    assert_eq(ddl.count("DEFAULT NULL"), 7)
    server = await load_fixture(provide_mariadb_server())
    async with await db.Database.initialize(server.config()) as database:
        await database.migrate({"001": ddl})
        report = await database.verify([Sample])
        assert_eq(
            [
                fact.status
                for fact in report.facts
                if fact.kind == "column.server_default_explicitness"
            ],
            ["unchecked"] * 7,
        )


@test(mark="fast")
def truncated_utc_text_is_not_a_supported_clock() -> None:
    with assert_raises(db.ModelDeclarationError):

        class Event[S = db.Pending](db.Model[S]):
            __row_type__: ClassVar[db.ReadType[Event[db.Row]]]
            created: db.Col[db.UtcDatetime] = db.Text(
                length=26, server_default=db.CurrentTimestamp
            )


@test(mark="slow")
async def exact_decimal_defaults_survive_ddl_omission_and_catalog_normalization() -> (
    None
):
    wide = Decimal(
        "-12345678901234567890123456789012345.123456789012345678901234567891"
    )

    class Receipt[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Receipt[db.Row]]]
        amount: db.GenCol[Decimal] = db.Decimal(
            5, 2, default=db.PENDING_GENERATION, server_default=Decimal("12.300")
        )
        exact: db.GenCol[Decimal] = db.Decimal(
            65, 30, default=db.PENDING_GENERATION, server_default=wide
        )

    server = await load_fixture(provide_mariadb_server())
    async with await db.Database.initialize(server.config()) as database:
        await database.migrate({"001": db.scaffold([Receipt])})
        report = await database.verify([Receipt])
        assert_eq(
            [
                fact.status
                for fact in report.facts
                if fact.kind == "column.server_default"
            ],
            ["matched", "matched"],
        )
        async with database.transaction() as tx:
            await tx.execute(db.insert(Receipt()))
            assert_eq(
                await tx.fetch_one(db.select(Receipt.amount, Receipt.exact)),
                (Decimal("12.30"), wide),
            )


@test(mark="slow")
async def decimal_drift_separates_numeric_value_and_declared_shape() -> None:
    class Amounts[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Amounts[db.Row]]]
        changed: db.Col[Decimal] = db.Decimal(5, 2, server_default=Decimal("12.30"))
        wider: db.Col[Decimal] = db.Decimal(5, 2, server_default=Decimal("12.30"))
        computed: db.Col[Decimal] = db.Decimal(5, 2, server_default=Decimal("12.30"))

    server = await load_fixture(provide_mariadb_server())
    async with await db.Database.initialize(server.config()) as database:
        await database.migrate(
            {
                "001": "CREATE TABLE amounts (changed DECIMAL(5,2) DEFAULT 12.31, wider DECIMAL(6,3) DEFAULT 12.300, computed DECIMAL(5,2) DEFAULT (abs(-12.30))) ENGINE=InnoDB"
            }
        )
        report = await database.verify([Amounts], policy="warn")
        assert_eq(
            {
                f.object_name: f.status
                for f in report.facts
                if f.kind == "column.server_default"
            },
            {"changed": "drift", "wider": "matched", "computed": "unchecked"},
        )
        assert_eq(
            [
                f.object_name
                for f in report.facts
                if f.kind == "column.type" and f.status == "drift"
            ],
            ["wider"],
        )


@test(
    [
        Param(name=value, value=value)
        for value in (
            "12.301",
            "1000",
            "-1000",
            "1e-100000",
            "NaN",
            "sNaN",
            "-Infinity",
        )
    ],
    mark="fast",
)
def inexact_decimal_defaults_fail_at_declaration(value: str) -> None:
    with assert_raises(db.ModelDeclarationError):

        class Receipt[S = db.Pending](db.Model[S]):
            __row_type__: ClassVar[db.ReadType[Receipt[db.Row]]]
            amount: db.Col[Decimal] = db.Decimal(5, 2, server_default=Decimal(value))


@test(mark="slow")
async def json_default_uses_exact_document_text_and_distinguishes_sql_null() -> None:
    document = """{ "z": 1.00, "a": "x'é" }"""

    class Payload[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Payload[db.Row]]]
        doc: db.GenCol[Json[dict[str, object]]] = db.Json(
            default=db.PENDING_GENERATION, server_default=document
        )
        literal: db.GenCol[Json[str | None]] = db.Json(
            default=db.PENDING_GENERATION, server_default="null"
        )
        absent: db.GenCol[Json[str] | None] = db.Json(
            default=db.PENDING_GENERATION, server_default=None
        )

    server = await load_fixture(provide_mariadb_server())
    async with await db.Database.initialize(server.config()) as database:
        await database.migrate({"001": db.scaffold([Payload])})
        report = await database.verify([Payload])
        assert_eq(
            [f.status for f in report.facts if f.kind == "column.server_default"],
            ["matched"] * 3,
        )
        async with database.transaction() as tx:
            await tx.execute(db.insert(Payload()))
            assert_eq(
                await tx.fetch_one(
                    db.select(Payload.doc, Payload.literal, Payload.absent), parse="no"
                ),
                (document, "null", None),
            )


@test(mark="slow")
async def json_default_drift_does_not_compare_parsed_documents() -> None:
    class Payload[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Payload[db.Row]]]
        reordered: db.Col[Json[dict[str, int]]] = db.Json(
            server_default='{"a":1,"b":2}'
        )
        number: db.Col[Json[float]] = db.Json(server_default="1.0")
        missing: db.Col[Json[int | None]] = db.Json(server_default="null")
        expression: db.Col[Json[int]] = db.Json(server_default="1")

    server = await load_fixture(provide_mariadb_server())
    async with await db.Database.initialize(server.config()) as database:
        await database.migrate(
            {
                "001": """CREATE TABLE payload (
            reordered JSON DEFAULT '{"b":2,"a":1}',
            number JSON DEFAULT '1',
            missing JSON DEFAULT NULL,
            expression JSON DEFAULT (concat('1',''))
        ) ENGINE=InnoDB"""
            }
        )
        report = await database.verify([Payload], policy="warn")
        assert_eq(
            {
                f.object_name: f.status
                for f in report.facts
                if f.kind == "column.server_default"
            },
            {
                "reordered": "drift",
                "number": "drift",
                "missing": "drift",
                "expression": "unchecked",
            },
        )


@test(
    [
        Param(name=name, value=value)
        for name, value in (
            ("mapping", {"a": 1}),
            ("array", []),
            ("malformed", '{"bad":}'),
            ("nan", "[NaN]"),
            ("infinite", "Infinity"),
        )
    ],
    mark="fast",
)
def json_requires_encoded_document_text(value: Any) -> None:
    with assert_raises(db.ModelDeclarationError):

        class Payload[S = db.Pending](db.Model[S]):
            __row_type__: ClassVar[db.ReadType[Payload[db.Row]]]
            doc: db.Col[Json[object]] = db.Json(server_default=value)


@test(mark="fast")
def mariadb_requires_exact_boolean_and_integer_kinds() -> None:
    number: Any = 1
    with assert_raises(db.ModelDeclarationError):

        class Flag[S = db.Pending](db.Model[S]):
            __row_type__: ClassVar[db.ReadType[Flag[db.Row]]]
            active: db.Col[bool] = db.Boolean(server_default=number)

    with assert_raises(db.ModelDeclarationError):

        class Total[S = db.Pending](db.Model[S]):
            __row_type__: ClassVar[db.ReadType[Total[db.Row]]]
            amount: db.Col[int] = db.Integer(server_default=True)


@test(mark="slow")
async def utc_clock_verifies_precision_and_returns_generated_values() -> None:
    class Event[S = db.Pending](db.Model[S]):
        __row_type__: ClassVar[db.ReadType[Event[db.Row]]]
        instant: db.GenCol[db.UtcDatetime] = db.DateTime(
            precision=3,
            default=db.PENDING_GENERATION,
            server_default=db.CurrentTimestamp,
        )
        stamp: db.GenCol[db.UtcDatetime] = db.Text(
            length=27, default=db.PENDING_GENERATION, server_default=db.CurrentTimestamp
        )

    server = await load_fixture(provide_mariadb_server())
    async with await db.Database.initialize(server.config()) as database:
        await database.migrate({"001": db.scaffold([Event])})
        report = await database.verify([Event])
        assert_eq(
            [f.status for f in report.facts if f.kind == "column.server_default"],
            ["matched", "matched"],
        )
        async with database.transaction() as tx:
            event = await tx.execute(db.insert(Event()).returning())
            assert isinstance(event.instant, db.UtcDatetime)
            assert isinstance(event.stamp, db.UtcDatetime)
            assert_eq(event.instant.datetime.microsecond % 1000, 0)
