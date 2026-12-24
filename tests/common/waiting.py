"""Shared event-driven wait helpers for tests.

Never use bare time.sleep() in tests — poll an explicit condition with a
bounded timeout instead. Fixed sleeps are simultaneously too slow (the happy
path always pays the full wait) and too flaky (the slow path needs more).

Usage:

    from tests.common.waiting import wait_until

    escrow = wait_until(
        lambda: indexer.get_escrow(address),       # truthy result ends the wait
        timeout=60,
        description=f"escrow {address} indexed",
    )
"""

import asyncio
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

DEFAULT_INTERVAL = 2.0


class WaitTimeout(AssertionError):
    """Raised when a condition does not become truthy within the timeout."""


def wait_until[T](
    condition: Callable[[], T],
    timeout: float,
    description: str,
    interval: float = DEFAULT_INTERVAL,
    suppress_exceptions: bool = True,
) -> T:
    """Poll `condition` until it returns a truthy value or `timeout` elapses.

    Args:
        condition: Zero-arg callable; a truthy return value ends the wait.
        timeout: Maximum seconds to wait.
        description: Human-readable description for the failure message.
        interval: Seconds between polls.
        suppress_exceptions: When True (default), exceptions from `condition`
            are treated as "not ready yet" and reported only if the wait
            ultimately times out. Set False to fail fast on errors.

    Returns:
        The truthy value returned by `condition`.

    Raises:
        WaitTimeout: If the timeout elapses first (an AssertionError subclass,
            so pytest reports it as a test failure, not an error).
    """
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            result = condition()
            if result:
                return result
        except Exception as exc:
            if not suppress_exceptions:
                raise
            last_error = exc
        time.sleep(interval)
    raise WaitTimeout(
        f"Timed out after {timeout}s waiting for: {description}"
        + (f" (last error: {last_error})" if last_error else "")
    )


def wait_seconds(seconds: float, description: str = "bounded wait") -> None:
    """Bounded explicit delay for protocol backoff or external propagation.

    Prefer `wait_until` whenever an observable condition exists. This helper is
    intentionally named and described so remaining fixed waits are easy to grep
    and justify while the suite moves away from bare sleeps.
    """
    if seconds < 0:
        raise ValueError("seconds must be non-negative")
    time.sleep(seconds)


async def async_wait_seconds(seconds: float, description: str = "bounded async wait") -> None:
    """Async counterpart to `wait_seconds` for explicit protocol delays."""
    if seconds < 0:
        raise ValueError("seconds must be non-negative")
    try:
        await asyncio.wait_for(asyncio.Event().wait(), timeout=seconds)
    except TimeoutError:
        return
