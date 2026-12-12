"""SQLite adapter for the backend-neutral query runtime."""

lazy import asyncio
lazy import logging
lazy from collections.abc import Sequence
lazy from pathlib import Path
lazy from sqlite3 import (
    SQLITE_BUSY,
    SQLITE_BUSY_SNAPSHOT,
    SQLITE_CONSTRAINT_CHECK,
    SQLITE_CONSTRAINT_FOREIGNKEY,
    SQLITE_CONSTRAINT_NOTNULL,
    SQLITE_CONSTRAINT_PRIMARYKEY,
    SQLITE_CONSTRAINT_ROWID,
    SQLITE_CONSTRAINT_UNIQUE,
    SQLITE_LOCKED,
    IntegrityError,
)
lazy from typing import TYPE_CHECKING, Any, Literal, cast

lazy import anyio
lazy from aiosqlite import Connection, Cursor, Error
lazy from anyio.lowlevel import checkpoint

lazy from snekql._migrations import MigrationPlan, MigrationResult, MigrationStatus
lazy from snekql._observation import Telemetry
lazy from snekql._query_codec import DialectQueryCodec
lazy from snekql._raw import NativeParameters
lazy from snekql._schema_verification import SchemaVerificationResult
lazy from snekql._statement_failure import StatementConstraintError
lazy from snekql._telemetry import ParameterVisibility
lazy from snekql.errors import DatabaseFailure, DatabaseRuntimeError, FailureCategory
lazy from snekql.model import Table
lazy from snekql.sqlite._buffered_connection import (
    BufferedConnection,
    BufferedExecuteConstraintError,
    ReadOnlyFile,
)
lazy from snekql.sqlite.config import Config, ReadOnlyConfig
lazy from snekql.sqlite.migrations import (
    SQLiteMigrationConnectionState,
    apply_sqlite_migrations,
    validate_sqlite_migrations,
    verify_sqlite_migrations,
)
lazy from snekql.sqlite.pool import (
    SQLiteConnectionPool,
    normalize_sqlite_database,
    open_sqlite_connection,
)
lazy from snekql.sqlite.retry import (
    DEFAULT_BUSY_RETRY_POLICY,
    BusyRetryPolicy,
    retry_on_sqlite_busy,
)
lazy from snekql.sqlite.schema import verify_sqlite_schema
lazy from snekql.storage import SchemaPolicy
lazy from snekql.telemetry import PoolStats
lazy from snekql.validation import NonNegativeFloat

if TYPE_CHECKING:
    lazy from snekql.runtime import CommitOutcome, IsolationLevel, TransactionMode

logger = logging.getLogger(__name__)


class SQLiteCursorAdapter:
    """Runtime cursor adapter backed by an aiosqlite cursor."""

    def __init__(self, cursor: Cursor) -> None:
        self.cursor: Cursor = cursor

    @property
    def columns(self) -> tuple[str, ...] | None:
        description = self.cursor.description
        # aiosqlite omits None from its annotation, but non-row statements return it.
        return (
            None if description is None else tuple(column[0] for column in description)  # ty: ignore[redundant-condition-strict]
        )

    @property
    def rowcount(self) -> int:
        return self.cursor.rowcount

    async def fetchone(self) -> Sequence[object] | None:
        row = await self.cursor.fetchone()
        if row is None:
            return None
        return cast("Sequence[object]", row)

    async def fetchmany(self, size: int = 1) -> Sequence[Sequence[object]]:
        rows = await self.cursor.fetchmany(size)
        return [cast("Sequence[object]", row) for row in rows]

    async def fetchall(self) -> Sequence[Sequence[object]]:
        rows = await self.cursor.fetchall()
        return [cast("Sequence[object]", row) for row in rows]

    async def complete(self) -> bool:
        """SQLite execute accepts one statement and has no additional responses."""

        await self.cursor.close()
        return False

    async def close(self) -> None:
        await self.cursor.close()


