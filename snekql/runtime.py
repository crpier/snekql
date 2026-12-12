"""Backend-neutral database lifecycle and transaction runtime."""

lazy import asyncio
lazy import logging
lazy from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
lazy from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    nullcontext,
)
lazy from enum import Enum
lazy from pathlib import Path
lazy from types import TracebackType
lazy from typing import (
    Any,
    Literal,
    Never,
    Protocol,
    Self,
    TypeVar,
    TypeVarTuple,
    cast,
    overload,
    runtime_checkable,
)

lazy import anyio
lazy import anyio.lowlevel

lazy from snekql._explain import (
    ExplainResult,
    compile_explain_plan,
    materialize_explain,
)
lazy from snekql._explain_types import ExplainFormat
lazy from snekql._migrations import (
    MigrationPlan,
    MigrationResult,
    MigrationStatus,
    prepare_migrations,
)
lazy from snekql._observation import Telemetry, validate_observer
lazy from snekql._query_plan import (
    SelectCardinality,
    SelectPlan,
    WritePlan,
    select_query_backend,
    validate_select_consumption,
)
lazy from snekql._query_readiness import _ExecutableQuery, _ExecutableUpdate
lazy from snekql._raw import NativeParameters, RawPlan, RawStatement, lower_raw
lazy from snekql._runtime_selection import (
    RuntimeConfig,
    resolve_runtime_config,
    validate_model_backends,
)
lazy from snekql._schema_verification import SchemaVerificationResult
lazy from snekql._statement_failure import StatementConstraintError
lazy from snekql._telemetry import (
    ParameterVisibility,
    QueryDiagnostics,
    fingerprint_sql,
    format_bound_params,
)
lazy from snekql.errors import (
    DatabaseFailure,
    DatabaseOperationTimeoutError,
    DatabaseRuntimeError,
    ExecutionError,
    MigrationDeclarationError,
    ParseMode,
    QueryConstructionError,
    TransactionClosedError,
    TransactionNotStartedError,
    TransactionReuseError,
    TransactionStateError,
)
lazy from snekql.model import (
    BackendFamily,
    Table,
    require_model_table_name,
)
lazy from snekql.query import (
    AnySelectQuery,
    InsertManyQuery,
    InsertQuery,
    InsertReturningValueQuery,
    _DeleteQuery,
    _ExecutableOptionalSelect,
    _ExecutableSelect,
    _ExecutableWrite,
    _ReturningQuery,
    _SchemaModelClass,
    _UpdateQuery,
)
lazy from snekql.storage import SchemaPolicy
lazy from snekql.telemetry import Observer, PoolStats
lazy from snekql.validation import NonNegativeFloat, PositiveInt, validate_boundary

logger = logging.getLogger(__name__)


def _log_query_failure(
    backend_family: BackendFamily,
    operation: str,
    sql: str,
    rendered_params: str,
) -> None:
    """Log safe query context without copying a driver's exception message."""

    logger.error(
        "%s %s query failed: %s params=%s",
        backend_family,
        operation,
        sql,
        rendered_params,
    )


# Transaction begin mode. ``deferred`` opens a plain transaction that acquires
# no lock until its first write (the SQL default); ``immediate`` declares write
# intent up front so a backend that can take the writer lock eagerly does so,
# trading deferred read concurrency for fair, fail-fast writer-lock acquisition.
# SQLite honors this as ``BEGIN`` vs ``BEGIN IMMEDIATE``; row-locking backends
# treat it as a no-op (see each adapter's ``begin``).
type TransactionMode = Literal["deferred", "immediate"]
type CommitOutcome = Literal["not_attempted", "rejected", "committed", "unknown"]


type IsolationLevel = Literal[
    "read_uncommitted", "read_committed", "repeatable_read", "serializable"
]

# ``fetch_all`` materializes and validates every row synchronously on the event
# loop. For large result sets that is a CPU-bound stretch that starves every
# other task on the loop, so the materialization loop yields a cooperative
# checkpoint every this-many rows. The interval is large enough that the
# per-checkpoint overhead is negligible on bounded results yet small enough that
# no single uninterrupted run blocks the loop for long. Callers with genuinely
# large results should stream with ``fetch_chunks`` instead.
FETCH_ALL_YIELD_INTERVAL = 1000


@validate_boundary(error_type=QueryConstructionError)
def _validate_chunk_size(*, size: PositiveInt) -> None:
    """Reject non-positive ``fetch_chunks`` batch sizes at the call site."""

    _ = size


SelectOwnerT = TypeVar("SelectOwnerT", bound=Table[Any])
OwnerT = TypeVar("OwnerT", bound=Table[Any])
ReadModelT = TypeVar("ReadModelT", bound=Table[Any])
# A single fresh variable used for both the scope and referenced unions of a
# projection select. Because the projection query pins its scope union to
# invariant and leaves its referenced union covariant, unifying both through
# one variable forces every referenced table to be in scope (i.e. joined).
ScopeRefT = TypeVar("ScopeRefT", bound=Table[Any])
T = TypeVar("T")
Ts = TypeVarTuple("Ts")


class RuntimeCursor(Protocol):
    """Cursor behavior required by backend-neutral transaction execution."""

    @property
    def rowcount(self) -> int: ...

    async def fetchone(self) -> Sequence[object] | None: ...

    async def fetchmany(self, size: int = ...) -> Sequence[Sequence[object]]: ...

    async def fetchall(self) -> Sequence[Sequence[object]]: ...

    async def close(self) -> None: ...


