"""Internal FIFO admission gate shared by backend connection pools.

Neither backend's underlying checkout is fair on its own, so each connection
pool puts a ``FairAdmissionGate`` in front of it: at most ``capacity``
acquirers are admitted at once, and parked acquirers are served strictly in
arrival order. Pools must uphold two contracts for the gate to decide service
order alone:

- ``capacity`` equals the pool's maximum number of connections, so an admitted
  acquirer always finds a free connection and the post-admission checkout
  never blocks.
- On release, the connection is returned to backend storage *before*
  ``release()`` frees the admission slot, under a cancellation shield, so the
  next FIFO waiter always finds a free connection to check out.
"""

lazy import asyncio
lazy import logging
lazy from collections import OrderedDict
lazy from collections.abc import Callable
lazy from typing import Literal

lazy import anyio
lazy from anyio.lowlevel import checkpoint

lazy from snekql._observation import Telemetry
lazy from snekql.errors import PoolTimeoutError
lazy from snekql.telemetry import PoolStats
lazy from snekql.validation import NonNegativeFloat, PositiveInt

logger = logging.getLogger(__name__)


class FairAdmissionGate:
    """FIFO ticket-queue admission gate bounding concurrent pool checkouts.

    ``admitted`` counts acquirers that hold an admission slot (a checked-out
    or about-to-be-checked-out connection) and is bounded by ``capacity``.
    ``condition`` coordinates pool bookkeeping and shutdown. Acquirers wait
    on individual events so a freed slot does not wake the entire queue.
    """

    admitted: int
    capacity: PositiveInt

    def __init__(
        self,
        *,
        capacity: PositiveInt,
        check_accepting_work: Callable[[], None],
        log_label: str,
        backend: Literal["sqlite", "mariadb"] = "sqlite",
    ) -> None:
        self.acquisition_cancellations: int = 0
        self.acquisition_failures: int = 0
        self.discarded_connections: int = 0
        self.telemetry: Telemetry = Telemetry(backend)
        self.admitted: int = 0
        self.capacity: PositiveInt = capacity
        self.condition: asyncio.Condition = asyncio.Condition()
        self._check_accepting_work: Callable[[], None] = check_accepting_work
        self._log_label: str = log_label
        # Head lookup and cancellation of any ticket are both constant time.
        self._waiters: OrderedDict[asyncio.Event, None] = OrderedDict()

    def snapshot(self, *, state: Literal["open", "closing", "closed"]) -> PoolStats:
        """Read admission state without yielding or reserving another slot."""
        return PoolStats(
            acquisition_cancellations=self.acquisition_cancellations,
            acquisition_failures=self.acquisition_failures,
            capacity=self.capacity,
            discarded_connections=self.discarded_connections,
            state=state,
            observer_failures=self.telemetry.failures,
            occupied=self.admitted,
            waiters=len(self._waiters),
        )

    async def admit(
        self,
        deadline: float,
        acquisition_timeout: NonNegativeFloat,
        /,
    ) -> None:
        """Observe admission while retaining ownership until callbacks return."""
        admitted = False
        try:
            with self.telemetry.measure("pool_wait"):
                await self._admit(deadline, acquisition_timeout)
                admitted = True
        except BaseException:
            if admitted:
                await self.release()
            raise

    async def _admit(
        self,
        deadline: float,
        acquisition_timeout: NonNegativeFloat,
        /,
    ) -> None:
        """Take a slot immediately or wait for the caller's FIFO turn.

        Queue and admission changes run synchronously on the pool's event loop.
        In particular, cancellation can unlink a ticket without another wait.
        """
        await checkpoint()
        self._check_accepting_work()
        if not self._waiters and self.admitted < self.capacity:
            self.check_deadline(deadline, acquisition_timeout)
            self.admitted += 1
            return

        remaining_timeout = deadline - anyio.current_time()
        if remaining_timeout <= 0:
            raise self._timeout_error(acquisition_timeout)
        ready = asyncio.Event()
        self._waiters[ready] = None
        try:
            with anyio.fail_after(remaining_timeout):
                while True:
                    await ready.wait()
                    self._check_accepting_work()
                    if deadline <= anyio.current_time():
                        raise self._timeout_error(acquisition_timeout)
                    if (
                        self.admitted < self.capacity
                        and next(iter(self._waiters)) is ready
                    ):
                        self.admitted += 1
                        return
                    # The pool's work state changed, without opening a slot.
                    ready.clear()
        except TimeoutError as error:
            raise self._timeout_error(acquisition_timeout) from error
        finally:
            del self._waiters[ready]
            # On cancellation or multiple returns, the next waiter may already
            # be eligible. Do not wait for another release to let it proceed.
            self._wake_next_waiter()

    async def release(self) -> None:
        """Free a slot, waking its FIFO successor and shutdown waiters."""
        with anyio.CancelScope(shield=True):
            async with self.condition:
                self.admitted -= 1
                self._wake_next_waiter()
                self.condition.notify_all()

    def _wake_next_waiter(self) -> None:
        if self.admitted < self.capacity and self._waiters:
            next(iter(self._waiters)).set()

    def notify_work_state_changed(self) -> None:
        """Wake all waiters to recheck work acceptance, under the condition lock."""
        for ready in self._waiters:
            ready.set()
        self.condition.notify_all()

    def check_deadline(
        self, deadline: float, acquisition_timeout: NonNegativeFloat, /
    ) -> None:
        """Reject exhausted positive budgets without removing zero-budget try-acquire."""
        if acquisition_timeout > 0 and deadline <= anyio.current_time():
            raise self._timeout_error(acquisition_timeout)

    def _timeout_error(self, acquisition_timeout: NonNegativeFloat) -> PoolTimeoutError:
        logger.warning(
            "%s connection acquisition timed out (timeout=%s)",
            self._log_label,
            acquisition_timeout,
        )
        return PoolTimeoutError("timed out acquiring database connection")


__all__ = ["FairAdmissionGate"]
