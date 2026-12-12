"""Explicit target preparation and execution for experimental migration packages."""

import asyncio
import hashlib
import json
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import TracebackType
from typing import Any, Literal
lazy import sqlite3
lazy from dataclasses import replace

import anyio
lazy import aiomysql
lazy import aiosqlite

from snekql.errors import (
    DatabaseOperationTimeoutError,
    DatabaseRuntimeError,
    MigrationLockError,
    MigrationLockTimeoutError,
    PoolTimeoutError,
    SchemaError,
)
from snekql.experimental._migration_checks import removed_check_obstacle
from snekql.experimental._migration_indexes import removed_indexes
from snekql.experimental._migration_mariadb import (
    MariaDBIndex,
    mariadb_check_obstacle,
    mariadb_declaration_obstacle,
    mariadb_declared_auto_increment,
    mariadb_declared_collation,
    mariadb_declared_foreign_keys,
    mariadb_declared_generation,
    mariadb_declared_indexes,
    mariadb_declared_invisible,
    mariadb_declared_json_columns,
    mariadb_declared_null_default,
    mariadb_declared_on_update,
    mariadb_declared_primary_key,
    mariadb_default_obstacle,
    mariadb_engine_obstacle,
    mariadb_extra_words,
    mariadb_foreign_key_obstacle,
    mariadb_json_check_columns,
    mariadb_observed_generation,
    mariadb_observed_on_update,
    mariadb_storage_type_matches,
    mariadb_table_engine,
    validate_mariadb_declarations,
)
from snekql.experimental._migration_package import read_document
from snekql.experimental._migration_prepare import (
    ExecutionStep,
    prepare_steps,
    validate_adopted,
    validate_completed,
    validate_preserved,
)
from snekql.experimental._migration_reconcile import matches_contraction
from snekql.experimental._migration_sql import (
    ascii_lower,
    tokens,
    without_auto_increment_counter,
)
from snekql.experimental.migrations import (
    AddCheck,
    CreateTable,
    DropIndex,
    Package,
    PackageError,
    TableState,
    _canonical,
    _digest,
    _Value,
)
from snekql.mariadb.config import Config as MariaDBConfig
from snekql.mariadb.identifiers import quote_identifier
from snekql.sqlite.config import Config as SQLiteConfig
lazy from snekql._settings import ConnectionSetting, apply_connection_settings
lazy from snekql.mariadb._pool import connect_owned
lazy from snekql.mariadb.settings import (
    _INNODB_STRICT_MODE_SETTING,
    _UTC_TIME_ZONE_SETTING,
    MARIADB_SESSION_SETTINGS,
    verify_mariadb_version,
)
lazy from snekql.sqlite.settings import (
    SQLITE_CONNECTION_SETTINGS,
    _sqlite_synchronous_setting,
)

logger = logging.getLogger(__name__)

_sqlite_opening_closes: set[asyncio.Task[None]] = set()
"""Own abandoned openings until their eventual connection has physically closed."""


async def _join_physical_close(task: asyncio.Task[None], seconds: float) -> None:
    """Observe this owned close under a fresh budget without cancelling its producer."""
    try:
        with anyio.fail_after(seconds):
            await asyncio.shield(task)
    except TimeoutError as error:
        operation = "migration close"
        raise DatabaseOperationTimeoutError(operation, seconds) from error


async def _close_sqlite_opening(opening: asyncio.Future[aiosqlite.Connection]) -> None:
    """Do not cancel the driver or close before its pending open produced a handle."""
    try:
        connection = await opening
    except Exception:
        logger.debug("abandoned migration SQLite opening failed", exc_info=True)
        return
    await connection.close()


def _sqlite_opening_closed(task: asyncio.Task[None]) -> None:
    """Observe detached cleanup, including shutdown that interrupts physical disposal."""
    _sqlite_opening_closes.discard(task)
    try:
        task.result()
    except BaseException:
        logger.warning("migration SQLite opening cleanup failed", exc_info=True)


def _abandon_sqlite_opening(
    opening: asyncio.Future[aiosqlite.Connection],
) -> asyncio.Task[None]:
    """Transfer ownership rather than queue close against a still-unopened driver."""
    task = asyncio.create_task(_close_sqlite_opening(opening))
    _sqlite_opening_closes.add(task)
    task.add_done_callback(_sqlite_opening_closed)
    return task


async def _open_sqlite(
    config: SQLiteConfig, lifetime: Connection
) -> aiosqlite.Connection:
    """Bound caller acquisition without cancelling the worker's pending physical open."""
    opening = asyncio.ensure_future(
        aiosqlite.connect(
            str(config.database),
            isolation_level=None,
            timeout=config.acquire_timeout,
        )
    )
    try:
        with anyio.fail_after(config.acquire_timeout):
            return await asyncio.shield(opening)
    except TimeoutError as error:
        lifetime._cleanup = _abandon_sqlite_opening(opening)  # noqa: SLF001 - module owns opening handoff
        msg = "timed out opening migration connection"
        raise PoolTimeoutError(msg) from error
    except anyio.get_cancelled_exc_class():
        lifetime._cleanup = _abandon_sqlite_opening(opening)  # noqa: SLF001 - module owns opening handoff
        raise


_HISTORY = "snekql_experimental_migrations"
_MARIADB_NO_SUCH_TABLE = 1146
_MARIADB_UNKNOWN_COLUMN = 1054
_PREPARED_VERSION = 1
_EXECUTION_EPOCH: Literal[1] = 1


def _require_execution_epoch(value: object) -> None:
    """Refuse incompatible interpretation before observation or execution."""
    if type(value) is not int or value != _EXECUTION_EPOCH:
        msg = "unsupported prepared execution epoch; retain original evidence; no automatic conversion"
        raise PackageError(msg)


class Reconciliation(_Value):
    """Durable acceptance of a structural postcondition, not an execution receipt."""

    step: int
    reason: str
    before_digest: str
    after_digest: str
    before_catalog: tuple[tuple[str, str, str], ...]
    after_catalog: tuple[tuple[str, str, str], ...]
    rendering_profile: tuple[str, ...]


class Progress(_Value):
    """Acknowledged progress, with structural acceptances distinguished from receipts."""

    revision: str
    digest: str
    phase: Literal["complete", "uncertain"]
    acknowledged_steps: int
    total_steps: int
    reconciliations: tuple[Reconciliation, ...] = ()


class Prepared(_Value):
    """Inspectable execution package bound to a target catalog observation."""

    execution_epoch: Literal[1]
    package: Package
    target_id: str
    catalog_digest: str
    steps: tuple[ExecutionStep, ...]
    preserve_unmanaged: bool = False

    def dump(self) -> str:
        """Export original sensitive execution evidence; the caller owns durable storage.

        The envelope versions persistence separately from execution interpretation.
        Digests detect changes, not malicious publishers. No target IO occurs.
        """
        _require_execution_epoch(self.execution_epoch)
        body = {"version": _PREPARED_VERSION, "prepared": self.model_dump(mode="json")}
        text = (
            json.dumps(
                body | {"digest": _digest(body)},
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
            )
            + "\n"
        )
        try:
            read_document(text, subject="prepared plan")
        except ValueError as error:
            raise PackageError(str(error)) from error
        return text

    @classmethod
    def load(cls, text: str) -> Prepared:
        """Validate retained evidence without connecting or re-lowering its steps.

        Raw unversioned Pydantic JSON is not this persistence contract. Loading
        still validates the nested package with its current supported reader.
        """
        try:
            value = read_document(text, subject="prepared plan")
            if not isinstance(value, dict) or set(value) != {
                "version",
                "prepared",
                "digest",
            }:
                msg = "prepared plan requires an explicit versioned integrity envelope"
                raise PackageError(msg)
            if (
                type(value["version"]) is not int
                or value["version"] != _PREPARED_VERSION
            ):
                msg = "unsupported prepared plan version; no automatic conversion"
                raise PackageError(msg)
            payload = value["prepared"]
            if not isinstance(payload, dict):
                msg = "invalid prepared plan payload"
                raise PackageError(msg)
            _require_execution_epoch(payload.get("execution_epoch"))
            body = {"version": value["version"], "prepared": payload}
            if value["digest"] != _digest(body):
                msg = "prepared plan integrity mismatch"
                raise PackageError(msg)
            Package.load(
                json.dumps(
                    payload.get("package"), ensure_ascii=False, separators=(",", ":")
                )
            )
            prepared = cls.model_validate(payload)
            if _digest(prepared.model_dump(mode="json")) != _digest(payload):
                msg = "prepared plan fields require their original explicit representation"
                raise PackageError(msg)
        except ValueError as error:
            msg = f"invalid or unsupported prepared plan: {error}"
            raise PackageError(msg) from error
        else:
            return prepared

    @property
    def statements(self) -> tuple[str, ...]:
        """Return frozen SQL in execution order."""
        return tuple(sql for step in self.steps for sql in step.statements)