class RuntimeConnection(Protocol):
    """Connection behavior required by backend-neutral transactions."""

    async def begin(
        self,
        mode: TransactionMode,
        *,
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> None: ...

    @property
    def commit_outcome(self) -> CommitOutcome:
        """Adapter evidence survives cleanup errors after acknowledgement."""
        ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    async def execute(
        self,
        sql: str,
        params: tuple[object, ...],
    ) -> RuntimeCursor: ...

    async def execute_stream(
        self,
        sql: str,
        params: tuple[object, ...],
    ) -> RuntimeCursor:
        """Execute a select for incremental fetching.

        The returned cursor must stream rows from the server rather than buffer
        the full result set client-side, so callers can ``fetchmany`` over an
        unbounded result without loading it all into memory. The cursor must be
        fully consumed or closed before another statement runs on the
        connection.
        """
        ...


@runtime_checkable
class BufferedSelectConnection(Protocol):
    """Optional adapter capability; owns execution, full fetch and cursor cleanup.

    The caller retains the operation deadline, diagnostics and materialization.
    Adapters without this capability keep the ordinary cursor lifecycle.
    """

    async def execute_buffered_select(
        self, sql: str, params: tuple[object, ...]
    ) -> Sequence[Sequence[object]]: ...


class LockingRuntimeConnection(Protocol):
    """Backends emitting locking SELECTs expose effective transaction access mode."""

    def is_read_only(self) -> bool: ...


class RawRuntimeCursor(RuntimeCursor, Protocol):
    """Raw cursors expose only normalized first-result metadata."""

    @property
    def columns(self) -> tuple[str, ...] | None: ...

    async def complete(self) -> bool:
        """Close the first result, reporting extras without buffering them."""
        ...


class RawRuntimeConnection(Protocol):
    """Adapter-owned native binding path, separate from builder diagnostics."""

    async def execute_raw(
        self,
        sql: str,
        params: NativeParameters,
        *,
        stream: bool = False,
    ) -> RawRuntimeCursor: ...


class QueryCodec(Protocol):
    """Query compile/materialize seam a backend adapter exposes as one object."""

    def compile_select_sql(
        self,
        query: AnySelectQuery,
    ) -> tuple[str, tuple[object, ...]]: ...

    def compile_select_plan[ResultT](
        self,
        query: _ExecutableSelect[Any, Any, Any, ResultT],
        *,
        cardinality: SelectCardinality,
        parse: ParseMode = "default",
        allow_buffered_limit: bool = False,
    ) -> SelectPlan[object]: ...

    def compile_write_plan[ResultT](
        self,
        query: _ExecutableWrite[Any, ResultT],
        *,
        parse: ParseMode = "default",
    ) -> WritePlan[object]: ...

    def materialize_select_row(
        self,
        query: AnySelectQuery,
        row: Sequence[object],
        *,
        parse: ParseMode = "default",
    ) -> object: ...


@runtime_checkable
class _FileAccessRuntime(Protocol):
    """Optional native file access restriction, independent of transaction policy."""

    @property
    def read_only_file(self) -> bool: ...


@runtime_checkable
class _ObservedRuntime(Protocol):
    """Optional observer and pool statistics support, without driver access."""

    def pool_stats(self) -> PoolStats: ...

    @property
    def telemetry(self) -> Telemetry: ...


class RuntimeBackend(Protocol):
    """Backend adapter seam used by Database and Transaction."""

    acquire_timeout: NonNegativeFloat
    backend_family: BackendFamily
    operation_timeout: NonNegativeFloat
    parameter_visibility: ParameterVisibility
    query_codec: QueryCodec

    def classify_failure(self, error: Exception) -> DatabaseFailure | None:
        """Normalize native evidence without changing recovery or retry policy."""
        ...

    async def acquire(
        self,
        acquisition_timeout: NonNegativeFloat,
    ) -> RuntimeConnection: ...

    async def release(self, connection: object) -> None: ...

    async def discard(self, connection: object) -> None: ...

    async def close(self, close_timeout: NonNegativeFloat) -> None: ...

    def check_accepting_work(self) -> None: ...

    def validate_migrations(self, migrations: MigrationPlan) -> None: ...

    async def apply_migrations(
        self,
        migrations: MigrationPlan,
        *,
        adopt_legacy: bool = False,
    ) -> MigrationResult: ...

    async def verify_migrations(
        self, migrations: MigrationPlan, *, minimum_applied: int | None = None
    ) -> MigrationStatus: ...

    async def verify_schema(
        self,
        models: Sequence[type[Table[Any]]],
        schema_policy: SchemaPolicy,
    ) -> SchemaVerificationResult: ...


class Unparsed[T]:
    """Static-only marker for a complete unchecked row. Narrow before use."""

    def __init__(self, _uninhabited: Never, /) -> None:
        msg = "Unparsed is a typing marker, not a result wrapper"
        raise TypeError(msg)


class _Omitted(Enum):
    PARSE = "omitted"


def _check_parse(parse: ParseMode) -> None:
    if type(parse) is not str or parse not in ("default", "strict", "no"):
        msg = "parse must be default, strict or no"
        raise QueryConstructionError(msg)


class ChunkStream[RowT]:
    """Incremental batch reader over one result, bound to a transaction.

    Created by ``Transaction.fetch_chunks``. It is both an async context manager
    and an async iterator: entering locks the transaction connection and opens
    a streaming cursor, iterating yields lists of up to ``size`` materialized
    rows, and exiting closes the cursor and releases the transaction lock regardless of
    how iteration ended. Use it inside ``async with`` rather than iterating the
    bare object so cleanup is deterministic.
    """

    def __init__(
        self,
        *,
        transaction: Transaction[Any],
        plan_factory: Callable[[], SelectPlan[object] | RawPlan],
        lock: anyio.Lock,
        size: PositiveInt,
    ) -> None:
        self._transaction: Transaction[Any] = transaction
        self._plan_factory: Callable[[], SelectPlan[object] | RawPlan] = plan_factory
        self._plan: SelectPlan[object] | RawPlan | None = None
        self._lock: anyio.Lock = lock
        self._size: PositiveInt = size
        self._lifetime: AbstractContextManager[None] | None = None
        self._failed: bool = False
        self._row_index = 0
        self._cursor: RuntimeCursor | None = None
        self._entered: bool = False
        self._owner_task: int | None = None

    async def __aenter__(self) -> Self:
        if self._entered:
            msg = "chunk stream is already open"
            raise DatabaseRuntimeError(msg)
        self._entered = True
        transaction = self._transaction
        transaction._check_nested_owner()  # noqa: SLF001
        await self._lock.acquire()
        self._owner_task = anyio.get_current_task().id
        try:
            transaction._check_nested_owner()  # noqa: SLF001
            connection = transaction.require_connection()
            plan = self._plan_factory()
            self._plan = plan
            transaction._validate_plan_backend(plan.backend)  # noqa: SLF001
            transaction._validate_locking_policy(connection, plan)  # noqa: SLF001
            lifetime = transaction._measure(  # noqa: SLF001
                "stream", plan.diagnostics, succeeded=lambda: not self._failed
            )
            lifetime.__enter__()
            self._lifetime = lifetime
            self._cursor = await transaction._run_query_operation(  # noqa: SLF001
                "fetch_chunks execution",
                lambda: transaction._open_cursor(connection, plan, stream=True),  # noqa: SLF001
                plan.diagnostics,
            )
            if isinstance(plan, RawPlan):
                with transaction._measure("materialization", plan.diagnostics):  # noqa: SLF001
                    plan.check_shape()
            transaction._stream_owner = self._owner_task  # noqa: SLF001
        except BaseException as error:
            pending = error
            try:
                if isinstance(self._plan, RawPlan):
                    await self._settle_cursor(error)
            except BaseException as cleanup_error:
                pending = cleanup_error
                raise
            finally:
                self._lock.release()
                self._finish_lifetime(pending)
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        _ = exc_type
        _ = traceback
        self._check_owner()
        cancellation = (
            await _pending_transaction_cancellation() if exc_value is None else None
        )
        pending = exc_value if cancellation is None else cancellation
        try:
            await self._settle_cursor(pending)
        except BaseException as error:
            pending = error
            raise
        finally:
            self._transaction._stream_owner = None  # noqa: SLF001
            self._lock.release()
            self._finish_lifetime(pending)
        if cancellation is not None:
            raise cancellation

    async def _settle_cursor(self, pending: BaseException | None = None) -> None:
        """Join cursor finalization on every terminal stream path."""
        if self._cursor is not None:
            await _join_transaction_cleanup(
                asyncio.create_task(self._finish_cursor(pending)),
                check_scope=pending is None or isinstance(pending, Exception),
            )

    async def _finish_cursor(
        self, pending: BaseException | None
    ) -> BaseException | None:
        """Perform cursor I/O in a retained task; the caller owns the lock."""
        try:
            if isinstance(self._plan, RawPlan):
                await self._finish_raw(pending)
            else:
                cursor, self._cursor = self._cursor, None
                if cursor is not None:
                    plan = cast("SelectPlan[object]", self._plan)
                    await self._transaction._run_query_operation(  # noqa: SLF001
                        "cursor close", cursor.close, plan.diagnostics
                    )
        except Exception as error:
            return error if pending is None or isinstance(pending, Exception) else None
        except BaseException as error:
            return error
        return None

    def _finish_lifetime(self, pending: BaseException | None) -> None:
        """Release the measurement after the cursor and transaction lock."""
        lifetime, self._lifetime = self._lifetime, None
        if lifetime is not None:
            lifetime.__exit__(
                type(pending) if pending is not None else None,
                pending,
                pending.__traceback__ if pending is not None else None,
            )

    def _check_owner(self) -> None:
        """Reject foreign-task cursor access before it can mutate stream state."""

        self._transaction._check_nested_owner()  # noqa: SLF001
        if self._owner_task is not None and (
            self._owner_task != anyio.get_current_task().id
        ):
            msg = "chunk stream must be consumed and closed by its owning task"
            raise DatabaseRuntimeError(msg)

    async def _finish_raw(self, pending: BaseException | None = None) -> None:
        """A completed raw stream cannot resume, including after caught failures."""

        cursor = self._cursor
        self._cursor = None
        plan = self._plan
        if cursor is None or not isinstance(plan, RawPlan):
            return
        await self._transaction._complete_raw_cursor(cursor, plan)  # noqa: SLF001
        if pending is None or isinstance(pending, Exception):
            try:
                with self._transaction._measure("materialization", plan.diagnostics):  # noqa: SLF001
                    plan.check_shape()
            except Exception as error:
                raise error from None

    def __aiter__(self) -> AsyncIterator[list[RowT]]:
        return self

    async def __anext__(self) -> list[RowT]:
        self._check_owner()
        cursor = self._cursor
        plan = self._plan
        if cursor is None and (self._failed or isinstance(plan, RawPlan)):
            raise StopAsyncIteration
        if cursor is None or plan is None:
            msg = "chunk stream is not open; use 'async with tx.fetch_chunks(...)'"
            raise DatabaseRuntimeError(msg)
        transaction = self._transaction
        try:
            rows = await transaction._run_query_operation(  # noqa: SLF001
                "fetch_chunks fetch",
                lambda: cursor.fetchmany(self._size),
                plan.diagnostics,
            )
            if not rows:
                if isinstance(plan, RawPlan):
                    await self._settle_cursor()
                raise StopAsyncIteration  # noqa: TRY301 - cleanup precedes iteration termination
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "%s fetch_chunks batch: %s params=%s rows=%d",
                    transaction.runtime.backend_family,
                    plan.diagnostics.sql,
                    transaction._format_bound_params(plan.diagnostics.params),  # noqa: SLF001
                    len(rows),
                )
            # Application decoding stays outside the driver-error boundary, so a
            # validation failure does not become an ExecutionError.
            with transaction._measure("materialization", plan.diagnostics):  # noqa: SLF001
                batch: list[RowT] = []
                for row in rows:
                    value = (
                        plan.materialize_row(tuple(row), row_index=self._row_index)
                        if isinstance(plan, RawPlan)
                        else plan.materialize_row(
                            tuple(row),
                            operation="fetch_chunks",
                            row_index=self._row_index,
                        )
                    )
                    batch.append(cast("RowT", value))
                    self._row_index += 1
                return batch
        except BaseException as error:
            if not isinstance(error, StopAsyncIteration):
                self._failed = True
                await self._settle_cursor(error)
            raise


async def _pending_transaction_cancellation() -> asyncio.CancelledError | None:
    """Observe pending or queued cancellation before committing to cleanup."""
    try:
        # Yield in the calling task before starting shielded finalization.
        # A queued scope cancellation may run before AnyIO delivers it.
        await anyio.lowlevel.checkpoint()
        await anyio.lowlevel.checkpoint_if_cancelled()
    except asyncio.CancelledError as error:
        return error
    return None


