"""Vertical tracer tests for typed compiled execution plans (#250)."""

from __future__ import annotations

from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from typing import Annotated, Any, ClassVar, assert_type
from uuid import UUID, uuid4

from pydantic import PlainSerializer
from snektest import assert_eq, assert_isinstance, assert_raises, test

from snekql._query_codec import DialectQueryCodec
from snekql._query_plan import SelectPlan, WritePlan
from snekql._query_readiness import _ExecutableQuery
from snekql.errors import ResultCardinalityError
from snekql.query import _OptionalQueryShape, _QueryShape, _WriteShape
from snekql.sqlite import (
    PENDING_GENERATION,
    Integer,
    Model,
    Pending,
    ReadType,
    Row,
    Text,
    insert,
    select,
)
from tests.helpers import initialized_database


class Token[S = Pending](Model[S]):
    """Model whose logical UUID differs from its SQLite wire value."""

    __row_type__: ClassVar[ReadType[Token[Row]]]

    id: Token.GenCol[int] = Integer(
        primary_key=True,
        auto_increment=True,
        default=PENDING_GENERATION,
    )
    value: Token.Col[Annotated[UUID, PlainSerializer(str, return_type=str)]] = Text(
        nullable=False
    )


class _UnlistedSelect[ResultT](_QueryShape[Any, Any, Any, ResultT, _ExecutableQuery]):
    """Internal query shape proving runtime does not enumerate select builders."""

    def __init__(self, state: object) -> None:
        self.state = state


class _UnlistedWrite[ResultT](_WriteShape[Any, ResultT]):
    """Internal query shape proving runtime does not enumerate write builders."""

    def __init__(self, state: object) -> None:
        self.state = state


@test(mark="fast")
def select_plan_carries_sql_backend_cardinality_and_validation() -> None:
    """A select plan owns compilation and validated row materialization."""

    source = uuid4()
    codec = DialectQueryCodec.for_backend("sqlite")
    query = select(Token.value).where(Token.value.eq(source))

    plan = assert_type(
        codec.compile_select_plan(query, cardinality="one", parse="default"),
        SelectPlan[UUID],
    )

    assert_eq(plan.sql, 'SELECT "value" FROM "token" WHERE ("value" = ?)')
    assert_eq(plan.params, (str(source),))
    assert_eq(plan.backend, "sqlite")
    assert_eq(plan.cardinality, "one")
    assert_eq(plan.materialize([(str(source),)]), source)


@test(mark="fast")
def select_plan_preserves_raw_materialization_policy() -> None:
    """The plan fixes parse="no" before Query Runtime executes it."""

    source = uuid4()
    plan = assert_type(
        DialectQueryCodec.for_backend("sqlite").compile_select_plan(
            select(Token.value),
            cardinality="one",
            parse="no",
        ),
        SelectPlan[object],
    )

    result = plan.materialize([(str(source),)])

    assert_isinstance(result, str)
    assert_eq(result, str(source))


@test(mark="fast")
def write_plan_carries_single_returning_execution_policy() -> None:
    """A single insert RETURNING plan owns its one-row result contract."""

    source = uuid4()
    codec = DialectQueryCodec.for_backend("sqlite")
    query = insert(Token(value=source)).returning(Token.value)

    plan = assert_type(
        codec.compile_write_plan(query, parse="default"),
        WritePlan[UUID],
    )

    assert_eq(
        plan.sql,
        'INSERT INTO "token" ("value") VALUES (?) RETURNING "value"',
    )
    assert_eq(plan.params, (str(source),))
    assert_eq(plan.backend, "sqlite")
    assert_eq(plan.cardinality, "one")
    assert_eq(plan.materialize(rowcount=1, rows=[(str(source),)]), source)


@test(mark="fast")
def write_plan_preserves_raw_materialization_policy() -> None:
    """An unchecked plan returns the original wire value."""

    source = uuid4()
    plan = assert_type(
        DialectQueryCodec.for_backend("sqlite").compile_write_plan(
            insert(Token(value=source)).returning(Token.value),
            parse="no",
        ),
        WritePlan[object],
    )

    result = plan.materialize(rowcount=1, rows=[(str(source),)])

    assert_isinstance(result, str)
    assert_eq(result, str(source))