class Recovery(_Value):
    """Inspectable evidence, not permission to guess whether uncertain work ran."""

    prepared: Prepared
    acknowledged_steps: int
    catalog_digest: str
    disposition: Literal[
        "retry_remaining", "finish", "ambiguous", "reconcile_structural"
    ]
    explanation: str
    before_catalog: tuple[tuple[str, str, str], ...]
    observed_catalog: tuple[tuple[str, str, str], ...]
    before_profile: tuple[str, ...]
    observed_profile: tuple[str, ...]


class Target:
    """An explicitly opened migration connection; never initialized implicitly.

    Connections are local to this context; prepared plans bind an observed target
    identity. SQLite applies a package atomically. MariaDB uses durable evidence
    and explicit recovery, not automatic replay.
    """

    def __init__(self, connection: Any, config: SQLiteConfig | MariaDBConfig) -> None:
        self._connection = connection
        self._config = config
        self._guard = anyio.Lock()
        self._closed = False
        self._closing = False
        self._close_task: asyncio.Task[None] | None = None
        self._sqlite = isinstance(config, SQLiteConfig)
        identity = (
            (
                "sqlite",
                str(config.database),
                secrets.token_hex(16) if str(config.database) == ":memory:" else None,
            )
            if isinstance(config, SQLiteConfig)
            else (
                "mariadb",
                str(config.database),
                str(config.unix_socket),
                config.host,
                config.port,
            )
        )
        self._target_id = _digest(identity)
        self._lock_name = (
            "snekql-exp:"
            + hashlib.sha256(str(config.database).encode()).hexdigest()[:40]
        )

    @asynccontextmanager
    async def _admitted(self) -> AsyncIterator[None]:
        """Bound only this caller's guard wait; do not disturb the active owner."""
        self._require_accepting()
        try:
            with anyio.fail_after(self._config.acquire_timeout):
                await self._guard.acquire()
        except TimeoutError as error:
            msg = "timed out acquiring migration target guard"
            raise PoolTimeoutError(msg) from error
        try:
            self._require_accepting()
            yield
        finally:
            self._guard.release()

    def _require_accepting(self) -> None:
        """Refuse new public work while an existing owner drains for context exit."""
        self._require_open()
        if self._closing:
            msg = "migration target is closing"
            raise PackageError(msg)

    async def _io[T](self, operation: str, call: Callable[[], Awaitable[T]]) -> T:
        """Give driver/control operations fresh budgets; abandon unsafe sessions."""
        self._require_open()
        try:
            with anyio.fail_after(self._config.operation_timeout):
                return await call()
        except TimeoutError as error:
            self._discard()
            raise DatabaseOperationTimeoutError(
                operation, self._config.operation_timeout
            ) from error
        except anyio.get_cancelled_exc_class():
            self._discard()
            raise

    def _discard(self) -> None:
        """Stop admitting work immediately; physical SQLite close may finish later."""
        self._closed = True
        if self._sqlite:
            self._start_close(interrupt=True)
        else:
            self._connection.close()

    def _start_close(self, *, interrupt: bool) -> asyncio.Task[None]:
        """Retain one owned SQLite close even after its caller has stopped waiting."""
        if self._close_task is None:
            self._close_task = asyncio.create_task(
                self._physical_close(interrupt=interrupt)
            )
            self._close_task.add_done_callback(self._close_finished)
        return self._close_task

    async def _physical_close(self, *, interrupt: bool) -> None:
        """Own the queued close independently of the interrupted operation's caller."""
        if interrupt:
            try:
                await self._connection.interrupt()
            except Exception:
                logger.warning("migration SQLite interrupt failed", exc_info=True)
        await self._connection.close()

    @staticmethod
    def _close_finished(task: asyncio.Task[None]) -> None:
        """Observe detached cleanup failures without claiming physical disposal."""
        try:
            task.result()
        except BaseException:
            logger.warning("migration SQLite physical close failed", exc_info=True)

    async def _close(self) -> None:
        """Drain this lifetime's owner/known cleanup, never unsafe policy SQL."""
        if self._closed:
            if self._close_task is not None:
                await _join_physical_close(
                    self._close_task, self._config.operation_timeout
                )
            return
        self._closing = True
        try:
            with anyio.fail_after(self._config.acquire_timeout):
                await self._guard.acquire()
        except TimeoutError as error:
            self._discard()
            msg = "timed out acquiring migration target shutdown guard"
            raise PoolTimeoutError(msg) from error
        except BaseException:
            self._discard()
            raise
        try:
            # The active owner may have discarded the connection while we waited.
            if self._closed:  # ty: ignore[redundant-condition-strict]
                if self._close_task is not None:
                    await _join_physical_close(
                        self._close_task, self._config.operation_timeout
                    )
                return
            self._closed = True
            if not self._sqlite:
                self._connection.close()
                return
            await _join_physical_close(
                self._start_close(interrupt=False), self._config.operation_timeout
            )
        finally:
            self._guard.release()

    async def _query(
        self, sql: str, params: tuple[object, ...] = ()
    ) -> list[tuple[Any, ...]]:
        cursor = await self._io("migration cursor", self._connection.cursor)
        failed = False
        try:
            await self._io(
                "migration execute",
                lambda: cursor.execute(sql, params if self._sqlite else params or None),
            )
            return [
                tuple(row) for row in await self._io("migration fetch", cursor.fetchall)
            ]
        except BaseException:
            failed = True
            raise
        finally:
            if not self._closed:
                with anyio.CancelScope(shield=True):
                    try:
                        await self._io("migration cursor close", cursor.close)
                    except BaseException:
                        self._discard()
                        if not failed:
                            raise
                        logger.warning("migration cursor cleanup failed", exc_info=True)

    def _require_open(self) -> None:
        if self._closed:
            msg = "migration target is closed"
            raise PackageError(msg)

    async def _require_metadata_coverage(self) -> None:
        """Require known full metadata authority, not privilege-filtered negative facts."""
        if await self._query("SELECT @@GLOBAL.skip_grant_tables") == [(1,)]:
            # Actual server grant bypass exposes all metadata, not an inferred role.
            return
        principal = (await self._query("SELECT CURRENT_USER()"))[0][0]
        if not isinstance(principal, str) or "@" not in principal:
            msg = "cannot identify MariaDB migration metadata authority"
            raise DatabaseRuntimeError(msg)
        user, _, host = principal.rpartition("@")
        grantee = f"'{user}'@'{host}'"
        grants = await self._query(
            "SELECT PRIVILEGE_TYPE FROM information_schema.USER_PRIVILEGES "
            "WHERE BINARY GRANTEE=BINARY %s UNION "
            "SELECT PRIVILEGE_TYPE FROM information_schema.SCHEMA_PRIVILEGES "
            "WHERE BINARY GRANTEE=BINARY %s "
            "AND BINARY TABLE_SCHEMA=BINARY DATABASE()",
            (grantee, grantee),
        )
        missing = {"SELECT", "SHOW VIEW", "TRIGGER", "EXECUTE"} - {
            row[0] for row in grants
        }
        if missing:
            msg = (
                "MariaDB migration metadata coverage requires direct global or "
                "exact-database grants for "
                + ", ".join(sorted(missing))
                + "; role/table/column grants alone are not supported"
            )
            raise DatabaseRuntimeError(msg)

    async def _catalog(self) -> list[tuple[Any, ...]]:
        if not self._sqlite:
            objects = await self._query("SHOW FULL TABLES")
            mode = (await self._query("SELECT @@SESSION.sql_mode"))[0][0]
            observed = []
            for name, kind in objects:
                if name == _HISTORY:
                    continue
                sql = (
                    await self._query("SHOW CREATE TABLE " + quote_identifier(name))
                )[0][1]
                if kind == "BASE TABLE":
                    try:
                        sql = without_auto_increment_counter(
                            sql,
                            backslash_escapes="NO_BACKSLASH_ESCAPES"
                            not in mode.split(","),
                        )
                    except SchemaError as error:
                        msg = f"unsupported MariaDB catalog metadata for {name!r}: {error}; cannot verify schema or recover from this rendering; committed MariaDB effects may remain"
                        raise PackageError(msg) from error
                observed.append((kind, name, sql))
            return sorted(observed)
        return await self._query(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema "
            "WHERE name NOT GLOB 'sqlite_*' AND name != ? ORDER BY type,name",
            (_HISTORY,),
        )

    async def _rendering_profile(self) -> tuple[str, ...]:
        if self._sqlite:
            return ()
        row = (
            await self._query(
                "SELECT VERSION(),@@SESSION.sql_mode,@@SESSION.sql_quote_show_create"
            )
        )[0]
        return tuple(str(value) for value in row)

    async def _record_observation(self, catalog: list[tuple[Any, ...]]) -> str:
        return _canonical(
            {"catalog": catalog, "profile": await self._rendering_profile()}
        )

    async def _history(self) -> list[tuple[Any, ...]]:
        if self._sqlite:
            exists = await self._query(
                "SELECT name FROM sqlite_schema WHERE name=?", (_HISTORY,)
            )
        else:
            exists = await self._query(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
                (_HISTORY,),
            )
        if not exists:
            return []
        if self._sqlite:
            columns = {
                row[1]
                for row in await self._query(
                    "PRAGMA table_info(`snekql_experimental_migrations`)"
                )
            }
        else:
            columns = {
                row[0]
                for row in await self._query(
                    "SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",
                    (_HISTORY,),
                )
            }
        expected = {
            "digest",
            "revision",
            "predecessor",
            "phase",
            "catalog",
            "acknowledged",
            "total",
            "state",
            "plan",
            "observation",
            "reconciliations",
        }
        if columns != expected:
            msg = "unsupported experimental ledger layout; no automatic conversion is available"
            raise PackageError(msg)
        return await self._query(
            "SELECT digest,revision,predecessor,phase,catalog,acknowledged,total,state,plan,observation,reconciliations FROM `snekql_experimental_migrations`"
        )

    async def status(self) -> tuple[Progress, ...]:
        """Read execution evidence without requiring an executable next package."""
        async with self._admitted():
            self._require_open()
            return tuple(
                Progress(
                    revision=row[1],
                    digest=row[0],
                    phase="complete" if row[3] == "complete" else "uncertain",
                    acknowledged_steps=row[5],
                    total_steps=row[6],
                    reconciliations=tuple(
                        Reconciliation.model_validate(item)
                        for item in json.loads(row[10])
                    ),
                )
                for row in await self._history()
            )

    async def prepare(
        self,
        package: Package,
        *,
        schema_writers_excluded: bool = False,
        preserve_unmanaged: bool = False,
    ) -> Prepared:
        """Observe without creating history or modifying the target schema."""
        async with self._admitted():
            self._require_open()
            Package.load(package.dump())
            if not self._sqlite and not schema_writers_excluded:
                msg = "MariaDB preparation requires caller exclusion of other schema writers"
                raise PackageError(msg)
            if package.target.backend != self._config.backend_family:
                msg = "package backend differs from target"
                raise PackageError(msg)
            objects = await self._catalog()
            catalog = _digest(objects)
            rows = await self._history()
            already_applied = self._check_history(package, rows)
            if preserve_unmanaged and not already_applied:
                if not self._sqlite:
                    msg_0 = "preservation review currently supports SQLite only"
                    raise PackageError(msg_0)
                validate_preserved(package, objects)
            else:
                self._check_catalog_history(rows, catalog)
            if not already_applied:
                await self._index_removal_environment(package)
                await self._check_addition_environment(package)
                await self._check_removal_authority(package)
                validate_adopted(package, objects)
                names = {row[1] for row in objects}
                conflicts = [
                    operation.table.name
                    for operation in package.draft.operations
                    if isinstance(operation, CreateTable)
                    and operation.table.name in names
                ]
                if conflicts:
                    msg = f"existing objects require explicit adoption: {conflicts}"
                    raise PackageError(msg)
            return Prepared(
                execution_epoch=package.execution_epoch,
                package=package,
                target_id=self._target_id,
                catalog_digest=catalog,
                steps=()
                if already_applied
                else prepare_steps(
                    package, objects, execution_epoch=package.execution_epoch
                ),
                preserve_unmanaged=preserve_unmanaged,
            )

    @staticmethod
    def _check_history(package: Package, rows: list[tuple[Any, ...]]) -> bool:
        """Validate linear ancestry and reject ambiguous progress, even on retries."""
        applied = False
        for digest, revision, _, phase, *_rest in rows:
            if phase != "complete":
                msg = f"uncertain progress for revision {revision!r}; inspect before recovery"
                raise PackageError(msg)
            if revision == package.draft.revision:
                if digest != package.digest:
                    msg = "applied revision execution identity changed"
                    raise PackageError(msg)
                applied = True
        if applied:
            return True
        predecessors = {row[2] for row in rows}
        heads = [row[0] for row in rows if row[0] not in predecessors]
        expected = [package.draft.predecessor] if package.draft.predecessor else []
        if heads != expected:
            msg = "package predecessor does not match target history head"
            raise PackageError(msg)
        prior = next((row for row in rows if row[0] == package.draft.predecessor), None)
        if (prior is None and package.draft.before.tables) or (
            prior is not None
            and prior[7] != _digest(package.draft.before.model_dump(mode="json"))
        ):
            msg = "before state does not match the recorded predecessor contract"
            raise PackageError(msg)
        return False

    @staticmethod
    def _check_catalog_history(rows: list[tuple[Any, ...]], catalog: str) -> None:
        predecessors = {row[2] for row in rows}
        heads = [row for row in rows if row[0] not in predecessors]
        if heads and heads[0][4] != catalog:
            msg = "catalog differs from the last accepted execution; adoption/reconciliation required"
            raise PackageError(msg)

    async def _begin(self) -> None:
        if self._sqlite:
            try:
                await self._query("BEGIN IMMEDIATE")
            except aiosqlite.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
                msg = "timed out acquiring migration SQLite writer lock"
                raise MigrationLockTimeoutError(msg) from error
        else:
            acquired = await self._query(
                "SELECT GET_LOCK(%s,%s)",
                (self._lock_name, self._config.acquire_timeout),
            )
            if acquired == [(0,)]:
                msg = "timed out acquiring migration advisory lock"
                raise MigrationLockTimeoutError(msg)
            if acquired != [(1,)]:
                msg = "could not acquire migration advisory lock"
                raise PackageError(msg)

    async def _execute_package(
        self, prepared: Prepared, *, start: int | None = None
    ) -> None:
        package = prepared.package
        validate_mariadb_declarations(package.target)
        first = start or 0
        if first < len(prepared.steps):
            await self._check_required(prepared.steps[first])
        if start is None:
            await self._start_package(prepared)
        marker = "?" if self._sqlite else "%s"
        for index, step in enumerate(prepared.steps[first:], start=first + 1):
            await self._check_addition_environment(package)
            await self._check_removal_authority(package, step=index - 1)
            if step.transactional and not self._sqlite:
                if await self._transactional_obstacles():
                    msg = "transactional data changes require InnoDB tables without triggers or stored routines"
                    raise PackageError(msg)
                await self._io("migration begin", self._connection.begin)
            await self._execute_step(step)
            observation = await self._catalog()
            await self._query(
                "UPDATE `snekql_experimental_migrations` SET acknowledged="  # noqa: S608 - fixed placeholders or quoted identifiers
                + marker
                + ", catalog="
                + marker
                + ", observation="
                + marker
                + " WHERE digest="
                + marker,
                (
                    index,
                    _digest(observation),
                    await self._record_observation(observation),
                    package.digest,
                ),
            )
            if step.transactional and not self._sqlite:
                await self._io("migration commit", self._connection.commit)
        if (
            self._sqlite
            and any(step.rebuild for step in prepared.steps)
            and await self._query("PRAGMA foreign_key_check")
        ):
            msg_0 = "rebuild failed foreign-key validation; completion not recorded"
            raise PackageError(msg_0)
        await self._check_addition_environment(package)
        completed_catalog = await self._catalog()
        if self._sqlite:
            validate_completed(package, completed_catalog)
        elif obstacle := await self._mariadb_presence_obstacle(
            package, completed_catalog
        ):
            raise PackageError(obstacle)
        await self._query(
            "UPDATE `snekql_experimental_migrations` SET phase='complete', catalog="  # noqa: S608 - fixed placeholders or quoted identifiers
            + marker
            + " WHERE digest="
            + marker,
            (_digest(completed_catalog), package.digest),
        )
        await self._io("migration commit", self._connection.commit)

    async def _check_removal_authority(
        self, package: Package, *, step: int | None = None
    ) -> None:
        """Disambiguate native DROP CONSTRAINT before it can remove an implicit FK."""
        if self._sqlite:
            return
        changes = (
            package.contractions
            if step is None
            else package.contractions[step : step + 1]
        )
        for change in changes:
            if change is None:
                continue
            for name in change.removed_checks:
                rows = await self._query(
                    "SELECT CONSTRAINT_TYPE FROM information_schema.TABLE_CONSTRAINTS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND CONSTRAINT_NAME=%s",
                    (change.before.name, name),
                )
                # A declaration may be created by an earlier package step. Its
                # actual namespace must be checked again immediately before DROP.
                if not rows and step is None:
                    continue
                if rows != [("CHECK",)]:
                    msg = "CHECK removal requires an unambiguous native CHECK name; an implicit FK/other constraint or unavailable metadata requires an explicit adapter"
                    raise PackageError(msg)

    async def _check_addition_environment(self, package: Package) -> None:
        """Require engine CHECK validation without changing the caller's session policy."""
        if not any(isinstance(op, AddCheck) for op in package.draft.operations):
            return
        sql = (
            "PRAGMA ignore_check_constraints"
            if self._sqlite
            else "SELECT @@SESSION.check_constraint_checks"
        )
        expected = [(0,)] if self._sqlite else [(1,)]
        if await self._query(sql) != expected:
            msg = "CHECK addition requires enabled engine constraint checking; no implicit session policy change"
            raise PackageError(msg)

    async def _index_removal_environment(self, package: Package) -> None:
        """Keep engine FK protection and refuse opaque application programs for DROP."""
        if self._sqlite or not any(
            isinstance(op, DropIndex) for op in package.draft.operations
        ):
            return
        checks = await self._query("SELECT @@SESSION.foreign_key_checks")
        triggers = await self._query("SHOW TRIGGERS")
        routines = await self._query(
            "SELECT ROUTINE_NAME FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()"
        )
        if checks != [(1,)] or any(row[2] != _HISTORY for row in triggers) or routines:
            msg = "index removal requires foreign_key_checks=1 and no opaque application triggers/routines; explicit adapter required"
            raise PackageError(msg)

    async def _removed_index_obstacle(
        self, package: Package, catalog: list[tuple[Any, ...]]
    ) -> str | None:
        """Prove negative index claims for completion and recovery finish alike."""
        for owner, name in removed_indexes(package):
            present = any(
                kind == "BASE TABLE" and ascii_lower(table) == ascii_lower(owner)
                for kind, table, _ in catalog
            )
            if not present or any(
                ascii_lower(row[2]) == ascii_lower(name)
                for row in await self._query(
                    "SHOW INDEX FROM " + quote_identifier(owner)
                )
            ):
                return f"removed index postcondition failed: {owner!r}.{name!r} remains or its owner is unavailable; committed MariaDB effects may remain"
        return None

    async def _mariadb_presence_obstacle(
        self, package: Package, catalog: list[tuple[Any, ...]]
    ) -> str | None:
        """Explain a managed table or column that cannot resolve on this server."""
        await self._index_removal_environment(package)
        obstacle = await self._removed_index_obstacle(package, catalog)
        if check_obstacle := removed_check_obstacle(package, catalog):
            obstacle = check_obstacle + "; committed MariaDB effects may remain"
        if obstacle or not package.target.tables:
            return obstacle
        mode = (await self._query("SELECT @@SESSION.sql_mode"))[0][0]
        definitions = {sql for kind, _, sql in catalog if kind == "BASE TABLE"}
        for table in package.target.tables:
            try:
                resolved = await self._query(
                    "SHOW CREATE TABLE " + quote_identifier(table.name)
                )
            except aiomysql.ProgrammingError as error:
                if error.args[:1] != (_MARIADB_NO_SUCH_TABLE,):
                    raise
                return f"managed table postcondition failed: {table.name!r} is missing; committed MariaDB effects may remain"
            # SHOW's name column may echo the requested spelling. Its definition
            # uses the server-resolved physical name, including case-folding modes.
            if (
                len(resolved) != 1
                or without_auto_increment_counter(
                    resolved[0][1],
                    backslash_escapes="NO_BACKSLASH_ESCAPES" not in mode.split(","),
                )
                not in definitions
            ):
                return f"managed table postcondition failed: {table.name!r} is not an observed base table; committed MariaDB effects may remain"
            if obstacle := (
                mariadb_engine_obstacle(
                    table,
                    resolved[0][1],
                    backslash_escapes="NO_BACKSLASH_ESCAPES" not in mode.split(","),
                )
                or mariadb_foreign_key_obstacle(
                    table,
                    resolved[0][1],
                    backslash_escapes="NO_BACKSLASH_ESCAPES" not in mode.split(","),
                )
                or await self._mariadb_reference_obstacle(
                    table,
                    definitions,
                    backslash_escapes="NO_BACKSLASH_ESCAPES" not in mode.split(","),
                )
            ):
                return obstacle
            checks = (
                mariadb_json_check_columns(
                    resolved[0][1],
                    backslash_escapes="NO_BACKSLASH_ESCAPES" not in mode.split(","),
                )
                if mariadb_declared_json_columns(table)
                else ()
            )
            if obstacle := await self._mariadb_column_obstacle(
                table,
                json_checks=checks,
                observed_definition=resolved[0][1],
                backslash_escapes="NO_BACKSLASH_ESCAPES" not in mode.split(","),
            ):
                return obstacle
        return None

    async def _mariadb_reference_obstacle(
        self, table: TableState, definitions: set[str], *, backslash_escapes: bool
    ) -> str | None:
        """Resolve referenced InnoDB base tables without acquiring ownership of them."""
        for key in mariadb_declared_foreign_keys(table):
            try:
                resolved = await self._query(
                    "SHOW CREATE TABLE " + quote_identifier(key.target)
                )
            except (aiomysql.ProgrammingError, aiomysql.OperationalError) as error:
                if error.args[:1] != (_MARIADB_NO_SUCH_TABLE,):
                    raise
                return f"managed table postcondition failed: {table.name!r} referenced table {key.target!r} is missing; committed MariaDB effects may remain"
            if (
                len(resolved) != 1
                or without_auto_increment_counter(
                    resolved[0][1], backslash_escapes=backslash_escapes
                )
                not in definitions
            ):
                return f"managed table postcondition failed: {table.name!r} referenced table {key.target!r} is not an observed base table; committed MariaDB effects may remain"
            try:
                engine = mariadb_table_engine(
                    resolved[0][1], backslash_escapes=backslash_escapes
                )
            except PackageError as error:
                return f"managed table postcondition failed: {table.name!r} referenced table {key.target!r} has unsupported engine metadata: {error}; committed MariaDB effects may remain"
            if engine != "innodb":
                return f"managed table postcondition failed: {table.name!r} referenced table {key.target!r} does not prove InnoDB storage; committed MariaDB effects may remain"
        return None

    async def _mariadb_column_obstacle(
        self,
        table: TableState,
        *,
        json_checks: tuple[str, ...] = (),
        observed_definition: str,
        backslash_escapes: bool,
    ) -> str | None:
        """Bind physical metadata by server-resolved names, then check recorded facts."""
        primary = mariadb_declared_primary_key(table)
        indexes = mariadb_declared_indexes(table)
        index_columns = tuple(name for index in indexes for name in index.columns)
        names = (
            tuple(column.name for column in table.columns)
            + primary
            + json_checks
            + index_columns
        )
        if not names:
            return mariadb_check_obstacle(
                table, observed_definition, ()
            ) or await self._mariadb_primary_key_obstacle(table, ())
        observed = await self._query(
            "SHOW FULL COLUMNS FROM " + quote_identifier(table.name)
        )
        if not observed or any(row[3] not in {"YES", "NO"} for row in observed):
            return f"managed column postcondition failed: {table.name!r} has no visible columns or unsupported nullability metadata; committed MariaDB effects may remain"
        metadata = {str(index): row for index, row in enumerate(observed)}
        namespace = ", ".join(
            f"'{index}' AS {quote_identifier(row[0])}"
            for index, row in metadata.items()
        )
        projection = ", ".join(quote_identifier(name) for name in names)
        # A constant derived table has no primary-key alias such as _rowid. It
        # exposes only catalog names, including invisible columns, while letting
        # the server perform identifier matching without fetching application data.
        try:
            resolved = await self._query(
                f"SELECT {projection} FROM (SELECT {namespace}) AS snekql_columns LIMIT 1"  # noqa: S608 - quoted identifiers and validated metadata constants only
            )
        except (aiomysql.ProgrammingError, aiomysql.OperationalError) as error:
            if error.args[:1] != (_MARIADB_UNKNOWN_COLUMN,):
                raise
            return f"managed column postcondition failed: declared columns of {table.name!r} do not all resolve in the observed physical column namespace; committed MariaDB effects may remain"
        if (
            len(resolved) != 1
            or len(resolved[0]) != len(names)
            or any(key not in metadata for key in resolved[0])
        ):
            return f"managed column postcondition failed: {table.name!r} has ambiguous resolved metadata; committed MariaDB effects may remain"
        matched = tuple(metadata[key] for key in resolved[0][: len(table.columns)])
        key_end = len(table.columns) + len(primary)
        primary_names = tuple(
            metadata[key][0] for key in resolved[0][len(table.columns) : key_end]
        )
        check_end = key_end + len(json_checks)
        checked_names = frozenset(
            metadata[key][0] for key in resolved[0][key_end:check_end]
        )
        indexed_names = tuple(metadata[key][0] for key in resolved[0][check_end:])
        for column, row in zip(table.columns, matched, strict=True):
            if row[3] != ("YES" if column.nullable else "NO"):
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} nullability differs from the recorded contract; committed MariaDB effects may remain"
        return (
            self._mariadb_type_obstacle(table, matched)
            or self._mariadb_generation_obstacle(table, matched)
            or self._mariadb_visibility_obstacle(table, matched)
            or self._mariadb_on_update_obstacle(table, matched)
            or self._mariadb_null_default_obstacle(table, matched)
            or mariadb_default_obstacle(
                table,
                observed_definition,
                tuple(row[0] for row in matched),
                backslash_escapes=backslash_escapes,
            )
            or mariadb_check_obstacle(
                table, observed_definition, tuple(row[0] for row in matched)
            )
            or self._mariadb_json_obstacle(table, matched, checked_names)
            or await self._mariadb_primary_key_obstacle(table, primary_names)
            or await self._mariadb_secondary_index_obstacle(
                table, indexes, indexed_names
            )
        )

    async def _mariadb_secondary_index_obstacle(
        self,
        table: TableState,
        indexes: tuple[MariaDBIndex, ...],
        names: tuple[str, ...],
    ) -> str | None:
        """Check named ascending BTREE claims; leave other indexes unclaimed."""
        if not indexes:
            return None
        observed = await self._query("SHOW INDEX FROM " + quote_identifier(table.name))
        offset = 0
        for index in indexes:
            rows = [row for row in observed if row[2] == index.name]
            columns = names[offset : offset + len(index.columns)]
            offset += len(index.columns)
            if any(
                row[1] != int(not index.unique)
                or row[5] != "A"
                or row[10] != "BTREE"
                or row[13] != "NO"
                for row in rows
            ) or tuple(sorted((row[3], row[4], row[7]) for row in rows)) != tuple(
                (position, column, prefix)
                for position, (column, prefix) in enumerate(
                    zip(columns, index.prefixes, strict=True), start=1
                )
            ):
                return f"managed table postcondition failed: {table.name!r} secondary index {index.name!r} is missing or differs from the recorded contract; committed MariaDB effects may remain"
        return None

    @staticmethod
    def _mariadb_json_obstacle(
        table: TableState,
        observed: tuple[tuple[Any, ...], ...],
        checked: frozenset[str],
    ) -> str | None:
        """Require a recognized JSON_VALID check bound to each JSON physical column."""
        declared = mariadb_declared_json_columns(table)
        for column, row in zip(table.columns, observed, strict=True):
            if column.name in declared and row[0] not in checked:
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} JSON validity constraint is missing or unsupported; committed MariaDB effects may remain"
        return None

    async def _mariadb_primary_key_obstacle(
        self, table: TableState, names: tuple[str, ...]
    ) -> str | None:
        """Compare native ordered, whole-column ascending primary-key metadata."""
        observed = await self._query(
            "SHOW INDEX FROM "
            + quote_identifier(table.name)
            + " WHERE Key_name = 'PRIMARY'"
        )
        expected = tuple(enumerate(names, start=1))
        if (
            any(row[1] != 0 or row[5] != "A" or row[7] is not None for row in observed)
            or tuple(sorted((row[3], row[4]) for row in observed)) != expected
        ):
            return f"managed table postcondition failed: {table.name!r} primary key differs from the recorded contract; committed MariaDB effects may remain"
        return None

    @staticmethod
    def _mariadb_type_obstacle(
        table: TableState, observed: tuple[tuple[Any, ...], ...]
    ) -> str | None:
        """Explain unsupported or different storage, generation or collation facts."""
        for column, row in zip(table.columns, observed, strict=True):
            try:
                matches = mariadb_storage_type_matches(column.definition, row[1])
            except PackageError as error:
                return f"managed column postcondition failed: {table.name!r}.{column.name!r}: {error}; committed MariaDB effects may remain"
            if not matches:
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} storage type differs from the recorded contract; committed MariaDB effects may remain"
            auto_increment = mariadb_declared_auto_increment(column.definition)
            if not isinstance(row[6], str):
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} has unsupported EXTRA metadata; committed MariaDB effects may remain"
            if auto_increment != ("AUTO_INCREMENT" in mariadb_extra_words(row[6])):
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} AUTO_INCREMENT differs from the recorded contract; committed MariaDB effects may remain"
            collation = mariadb_declared_collation(column.definition)
            if collation is not None and row[2] != collation:
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} collation differs from the recorded contract; committed MariaDB effects may remain"
        return None

    @staticmethod
    def _mariadb_generation_obstacle(
        table: TableState, observed: tuple[tuple[Any, ...], ...]
    ) -> str | None:
        """Compare generation storage kind, not expression or resulting values."""
        for column, row in zip(table.columns, observed, strict=True):
            try:
                generation = mariadb_observed_generation(row[6])
            except PackageError as error:
                return f"managed column postcondition failed: {table.name!r}.{column.name!r}: {error}; committed MariaDB effects may remain"
            if generation != mariadb_declared_generation(column.definition):
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} generation kind differs from the recorded contract; committed MariaDB effects may remain"
        return None

    @staticmethod
    def _mariadb_visibility_obstacle(
        table: TableState, observed: tuple[tuple[Any, ...], ...]
    ) -> str | None:
        """Compare native invisible flags independently of physical name presence."""
        for column, row in zip(table.columns, observed, strict=True):
            if mariadb_declared_invisible(column.definition) != (
                "INVISIBLE" in mariadb_extra_words(row[6])
            ):
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} visibility differs from the recorded contract; committed MariaDB effects may remain"
        return None

    @staticmethod
    def _mariadb_on_update_obstacle(
        table: TableState, observed: tuple[tuple[Any, ...], ...]
    ) -> str | None:
        """Compare automatic-update clauses independently of defaults and values."""
        for column, row in zip(table.columns, observed, strict=True):
            try:
                actual = mariadb_observed_on_update(row[6])
            except PackageError as error:
                return f"managed column postcondition failed: {table.name!r}.{column.name!r}: {error}; committed MariaDB effects may remain"
            if actual != mariadb_declared_on_update(column.definition):
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} ON UPDATE differs from the recorded contract; committed MariaDB effects may remain"
        return None

    @staticmethod
    def _mariadb_null_default_obstacle(
        table: TableState, observed: tuple[tuple[Any, ...], ...]
    ) -> str | None:
        """Require native NULL default metadata for explicit nullable NULL claims."""
        for column, row in zip(table.columns, observed, strict=True):
            if mariadb_declared_null_default(column.definition) and row[5] is not None:
                return f"managed column postcondition failed: {table.name!r}.{column.name!r} DEFAULT NULL differs from native default metadata; committed MariaDB effects may remain"
        return None

    async def _start_package(self, prepared: Prepared) -> None:
        package = prepared.package
        suffix = "STRICT" if self._sqlite else "ENGINE=InnoDB"
        await self._query(
            "CREATE TABLE IF NOT EXISTS `snekql_experimental_migrations` ("
            "digest VARCHAR(64) PRIMARY KEY, revision TEXT NOT NULL, predecessor VARCHAR(64), "
            "phase TEXT NOT NULL, catalog TEXT NOT NULL, acknowledged INTEGER NOT NULL, total INTEGER NOT NULL, state TEXT NOT NULL, plan TEXT NOT NULL, observation LONGTEXT NOT NULL, reconciliations LONGTEXT NOT NULL) "
            + suffix
            if not self._sqlite
            else "CREATE TABLE IF NOT EXISTS `snekql_experimental_migrations` ("
            "digest TEXT PRIMARY KEY, revision TEXT NOT NULL, predecessor TEXT, "
            "phase TEXT NOT NULL, catalog TEXT NOT NULL, acknowledged INTEGER NOT NULL, total INTEGER NOT NULL, state TEXT NOT NULL, plan TEXT NOT NULL, observation TEXT NOT NULL, reconciliations TEXT NOT NULL) STRICT"
        )
        markers = (
            "?,?,?,?,?,?,?,?,?,?,?"
            if self._sqlite
            else "%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s"
        )
        observation = await self._catalog()
        await self._query(
            "INSERT INTO `snekql_experimental_migrations` (digest,revision,predecessor,phase,catalog,acknowledged,total,state,plan,observation,reconciliations) VALUES("
            + markers
            + ")",
            (
                package.digest,
                package.draft.revision,
                package.draft.predecessor,
                "started",
                _digest(observation),
                0,
                len(package.statements),
                _digest(package.target.model_dump(mode="json")),
                _digest(prepared.model_dump(mode="json")),
                await self._record_observation(observation),
                "[]",
            ),
        )

    async def _check_required(self, step: ExecutionStep) -> None:
        quote = quote_identifier
        for table, column in step.required:
            if await self._query(
                f"SELECT 1 FROM {quote(table)} WHERE {quote(column)} IS NULL LIMIT 1"  # noqa: S608 - fixed placeholders or quoted identifiers
            ):
                msg = f"{table}.{column}: NULL rows remain; backfill before requiring the column"
                raise PackageError(msg)
        if step.required and not self._sqlite:
            mode = (await self._query("SELECT @@SESSION.sql_mode"))[0][0]
            if not _INNODB_STRICT_MODE_SETTING.matches(mode):
                msg = "required-column alteration needs strict MariaDB SQL mode"
                raise PackageError(msg)

    async def _validate_copy_contract(self, step: ExecutionStep) -> None:
        """Cross-check planned copying against SQLite's independent column metadata."""
        if step.copy_tables is None:
            return
        columns = await self._query(
            "SELECT name, hidden FROM pragma_table_xinfo(?)", (step.copy_tables[0],)
        )
        ordinary = {name for name, hidden in columns if hidden == 0}
        dropped = set(step.dropped_columns)
        copied = set(step.copy_columns)
        if (
            not columns
            or any(hidden not in {0, 2, 3} for _, hidden in columns)
            or not dropped <= {name for name, _ in columns}
            or len(copied) != len(step.copy_columns)
            or copied != ordinary - dropped
        ):
            msg = "SQLite rebuild copy contract differs from engine column metadata; reprepare or use an explicit adapter"
            raise PackageError(msg)

    async def _validate_copied_values(
        self, tables: tuple[str, str], dropped_columns: tuple[str, ...]
    ) -> None:
        """Compare retained typed values and row identity before dropping the source."""
        source, destination = tables
        columns = await self._query(
            "SELECT name, pk FROM pragma_table_xinfo(?)", (source,)
        )
        names = [name for name, _ in columns]
        retained = [name for name in names if name not in dropped_columns]
        storage = await self._query(
            "SELECT wr FROM pragma_table_list WHERE schema='main' AND name=?", (source,)
        )
        if storage == [(0,)]:
            folded = {ascii_lower(name) for name in names}
            rowid = next(
                (name for name in ("_rowid_", "rowid", "oid") if name not in folded),
                None,
            )
            if rowid is None:
                msg = "rebuild copied values cannot be checked without accessible row identity"
                raise PackageError(msg)
            identity = [rowid]
        elif storage == [(1,)]:
            identity = [name for name, primary in columns if primary]
            if not identity or not set(identity) <= set(retained):
                msg = "rebuild copied values require a retained SQLite primary key"
                raise PackageError(msg)
        else:
            msg = "rebuild copied values require known SQLite table storage"
            raise PackageError(msg)
        # Repeat the complete identity in every batch: otherwise values could move
        # between rows while each batch still has the same set of values. Equal
        # row counts and distinct identities make one-way EXCEPT sufficient.
        retained = [name for name in retained if name not in identity]
        for offset in range(0, max(len(retained), 1), 64):
            selected = identity + retained[offset : offset + 64]
            projection = ", ".join(
                f"typeof({quote_identifier(name)}), {quote_identifier(name)} COLLATE BINARY"
                for name in selected
            )
            mismatch = await self._query(
                f"SELECT 1 FROM (SELECT {projection} FROM {quote_identifier(source)} "  # noqa: S608 - fixed placeholders or quoted identifiers
                f"EXCEPT SELECT {projection} FROM {quote_identifier(destination)}) LIMIT 1"
            )
            if mismatch:
                msg = "rebuild did not preserve copied values; completion not recorded"
                raise PackageError(msg)

    async def _execute_step(self, step: ExecutionStep) -> None:
        await self._check_required(step)
        await self._validate_copy_contract(step)
        quote = quote_identifier
        sequence = []
        if step.sequence_table:
            sequence = await self._query(
                "SELECT seq FROM sqlite_sequence WHERE name=?", (step.sequence_table,)
            )
            if len(sequence) > 1:
                msg = "ambiguous SQLite sequence metadata"
                raise PackageError(msg)
        count = None
        if step.copy_tables:
            count = (
                await self._query(f"SELECT COUNT(*) FROM {quote(step.copy_tables[0])}")  # noqa: S608 - fixed placeholders or quoted identifiers
            )[0][0]
        for index, (sql, params) in enumerate(
            zip(step.statements, step.bindings, strict=True)
        ):
            await self._query(sql, params)
            if index == step.copy_at and step.copy_tables:
                copied = (
                    await self._query(
                        f"SELECT COUNT(*) FROM {quote(step.copy_tables[1])}"  # noqa: S608 - fixed placeholders or quoted identifiers
                    )
                )[0][0]
                if copied != count:
                    msg = "rebuild did not preserve row count"
                    raise PackageError(msg)
                await self._validate_copied_values(
                    step.copy_tables, step.dropped_columns
                )
        if step.validate_triggers:
            await self._validate_triggers()
        if sequence:
            current = await self._query(
                "SELECT seq FROM sqlite_sequence WHERE name=?", (step.sequence_table,)
            )
            highwater = max(sequence[0][0], current[0][0] if current else 0)
            await self._query(
                "DELETE FROM sqlite_sequence WHERE name=?", (step.sequence_table,)
            )
            await self._query(
                "INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)",
                (step.sequence_table, highwater),
            )

    async def _validate_triggers(self) -> None:
        """Ask SQLite to compile trigger programs without executing their effects."""
        for owner, sql in await self._query(
            "SELECT tbl_name,sql FROM sqlite_schema WHERE type='trigger'"
        ):
            stream = tokens(sql)
            event = next(
                (
                    token.value.casefold()
                    for token in stream[3:]
                    if token.kind == "word"
                    and token.value.casefold() in {"insert", "update", "delete"}
                ),
                None,
            )
            table = quote_identifier(owner)
            if event == "insert":
                statement = f"EXPLAIN INSERT INTO {table} DEFAULT VALUES"
            elif event == "delete":
                statement = f"EXPLAIN DELETE FROM {table} WHERE 0"  # noqa: S608 - fixed placeholders or quoted identifiers
            elif event == "update":
                columns = await self._query(f"PRAGMA table_xinfo({table})")
                assignments = ", ".join(
                    f"{quote_identifier(row[1])}={quote_identifier(row[1])}"
                    for row in columns
                    if row[6] == 0
                )
                statement = f"EXPLAIN UPDATE {table} SET {assignments} WHERE 0"  # noqa: S608 - fixed placeholders or quoted identifiers
            else:
                msg = "unsupported trigger declaration during rebuild validation"
                raise PackageError(msg)
            await self._query(statement)

    async def inspect_recovery(
        self, prepared: Prepared, *, schema_writers_excluded: bool = False
    ) -> Recovery:
        """Classify progress using durable acknowledgement and current catalog evidence."""
        async with self._admitted():
            self._require_open()
            self._require_recovery_access(prepared, excluded=schema_writers_excluded)
            async with self._coordinated():
                return await self._assess_recovery(prepared)

    def _require_recovery_access(self, prepared: Prepared, *, excluded: bool) -> None:
        _require_execution_epoch(prepared.execution_epoch)
        if self._sqlite or not excluded:
            msg = "recovery requires MariaDB with external schema writers excluded"
            raise PackageError(msg)
        if (
            prepared.target_id != self._target_id
            or prepared.package.target.backend != "mariadb"
        ):
            msg = "recovery plan belongs to another target"
            raise PackageError(msg)
        Package.load(prepared.package.dump())

    async def _transactional_obstacles(self) -> bool:
        unsafe = await self._query(
            "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE' AND ENGINE <> 'InnoDB'"
        )
        triggers = await self._query("SHOW TRIGGERS")
        routines = await self._query(
            "SELECT ROUTINE_NAME FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA=DATABASE()"
        )
        return bool(unsafe or triggers or routines)

    async def _assess_recovery(self, prepared: Prepared) -> Recovery:
        rows = await self._history()
        pending = [row for row in rows if row[3] != "complete"]
        if len(pending) != 1 or pending[0][0] != prepared.package.digest:
            msg = "no unique incomplete execution matches this package"
            raise PackageError(msg)
        row = pending[0]
        if row[8] != _digest(prepared.model_dump(mode="json")):
            msg = "recovery requires the original reviewed prepared plan"
            raise PackageError(msg)
        self._check_history(
            prepared.package, [item for item in rows if item[3] == "complete"]
        )
        await self._index_removal_environment(prepared.package)
        await self._check_addition_environment(prepared.package)
        observation = await self._catalog()
        catalog = _digest(observation)
        recorded = json.loads(row[9])
        baseline = recorded["catalog"]
        profile = await self._rendering_profile()
        if _digest(baseline) != row[4]:
            msg = "recorded observation does not match the acknowledged catalog"
            raise PackageError(msg)
        acknowledged = int(row[5])
        if int(row[6]) != len(prepared.steps) or not 0 <= acknowledged <= len(
            prepared.steps
        ):
            msg = "invalid recorded progress"
            raise PackageError(msg)
        disposition: Literal[
            "retry_remaining", "finish", "ambiguous", "reconcile_structural"
        ] = "ambiguous"
        explanation = "catalog differs from the last acknowledgement; structural completion needs reconciliation"
        declaration_obstacle = mariadb_declaration_obstacle(prepared.package.target)
        if recorded["profile"] != list(profile) or declaration_obstacle:
            explanation = (
                declaration_obstacle
                or "server/session rendering profile differs from the acknowledged observation"
            )
        elif catalog == row[4]:
            await self._check_removal_authority(prepared.package, step=acknowledged)
            if await self._transactional_obstacles():
                explanation = "transactional recovery is not proven with non-InnoDB tables, triggers or stored routines"
            else:
                disposition = (
                    "finish"
                    if acknowledged == len(prepared.steps)
                    else "retry_remaining"
                )
                explanation = "catalog matches the last durable acknowledgement; transactional updates and their markers commit together"
                if disposition == "finish" and (
                    obstacle := await self._mariadb_presence_obstacle(
                        prepared.package, observation
                    )
                ):
                    disposition = "ambiguous"
                    explanation = obstacle
        elif (
            acknowledged < len(prepared.steps)
            and "NO_BACKSLASH_ESCAPES" not in profile[1].split(",")
            and not await self._transactional_obstacles()
            and matches_contraction(
                prepared.package.contractions[acknowledged], baseline, observation
            )
        ):
            disposition = "reconcile_structural"
            explanation = "the entire observed catalog matches exactly the next planned contraction; explicit acceptance is required"
        return Recovery(
            prepared=prepared,
            acknowledged_steps=acknowledged,
            catalog_digest=catalog,
            disposition=disposition,
            explanation=explanation,
            before_catalog=tuple((kind, name, sql) for kind, name, sql in baseline),
            observed_catalog=tuple(
                (kind, name, sql) for kind, name, sql in observation
            ),
            before_profile=tuple(recorded["profile"]),
            observed_profile=profile,
        )

    async def reconcile(
        self, recovery: Recovery, *, reason: str, schema_writers_excluded: bool = False
    ) -> Recovery:
        """Accept one verified structural postcondition without replaying or continuing."""
        if not reason.strip():
            msg = "reconciliation requires a nonempty review reason"
            raise PackageError(msg)
        async with self._admitted():
            self._require_open()
            self._require_recovery_access(
                recovery.prepared, excluded=schema_writers_excluded
            )
            async with self._coordinated():
                current = await self._assess_recovery(recovery.prepared)
                if current != recovery or current.disposition != "reconcile_structural":
                    msg = "reconciliation evidence is stale or does not prove a supported structural transition"
                    raise PackageError(msg)
                row = next(
                    row
                    for row in await self._history()
                    if row[0] == recovery.prepared.package.digest
                )
                observation = await self._catalog()
                acceptance = Reconciliation(
                    step=current.acknowledged_steps + 1,
                    reason=reason.strip(),
                    before_digest=row[4],
                    after_digest=current.catalog_digest,
                    before_catalog=current.before_catalog,
                    after_catalog=current.observed_catalog,
                    rendering_profile=current.observed_profile,
                )
                audit = [*json.loads(row[10]), acceptance.model_dump(mode="json")]
                await self._io("migration begin", self._connection.begin)
                await self._query(
                    "UPDATE `snekql_experimental_migrations` SET acknowledged=%s,catalog=%s,observation=%s,reconciliations=%s WHERE digest=%s",
                    (
                        acceptance.step,
                        current.catalog_digest,
                        await self._record_observation(observation),
                        _canonical(audit),
                        recovery.prepared.package.digest,
                    ),
                )
                await self._io("migration commit", self._connection.commit)
                return await self._assess_recovery(recovery.prepared)

    async def resume(
        self, recovery: Recovery, *, schema_writers_excluded: bool = False
    ) -> Literal["applied"]:
        """Recheck reviewed evidence under coordination and continue only proven work."""
        async with self._admitted():
            self._require_open()
            self._require_recovery_access(
                recovery.prepared, excluded=schema_writers_excluded
            )
            async with self._coordinated():
                current = await self._assess_recovery(recovery.prepared)
                if current != recovery or current.disposition not in {
                    "retry_remaining",
                    "finish",
                }:
                    msg = "recovery evidence is stale or ambiguous; inspect before continuing"
                    raise PackageError(msg)
                await self._execute_package(
                    recovery.prepared, start=current.acknowledged_steps
                )
            return "applied"

    @asynccontextmanager
    async def _coordinated(self, *, rebuild: bool = False) -> AsyncIterator[None]:
        """Restore connection policy even if acquisition or execution is cancelled."""
        failed = False
        acquired = False
        try:
            if rebuild:
                await self._query("PRAGMA foreign_keys=OFF")
            await self._begin()
            acquired = True
            yield
        except BaseException as error:
            failed = True
            if isinstance(error, anyio.get_cancelled_exc_class()):
                self._discard()
            if not self._closed:
                with anyio.CancelScope(shield=True):
                    try:
                        await self._io("migration rollback", self._connection.rollback)
                    except BaseException:
                        self._discard()
                        logger.warning("migration rollback failed", exc_info=True)
            raise
        finally:
            if not self._closed:
                with anyio.CancelScope(shield=True):
                    try:
                        await self._restore_policy(rebuild=rebuild, acquired=acquired)
                    except BaseException:
                        self._discard()
                        if not failed:
                            raise
                        logger.warning("migration policy cleanup failed", exc_info=True)

    async def _restore_policy(self, *, rebuild: bool, acquired: bool) -> None:
        """Restore policy only on a known-safe, still-admitted connection."""
        if rebuild:
            await self._query("PRAGMA foreign_keys=ON")
        if not self._sqlite and acquired:
            await self._io("migration advisory lock release", self._release_lock)

    async def _release_lock(self) -> None:
        """Drain recursive ownership within one fresh, bounded release operation."""
        released = False
        while True:
            rows = await self._query("SELECT RELEASE_LOCK(%s)", (self._lock_name,))
            if rows == [(1,)]:
                released = True
                continue
            if released and rows in ([(0,)], [(None,)]):
                return
            msg = "could not confirm release of migration advisory lock; inspect fresh execution evidence before retry"
            raise MigrationLockError(msg)

    async def apply(self, prepared: Prepared) -> Literal["applied", "already_applied"]:
        """Recheck observations under coordination; never replay uncertain progress."""
        async with self._admitted():
            self._require_open()
            _require_execution_epoch(prepared.execution_epoch)
            package = Package.load(prepared.package.dump())
            if package.target.backend != self._config.backend_family:
                msg = "package backend differs from target"
                raise PackageError(msg)
            if prepared.target_id != self._target_id:
                msg = "prepared plan belongs to another target"
                raise PackageError(msg)
            rebuild = self._sqlite and any(step.rebuild for step in prepared.steps)
            async with self._coordinated(rebuild=rebuild):
                rows = await self._history()
                already_applied = self._check_history(package, rows)
                objects = await self._catalog()
                catalog = _digest(objects)
                if prepared.preserve_unmanaged and not already_applied:
                    validate_preserved(package, objects)
                else:
                    self._check_catalog_history(rows, catalog)
                if already_applied:
                    await self._io("migration rollback", self._connection.rollback)
                    return "already_applied"
                await self._index_removal_environment(package)
                await self._check_addition_environment(package)
                await self._check_removal_authority(package)
                validate_adopted(package, objects)
                if prepared.catalog_digest != catalog:
                    msg = "prepared catalog is stale; prepare and review again"
                    raise PackageError(msg)
                if prepared.steps != prepare_steps(
                    package, objects, execution_epoch=prepared.execution_epoch
                ):
                    msg_0 = "prepared execution steps have changed"
                    raise PackageError(msg_0)
                await self._execute_package(prepared)
            return "applied"


