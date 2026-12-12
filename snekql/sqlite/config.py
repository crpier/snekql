"""SQLite runtime configuration for snekql."""

lazy from dataclasses import dataclass
lazy from importlib import import_module
lazy from pathlib import Path
lazy from typing import TYPE_CHECKING, Any, Literal, cast

lazy from snekql._telemetry import ParameterVisibility
lazy from snekql.errors import DatabaseRuntimeError
lazy from snekql.sqlite.retry import (
    DEFAULT_BUSY_BASE_BACKOFF,
    DEFAULT_BUSY_MAX_BACKOFF,
    DEFAULT_BUSY_MAX_RETRIES,
)
lazy from snekql.validation import (
    NonNegativeFloat,
    NonNegativeInt,
    PositiveInt,
    validate_boundary,
)

if TYPE_CHECKING:
    lazy from snekql._runtime_selection import RuntimeConfig


def _resolve_pool_size(
    database: Path | Literal[":memory:"],
    pool_size: PositiveInt,
) -> PositiveInt:
    """Keep exact SQLite in-memory databases on a single connection."""

    if str(database) == ":memory:":
        return 1
    return pool_size


@validate_boundary(error_type=DatabaseRuntimeError)
def _validate_sqlite_config(  # noqa: PLR0913
    *,
    acquire_timeout: NonNegativeFloat,
    busy_base_backoff: NonNegativeFloat,
    busy_max_backoff: NonNegativeFloat,
    busy_max_retries: NonNegativeInt,
    database: Path | Literal[":memory:"],
    durability: Literal["normal", "full"],
    operation_timeout: NonNegativeFloat,
    pool_size: PositiveInt,
    parameter_visibility: ParameterVisibility,
) -> None:
    """Validate SQLite configuration at construction time.

    Backend configuration objects are the future public seam between database
    families, so invalid numeric and database target values should fail before
    runtime initialization begins.
    """

    del acquire_timeout, busy_base_backoff, busy_max_backoff, busy_max_retries
    del operation_timeout, parameter_visibility, pool_size
    if durability == "full" and str(database) == ":memory:":
        msg = "SQLite full durability requires a file-backed database"
        raise DatabaseRuntimeError(msg)


class _SQLiteBackend:
    @property
    def backend_family(self) -> Literal["sqlite"]:
        """Identify the backend family this config initializes."""
        return "sqlite"

    async def initialize_runtime(self) -> object:
        """Import the driver only at initialization time."""
        try:
            runtime_module = import_module("snekql.sqlite.runtime")
            return await cast("Any", runtime_module).initialize_runtime(self)
        except ModuleNotFoundError as error:
            if error.name == "aiosqlite":
                msg = (
                    "SQLite runtime requires the aiosqlite extra; "
                    "install with snekql[aiosqlite]"
                )
                raise DatabaseRuntimeError(msg) from error
            raise


@dataclass(frozen=True, kw_only=True)
class Config(_SQLiteBackend):
    """SQLite backend configuration for explicit runtime initialization.

    >>> from pathlib import Path
    >>> config = Config(database=Path("app.db"))
    >>> config.pool_size
    5
    >>> Config(database=Path("app.db"), durability="full").durability
    'full'

    File-backed databases use WAL. `normal` preserves the default synchronization
    policy; `full` synchronizes the WAL on each commit. FULL requires a file-backed
    target and depends on the storage stack honoring SQLite's sync requests.
    """

    database: Path | Literal[":memory:"]
    durability: Literal["normal", "full"] = "normal"
    acquire_timeout: NonNegativeFloat = 30.0
    operation_timeout: NonNegativeFloat = 30.0
    pool_size: PositiveInt = 5
    parameter_visibility: ParameterVisibility = "redacted"
    # Retries layered on top of the per-connection ``busy_timeout`` PRAGMA when
    # a ``mode="immediate"`` transaction loses the writer-lock race. Bounds how
    # much in-process write contention is absorbed before a busy lock surfaces.
    busy_max_retries: NonNegativeInt = DEFAULT_BUSY_MAX_RETRIES
    # Exponential backoff (seconds) between those retries, capped at
    # ``busy_max_backoff``, with full jitter per sleep. Only needs to
    # desynchronize colliding writers; the long wait is the ``busy_timeout``.
    busy_base_backoff: NonNegativeFloat = DEFAULT_BUSY_BASE_BACKOFF
    busy_max_backoff: NonNegativeFloat = DEFAULT_BUSY_MAX_BACKOFF

    def __post_init__(self) -> None:
        _validate_sqlite_config(
            acquire_timeout=self.acquire_timeout,
            busy_base_backoff=self.busy_base_backoff,
            busy_max_backoff=self.busy_max_backoff,
            busy_max_retries=self.busy_max_retries,
            database=self.database,
            durability=self.durability,
            operation_timeout=self.operation_timeout,
            pool_size=self.pool_size,
            parameter_visibility=self.parameter_visibility,
        )
        pool_size = _resolve_pool_size(self.database, self.pool_size)
        object.__setattr__(self, "pool_size", pool_size)


@validate_boundary(error_type=DatabaseRuntimeError)
def _validate_reader(
    database: Path,
    acquire_timeout: NonNegativeFloat,
    operation_timeout: NonNegativeFloat,
    pool_size: PositiveInt,
    parameter_visibility: ParameterVisibility,
) -> None:
    del acquire_timeout, operation_timeout, pool_size, parameter_visibility
    if str(database) == ":memory:" or "\0" in str(database):
        msg = "SQLite read-only access requires a file path"
        raise DatabaseRuntimeError(msg)


@dataclass(frozen=True, kw_only=True)
class ReadOnlyConfig(_SQLiteBackend):
    """Open an existing SQLite file read-only, without choosing its journal mode.

    Live WAL access can still create or use auxiliary files in the directory.
    """

    database: Path
    acquire_timeout: NonNegativeFloat = 30.0
    operation_timeout: NonNegativeFloat = 30.0
    pool_size: PositiveInt = 5
    parameter_visibility: ParameterVisibility = "redacted"

    def __post_init__(self) -> None:
        _validate_reader(
            self.database,
            self.acquire_timeout,
            self.operation_timeout,
            self.pool_size,
            self.parameter_visibility,
        )


def _build_default_config(
    *,
    acquire_timeout: NonNegativeFloat,
    database: Path | Literal[":memory:"],
    operation_timeout: NonNegativeFloat,
    pool_size: PositiveInt,
) -> RuntimeConfig[Literal["sqlite"]]:
    """Build a SQLite config for the legacy ``database=`` initializer shape."""

    return Config(
        acquire_timeout=acquire_timeout,
        database=database,
        operation_timeout=operation_timeout,
        pool_size=pool_size,
    )