class SQLiteConnectionAdapter:
    """Runtime connection adapter backed by an aiosqlite connection."""

    def __init__(
        self,
        connection: Connection,
        *,
        retry_policy: BusyRetryPolicy = DEFAULT_BUSY_RETRY_POLICY,
    ) -> None:
        self.connection: Connection = connection
        self.commit_outcome: CommitOutcome = "not_attempted"
        self.retry_policy: BusyRetryPolicy = retry_policy
        self._previous_transaction_settings: dict[
            Literal["query_only", "read_uncommitted"], bool
        ] = {}

    async def begin(
        self,
        mode: TransactionMode = "deferred",
        *,
        read_only: bool | None = None,
        isolation: IsolationLevel | None = None,
    ) -> None:
        if read_only is not None:
            await self._set_transaction_pragma("query_only", enabled=read_only)
        if isolation is not None:
            await self._set_transaction_pragma("read_uncommitted", enabled=False)
        if mode == "immediate":
            # ``BEGIN IMMEDIATE`` takes the single writer lock now, so a losing
            # writer contends here -- before doing any read work -- rather than
            # discovering it can't write only at the first write statement. The
            # in-driver ``busy_timeout`` makes that contention wait; the bounded
            # retry-with-jitter absorbs a collision that outlasts the PRAGMA
            # wait, while a genuinely stuck lock still surfaces once the budget
            # is spent. Retrying lock acquisition (before any statement runs) is
            # safe; retrying a write inside an open transaction is not -- under
            # WAL a concurrent commit turns it into an unrecoverable
            # ``SQLITE_BUSY_SNAPSHOT``.
            await retry_on_sqlite_busy(self._begin_immediate, self.retry_policy)
            return
        await self._execute_control_sql("BEGIN")

    async def _begin_immediate(self) -> None:
        await self._execute_control_sql("BEGIN IMMEDIATE")

    async def commit(self) -> None:
        self.commit_outcome = "unknown"
        try:
            cursor = await self.connection.execute("COMMIT", ())
        except Error as e:
            # These engine responses leave the transaction open and uncommitted.
            if (
                getattr(e, "sqlite_errorcode", None)
                in {SQLITE_BUSY, SQLITE_CONSTRAINT_FOREIGNKEY}
                and self.connection.in_transaction
            ):
                self.commit_outcome = "rejected"
            raise
        self.commit_outcome = "committed"
        await cursor.close()
        await self._restore_transaction_policy()

    async def rollback(self) -> None:
        await self._execute_control_sql("ROLLBACK")
        await self._restore_transaction_policy()

    async def execute(
        self,
        sql: str,
        params: tuple[object, ...],
    ) -> SQLiteCursorAdapter:
        try:
            cursor = await self.connection.execute(sql, params)
        except IntegrityError as e:
            if self._recoverable_constraint(e):
                raise StatementConstraintError(e) from e
            raise
        return SQLiteCursorAdapter(cursor)

    async def execute_buffered_select(
        self, sql: str, params: tuple[object, ...]
    ) -> Sequence[Sequence[object]]:
        """Collect an ordinary many-row SELECT with worker-owned cursor cleanup."""
        if not isinstance(self.connection, BufferedConnection):
            cursor = await self.execute(sql, params)
            try:
                return await cursor.fetchall()
            finally:
                await cursor.close()
        try:
            return cast(
                "Sequence[Sequence[object]]",
                await self.connection.execute_fetchall(sql, params),
            )
        except BufferedExecuteConstraintError as failure:
            error = failure.original
        # Raise outside the wrapper handler, preserving the driver's own cause
        # without installing the private stage marker as exception context.
        if self._recoverable_constraint(error):
            raise StatementConstraintError(error) from error
        raise error

    async def execute_stream(
        self,
        sql: str,
        params: tuple[object, ...],
    ) -> SQLiteCursorAdapter:
        # aiosqlite's default cursor already yields rows lazily, so incremental
        # fetchmany over it streams without buffering the full result set.
        return await self.execute(sql, params)

    async def execute_raw(
        self,
        sql: str,
        params: NativeParameters,
        *,
        stream: bool = False,
    ) -> SQLiteCursorAdapter:
        """Omitted parameters remain omitted at the native connector boundary."""

        del stream
        try:
            cursor = (
                await self.connection.execute(sql)
                if params is None
                else await self.connection.execute(sql, params)
            )
        except IntegrityError as e:
            if self._recoverable_constraint(e):
                raise StatementConstraintError(e) from e
            raise
        return SQLiteCursorAdapter(cursor)

    def _recoverable_constraint(self, error: IntegrityError) -> bool:
        """A whole-transaction rollback must never be mistaken for a failed statement."""
        return self.connection.in_transaction and getattr(
            error, "sqlite_errorcode", None
        ) in {
            SQLITE_CONSTRAINT_CHECK,
            SQLITE_CONSTRAINT_FOREIGNKEY,
            SQLITE_CONSTRAINT_NOTNULL,
            SQLITE_CONSTRAINT_PRIMARYKEY,
            SQLITE_CONSTRAINT_ROWID,
            SQLITE_CONSTRAINT_UNIQUE,
        }

    async def _set_transaction_pragma(
        self,
        pragma: Literal["query_only", "read_uncommitted"],
        *,
        enabled: bool,
    ) -> None:
        """Snapshot the actual leased setting before applying a transaction override."""
        cursor = await self.connection.execute(f"PRAGMA {pragma}")
        try:
            row = await cursor.fetchone()
        finally:
            await cursor.close()
        if row is None or row[0] not in (0, 1):
            msg = f"could not determine SQLite {pragma} state"
            raise DatabaseRuntimeError(msg)
        self._previous_transaction_settings[pragma] = bool(row[0])
        await self._execute_control_sql(f"PRAGMA {pragma} = {int(enabled)}")

    async def _restore_transaction_policy(self) -> None:
        """Restore leased connection settings before it can return to the pool."""
        for pragma, enabled in self._previous_transaction_settings.items():
            await self._execute_control_sql(f"PRAGMA {pragma} = {int(enabled)}")
        self._previous_transaction_settings.clear()

    async def _execute_control_sql(self, sql: str) -> None:
        cursor = await self.connection.execute(sql, ())
        try:
            return
        finally:
            await cursor.close()


