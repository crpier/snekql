"""Exercise the complete worked example, not a stand-in typing API (#603)."""

from typing import Annotated, ClassVar, assert_type

from pydantic import AfterValidator
from snektest import assert_eq, assert_is, assert_raises, load_fixture, test

from snekql import mariadb, sqlite
from tests.fixtures.interface_items import Item, NativeItem
from tests.helpers import initialized_database, provide_mariadb_server


@test(mark="fast")
def factories_and_validators_cannot_invent_pending_generation() -> None:
    """Only a declared or explicitly supplied pending marker controls omission."""

    def generate() -> object:
        return sqlite.PENDING_GENERATION

    type InvalidNumber = Annotated[int, AfterValidator(lambda _: generate())]

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        key: sqlite.GenCol[object] = sqlite.Integer(default_factory=generate)
        number: sqlite.GenCol[InvalidNumber] = sqlite.Integer(
            default=sqlite.PENDING_GENERATION
        )

    with assert_raises(sqlite.ModelValidationError):
        Entry()
    with assert_raises(sqlite.ModelValidationError):
        Entry(key=1, number=2)


@test(mark="medium")
async def sqlite_item_lifecycle_and_parse_modes() -> None:
    item = Item(payload={"x": 1})
    assert_type(item, Item[sqlite.Pending])
    async with (
        await initialized_database(
            database=":memory:", models=[Item], verify=True
        ) as database,
        database.transaction() as tx,
    ):
        created = await tx.execute(sqlite.insert(item).returning())
        assert_type(created, Item[sqlite.Row])
        assert_is(item.id, sqlite.PENDING_GENERATION)
        query = sqlite.select(Item).where(Item.id.eq(created.id))
        row = await tx.fetch_one(query)
        assert_type(row, Item[sqlite.Row])
        assert_eq(
            row, sqlite.complete(Item, id=1, payload={"x": 1}, active=True, note=None)
        )
        raw = await tx.fetch_one(query, parse="no")
        assert_type(raw, sqlite.Unparsed[Item[sqlite.Row]])
        assert_eq(raw, {"id": 1, "payload": '{"x":1}', "active": 1, "note": None})
        with assert_raises(sqlite.ResultValidationError) as error:
            await tx.fetch_one(query, parse="strict")
        assert_eq(error.exception.path, ("active",))
        payloads = await tx.fetch_all(sqlite.select(Item.payload), parse="strict")
        assert_type(payloads, list[dict[str, int]])
        assert_eq(payloads, [{"x": 1}])


@test(mark="slow")
async def mariadb_item_lifecycle_and_parse_modes() -> None:
    server = await load_fixture(provide_mariadb_server())
    item = NativeItem(payload={"x": 1})
    assert_type(item, NativeItem[mariadb.Pending])
    async with (
        await initialized_database(
            server.config(), models=[NativeItem], verify=True
        ) as database,
        database.transaction() as tx,
    ):
        created = await tx.execute(mariadb.insert(item).returning())
        assert_type(created, NativeItem[mariadb.Row])
        assert_is(item.id, mariadb.PENDING_GENERATION)
        query = mariadb.select(NativeItem).where(NativeItem.id.eq(created.id))
        row = await tx.fetch_one(query)
        assert_type(row, NativeItem[mariadb.Row])
        assert_eq(
            row,
            mariadb.complete(
                NativeItem, id=1, payload={"x": 1}, active=True, note=None
            ),
        )
        raw = await tx.fetch_one(query, parse="no")
        assert_type(raw, mariadb.Unparsed[NativeItem[mariadb.Row]])
        assert_eq(raw, {"id": 1, "payload": '{"x":1}', "active": 1, "note": None})
        with assert_raises(mariadb.ResultValidationError) as error:
            await tx.fetch_one(query, parse="strict")
        assert_eq(error.exception.path, ("active",))
        payloads = await tx.fetch_all(
            mariadb.select(NativeItem.payload), parse="strict"
        )
        assert_type(payloads, list[dict[str, int]])
        assert_eq(payloads, [{"x": 1}])


@test(mark="medium")
async def mismatched_contracts_fail_at_the_boundary_that_owns_them() -> None:
    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        label: sqlite.Col[str] = sqlite.Text()
        code: sqlite.Col[int | None] = sqlite.Integer(nullable=False)

    async with await initialized_database(
        database=":memory:", models=[Entry], verify=True
    ) as database:
        async with database.transaction() as tx:
            await tx.execute(sqlite.raw("INSERT INTO entry(code) VALUES (10)"))
            with assert_raises(sqlite.ResultValidationError) as error:
                await tx.fetch_one(sqlite.select(Entry))
            assert_eq(error.exception.path, ("label",))
            assert_eq(
                await tx.fetch_one(sqlite.select(Entry), parse="no"),
                {"label": None, "code": 10},
            )
        bad_write = Entry(label="allowed", code=None)
        with assert_raises(sqlite.ExecutionError):
            async with database.transaction() as tx:
                await tx.execute(sqlite.insert(bad_write))