async def _join_transaction_cleanup(
    task: asyncio.Task[BaseException | None], *, check_scope: bool
) -> None:
    """Settle owned cleanup before propagating cancellation or failure."""
    cancellation: asyncio.CancelledError | None = None
    cleanup_error: BaseException | None = None
    with anyio.CancelScope(shield=True):
        while True:
            try:
                cleanup_error = await asyncio.shield(task)
                break
            except asyncio.CancelledError as error:
                if task.cancelled():
                    raise
                cancellation = error
    if cancellation is not None:
        raise cancellation
    if check_scope and (cleanup_error is None or isinstance(cleanup_error, Exception)):
        # Observe a scope cancellation deferred by the shield, regardless of
        # whether cleanup succeeded. Driver evidence has already settled.
        try:
            await anyio.lowlevel.checkpoint_if_cancelled()
        except asyncio.CancelledError as error:
            raise error from cleanup_error
    if cleanup_error is not None:
        raise cleanup_error


class _NestedTransaction(AbstractAsyncContextManager[None]):
    """An explicit savepoint on an existing Transaction's connection."""

    def __init__(self, transaction: Transaction[Any]) -> None:
        self._transaction: Transaction[Any] = transaction
        self._name: str = ""
        self._used: bool = False
        self.failed: bool = False

    async def __aenter__(self) -> None:
        if self._used:
            msg = "nested transaction contexts are single-use"
            raise TransactionReuseError(msg)
        self._used = True
        transaction = self._transaction
        self._check_access()
        async with transaction._lock:  # noqa: SLF001
            transaction._check_nested_owner()  # noqa: SLF001
            transaction.require_connection()
            if transaction._closing:  # noqa: SLF001
                msg = "transaction is already closing"
                raise TransactionClosedError(msg)
            transaction._savepoint_sequence += 1  # noqa: SLF001
            self._name = f"snekql_sp_{transaction._savepoint_sequence}"  # noqa: SLF001
            # Reserve ownership before driver I/O, so a concurrent exit cannot
            # start closing the lease between SAVEPOINT and publishing the stack.
            previous = transaction._nested_owner  # noqa: SLF001
            transaction._nested_owner = anyio.get_current_task().id  # noqa: SLF001
            try:
                await self._control("SAVEPOINT")
            except BaseException:
                transaction._nested_owner = previous  # noqa: SLF001
                raise
            transaction._nested_stack.append(self)  # noqa: SLF001

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_value, traceback
        transaction = self._transaction
        self._check_access()
        if transaction.connection is None or transaction.closed:
            transaction.require_connection()
        if not transaction._nested_stack or transaction._nested_stack[-1] is not self:  # noqa: SLF001
            msg = "nested transaction contexts must exit once in stack order"
            raise TransactionStateError(msg)
        pending = (
            await _pending_transaction_cancellation() if exc_type is None else None
        )
        cleanup_type = type(pending) if pending is not None else exc_type
        # Validate ownership in the caller, but let a retained task settle the
        # savepoint before cancellation can unwind the enclosing context.
        await _join_transaction_cleanup(
            asyncio.create_task(self._finish(cleanup_type)),
            check_scope=cleanup_type is None,
        )
        if pending is not None:
            raise pending

    async def _finish(
        self, exc_type: type[BaseException] | None
    ) -> BaseException | None:
        try:
            await self._close_savepoint(exc_type)
        except BaseException as error:
            return error
        return None

    async def _close_savepoint(self, exc_type: type[BaseException] | None) -> None:
        transaction = self._transaction
        async with transaction._lock:  # noqa: SLF001
            try:
                if not transaction._connection_reusable:  # noqa: SLF001
                    if exc_type is not None:
                        return
                    msg = "nested transaction cannot release an unsafe connection"
                    raise DatabaseRuntimeError(msg)  # noqa: TRY301 - stack cleanup must run
                if exc_type is not None or self.failed:
                    await self._control("ROLLBACK TO SAVEPOINT")
                await self._control("RELEASE SAVEPOINT")
            except Exception:
                if exc_type is None:
                    raise
                logger.error(  # noqa: TRY400 - driver text may contain raw SQL values
                    "nested transaction cleanup failed",
                    extra={"backend": transaction.runtime.backend_family},
                )
            finally:
                transaction._nested_stack.pop()  # noqa: SLF001
                if not transaction._nested_stack:  # noqa: SLF001
                    transaction._nested_owner = None  # noqa: SLF001
            if self.failed and exc_type is None:
                msg = "nested transaction rolled back after a caught constraint failure"
                raise TransactionStateError(msg)

    def _check_access(self) -> None:
        """Reject foreign tasks and held cursors before waiting on the connection lock."""
        transaction = self._transaction
        transaction._check_nested_owner()  # noqa: SLF001
        if transaction._stream_owner is not None:  # noqa: SLF001
            msg = "close the active stream before crossing a savepoint boundary"
            raise TransactionStateError(msg)

    async def _control(self, command: str) -> None:
        """Run control and cleanup under one deadline, even for a failed savepoint.

        Only control may bypass the rollback-required guard. Physical connection
        safety is still required; no control operation revives an unsafe connection.
        """
        transaction = self._transaction
        connection = transaction.connection
        if (
            connection is None
            or transaction.closed
            or not transaction._connection_reusable  # noqa: SLF001
        ):
            connection = transaction.require_connection()

        async def execute() -> None:
            cursor = await connection.execute(f"{command} {self._name}", ())
            await cursor.close()

        try:
            await transaction._run_driver_operation(command.lower(), execute)  # noqa: SLF001
        except DatabaseOperationTimeoutError:
            raise
        except Exception as e:
            msg = f"could not execute {command.lower()}"
            if transaction._raw_diagnostics:  # noqa: SLF001
                raise DatabaseRuntimeError(
                    msg, failure=transaction.runtime.classify_failure(e)
                ) from None
            raise DatabaseRuntimeError(
                msg, failure=transaction.runtime.classify_failure(e)
            ) from e


