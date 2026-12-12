"""Runtime async-safety and lifecycle regression tests."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar, Literal, cast

import anyio
import anyio.lowlevel
from snektest import assert_eq, assert_raises, test

from snekql._migrations import MigrationPlan, MigrationResult, MigrationStatus
from snekql._query_plan import SelectCardinality, SelectPlan, WritePlan
from snekql._telemetry import ParameterVisibility
from snekql.mariadb.runtime import MariaDBConnectionPool
from snekql.model import BackendFamily, Table
from snekql.query import AnySelectQuery, _ExecutableSelect, _ExecutableWrite
from snekql.runtime import (
    CommitOutcome,
    IsolationLevel,
    QueryCodec,
    RuntimeConnection,
    TransactionMode,
)
from snekql.sqlite import (
    PENDING_GENERATION,
    Database,
    DatabaseClosedError,
    DatabaseCloseTimeoutError,
    DatabaseClosingError,
    DatabaseOperationTimeoutError,
    DatabaseRuntimeError,
    Integer,
    Model,
    Pending,
    ReadType,
    Row,
    SchemaPolicy,
    SchemaVerificationResult,
    Text,
    Transaction,
    insert,
    select,
)
from snekql.validation import NonNegativeFloat
from tests.helpers import SQLITE_CODEC, initialized_database


class _AsyncUser[S = Pending](Model[S]):
    """Table model used by async lifecycle tests."""

    __row_type__: ClassVar[ReadType[_AsyncUser[Row]]]

    id: _AsyncUser.GenCol[int] = Integer(
        primary_key=True,
        auto_increment=True,
        default=PENDING_GENERATION,
    )
    email: _AsyncUser.Col[str] = Text(nullable=False)


class _FakeCursor:
    """Minimal runtime cursor for fake transaction connections."""

    @property
    def rowcount(self) -> int:
        return 0

    async def fetchone(self) -> Sequence[object] | None:
        return None

    async def fetchmany(self, size: int = 1) -> Sequence[Sequence[object]]:
        del size
        return cast("Sequence[Sequence[object]]", [])

    async def fetchall(self) -> Sequence[Sequence[object]]:
        return cast("Sequence[Sequence[object]]", [])

    async def close(self) -> None:
        return None


class _SlowExecuteConnection:
    """Connection fake that exposes whether commit races an active query."""

    def __init__(self) -> None:
        self.commit_outcome: CommitOutcome = "unknown"
        self.allow_execute_finish: anyio.Event = anyio.Event()
        self.commit_called: bool = False
        self.execute_started: anyio.Event = anyio.Event()

    async def begin(
        self,
        mode: TransactionMode = "deferred",
        *,
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> None:
        del read_only, isolation
        _ = mode

    async def commit(self) -> None:
        self.commit_called = True

    async def rollback(self) -> None:
        return None

    async def execute(self, sql: str, params: tuple[object, ...]) -> _FakeCursor:
        _ = sql
        _ = params
        self.execute_started.set()
        await self.allow_execute_finish.wait()
        return _FakeCursor()

    async def execute_stream(self, sql: str, params: tuple[object, ...]) -> _FakeCursor:
        return await self.execute(sql, params)


class _BlockingDriverOperationConnection:
    """Connection fake that never completes one selected driver operation."""

    def __init__(self, operation: str) -> None:
        self.commit_outcome: CommitOutcome = "unknown"
        self.operation = operation
        self.started = anyio.Event()

    async def _block_if_selected(self, operation: str) -> None:
        if self.operation == operation:
            self.started.set()
            await anyio.sleep_forever()
        if self.operation == f"{operation}-error":
            msg = f"driver {operation} failed"
            raise RuntimeError(msg)

    async def begin(
        self,
        mode: TransactionMode = "deferred",
        *,
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> None:
        del read_only, isolation
        _ = mode
        await self._block_if_selected("begin")

    async def commit(self) -> None:
        await self._block_if_selected("commit")

    async def rollback(self) -> None:
        await self._block_if_selected("rollback")

    async def execute(self, sql: str, params: tuple[object, ...]) -> _FakeCursor:
        _ = sql
        _ = params
        await self._block_if_selected("write")
        return _FakeCursor()

    async def execute_stream(self, sql: str, params: tuple[object, ...]) -> _FakeCursor:
        return await self.execute(sql, params)


class _ReleaseBlockingConnection:
    """Connection fake used to cancel transaction cleanup during release."""

    def __init__(self) -> None:
        self.commit_outcome: CommitOutcome = "unknown"

    async def begin(
        self,
        mode: TransactionMode = "deferred",
        *,
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> None:
        del read_only, isolation
        _ = mode

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def execute(self, sql: str, params: tuple[object, ...]) -> _FakeCursor:
        _ = sql
        _ = params
        return _FakeCursor()

    async def execute_stream(self, sql: str, params: tuple[object, ...]) -> _FakeCursor:
        return await self.execute(sql, params)


class _CannedQueryCodec:
    """Query codec fake returning canned SQL and empty materializations."""

    def compile_select_sql(
        self,
        query: AnySelectQuery,
    ) -> tuple[str, tuple[object, ...]]:
        _ = query
        return "SELECT 1", ()

    def compile_write_sql(self, query: object) -> tuple[str, tuple[object, ...]]:
        _ = query
        return "INSERT INTO async_user VALUES (?)", ("alice@example.com",)

    def compile_select_plan[ResultT](
        self,
        query: _ExecutableSelect[Any, Any, Any, ResultT],
        *,
        cardinality: SelectCardinality,
        parse: Literal["default", "strict", "no"] = "default",
        allow_buffered_limit: bool = False,
    ) -> SelectPlan[object]:
        return SQLITE_CODEC.compile_select_plan(
            query,
            cardinality=cardinality,
            parse=parse,
            allow_buffered_limit=allow_buffered_limit,
        )

    def compile_write_plan[ResultT](
        self,
        query: _ExecutableWrite[Any, ResultT],
        *,
        parse: Literal["default", "strict", "no"] = "default",
    ) -> WritePlan[object]:
        return SQLITE_CODEC.compile_write_plan(query, parse=parse)

    def materialize_select_row(
        self,
        query: AnySelectQuery,
        row: Sequence[object],
        *,
        parse: Literal["default", "strict", "no"] = "default",
    ) -> object:
        _ = query
        _ = row
        _ = parse
        return object()

    def materialize_write_rows(
        self,
        query: object,
        rows: Sequence[Sequence[object]],
        *,
        parse: Literal["default", "strict", "no"] = "default",
    ) -> list[object]:
        _ = query
        _ = rows
        _ = parse
        return []


class _FakeRuntime:
    """Runtime fake with just enough behavior for Transaction lifecycle tests."""

    backend_family: BackendFamily = "sqlite"

    def __init__(self, connection: RuntimeConnection) -> None:
        self.acquire_timeout: NonNegativeFloat = 1.0
        self.operation_timeout: NonNegativeFloat = 1.0
        self.parameter_visibility: ParameterVisibility = "redacted"
        self.connection: RuntimeConnection = connection
        self.query_codec: QueryCodec = _CannedQueryCodec()
        self.release_allowed: anyio.Event = anyio.Event()
        self.release_started: anyio.Event = anyio.Event()
        self.discarded: bool = False
        self.released: bool = False

    @staticmethod
    def classify_failure(error: Exception) -> None:
        """This lifecycle fake emits no native database errors."""
        del error

    async def acquire(
        self,
        acquisition_timeout: NonNegativeFloat,
    ) -> RuntimeConnection:
        _ = acquisition_timeout
        return self.connection

    async def release(self, connection: object) -> None:
        _ = connection
        self.release_started.set()
        await self.release_allowed.wait()
        self.released = True

    async def discard(self, connection: object) -> None:
        _ = connection
        self.discarded = True

    async def close(self, close_timeout: NonNegativeFloat) -> None:
        _ = close_timeout

    def check_accepting_work(self) -> None:
        return None

    def validate_migrations(self, migrations: MigrationPlan) -> None:
        _ = migrations

    async def apply_migrations(
        self,
        migrations: MigrationPlan,
        *,
        adopt_legacy: bool = False,
    ) -> MigrationResult:
        _ = migrations
        _ = adopt_legacy
        return MigrationResult(applied=(), already_applied=(), legacy_adopted=False)

    async def verify_migrations(
        self, migrations: MigrationPlan, *, minimum_applied: int | None = None
    ) -> MigrationStatus:
        _ = minimum_applied
        return MigrationStatus(
            applied=(),
            history_present=False,
            pending=tuple(migration.name for migration in migrations),
        )

    async def verify_schema(
        self,
        models: Sequence[type[Table[Any]]],
        schema_policy: SchemaPolicy,
    ) -> SchemaVerificationResult:
        _ = models
        _ = schema_policy
        return SchemaVerificationResult(checked_tables=(), issues=())


class _DeadlineRuntime(_FakeRuntime):
    """Runtime fake recording whether transaction cleanup releases or discards."""

    async def release(self, connection: object) -> None:
        _ = connection
        self.released = True

    async def discard(self, connection: object) -> None:
        _ = connection
        self.discarded = True


class _NeverClosingPool:
    """aiomysql-like pool fake whose close wait times out."""

    def __init__(self) -> None:
        self.close_called: bool = False

    async def acquire(self) -> object:
        return object()

    def close(self) -> None:
        self.close_called = True

    def release(self, connection: object) -> None:
        _ = connection

    async def wait_closed(self) -> None:
        await anyio.sleep_forever()


@test(mark="medium")
async def sqlite_memory_database_serializes_concurrent_work_on_one_connection() -> None:
    """Exact ':memory:' databases do not lazily open independent schemas."""

    database = await initialized_database(
        database=":memory:",
        models=[_AsyncUser],
        pool_size=5,
    )
    try:
        async with (
            anyio.create_task_group() as task_group,
            database.transaction() as tx,
        ):
            await tx.execute(insert(_AsyncUser(email="held@example.com")))
            task_group.start_soon(_insert_async_user, database, "second@example.com")
            await anyio.lowlevel.checkpoint()

        async with database.transaction() as tx:
            emails = await tx.fetch_all(select(_AsyncUser.email))
    finally:
        await database.close()

    assert_eq(sorted(emails), ["held@example.com", "second@example.com"])


@test(mark="fast")
async def shared_transaction_close_waits_for_active_query() -> None:
    """A shared Transaction serializes close behind in-flight query execution."""

    connection = _SlowExecuteConnection()
    runtime = _FakeRuntime(connection)
    transaction = Transaction(runtime=runtime, timeout=1.0)
    _ = await transaction.__aenter__()

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(
            transaction.execute,
            insert(_AsyncUser(email="alice@example.com")),
        )
        await connection.execute_started.wait()
        task_group.start_soon(transaction.__aexit__, None, None, None)
        await anyio.lowlevel.checkpoint()

        assert_eq(connection.commit_called, False)
        connection.allow_execute_finish.set()
        runtime.release_allowed.set()

    assert_eq(connection.commit_called, True)


@test(mark="fast")
async def transaction_cleanup_release_is_shielded_from_cancellation() -> None:
    """Cancellation during Transaction.__aexit__ does not skip connection release."""

    runtime = _FakeRuntime(_ReleaseBlockingConnection())
    transaction = Transaction(runtime=runtime, timeout=1.0)
    _ = await transaction.__aenter__()
    close_finished = anyio.Event()
    close_scope: anyio.CancelScope | None = None

    async def close_transaction() -> None:
        nonlocal close_scope
        with anyio.CancelScope() as cancel_scope:
            close_scope = cancel_scope
            await transaction.__aexit__(None, None, None)
        close_finished.set()

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(close_transaction)
        await runtime.release_started.wait()
        assert close_scope is not None
        close_scope.cancel()
        await anyio.lowlevel.checkpoint()

        assert_eq(close_finished.is_set(), False)
        assert_eq(runtime.released, False)
        runtime.release_allowed.set()
        await close_finished.wait()

    assert_eq(runtime.released, True)


@test(mark="fast")
async def transaction_statement_timeout_discards_the_connection() -> None:
    """A timed-out statement fails closed instead of returning unknown state."""

    runtime = _DeadlineRuntime(_BlockingDriverOperationConnection("write"))
    transaction = Transaction(runtime=runtime, timeout=0.01)

    with assert_raises(DatabaseOperationTimeoutError) as raised:
        async with transaction as tx:
            await tx.execute(insert(_AsyncUser(email="secret@example.com")))

    assert_eq(raised.exception.operation, "write")
    assert_eq(runtime.discarded, True)
    assert_eq(runtime.released, False)


@test(mark="fast")
async def cancelled_transaction_statement_discards_the_connection() -> None:
    """Caller cancellation cannot recycle a connection with in-flight I/O."""

    connection = _BlockingDriverOperationConnection("write")
    runtime = _DeadlineRuntime(connection)
    finished = anyio.Event()
    scope_holder: list[anyio.CancelScope] = []

    async def run_statement() -> None:
        with anyio.CancelScope() as scope:
            scope_holder.append(scope)
            try:
                async with Transaction(runtime=runtime, timeout=1.0) as transaction:
                    await transaction.execute(
                        insert(_AsyncUser(email="secret@example.com"))
                    )
            finally:
                finished.set()

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(run_statement)
        await connection.started.wait()
        scope_holder[0].cancel()
        await finished.wait()

    assert_eq(runtime.discarded, True)
    assert_eq(runtime.released, False)


@test(mark="fast")
async def transaction_begin_timeout_discards_the_connection() -> None:
    """A timed-out BEGIN cannot return its physical connection to the pool."""

    runtime = _DeadlineRuntime(_BlockingDriverOperationConnection("begin"))
    transaction = Transaction(runtime=runtime, timeout=0.01)

    with assert_raises(DatabaseOperationTimeoutError):
        _ = await transaction.__aenter__()

    assert_eq(runtime.discarded, True)
    assert_eq(runtime.released, False)


@test(mark="fast")
async def transaction_begin_failure_discards_the_connection() -> None:
    """A failed BEGIN never recycles a connection in unknown state."""

    runtime = _DeadlineRuntime(_BlockingDriverOperationConnection("begin-error"))
    transaction = Transaction(runtime=runtime, timeout=1.0)

    with assert_raises(DatabaseRuntimeError):
        _ = await transaction.__aenter__()

    assert_eq(runtime.discarded, True)
    assert_eq(runtime.released, False)


@test(mark="fast")
async def transaction_commit_failure_discards_the_connection() -> None:
    """A failed commit never recycles a connection with ambiguous outcome."""

    runtime = _DeadlineRuntime(_BlockingDriverOperationConnection("commit-error"))
    transaction = Transaction(runtime=runtime, timeout=1.0)

    with assert_raises(DatabaseRuntimeError):
        async with transaction:
            pass

    assert_eq(runtime.discarded, True)
    assert_eq(runtime.released, False)


@test(mark="fast")
async def transaction_commit_timeout_discards_the_connection() -> None:
    """A timed-out commit reports ambiguity and discards the connection."""

    runtime = _DeadlineRuntime(_BlockingDriverOperationConnection("commit"))
    transaction = Transaction(runtime=runtime, timeout=0.01)

    with assert_raises(DatabaseOperationTimeoutError) as raised:
        async with transaction:
            pass

    assert_eq(raised.exception.operation, "transaction commit")
    assert_eq(runtime.discarded, True)
    assert_eq(runtime.released, False)


@test(mark="fast")
async def transaction_rollback_timeout_preserves_the_body_error() -> None:
    """Rollback ambiguity discards the connection without hiding the cause."""

    runtime = _DeadlineRuntime(_BlockingDriverOperationConnection("rollback"))
    transaction = Transaction(runtime=runtime, timeout=0.01)

    with assert_raises(ValueError):
        async with transaction:
            msg = "application failed"
            raise ValueError(msg)

    assert_eq(runtime.discarded, True)
    assert_eq(runtime.released, False)


@test(mark="fast")
async def mariadb_close_timeout_keeps_pool_rejecting_new_work() -> None:
    """A timed-out MariaDB close cannot re-admit work after pool.close()."""

    pool = MariaDBConnectionPool(_NeverClosingPool())

    with assert_raises(DatabaseCloseTimeoutError):
        await pool.close(0.0)

    with assert_raises(DatabaseClosingError):
        pool.check_accepting_work()


async def _insert_async_user(database: Database, email: str) -> None:
    async with database.transaction(timeout=1.0) as tx:
        await tx.execute(insert(_AsyncUser(email=email)))


@test(mark="medium")
async def database_async_with_closes_on_block_exit() -> None:
    """`async with await Database.initialize(...)` closes the runtime on exit."""

    async with (
        await initialized_database(
            database=":memory:",
            models=[_AsyncUser],
        ) as database,
        database.transaction() as tx,
    ):
        await tx.execute(insert(_AsyncUser(email="alice@example.com")))

    with assert_raises(DatabaseClosedError):
        _ = database.transaction()


@test(mark="medium")
async def database_async_with_closes_when_block_raises() -> None:
    """The runtime is closed even when the `async with` body raises."""

    failure = RuntimeError("boom")
    database = await initialized_database(database=":memory:", models=[_AsyncUser])

    with assert_raises(RuntimeError):
        async with database:
            raise failure

    with assert_raises(DatabaseClosedError):
        _ = database.transaction()
