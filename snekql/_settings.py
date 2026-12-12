"""Backend-neutral connection settings: apply once, then verify.

snekql's correctness guarantees depend on engine settings being in effect on
*every* connection (for example SQLite ``foreign_keys`` enforcement or MariaDB
strict ``sql_mode``). Some of these settings silently no-op on misconfigured
builds or unsupported targets, so each one is applied and then read back; a
setting that did not take effect fails fast rather than degrading silently.

Backends declare their required settings as :class:`ConnectionSetting` values
and run them through :func:`apply_connection_settings` at the single per-
connection seam each backend owns.
"""

lazy from collections.abc import Callable, Sequence
lazy from dataclasses import dataclass
lazy from typing import Protocol

lazy from snekql.errors import DatabaseRuntimeError

_UNSET = sentinel("_UNSET")
"""The setting has a predicate rather than an explicit expected value."""


class SettingsProbe(Protocol):
    """Minimal connection seam used to apply and read back settings."""

    async def execute(self, sql: str) -> None:
        """Run a statement that produces no result of interest."""
        ...

    async def fetch_value(self, sql: str) -> object:
        """Run a probe statement and return its first column's value."""
        ...


@dataclass(frozen=True, kw_only=True)
class ConnectionSetting:
    """One required engine setting plus how to apply and verify it.

    ``apply_statements`` are executed in order (empty for verify-only settings
    such as a build-time encoding check), then ``probe_sql`` is read back and
    compared against ``expected_value`` or ``predicate``.
    """

    name: str
    probe_sql: str
    apply_statements: tuple[str, ...] = ()
    expected_value: object = _UNSET
    predicate: Callable[[object], bool] | None = None
    expectation: str = ""

    def matches(self, value: object) -> bool:
        """Whether the read-back value satisfies this setting."""

        if self.predicate is not None:
            return self.predicate(value)
        return value == self.expected_value

    def verify(self, value: object, *, backend: str) -> None:
        """Use identical verification and diagnostics on async and native probes."""
        if not self.matches(value):
            msg = (
                f"{backend} connection setting {self.name!r} did not take "
                f"effect: expected {self.describe_expectation()}, got {value!r}"
            )
            raise DatabaseRuntimeError(msg)

    def describe_expectation(self) -> str:
        """Human-readable description of the required value."""

        if self.expectation:
            return self.expectation
        if self.expected_value is not _UNSET:
            return repr(self.expected_value)
        return "a satisfied predicate"


async def apply_connection_settings(
    probe: SettingsProbe,
    settings: Sequence[ConnectionSetting],
    *,
    backend: str,
) -> None:
    """Apply each required setting and verify it actually took effect."""

    for setting in settings:
        for statement in setting.apply_statements:
            await probe.execute(statement)
        value = await probe.fetch_value(setting.probe_sql)
        setting.verify(value, backend=backend)


__all__ = [
    "ConnectionSetting",
    "SettingsProbe",
    "apply_connection_settings",
]