class Transaction[FamilyT: BackendFamily]:
    """Async transaction that executes built snekql queries on one connection.

    Single-use and not re-entrant: enter it exactly once with ``async with
    db.transaction()``, run queries while it is open, and let the block exit
    commit (clean exit) or roll back (the block raised). Using it off that path
    raises a ``TransactionStateError`` subclass -- ``TransactionNotStartedError``
    before entry, ``TransactionClosedError`` after close, ``TransactionReuseError``
    on a second entry. Queries on one transaction are serialized on its single
    connection, so sharing it across tasks is safe but offers no parallelism; open
    separate transactions for concurrent work. Active nested contexts reserve
    transaction use for their entering task. See ``docs/error-handling.md``.

    >>> async def create_user(transaction: Transaction[Any], user: User[Pending]) -> None:
    ...     await transaction.execute(insert(user))
    """

    def __init__(  # noqa: PLR0913 - explicit budgets and transaction policies
        self,
        *,
        runtime: RuntimeBackend | None = None,
        timeout: NonNegativeFloat = 0.0,
        acquisition_timeout: NonNegativeFloat | None = None,
        mode: TransactionMode = "deferred",
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> None:
        if runtime is None:
            msg = "use db.transaction(...) to start a transaction"
            raise DatabaseRuntimeError(msg)
        self._read_only_file = (
            isinstance(runtime, _FileAccessRuntime) and runtime.read_only_file
        )
        if self._read_only_file:
            if read_only is False:
                msg = "read-only file cannot start a read-write transaction"
                raise DatabaseRuntimeError(msg)
            read_only = True
        if runtime.backend_family == "sqlite":
            if isolation not in (None, "serializable"):
                msg = "SQLite supports only serializable isolation"
                raise DatabaseRuntimeError(msg)
            if read_only is True and mode == "immediate":
                msg = "SQLite read-only transactions cannot request immediate write intent"
                raise DatabaseRuntimeError(msg)
        self._telemetry: Telemetry | None = (
            runtime.telemetry if isinstance(runtime, _ObservedRuntime) else None
        )
        self._lifetime: AbstractContextManager[None] | None = None
        self._closing = False
        self._close_owner: int | None = None
        self._close_task: asyncio.Task[BaseException | None] | None = None
        self._commit_outcome: CommitOutcome = "not_attempted"
        self.closed: bool = False
        self.connection: RuntimeConnection | None = None
        self.runtime: RuntimeBackend = runtime
        self.timeout: NonNegativeFloat = timeout
        self.acquisition_timeout: NonNegativeFloat = (
            timeout if acquisition_timeout is None else acquisition_timeout
        )
        self.mode: TransactionMode = mode
        self.read_only: bool | None = read_only
        self.isolation: IsolationLevel | None = isolation
        self._started_isolation: IsolationLevel | None = None
        self._connection_reusable: bool = True
        self._raw_diagnostics: bool = False
        self._entering: bool = False
        self._savepoint_sequence: int = 0
        self._nested_stack: list[_NestedTransaction] = []
        self._nested_owner: int | None = None
        self._stream_owner: int | None = None
        self._lock: anyio.Lock = anyio.Lock()

    async def __aenter__(self) -> Self:  # noqa: C901 - retain lease ownership across entry failures
        # A Transaction is single-use and not re-entrant: it is entered exactly
        # once and cannot be restarted. Re-entering one that is still open, or
        # one already used and closed, is reuse rather than a closed-use error.
        if self._entering or self.connection is not None:
            msg = (
                "transaction is already in progress; a Transaction is "
                "single-use and not re-entrant"
            )
            raise TransactionReuseError(msg)
        if self.closed:
            msg = (
                "transaction has already been used; create a new one with "
                "db.transaction()"
            )
            raise TransactionReuseError(msg)
        logger.debug(
            "%s transaction acquiring connection (timeout=%s, mode=%s)",
            self.runtime.backend_family,
            self.acquisition_timeout,
            self.mode,
        )
        # Reserve entry before the first await. A rejected competing caller
        # must not acquire a connection or reset the owner's reservation.
        self._entering = True
        try:
            try:
                connection = await self.runtime.acquire(self.acquisition_timeout)
            except DatabaseRuntimeError as e:
                if e.failure is None and isinstance(e.__cause__, Exception):
                    e.failure = self.runtime.classify_failure(e.__cause__)
                raise
            except Exception as e:
                msg = "could not acquire transaction connection"
                raise DatabaseRuntimeError(
                    msg, failure=self.runtime.classify_failure(e)
                ) from e
            try:
                lifetime = (
                    self._telemetry.measure(
                        "transaction",
                        succeeded=lambda: self._commit_outcome == "committed",
                    )
                    if self._telemetry is not None
                    else nullcontext()
                )
                lifetime.__enter__()
                self._lifetime = lifetime
                isolation = self.isolation
                await self._run_driver_operation(
                    "transaction begin",
                    lambda: connection.begin(
                        self.mode, read_only=self.read_only, isolation=isolation
                    ),
                )
            except BaseException as error:
                logger.error(  # noqa: TRY400 - driver messages can contain private values
                    "transaction begin failed",
                    extra={"backend": self.runtime.backend_family},
                )
                with anyio.CancelScope(shield=True):
                    await self.runtime.discard(connection)
                self._connection_reusable = False
                self.closed = True
                if isinstance(error, DatabaseOperationTimeoutError):
                    raise
                if isinstance(error, Exception):
                    msg = "could not begin transaction"
                    raise DatabaseRuntimeError(
                        msg, failure=self.runtime.classify_failure(error)
                    ) from error
                raise
            self._started_isolation = isolation
            self.connection = connection
            logger.debug("%s transaction begin", self.runtime.backend_family)
        except BaseException as error:
            self._finish_lifetime(error)
            raise
        else:
            return self
        finally:
            self._entering = False

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        _ = traceback
        self._check_nested_owner()
        if self._stream_owner == anyio.get_current_task().id:
            msg = "close the chunk stream before closing its transaction"
            raise TransactionStateError(msg)
        if self._closing:
            await self._reject_duplicate_exit()
        # Savepoint entry must see this before the cancellation checkpoint.
        self._closing = True
        owner_task = anyio.get_current_task().id
        cancellation = (
            await _pending_transaction_cancellation() if exc_type is None else None
        )
        if cancellation is not None:
            exc_type, exc_value = type(cancellation), cancellation

        async def finish() -> BaseException | None:
            """Keep process-control failures in the caller, not a background Task."""
            pending = exc_value
            try:
                try:
                    await self._close(exc_type, owner_task=owner_task)
                except BaseException as error:
                    pending = error
                    raise
                finally:
                    if self._close_owner == owner_task:
                        self._finish_lifetime(pending)
                    elif self.connection is not None:
                        # No lease was claimed. Let its owner retry cleanup.
                        self._closing = False
                        self._close_task = None
            except BaseException as error:
                return error
            return None

        # Native Task.cancel() bypasses AnyIO cancellation shields, including
        # while waiting for the transaction lock or restoring session policy.
        # Join owned cleanup even after repeated cancellation; its driver calls
        # retain their deadlines, and commit evidence settles before returning.
        self._close_task = asyncio.create_task(finish())
        await _join_transaction_cleanup(self._close_task, check_scope=exc_type is None)
        if cancellation is not None:
            raise cancellation

    async def _reject_duplicate_exit(self) -> None:
        """A competing exit may wait, but never owns cleanup or its span."""
        if self._close_task is not None:
            await asyncio.shield(self._close_task)
        msg = "transaction is already closing or closed"
        raise TransactionClosedError(msg)

    async def _close(  # noqa: PLR0912 - retain lease ownership across all cleanup paths
        self, exc_type: type[BaseException] | None, *, owner_task: int
    ) -> None:
        """Finish native transaction control before returning or discarding its lease."""
        with anyio.CancelScope(shield=True):
            async with self._lock:
                if self._nested_owner not in (None, owner_task):
                    msg = "nested transaction must be used by its owning task"
                    raise TransactionStateError(msg)
                connection = self.connection
                if connection is None:
                    msg = "transaction is closed"
                    raise TransactionClosedError(msg)
                self._close_owner = owner_task
                self.connection = None
                self.closed = True
                if self._nested_stack:
                    self._connection_reusable = False
                    self._nested_stack.clear()
                    self._nested_owner = None
                    await self.runtime.discard(connection)
                    if exc_type is None:
                        msg = "transaction closed with unfinished nested contexts"
                        raise TransactionStateError(msg)
                    return
                if not self._connection_reusable:
                    await self.runtime.discard(connection)
                    logger.warning(
                        "%s transaction discarded after unsafe operation",
                        self.runtime.backend_family,
                    )
                    return
                try:
                    if exc_type is None:
                        self._commit_outcome = "unknown"
                        try:
                            await self._run_driver_operation(
                                "transaction commit",
                                connection.commit,
                            )
                        finally:
                            if connection.commit_outcome in (
                                "committed",
                                "rejected",
                            ):
                                self._commit_outcome = connection.commit_outcome
                        self._commit_outcome = "committed"
                        logger.debug(
                            "%s transaction commit", self.runtime.backend_family
                        )
                    else:
                        await self._run_driver_operation(
                            "transaction rollback",
                            connection.rollback,
                        )
                        logger.debug(
                            "%s transaction rollback (%s)",
                            self.runtime.backend_family,
                            exc_type.__name__,
                        )
                except Exception as error:
                    self._connection_reusable = False
                    self._report_close_failure(error, during_error=exc_type is not None)
                finally:
                    if self._connection_reusable:
                        await self.runtime.release(connection)
                        logger.debug(
                            "%s transaction released", self.runtime.backend_family
                        )
                    else:
                        await self.runtime.discard(connection)
                        logger.warning(
                            "%s transaction discarded", self.runtime.backend_family
                        )

    def _finish_lifetime(self, pending: BaseException | None) -> None:
        """Close one measurement only after native transaction cleanup has run."""
        lifetime, self._lifetime = self._lifetime, None
        if lifetime is not None:
            lifetime.__exit__(
                type(pending) if pending is not None else None,
                pending,
                pending.__traceback__ if pending is not None else None,
            )

    @property
    def commit_outcome(self) -> CommitOutcome:
        """Evidence about the managed outer COMMIT, not arbitrary raw SQL commits.

        >>> transaction = db.transaction()
        >>> transaction.commit_outcome
        'not_attempted'

        Unknown outcomes require reconciliation before retrying. The property
        remains readable after closure and does not imply connection reusability.
        """
        return self._commit_outcome

    def begin_nested(self) -> AbstractAsyncContextManager[None]:
        """Create a savepoint context without acquiring another connection.

        >>> async def optional_write(transaction, statement):
        ...     async with transaction.begin_nested():
        ...         await transaction.execute(statement)

        Queries still run through this Transaction. Success releases the savepoint;
        only the outer transaction commits. An exception rolls back the nested work
        and propagates to the caller. Recognized constraint failures require
        rollback before further work; other driver failures remain terminal.
        Savepoints never make an unsafe connection reusable. Contexts are
        single-use and reserve Transaction use for their entering task until exit.
        """
        return _NestedTransaction(self)

    @overload
    async def fetch_all[RowT](
        self,
        query: RawStatement[FamilyT, RowT, Literal[False]],
        *,
        parse: Literal["default", "no"] = "default",
    ) -> list[RowT]: ...
    @overload
    async def fetch_all[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: Literal["default", "strict"] = "default",
    ) -> list[RowT]: ...
    @overload
    async def fetch_all[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: Literal["no"],
    ) -> list[Unparsed[RowT]]: ...
    @overload
    async def fetch_all[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: ParseMode,
    ) -> list[RowT] | list[Unparsed[RowT]]: ...

    async def fetch_all(
        self,
        query: object,
        *,
        parse: ParseMode = "default",
    ) -> list[object]:
        """Fetch all rows from a builder select or raw statement into a list.

        Intended for bounded result sets. The whole result is loaded into memory
        and each row is validated synchronously on the event loop; the loop
        yields a cooperative checkpoint periodically so a large materialization
        does not monopolize it, but the read still holds the connection for its
        full duration. For large or unbounded results stream with ``fetch_chunks``
        instead, which fetches incrementally from a server-side cursor and keeps
        per-batch materialization small.
        """

        _check_parse(parse)
        self._check_nested_owner()
        async with self._lock:
            self._check_nested_owner()
            connection = self.require_connection()
            if isinstance(query, RawStatement):
                plan = lower_raw(
                    query,
                    backend=self.runtime.backend_family,
                    operation="fetch_all",
                    parse=parse,
                )
            else:
                self._validate_plan_backend(select_query_backend(query))
                plan = self.runtime.query_codec.compile_select_plan(
                    cast("_ExecutableSelect[FamilyT, Any, Any, object]", query),
                    cardinality="many",
                    parse=parse,
                )
                self._validate_plan_backend(plan.backend)
            _, rows = await self._execute_buffered(
                connection,
                plan=plan,
                operation="fetch_all",
            )
            with self._measure("materialization", plan.diagnostics):
                if isinstance(plan, RawPlan):
                    plan.check_shape()
                materialized: list[object] = []
                for index, row in enumerate(rows):
                    if index and index % FETCH_ALL_YIELD_INTERVAL == 0:
                        await anyio.lowlevel.checkpoint()
                    materialized.append(
                        plan.materialize_row(tuple(row), row_index=index)
                    )
                return materialized

    @overload
    def fetch_chunks[RowT](
        self,
        query: RawStatement[FamilyT, RowT, Literal[False]],
        *,
        size: PositiveInt,
        parse: Literal["default", "no"] = "default",
    ) -> ChunkStream[RowT]: ...
    @overload
    def fetch_chunks[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        size: PositiveInt,
        parse: Literal["default", "strict"] = "default",
    ) -> ChunkStream[RowT]: ...
    @overload
    def fetch_chunks[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        size: PositiveInt,
        parse: Literal["no"],
    ) -> ChunkStream[Unparsed[RowT]]: ...
    @overload
    def fetch_chunks[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        size: PositiveInt,
        parse: ParseMode,
    ) -> ChunkStream[RowT] | ChunkStream[Unparsed[RowT]]: ...

    def fetch_chunks(
        self,
        query: object,
        *,
        size: PositiveInt,
        parse: ParseMode = "default",
    ) -> ChunkStream[object]:
        """Stream a select's rows in batches of at most ``size`` rows.

        Unlike ``fetch_all``, rows are fetched incrementally from a server-side
        (unbounded) cursor, so an arbitrarily large result set never has to fit
        in memory at once. Each batch holds up to ``size`` materialized rows; the
        final batch may be smaller and an empty result yields nothing.

        Returns a ``ChunkStream`` -- an async context manager that is also an
        async iterator. Always consume it inside ``async with`` so the cursor is
        closed and the connection released deterministically on full
        consumption, early ``break``, or an error mid-iteration::

            async with tx.fetch_chunks(select(User), size=500) as stream:
                async for batch in stream:
                    ...

        The single transaction connection is held for the lifetime of the
        stream: no other query may run on this transaction, and the stream must
        be closed before the transaction commits. Open and consume the stream
        within one task.
        """

        _check_parse(parse)
        if isinstance(query, RawStatement):
            try:
                _validate_chunk_size(size=size)
            except Exception:
                msg = "raw stream size must be a positive integer"
                raise QueryConstructionError(msg) from None
            lower_raw(
                query,
                backend=self.runtime.backend_family,
                operation="fetch_chunks",
                parse=parse,
            )
        else:
            _validate_chunk_size(size=size)
            self._validate_plan_backend(select_query_backend(query))

        def plan_factory() -> SelectPlan[object] | RawPlan:
            if isinstance(query, RawStatement):
                return lower_raw(
                    query,
                    backend=self.runtime.backend_family,
                    operation="fetch_chunks",
                    parse=parse,
                )
            return self.runtime.query_codec.compile_select_plan(
                cast("_ExecutableSelect[FamilyT, Any, Any, object]", query),
                cardinality="many",
                parse=parse,
            )

        return ChunkStream[object](
            transaction=self,
            plan_factory=plan_factory,
            lock=self._lock,
            size=size,
        )

    def _allow_buffered_limit(self) -> bool:
        # MariaDB can turn plain reads into locking reads in SERIALIZABLE.
        # Inherited session defaults are unknown, so preserve the full read.
        return self._started_isolation in (
            "read_uncommitted",
            "read_committed",
            "repeatable_read",
        )

    @overload
    async def fetch_one[RowT](
        self,
        query: RawStatement[FamilyT, RowT, Literal[False]],
        *,
        parse: Literal["default", "no"] = "default",
    ) -> RowT: ...
    @overload
    async def fetch_one[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: Literal["default", "strict"] = "default",
    ) -> RowT: ...
    @overload
    async def fetch_one[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: Literal["no"],
    ) -> Unparsed[RowT]: ...
    @overload
    async def fetch_one[ScopeT, RowT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: ParseMode,
    ) -> RowT | Unparsed[RowT]: ...

    async def fetch_one(
        self,
        query: object,
        *,
        parse: ParseMode = "default",
    ) -> object:
        """Fetch the single row a select must match (exactly-one contract).

        Raises ``NoResultError`` when no row matches and ``MultipleResultsError``
        when more than one does. Because absence raises, a returned ``None`` for
        a single-value select unambiguously means SQL ``NULL`` rather than a
        missing row. Use ``fetch_one_or_none`` when a missing row is expected,
        and ``.limit(1)`` to take the first of several rows on purpose.
        """

        _check_parse(parse)
        self._check_nested_owner()
        async with self._lock:
            self._check_nested_owner()
            connection = self.require_connection()
            if isinstance(query, RawStatement):
                plan = lower_raw(
                    query,
                    backend=self.runtime.backend_family,
                    operation="fetch_one",
                    parse=parse,
                )
            else:
                plan = self.runtime.query_codec.compile_select_plan(
                    cast("_ExecutableSelect[FamilyT, Any, Any, object]", query),
                    cardinality="one",
                    parse=parse,
                    allow_buffered_limit=self._allow_buffered_limit(),
                )
                self._validate_plan_backend(plan.backend)
            _, raw_rows = await self._execute_buffered(
                connection,
                plan=plan,
                operation="fetch_one",
            )
        with self._measure("materialization", plan.diagnostics):
            if isinstance(plan, RawPlan):
                plan.check_shape()
            rows = [tuple(row) for row in raw_rows]
            return plan.materialize(rows)

    @overload
    async def fetch_one_or_none[RowT](
        self,
        query: RawStatement[FamilyT, RowT, Literal[False]],
        *,
        parse: Literal["default", "no"] = "default",
    ) -> RowT | None: ...
    @overload
    async def fetch_one_or_none[ScopeT, RowT](
        self,
        query: _ExecutableOptionalSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: Literal["default", "strict"] = "default",
    ) -> RowT | None: ...
    @overload
    async def fetch_one_or_none[ScopeT, RowT](
        self,
        query: _ExecutableOptionalSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: Literal["no"],
    ) -> Unparsed[RowT] | None: ...
    @overload
    async def fetch_one_or_none[ScopeT, RowT](
        self,
        query: _ExecutableOptionalSelect[FamilyT, ScopeT, ScopeT, RowT]
        | RawStatement[FamilyT, RowT],
        *,
        parse: ParseMode,
    ) -> RowT | Unparsed[RowT] | None: ...

    async def fetch_one_or_none(
        self,
        query: object,
        *,
        parse: ParseMode = "default",
    ) -> object:
        """Fetch zero or one row, returning ``None`` when none matches.

        Raises ``MultipleResultsError`` when more than one row matches. Builder
        selects accept model, tuple, and join rows: for these ``None`` can only
        mean a missing row. Single-value selects are rejected because their
        ``None`` would also mean SQL ``NULL`` -- reach for ``fetch_one``, or for
        the zero-or-one case ``fetch_all`` or a tuple select that includes a
        non-nullable column. Raw statements use their declared row mode and
        require result columns, without the builder's scalar restriction.
        """

        _check_parse(parse)
        validate_select_consumption(query, cardinality="one_or_none")
        self._check_nested_owner()
        async with self._lock:
            self._check_nested_owner()
            connection = self.require_connection()
            if isinstance(query, RawStatement):
                plan = lower_raw(
                    query,
                    backend=self.runtime.backend_family,
                    operation="fetch_one_or_none",
                    parse=parse,
                )
            else:
                self._validate_plan_backend(select_query_backend(query))
                plan = self.runtime.query_codec.compile_select_plan(
                    cast("_ExecutableSelect[FamilyT, Any, Any, object]", query),
                    cardinality="one_or_none",
                    parse=parse,
                    allow_buffered_limit=self._allow_buffered_limit(),
                )
                self._validate_plan_backend(plan.backend)
            _, rows = await self._execute_buffered(
                connection,
                plan=plan,
                operation="fetch_one_or_none",
            )
        with self._measure("materialization", plan.diagnostics):
            if isinstance(plan, RawPlan):
                plan.check_shape()
            return plan.materialize(rows)

    @overload
    async def execute(
        self,
        query: _UpdateQuery[FamilyT, Any, Any, int, _ExecutableUpdate]
        | _DeleteQuery[FamilyT, Any, Any, int, _ExecutableQuery],
    ) -> int: ...
    @overload
    async def execute(
        self,
        query: InsertQuery[FamilyT, Any, Any] | InsertManyQuery[FamilyT, Any, Any],
    ) -> None: ...
    @overload
    async def execute[ResultT](
        self,
        query: _ExecutableWrite[FamilyT, ResultT],
    ) -> ResultT: ...
    # A single RETURNING value may itself be a list; match it before batches.
    @overload
    async def execute[RowT](
        self,
        query: InsertReturningValueQuery[FamilyT, Any, RowT],
        *,
        parse: Literal["default", "strict"],
    ) -> RowT: ...
    @overload
    async def execute[RowT](
        self,
        query: InsertReturningValueQuery[FamilyT, Any, RowT],
        *,
        parse: Literal["no"],
    ) -> Unparsed[RowT]: ...
    @overload
    async def execute[RowT](
        self,
        query: InsertReturningValueQuery[FamilyT, Any, RowT],
        *,
        parse: ParseMode,
    ) -> RowT | Unparsed[RowT]: ...
    @overload
    async def execute[RowT](
        self,
        query: _ExecutableWrite[FamilyT, list[RowT]],
        *,
        parse: Literal["default", "strict"],
    ) -> list[RowT]: ...
    @overload
    async def execute[RowT](
        self,
        query: _ExecutableWrite[FamilyT, list[RowT]],
        *,
        parse: Literal["no"],
    ) -> list[Unparsed[RowT]]: ...
    @overload
    async def execute[RowT](
        self,
        query: _ExecutableWrite[FamilyT, list[RowT]],
        *,
        parse: ParseMode,
    ) -> list[RowT] | list[Unparsed[RowT]]: ...
    @overload
    async def execute[RowT](
        self,
        query: _ReturningQuery[FamilyT, RowT],
        *,
        parse: Literal["default", "strict"],
    ) -> RowT: ...
    @overload
    async def execute[RowT](
        self,
        query: _ReturningQuery[FamilyT, RowT],
        *,
        parse: Literal["no"],
    ) -> Unparsed[RowT]: ...
    @overload
    async def execute[RowT](
        self,
        query: _ReturningQuery[FamilyT, RowT],
        *,
        parse: ParseMode,
    ) -> RowT | Unparsed[RowT]: ...
    @overload
    async def execute[RowT](
        self,
        query: RawStatement[FamilyT, RowT, bool],
    ) -> int: ...

    async def execute(
        self,
        query: object,
        *,
        parse: ParseMode | _Omitted = _Omitted.PARSE,
    ) -> object:
        """Execute a builder write or raw no-column command in this transaction.

        Raw statements return the connector's rowcount. Builder results depend
        on query shape; see ``insert`` / ``update`` /
        ``delete`` for return-value details.
        """

        mode: ParseMode = "default" if parse is _Omitted.PARSE else parse
        _check_parse(mode)
        self._check_nested_owner()
        async with self._lock:
            self._check_nested_owner()
            connection = self.require_connection()
            if self._read_only_file:
                msg = "execute is unavailable on a read-only file; use fetch methods for reads"
                raise DatabaseRuntimeError(msg)
            if isinstance(query, RawStatement):
                plan = lower_raw(
                    query,
                    backend=self.runtime.backend_family,
                    operation="execute",
                    parse="default",
                )
            else:
                plan = self.runtime.query_codec.compile_write_plan(
                    cast("_ExecutableWrite[FamilyT, object]", query),
                    parse=mode,
                )
                self._validate_plan_backend(plan.backend)
            if parse is not _Omitted.PARSE and (
                isinstance(plan, RawPlan) or not plan.returns_rows
            ):
                msg = "parse requires a write with RETURNING"
                raise QueryConstructionError(msg)
            affected_rows, returned_rows = await self._execute_buffered(
                connection,
                plan=plan,
                operation="write",
            )
            with self._measure("materialization", plan.diagnostics):
                if isinstance(plan, RawPlan):
                    plan.check_shape()
                    return affected_rows
                return plan.materialize(
                    rowcount=affected_rows,
                    rows=returned_rows,
                )

    async def explain[ScopeT, RowT, ResultT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | _ExecutableWrite[FamilyT, ResultT],
        *,
        format: ExplainFormat = "native",  # noqa: A002 - SQL format selection
    ) -> ExplainResult:
        """Inspect a built query's backend-native plan without executing its writes.

        SQLite uses `EXPLAIN QUERY PLAN`; MariaDB uses `EXPLAIN`.
        Results retain native columns/rows and add a typed `plan` for SQLite.
        MariaDB `format="json"` adds a typed JSON plan instead of tabular output.
        Traversal describes structure, not execution order or a performance verdict.
        MariaDB may acquire row locks while optimizing FOR UPDATE queries;
        those plans require a read-write Transaction. Use `compile()` for no IO.
        """

        return await self._explain(query, analyze=False, plan_format=format)

    async def explain_analyze[ScopeT, RowT, ResultT](
        self,
        query: _ExecutableSelect[FamilyT, ScopeT, ScopeT, RowT]
        | _ExecutableWrite[FamilyT, ResultT],
        *,
        format: ExplainFormat = "native",  # noqa: A002 - SQL format selection
    ) -> ExplainResult:
        """Execute a query to collect MariaDB's actual optimizer statistics.

        Writes really run in this Transaction and commit on its normal exit.
        This method does not create a savepoint or automatically roll back.
        Use MariaDB `format="json"` for typed actual rows, loops, and timings.
        SQLite and unsupported statement shapes raise `QueryCompilationError`.
        """

        return await self._explain(query, analyze=True, plan_format=format)

    async def _explain(
        self, query: object, *, analyze: bool, plan_format: ExplainFormat
    ) -> ExplainResult:
        """Share transaction locking, deadlines, cleanup, and safe raw diagnostics."""

        self._check_nested_owner()
        async with self._lock:
            self._check_nested_owner()
            connection = self.require_connection()
            plan = compile_explain_plan(
                query,
                backend=self.runtime.backend_family,
                analyze=analyze,
                plan_format=plan_format,
            )
            _, rows = await self._execute_buffered(
                connection,
                plan=plan,
                operation="explain_analyze" if analyze else "explain",
            )
            with self._measure("materialization", plan.diagnostics):
                plan.check_shape()
                return materialize_explain(
                    backend=plan.backend,
                    columns=plan.columns or (),
                    rows=tuple(tuple(row) for row in rows),
                    analyzed=analyze,
                    plan_format=plan_format,
                )

    def _check_nested_owner(self) -> None:
        """Savepoints reserve the connection's logical work for one task."""
        if (
            self._nested_owner is not None
            and self._nested_owner != anyio.get_current_task().id
        ):
            msg = "nested transaction must be used by its owning task"
            raise TransactionStateError(msg)

    def _report_close_failure(self, error: Exception, *, during_error: bool) -> None:
        """Rollback preserves pending errors; raw lifecycle diagnostics stay safe."""

        logger.error(
            "transaction close failed",
            extra={"backend": self.runtime.backend_family},
        )
        if during_error:
            return
        if isinstance(error, DatabaseOperationTimeoutError):
            if self._raw_diagnostics:
                raise error from None
            raise error
        msg = "could not close transaction"
        failure = self.runtime.classify_failure(error)
        if self._raw_diagnostics:
            raise DatabaseRuntimeError(msg, failure=failure) from None
        raise DatabaseRuntimeError(msg, failure=failure) from error

    async def _open_cursor(
        self,
        connection: RuntimeConnection,
        plan: SelectPlan[object] | WritePlan[object] | RawPlan,
        *,
        stream: bool = False,
    ) -> RuntimeCursor:
        """Choose the adapter's native raw path without another connection."""

        if isinstance(plan, RawPlan):
            self._raw_diagnostics = True
            # Both supported adapters implement this additional native boundary.
            cursor = await cast("RawRuntimeConnection", connection).execute_raw(
                plan.sql,
                plan.params,
                stream=stream,
            )
            try:
                plan.columns = cursor.columns
            except BaseException as error:
                await self._complete_raw_cursor(
                    cursor, plan, pending=error, observe=False
                )
                raise
            return cursor
        if plan.sql is None:
            msg = "cannot open a cursor for an empty execution plan"
            raise DatabaseRuntimeError(msg)
        if stream:
            return await connection.execute_stream(plan.sql, plan.params)
        return await connection.execute(plan.sql, plan.params)

    async def _complete_raw_cursor(
        self,
        cursor: RuntimeCursor,
        plan: RawPlan,
        *,
        pending: BaseException | None = None,
        observe: bool = True,
    ) -> None:
        """Cleanup errors supersede result errors, but never cancellation."""

        try:
            plan.additional_results = await self._run_query_operation(
                "raw cursor completion",
                cast("RawRuntimeCursor", cursor).complete,
                plan.diagnostics,
                observe=observe,
            )
        except BaseException:
            if pending is not None and not isinstance(pending, Exception):
                raise pending from None
            raise
        if plan.additional_results:
            self._connection_reusable = False

    @staticmethod
    def _validate_locking_policy(
        connection: RuntimeConnection,
        plan: SelectPlan[object] | WritePlan[object] | RawPlan,
    ) -> None:
        """Reject locking before driver handling can mark the connection unsafe."""
        if (
            isinstance(plan, (SelectPlan, RawPlan))
            and plan.requires_write_transaction
            and cast("LockingRuntimeConnection", connection).is_read_only()
        ):
            msg = "locking SELECT requires a read-write transaction"
            raise TransactionStateError(msg)

    async def _execute_buffered(
        self,
        connection: RuntimeConnection,
        *,
        plan: SelectPlan[object] | WritePlan[object] | RawPlan,
        operation: str,
    ) -> tuple[int, Sequence[Sequence[object]]]:
        """Collect driver output and close before application materialization.

        A zero limit skips fetching for a command; None collects every row.
        Execution, fetch, and close share the buffered operation's deadline.
        Cardinality and decoding run outside the driver-error boundary.
        """

        self._validate_locking_policy(connection, plan)
        sql = plan.sql
        if sql is None:
            return 0, ()
        diagnostics = plan.diagnostics
        fetch_limit = plan.fetch_limit

        async def collect() -> tuple[int, Sequence[Sequence[object]]]:
            if (
                isinstance(plan, SelectPlan)
                and fetch_limit is None
                and isinstance(connection, BufferedSelectConnection)
            ):
                return -1, await connection.execute_buffered_select(sql, plan.params)
            cursor = await self._open_cursor(connection, plan)
            pending: BaseException | None = None
            try:
                if fetch_limit is None:
                    rows = await cursor.fetchall()
                elif fetch_limit:
                    rows = await cursor.fetchmany(fetch_limit)
                else:
                    rows = ()
                rowcount = cursor.rowcount
            except BaseException as error:
                pending = error
                raise
            else:
                return rowcount, rows
            finally:
                if isinstance(plan, RawPlan):
                    await self._complete_raw_cursor(
                        cursor, plan, pending=pending, observe=False
                    )
                else:
                    await cursor.close()

        output = await self._run_query_operation(operation, collect, diagnostics)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "%s %s executed: %s params=%s rows=%d",
                self.runtime.backend_family,
                operation,
                diagnostics.sql,
                self._format_bound_params(diagnostics.params),
                len(output[1]),
            )
        return output

    async def _run_query_operation[ResultT](
        self,
        operation: str,
        operation_call: Callable[[], Awaitable[ResultT]],
        diagnostics: QueryDiagnostics,
        *,
        observe: bool = True,
    ) -> ResultT:
        """Translate query driver failures without catching row materialization.

        Buffered execution and stream interactions share classification and
        logging. Transaction control retains its separate lifecycle handling.
        """

        try:
            return await self._run_driver_operation(
                operation,
                operation_call,
                recover_constraints=True,
                diagnostics=diagnostics,
                observe=observe,
            )
        except DatabaseOperationTimeoutError as error:
            if diagnostics.raw or self.runtime.parameter_visibility == "redacted":
                # Native timeout messages can contain the same private values as
                # other driver failures, independently of our own deadline.
                raise error from None
            raise
        except Exception as error:
            if diagnostics.raw:
                logger.error(  # noqa: TRY400 - exception text may contain raw SQL
                    "raw driver operation failed",
                    extra={
                        "operation": operation,
                        "backend": self.runtime.backend_family,
                    },
                )
                raise self._execution_error(
                    diagnostics.failure_message,
                    sql="",
                    params=(),
                    failure=self.runtime.classify_failure(error),
                ) from None
            _log_query_failure(
                self.runtime.backend_family,
                operation,
                diagnostics.sql,
                self._format_bound_params(diagnostics.params),
            )
            execution_error = self._execution_error(
                diagnostics.failure_message,
                sql=diagnostics.sql,
                params=diagnostics.params,
                failure=self.runtime.classify_failure(error),
            )
            if self.runtime.parameter_visibility == "redacted":
                # Driver messages and notes can contain bound values even when
                # the ExecutionError's own string representation redacts them.
                raise execution_error from None
            raise execution_error from error

    async def _run_driver_operation[ResultT](
        self,
        operation: str,
        operation_call: Callable[[], Awaitable[ResultT]],
        *,
        recover_constraints: bool = False,
        diagnostics: QueryDiagnostics | None = None,
        observe: bool = True,
    ) -> ResultT:
        """Run one driver operation within the transaction's timeout."""

        try:
            with (
                self._measure("driver", diagnostics) if observe else nullcontext(),
                anyio.fail_after(self.timeout),
            ):
                return await operation_call()
        except TimeoutError as error:
            self._connection_reusable = False
            logger.warning(
                "%s %s timed out (timeout=%s)",
                self.runtime.backend_family,
                operation,
                self.timeout,
            )
            raise DatabaseOperationTimeoutError(operation, self.timeout) from error
        except StatementConstraintError as e:
            if recover_constraints and self._nested_stack and self._connection_reusable:
                self._nested_stack[-1].failed = True
            else:
                self._connection_reusable = False
            raise e.original from None
        except BaseException:
            self._connection_reusable = False
            raise

    def _measure(
        self,
        kind: Literal["driver", "materialization", "stream"],
        diagnostics: QueryDiagnostics | None,
        *,
        succeeded: Callable[[], bool] | None = None,
    ) -> AbstractContextManager[None]:
        """Observe only supported runtimes; never hash SQL when observation is off."""
        if self._telemetry is None or self._telemetry.observer is None:
            return nullcontext()
        fingerprint = None
        if diagnostics is not None:
            fingerprint = (
                "raw"
                if diagnostics.raw
                else fingerprint_sql(
                    self.runtime.backend_family,
                    diagnostics.identity_sql or diagnostics.sql,
                )
            )
        return self._telemetry.measure(
            kind, fingerprint=fingerprint, succeeded=succeeded
        )

    def _format_bound_params(self, params: tuple[object, ...]) -> str:
        """Apply this runtime's parameter visibility policy to telemetry."""

        return format_bound_params(params, self.runtime.parameter_visibility)

    def _execution_error(
        self,
        message: str,
        *,
        sql: str,
        params: tuple[object, ...],
        failure: DatabaseFailure | None = None,
    ) -> ExecutionError:
        """Build an execution failure carrying the runtime telemetry policy."""

        return ExecutionError(
            message,
            sql=sql,
            params=params,
            parameter_visibility=self.runtime.parameter_visibility,
            failure=failure,
        )

    def require_connection(self) -> RuntimeConnection:
        """Return the active connection or reject use before start / after close.

        A query run after the transaction closed raises ``TransactionClosedError``;
        one run before the transaction was ever entered raises
        ``TransactionNotStartedError``. Both are ``TransactionStateError``
        subclasses, so a caller can catch either uniformly.
        """

        connection = self.connection
        if self.closed:
            msg = "transaction is closed"
            raise TransactionClosedError(msg)
        if connection is None:
            msg = (
                "transaction has not been started; enter it with "
                "'async with db.transaction()'"
            )
            raise TransactionNotStartedError(msg)
        if not self._connection_reusable:
            msg = "transaction connection is unsafe after a timed-out operation"
            raise DatabaseRuntimeError(msg)
        if self._nested_stack and self._nested_stack[-1].failed:
            msg = "nested transaction requires rollback before further work"
            raise TransactionStateError(msg)
        return connection

    def _validate_plan_backend(self, received_backend: BackendFamily) -> None:
        """Reject a compiled plan for a different Backend Runtime Adapter."""

        expected_backend = self.runtime.backend_family
        if received_backend == expected_backend:
            return
        msg = (
            f"backend mismatch: expected {expected_backend} query, "
            f"received {received_backend} query"
        )
        raise DatabaseRuntimeError(msg)


