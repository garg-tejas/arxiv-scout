from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from email.utils import parsedate_to_datetime

import httpx

logger = logging.getLogger(__name__)

MIN_RETRY_WAIT_SECONDS = 0.5
# A longer wait would hold the session in a running step, so the call gives up.
MAX_RETRY_WAIT_SECONDS = 60.0


class MinimumIntervalGate:
    """Keeps a minimum delay between the start times of calls.

    Calls also wait for each other to finish unless `overlap` is set, which suits
    a service that limits the request rate but not the open connections.
    """

    def __init__(self, min_interval_seconds: float, *, overlap: bool = False) -> None:
        self._overlap = overlap
        self._min_interval_seconds = max(min_interval_seconds, 0.0)
        self._last_started_at = 0.0
        self._lock = asyncio.Lock()

    async def run(
        self, operation: Callable[[], Awaitable[httpx.Response]]
    ) -> httpx.Response:
        async with self._lock:
            wait = self._min_interval_seconds - (
                time.monotonic() - self._last_started_at
            )
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_started_at = time.monotonic()
            if not self._overlap:
                return await operation()
        return await operation()


def retry_wait_seconds(
    response: httpx.Response, attempt: int, *, backoff_seconds: float
) -> float:
    """Honour Retry-After (seconds or HTTP date); otherwise back off exponentially."""
    retry_after = response.headers.get("retry-after")
    if retry_after:
        try:
            return max(float(retry_after), MIN_RETRY_WAIT_SECONDS)
        except ValueError:
            try:
                target = parsedate_to_datetime(retry_after).timestamp()
            except (TypeError, ValueError):
                pass
            else:
                return max(target - time.time(), MIN_RETRY_WAIT_SECONDS)
    return backoff_seconds * (2**attempt)


async def get_with_rate_limit_retries(
    send: Callable[[], Awaitable[httpx.Response]],
    *,
    gate: MinimumIntervalGate,
    max_retries: int,
    backoff_seconds: float,
    label: str,
) -> httpx.Response:
    """Send through the gate, retrying only on HTTP 429 with a bearable wait."""
    for attempt in range(max_retries + 1):
        response = await gate.run(send)
        if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
            response.raise_for_status()
            return response
        wait = retry_wait_seconds(response, attempt, backoff_seconds=backoff_seconds)
        if attempt == max_retries or wait > MAX_RETRY_WAIT_SECONDS:
            response.raise_for_status()
        logger.warning(
            "%s rate limited; retry %d/%d in %.2fs",
            label,
            attempt + 1,
            max_retries,
            wait,
        )
        await asyncio.sleep(wait)
    raise AssertionError("unreachable: the final attempt returns or raises")