class SQLiteRuntime:
    """SQLite adapter satisfying the backend-neutral runtime seam."""

    backend_family: Literal["sqlite"] = "sqlite"

    def __init__(
        self,
        *,
        acquire_timeout: NonNegativeFloat,
        operation_timeout: NonNegativeFloat = 30.0,
        connection_pool: SQLiteConnectionPool,
        parameter_visibility: ParameterVisibility = "redacted",
        busy_retry_policy: BusyRetryPolicy = DEFAULT_BUSY_RETRY_POLICY,
    ) -> None:
        self.acquire_timeout: NonNegativeFloat = acquire_timeout
        self.operation_timeout: NonNegativeFloat = operation_timeout
        self.parameter_visibility: ParameterVisibility = parameter_visibility
        self.connection_pool: SQLiteConnectionPool = connection_pool
        self.busy_retry_policy: BusyRetryPolicy = busy_retry_policy
        self.query_codec: DialectQueryCodec = DialectQueryCodec.for_backend("sqlite")

    @staticmethod
    def classify_failure(error: Exception) -> DatabaseFailure | None:
        """Use SQLite extended codes, never constraint text or guessed SQLSTATE."""
        if not isinstance(error, Error):
            return None
        code = getattr(error, "sqlite_errorcode", None)
        code = code if type(code) is int else None
        categories: dict[int, FailureCategory] = {
            SQLITE_CONSTRAINT_PRIMARYKEY: "unique_violation",
            SQLITE_CONSTRAINT_UNIQUE: "unique_violation",
            SQLITE_CONSTRAINT_ROWID: "unique_violation",
            SQLITE_CONSTRAINT_NOTNULL: "not_null_violation",
            SQLITE_CONSTRAINT_CHECK: "check_violation",
            SQLITE_CONSTRAINT_FOREIGNKEY: "foreign_key_violation",
        }
        category = categories.get(code, "unknown") if code is not None else "unknown"
        if code == SQLITE_BUSY_SNAPSHOT:
            category = "serialization_conflict"
        elif code is not None and code & 0xFF in {SQLITE_BUSY, SQLITE_LOCKED}:
            category = "lock_conflict"
        return DatabaseFailure(
            backend="sqlite",
            category=category,
            code=code,
        )

    @property
    def read_only_file(self) -> bool:
        """Whether every physical lease uses SQLite's native read-only mode."""
        return isinstance(self.connection_pool.database_path, ReadOnlyFile)

    @property
    def telemetry(self) -> Telemetry:
        """Share one observer dispatcher across pool and runtime operations."""
        return self.connection_pool.gate.telemetry

    def pool_stats(self) -> PoolStats:
        """Expose capacity accounting without exposing the backend driver pool."""
        pool = self.connection_pool
        return pool.gate.snapshot(
            state="closed" if pool.closed else "closing" if pool.closing else "open"
        )

    async def acquire(
        self,
        acquisition_timeout: NonNegativeFloat,
    ) -> SQLiteConnectionAdapter:
        connection = await self.connection_pool.acquire(acquisition_timeout)
        return SQLiteConnectionAdapter(connection, retry_policy=self.busy_retry_policy)

    async def release(self, connection: object) -> None:
        if not isinstance(connection, SQLiteConnectionAdapter):
            msg = "SQLite runtime cannot release a foreign connection"
            raise DatabaseRuntimeError(msg)
        with anyio.CancelScope(shield=True):
            await self.connection_pool.release(connection.connection)

    async def discard(self, connection: object) -> None:
        """Physically close a connection whose driver state is uncertain."""

        if not isinstance(connection, SQLiteConnectionAdapter):
            msg = "SQLite runtime cannot discard a foreign connection"
            raise DatabaseRuntimeError(msg)
        with anyio.CancelScope(shield=True):
            await self.connection_pool.discard(connection.connection)

    async def close(self, close_timeout: NonNegativeFloat) -> None:
        with anyio.CancelScope(shield=True):
            await self.connection_pool.close(close_timeout)

    def check_accepting_work(self) -> None:
        self.connection_pool.check_accepting_work()

    def validate_migrations(self, migrations: MigrationPlan) -> None:
        """Reject invalid SQLite bodies before any pool acquisition."""

        validate_sqlite_migrations(migrations)

    async def _settle_schema_connection(  # noqa: C901 - retain lease ownership across native cancellation
        self,
        connection: Connection,
        *,
        reusable: bool,
        rollback_pending: bool = False,
    ) -> None:
        """Return only a transaction-clean schema connection to the pool."""

        async def finish() -> BaseException | None:
            """Settle the lease independently of caller cancellation."""
            # Native cancellation bypasses AnyIO shielding. The worker retains
            # the lease until rollback and return/discard have both settled.
            try:
                discard = False
                with anyio.CancelScope(shield=True):
                    # A cancelled verification can leave BEGIN queued behind
                    # worker activity even when the current snapshot says idle.
                    if rollback_pending or connection.in_transaction:
                        try:
                            await connection.rollback()
                        except Exception:
                            discard = True
                    if discard or not reusable or connection.in_transaction:
                        await self.connection_pool.discard(connection)
                    else:
                        await self.connection_pool.release(connection)
            except BaseException as e:
                return e
            return None

        cleanup = asyncio.create_task(finish())
        cancellation: asyncio.CancelledError | None = None
        cleanup_error: BaseException | None = None
        with anyio.CancelScope(shield=True):
            while True:
                try:
                    cleanup_error = await asyncio.shield(cleanup)
                    break
                except asyncio.CancelledError as e:
                    if cleanup.cancelled():
                        raise
                    cancellation = e
        if cancellation is not None:
            raise cancellation
        if cleanup_error is not None:
            raise cleanup_error
        await checkpoint()

    async def apply_migrations(
        self,
        migrations: MigrationPlan,
        *,
        adopt_legacy: bool = False,
    ) -> MigrationResult:
        """Apply pending migrations on a pooled connection (ADR 0007)."""

        if self.read_only_file:
            msg = "cannot migrate a read-only SQLite file"
            raise DatabaseRuntimeError(msg)
        connection = await self.connection_pool.acquire(self.acquire_timeout)
        connection_state = SQLiteMigrationConnectionState()
        try:
            return await apply_sqlite_migrations(
                connection,
                connection_state,
                migrations,
                adopt_legacy=adopt_legacy,
                busy_retry_policy=self.busy_retry_policy,
            )
        finally:
            await self._settle_schema_connection(
                connection, reusable=connection_state.reusable
            )

    async def verify_migrations(
        self, migrations: MigrationPlan, *, minimum_applied: int | None = None
    ) -> MigrationStatus:
        """Read and compare Migration History without changing it."""

        connection = await self.connection_pool.acquire(self.acquire_timeout)
        connection_state = SQLiteMigrationConnectionState()
        try:
            return await verify_sqlite_migrations(
                connection,
                connection_state,
                migrations,
                minimum_applied=minimum_applied,
            )
        finally:
            await self._settle_schema_connection(
                connection, reusable=connection_state.reusable
            )

    async def verify_schema(
        self,
        models: Sequence[type[Table[Any]]],
        schema_policy: SchemaPolicy,
    ) -> SchemaVerificationResult:
        """Verify the live schema against models on a pooled connection."""

        connection = await self.connection_pool.acquire(self.acquire_timeout)
        try:
            result = await verify_sqlite_schema(connection, models, schema_policy)
        except BaseException:
            await self._settle_schema_connection(
                connection, reusable=True, rollback_pending=True
            )
            raise
        else:
            await self._settle_schema_connection(connection, reusable=True)
            return result