class Database[FamilyT: BackendFamily]:
    """Connected snekql runtime service for database-backed execution.

    `Database.initialize(...)` is the only public construction path and is
    **connect-only**: it opens connectivity and a connection pool and hands out
    Transactions, and does no schema work at all (see ADR 0007). Schema comes
    into existence only by applying Migrations with `db.migrate(...)`; the
    recorded head is checked with `db.verify_migrations(...)`, and the resulting
    schema is checked against Table Models with `db.verify(...)`.

    It is an async context manager: `async with await Database.initialize(...) as
    db:` closes the runtime on block exit; `close()` can also be called directly.
    """

    def __init__(self, _initialized: Never, /) -> None:
        self.runtime: RuntimeBackend
        msg = "use Database.initialize(...) to create a Database"
        raise DatabaseRuntimeError(msg)

    @overload
    @classmethod
    async def initialize(
        cls,
        backend: RuntimeConfig[FamilyT],
        *,
        observer: Observer | None = None,
    ) -> Self: ...

    @overload
    @classmethod
    async def initialize(
        cls: type[Database[Literal["sqlite"]]],
        *,
        database: Path | Literal[":memory:"],
        observer: Observer | None = None,
        pool_size: PositiveInt = 5,
        acquire_timeout: NonNegativeFloat = 30.0,
        operation_timeout: NonNegativeFloat = 30.0,
    ) -> Database[Literal["sqlite"]]: ...

    @classmethod
    async def initialize(  # noqa: PLR0913 - retain legacy initialization keywords
        cls,
        backend: object | None = None,
        *,
        database: Path | Literal[":memory:"] | None = None,
        observer: Observer | None = None,
        pool_size: PositiveInt = 5,
        acquire_timeout: NonNegativeFloat = 30.0,
        operation_timeout: NonNegativeFloat = 30.0,
    ) -> Self:
        """Open connectivity and a connection pool; do no schema work.

        Initialization only proves it can connect and returns a live Database.
        Apply Migrations with `db.migrate(...)`, check their recorded head with
        `db.verify_migrations(...)`, and verify the schema against Table Models
        with `db.verify(...)`; a wrong-backend deploy is caught at the first
        `verify` or query, not here.
        """

        validate_observer(observer)
        try:
            runtime_config = resolve_runtime_config(
                backend=backend,
                database=database,
                pool_size=pool_size,
                acquire_timeout=acquire_timeout,
                operation_timeout=operation_timeout,
            )
            backend_family = runtime_config.backend_family
            logger.info("%s database initialization started", backend_family)
            logger.debug(
                "%s backend selected (pool_size=%s, acquire_timeout=%s)",
                backend_family,
                runtime_config.pool_size,
                runtime_config.acquire_timeout,
            )
            runtime = cast(
                "RuntimeBackend",
                await runtime_config.initialize_runtime(),
            )
            if observer is not None:
                if not isinstance(runtime, _ObservedRuntime):
                    await runtime.close(runtime_config.acquire_timeout)
                    msg = "backend does not support telemetry observers"
                    raise DatabaseRuntimeError(msg)  # noqa: TRY301 - close unsupported runtime before rejecting
                runtime.telemetry.observer = observer
            logger.info("%s database initialization completed", backend_family)
        except Exception:
            logger.exception("database initialization failed")
            raise
        database_instance = cls.__new__(cls)
        database_instance.runtime = runtime
        return database_instance

    def pool_stats(self) -> PoolStats:
        """Return an immutable, nonblocking snapshot of pool capacity utilization.

        Occupied slots include connection setup and detached physical cleanup.
        A snapshot is diagnostic evidence, not a promise that checkout will succeed.
        """
        if not isinstance(self.runtime, _ObservedRuntime):
            msg = "backend does not expose pool statistics"
            raise DatabaseRuntimeError(msg)
        return self.runtime.pool_stats()

    async def migrate(
        self,
        migrations: dict[str, str],
        *,
        adopt_legacy: bool = False,
    ) -> MigrationResult:
        """Apply pending Migrations imperatively against this live Database.

        Snapshots one complete ordered declaration before I/O, checks that
        ordered checksummed history is its exact prefix, and applies the pending
        suffix one migration at a time. Migrations are the sole schema-creation
        authority. Pair with `verify_migrations(...)` and `verify(...)`.
        """

        migration_plan = prepare_migrations(migrations)
        if type(adopt_legacy) is not bool:
            msg = "adopt_legacy must be an exact bool"
            raise MigrationDeclarationError(msg)
        self.runtime.validate_migrations(migration_plan)
        backend_family = self.runtime.backend_family
        try:
            logger.info(
                "%s database migrate started: %d migration(s)",
                backend_family,
                len(migration_plan),
            )
            result = await self.runtime.apply_migrations(
                migration_plan, adopt_legacy=adopt_legacy
            )
            logger.info(
                "%s database migrate completed: %d migration(s)",
                backend_family,
                len(migration_plan),
            )
        except Exception:
            logger.exception("database migrate failed")
            raise
        return result

    async def migration_status(self, migrations: dict[str, str]) -> MigrationStatus:
        """Inspect a complete declaration without applying or adopting migrations.

        `status = await db.migration_status(MIGRATIONS)` returns immutable ordered
        `applied` and `pending` names plus `history_present`. Missing history means
        all declarations are pending, not that the database is empty. Malformed,
        legacy, and divergent history raise `MigrationHistoryError`.
        """

        migration_plan = prepare_migrations(migrations)
        self.runtime.validate_migrations(migration_plan)
        return await self.runtime.verify_migrations(migration_plan, minimum_applied=0)

    async def verify_migrations(
        self,
        migrations: dict[str, str],
        *,
        policy: Literal["strict", "compatible"] = "strict",
        approved_later: dict[str, str] | None = None,
    ) -> None:
        """Verify history without executing SQL bodies or changing the schema.

        `policy="strict"` requires the exact declared head. `policy="compatible"`
        requires the entire known declaration followed by zero or more approved
        later migrations in order, with matching SQL checksums. Approvals are
        application-specific assertions, not proof of schema compatibility.

        ```python
        await db.verify_migrations(known, policy="strict")
        await db.verify_migrations(
            known, policy="compatible", approved_later=reviewed_suffix
        )
        ```
        """

        migration_plan = prepare_migrations(migrations)
        minimum_applied: int | None = None
        if type(policy) is not str or policy not in {"strict", "compatible"}:
            msg = "migration verification policy must be strict or compatible"
            raise MigrationDeclarationError(msg)
        if policy == "strict" and approved_later is not None:
            msg = "strict verification does not accept approved_later"
            raise MigrationDeclarationError(msg)
        if policy == "compatible":
            if approved_later is None:
                msg = "compatible verification requires approved_later"
                raise MigrationDeclarationError(msg)
            later_plan = prepare_migrations(approved_later)
            known_names = {migration.name for migration in migration_plan}
            if any(migration.name in known_names for migration in later_plan):
                msg = "approved_later must not repeat a known migration name"
                raise MigrationDeclarationError(msg)
            minimum_applied = len(migration_plan)
            migration_plan = prepare_migrations(
                {
                    migration.name: migration.sql
                    for migration in (*migration_plan, *later_plan)
                }
            )
        self.runtime.validate_migrations(migration_plan)
        backend_family = self.runtime.backend_family
        try:
            logger.info(
                "%s migration verification started: %d migration(s)",
                backend_family,
                len(migration_plan),
            )
            await self.runtime.verify_migrations(
                migration_plan, minimum_applied=minimum_applied
            )
            logger.info(
                "%s migration verification completed: %d migration(s)",
                backend_family,
                len(migration_plan),
            )
        except Exception:
            logger.exception("migration verification failed")
            raise

    async def verify(
        self,
        models: Sequence[_SchemaModelClass[FamilyT, Any, Any]],
        *,
        policy: SchemaPolicy = "strict",
    ) -> SchemaVerificationResult:
        """Verify the live schema against Table Models, a partial structural check.

        Inspects every model before applying the Schema Policy. `strict` raises
        `SchemaVerificationError` with the result attached; `warn` logs drift and
        returns it. Verification ties hand-written Migrations back to current
        model metadata and never creates anything. It remains deliberately
        partial and structural; see `docs/schema-drift.md` for the exact scope.
        """

        backend_family = self.runtime.backend_family
        table_models = cast("Sequence[type[Table[Any]]]", models)
        try:
            validate_model_backends(backend_family, table_models)
            table_names = tuple(
                require_model_table_name(model) for model in table_models
            )
            logger.info(
                "%s database verify started: %d model(s) %r, policy=%s",
                backend_family,
                len(models),
                table_names,
                policy,
            )
            verification_result = await self.runtime.verify_schema(table_models, policy)
            logger.info(
                "%s database verify completed: %d model(s) %r",
                backend_family,
                len(models),
                table_names,
            )
        except Exception:
            logger.exception("database verify failed")
            raise
        return verification_result

    def transaction(
        self,
        *,
        timeout: NonNegativeFloat | None = None,
        mode: TransactionMode = "deferred",
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> Transaction[FamilyT]:
        """Create a transaction context manager using the runtime backend.

        ``mode="immediate"`` declares write intent so the backend acquires the
        writer lock when the transaction opens instead of on its first write.
        On SQLite this issues ``BEGIN IMMEDIATE``, which queues fairly on the
        single writer lock and lets a losing writer be retried at acquisition
        rather than failing mid-transaction; prefer it for write transactions
        under contention. It is a no-op on row-locking backends.

        Omitted isolation/access options preserve connection defaults. Explicit
        policies apply to this outer Transaction and its savepoints only. SQLite
        supports serializable isolation and rejects read-only immediate mode.
        Policy setup and restoration share begin/commit/rollback deadlines;
        restoration failure can occur after a successful commit.
        """

        return cast(
            "Transaction[FamilyT]",
            self._validated_transaction(
                timeout=timeout, mode=mode, read_only=read_only, isolation=isolation
            ),
        )

    @validate_boundary(error_type=DatabaseRuntimeError)
    def _validated_transaction(
        self,
        *,
        timeout: NonNegativeFloat | None = None,
        mode: TransactionMode = "deferred",
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> Transaction[Any]:
        """Validate public transaction arguments outside the generic signature."""

        self.runtime.check_accepting_work()
        acquisition_timeout = (
            self.runtime.acquire_timeout if timeout is None else timeout
        )
        operation_timeout = (
            self.runtime.operation_timeout if timeout is None else timeout
        )
        return Transaction[Any](
            runtime=self.runtime,
            timeout=operation_timeout,
            acquisition_timeout=acquisition_timeout,
            mode=mode,
            read_only=read_only,
            isolation=isolation,
        )

    async def close(self) -> None:
        """Close this database runtime idempotently when shutdown succeeds."""

        with anyio.CancelScope(shield=True):
            await self.runtime.close(self.runtime.acquire_timeout)

    async def __aenter__(self) -> Self:
        """Enter an `async with` block over an already-initialized Database.

        Use as `async with await Database.initialize(...) as db:`; the matching
        `__aexit__` calls `close()`, so the runtime is shut down even when the
        block raises.
        """

        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        _ = exc_type
        _ = exc_value
        _ = traceback
        await self.close()