class _SessionSettingsProbe:
    """Apply shared admission policy through the target's fail-closed I/O owner."""

    def __init__(self, target: Target) -> None:
        self.target = target

    async def execute(self, sql: str) -> None:
        await self.target._query(sql)  # noqa: SLF001 - module owns target admission

    async def fetch_value(self, sql: str) -> object:
        rows = await self.target._query(sql)  # noqa: SLF001 - module owns target admission
        return rows[0][0] if rows else None


class Connection:
    """Single-use migration lifetime, retained before opening and after context exit.

    Use ``async with`` to obtain a Target. After failed entry or context exit,
    ``wait_closed`` joins this lifetime's retained cleanup, not other connections.
    """

    def __init__(self, config: SQLiteConfig | MariaDBConfig) -> None:
        self._config = config
        self._cleanup: asyncio.Task[None] | None = None
        self._cleanup_error: BaseException | None = None
        self._entered = False
        self._finished = False
        self._context = _connect(config, self)

    async def __aenter__(self) -> Target:
        """Open once; retain cleanup ownership even if no Target can be yielded."""
        if self._entered:
            msg = "migration connection lifetime is single-use"
            raise PackageError(msg)
        self._entered = True
        try:
            return await self._context.__aenter__()
        except BaseException:
            self._finished = True
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        """Keep existing context-exit deadlines and primary-error precedence."""
        if not self._entered or self._finished:
            msg = "migration connection lifetime is not active"
            raise PackageError(msg)
        try:
            return await self._context.__aexit__(exc_type, exc, traceback)
        finally:
            self._finished = True

    async def wait_closed(self) -> None:
        """Join retained cleanup under a fresh operation budget without cancelling it.

        Call after failed entry or context exit. Timeout/cancellation is not physical
        stop; retry this wait while keeping the owning loop alive. Success observes
        local disposal, not native server quiescence or application readiness.
        """
        if not self._finished:
            msg = "exit migration connection before waiting for cleanup"
            raise PackageError(msg)
        if self._cleanup is not None:
            await _join_physical_close(self._cleanup, self._config.operation_timeout)
        elif self._cleanup_error is not None:
            raise self._cleanup_error