async def initialize_runtime(config: Config | ReadOnlyConfig) -> SQLiteRuntime:
    """Open SQLite connectivity and a connection pool; do no schema work.

    Initialization is connect-only (ADR 0007): it proves it can open and use a
    connection and returns a live runtime. Migrations and verification are
    explicit verbs on the Database.
    """

    if isinstance(config, ReadOnlyConfig):
        path = Path(config.database)
        if not path.is_absolute():
            path = await asyncio.to_thread(path.absolute)
        database_path = ReadOnlyFile(path)
        retry_policy = DEFAULT_BUSY_RETRY_POLICY
        durability: Literal["normal", "full"] = "normal"  # Unused for readers.
    else:
        database_path = normalize_sqlite_database(config.database)
        retry_policy = BusyRetryPolicy(
            max_retries=config.busy_max_retries,
            base_backoff=config.busy_base_backoff,
            max_backoff=config.busy_max_backoff,
        )
        durability = config.durability
    logger.debug("sqlite connection opening")
    connection = await open_sqlite_connection(database_path, durability=durability)
    return SQLiteRuntime(
        acquire_timeout=config.acquire_timeout,
        operation_timeout=config.operation_timeout,
        connection_pool=SQLiteConnectionPool(
            database_path=database_path,
            initial_connection=connection,
            durability=durability,
            pool_size=config.pool_size,
        ),
        parameter_visibility=config.parameter_visibility,
        busy_retry_policy=retry_policy,
    )


__all__ = [
    "SQLiteConnectionAdapter",
    "SQLiteCursorAdapter",
    "SQLiteRuntime",
    "initialize_runtime",
]