@test(mark="fast")
def missing_single_returning_row_raises_package_cardinality_error() -> None:
    """Single-row RETURNING absence never leaks list IndexError."""

    plan = DialectQueryCodec.for_backend("sqlite").compile_write_plan(
        insert(Token(value=uuid4())).returning(Token.value),
    )

    with assert_raises(ResultCardinalityError):
        _ = plan.materialize(rowcount=0, rows=[])


@test(mark="medium")
async def runtime_executes_unlisted_select_and_write_shapes_through_plans() -> None:
    """Adding equivalent query shapes requires no Transaction class dispatch."""

    source = uuid4()
    database = await initialized_database(database=":memory:", models=[Token])
    try:
        async with database.transaction() as transaction:
            base_write = insert(Token(value=source)).returning(Token.value)
            written = assert_type(
                await transaction.execute(_UnlistedWrite[UUID](base_write.state)),
                UUID,
            )
            base_select = select(Token.value).where(Token.value.eq(source))
            fetched = assert_type(
                await transaction.fetch_one(_UnlistedSelect[UUID](base_select.state)),
                UUID,
            )
    finally:
        await database.close()

    assert_eq(written, source)
    assert_eq(fetched, source)


@test(mark="medium")
async def ignored_insert_returning_raises_package_cardinality_error() -> None:
    """A trigger-suppressed insert exercises the former models[0] failure."""

    class Message[S = Pending](Model[S]):
        """Rows whose blocked body is ignored by a trigger."""

        __row_type__: ClassVar[ReadType[Message[Row]]]

        id: Message.GenCol[int] = Integer(
            primary_key=True,
            auto_increment=True,
            default=PENDING_GENERATION,
        )
        body: Message.Col[str] = Text(nullable=False)

    with TemporaryDirectory() as directory:
        database_path = Path(directory) / "plans.db"
        database = await initialized_database(database=database_path, models=[Message])
        raw_connection = connect(database_path)
        try:
            raw_connection.execute(
                """
                CREATE TRIGGER ignore_blocked_message
                BEFORE INSERT ON message
                WHEN NEW.body = 'blocked'
                BEGIN
                    SELECT RAISE(IGNORE);
                END
                """
            )
            raw_connection.commit()
        finally:
            raw_connection.close()
        try:
            async with database.transaction() as transaction:
                with assert_raises(ResultCardinalityError):
                    _ = await transaction.execute(
                        insert(Message(body="blocked")).returning(Message.id),
                    )
        finally:
            await database.close()


@test(mark="medium")
async def fetch_all_executes_select_state_without_builder_dispatch() -> None:
    """Buffered reads accept new select shapes through the existing plan seam."""

    source = uuid4()
    async with await initialized_database(
        database=":memory:", models=[Token]
    ) as database:
        async with database.transaction() as transaction:
            await transaction.execute(insert(Token(value=source)))
        query = _UnlistedSelect[UUID](select(Token.value).state)

        async with database.transaction() as transaction:
            fetched = await transaction.fetch_all(query)

    assert_eq(fetched, [source])


class _UnlistedOptionalSelect[ResultT](
    _OptionalQueryShape[Any, Any, Any, ResultT, _ExecutableQuery]
):
    """Optional select shape with no runtime-specific dispatch registration."""

    def __init__(self, state: object) -> None:
        self.state: object = state


@test(mark="medium")
async def optional_fetch_executes_select_state_without_builder_dispatch() -> None:
    """Optional cardinality uses the compiled row contract for new shapes."""

    source = uuid4()
    async with await initialized_database(
        database=":memory:", models=[Token]
    ) as database:
        async with database.transaction() as transaction:
            await transaction.execute(insert(Token(value=source)))
        query = _UnlistedOptionalSelect[Token[Row]](select(Token).state)

        async with database.transaction() as transaction:
            fetched = await transaction.fetch_one_or_none(query)

    assert fetched is not None
    assert_eq(fetched.value, source)


@test(mark="medium")
async def stream_executes_select_state_without_builder_dispatch() -> None:
    """Streaming reads use the same plan-owned row decoder as buffered reads."""

    source = uuid4()
    async with await initialized_database(
        database=":memory:", models=[Token]
    ) as database:
        async with database.transaction() as transaction:
            await transaction.execute(insert(Token(value=source)))
        query = _UnlistedSelect[UUID](select(Token.value).state)

        async with (
            database.transaction() as transaction,
            transaction.fetch_chunks(query, size=1) as chunks,
        ):
            fetched = [chunk async for chunk in chunks]

    assert_eq(fetched, [[source]])
