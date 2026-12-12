"""MariaDB driver values, including native Boolean, Json and SUM (#603)."""

from decimal import Decimal
from typing import ClassVar, assert_type

from pydantic import BaseModel, Json
from snektest import assert_eq, assert_raises, load_fixture, test

from snekql import mariadb as db
from tests.helpers import initialized_database, provide_mariadb_server


class Document[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Document[db.Row]]]
    id: db.Col[int] = db.Integer(primary_key=True)
    active: db.Col[bool] = db.Boolean(nullable=False)
    payload: db.Col[Json[list[int]]] = db.Json(nullable=False)


class RawPayload(BaseModel):
    payload: Json[list[int]]


@test(mark="slow")
async def driver_values_and_result_policies_remain_distinct() -> None:
    server = await load_fixture(provide_mariadb_server())
    async with (
        await initialized_database(server.config(), models=[Document]) as database,
        database.transaction() as tx,
    ):
        insert = db.insert(Document(id=1, active=True, payload=[1]))
        unchecked = await tx.execute(insert.returning(Document.payload), parse="no")
        assert_type(unchecked, db.Unparsed[list[int]])
        assert_eq(unchecked, "[1]")
        query = db.select(Document)
        assert_eq((await tx.fetch_one(query)).active is True, True)
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_one(query, parse="strict")
        assert_eq(raised.exception.path, ("active",))
        raw = await tx.fetch_one(query, parse="no")
        assert_type(raw, db.Unparsed[Document[db.Row]])
        assert_eq(raw, {"id": 1, "active": 1, "payload": "[1]"})
        if isinstance(raw, dict):
            assert_eq(type(raw["active"]), int)
        payloads = await tx.fetch_all(db.select(Document.payload), parse="strict")
        assert_type(payloads, list[list[int]])
        assert_eq(payloads, [[1]])
        statement = db.raw("SELECT payload FROM document", result=RawPayload)
        assert_eq(await tx.fetch_one(statement), RawPayload(payload="[1]"))
        assert_eq(await tx.fetch_one(statement, parse="no"), {"payload": "[1]"})
        total = await tx.fetch_one(db.select(Document.id.sum()), parse="no")
        assert_eq(type(total), Decimal)
        async with tx.fetch_chunks(query, size=1, parse="strict") as batches:
            with assert_raises(db.ResultValidationError):
                await anext(batches)
            with assert_raises(StopAsyncIteration):
                await anext(batches)
        assert_eq(await tx.fetch_one(db.select(Document.id)), 1)