def connect(config: SQLiteConfig | MariaDBConfig) -> Connection:
    """Construct an unopened lifetime; async entry yields its dedicated Target.

    Retain the returned object to await ``wait_closed()`` after failed entry/exit.
    Construction opens nothing; the existing ``async with connect(config)`` form
    remains valid. No global drain, automatic replay or cumulative timer is added.
    """
    return Connection(config)


@asynccontextmanager
async def _connect(
    config: SQLiteConfig | MariaDBConfig, lifetime: Connection
) -> AsyncIterator[Target]:
    """Open a dedicated migration connection; importing the module opens nothing.

    Physical opening uses the acquisition budget; abandoned SQLite opens retain
    cleanup ownership, and native opens use the shared owned/TLS connector.
    Checked-out I/O has separate per-operation budgets; neither budget
    limits the caller's time inside the yielded context. File-backed SQLite
    preserves DELETE/WAL rather than selecting WAL, and applies Config.durability
    synchronization for this connection. In-memory targets retain native policy.
    Context exit stops admission and drains the active operation under a fresh
    acquisition budget before physical close. A known retained SQLite close is
    joined under a fresh operation budget even after I/O failure; expiry/cancellation
    retains its owner. Failed/cancelled guard drain discards the connection, not the
    caller's task. No global drain of other targets or abandoned openings is implied;
    failed exit/return is not physical quiescence. Retained cleanup needs a live loop.
    Native metadata requires direct global or exact-database SELECT, SHOW VIEW,
    TRIGGER and EXECUTE grants, or the server's explicit unrestricted grant-bypass
    profile. Role/table/column grants alone are not admitted. Caller keeps
    authorization stable through preparation/recovery. This is not
    an audit of every DDL/DML privilege or a database-readiness certificate.
    """
    if not isinstance(config, (SQLiteConfig, MariaDBConfig)):
        msg = "a migration target requires a writable backend Config"
        raise PackageError(msg)
    if isinstance(config, SQLiteConfig):
        connection = await _open_sqlite(config, lifetime)
    else:
        try:
            with anyio.fail_after(config.acquire_timeout):
                connection = await connect_owned(
                    require_tls=config.tls is not None,
                    host=config.host,
                    port=config.port,
                    user=config.user,
                    password=config.password,
                    db=config.database,
                    charset=config.charset,
                    unix_socket=str(config.unix_socket) if config.unix_socket else None,
                    ssl=config.tls._create_ssl_context() if config.tls else None,  # noqa: SLF001 - same library TLS implementation
                    autocommit=True,
                )
        except TimeoutError as error:
            msg = "timed out opening migration connection"
            raise PoolTimeoutError(msg) from error
    target = Target(connection, config)
    failed = False
    try:
        if isinstance(config, SQLiteConfig):
            await apply_connection_settings(
                _SessionSettingsProbe(target),
                tuple(
                    setting
                    for setting in SQLITE_CONNECTION_SETTINGS
                    if setting.name in {"foreign_keys", "encoding"}
                ),
                backend="sqlite",
            )
            if str(config.database) != ":memory:":
                await apply_connection_settings(
                    _SessionSettingsProbe(target),
                    (
                        ConnectionSetting(
                            name="journal_mode",
                            probe_sql="PRAGMA journal_mode",
                            predicate=lambda value: value in ("delete", "wal"),
                            expectation="'delete' or 'wal' (preserved)",
                        ),
                        _sqlite_synchronous_setting(config.durability),
                    ),
                    backend="sqlite",
                )
        else:
            await verify_mariadb_version(_SessionSettingsProbe(target))
            await target._require_metadata_coverage()  # noqa: SLF001 - module owns native admission
            await apply_connection_settings(
                _SessionSettingsProbe(target),
                (
                    _INNODB_STRICT_MODE_SETTING,
                    _UTC_TIME_ZONE_SETTING,
                    # Verify inherited integrity prerequisites; do not repair policy
                    # or overwrite sql_mode/rendering/recovery evidence at admission.
                    *(
                        replace(setting, apply_statements=())
                        for setting in MARIADB_SESSION_SETTINGS
                        if setting.name
                        in {
                            "foreign_key_checks",
                            "check_constraint_checks",
                            "unique_checks",
                        }
                    ),
                ),
                backend="mariadb",
            )
        yield target
    except BaseException:
        failed = True
        raise
    finally:
        try:
            with anyio.CancelScope(shield=True):
                try:
                    await target._close()  # noqa: SLF001 - module owns connection lifecycle
                except BaseException as error:
                    lifetime._cleanup_error = error  # noqa: SLF001 - preserve observed cleanup failure, not the body error
                    if not failed:
                        raise
                    logger.warning("migration connection cleanup failed", exc_info=True)
        finally:
            lifetime._cleanup = target._close_task  # noqa: SLF001 - retain this lifetime's physical owner
