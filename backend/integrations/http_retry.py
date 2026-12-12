from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from email.utils import parsedate_to_datetime

import httpx

logger = logging.getLogger(__name__)

MIN_RETRY_WAIT_SECONDS = 0.5


class MinimumIntervalGate:
    """Serializes calls and keeps a minimum delay between their start times."""

    def __init__(self, min_interval_seconds: float) -> None:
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
    """Send through the gate, retrying only on HTTP 429."""
    for attempt in range(max_retries + 1):
        response = await gate.run(send)
        if response.status_code != httpx.codes.TOO_MANY_REQUESTS:
            response.raise_for_status()
            return response
        if attempt == max_retries:
            response.raise_for_status()
        wait = retry_wait_seconds(response, attempt, backoff_seconds=backoff_seconds)
        logger.warning(
            "%s rate limited; retry %d/%d in %.2fs",
            label,
            attempt + 1,
            max_retries,
            wait,
        )
        await asyncio.sleep(wait)
    raise AssertionError("unreachable: the final attempt returns or raises")
