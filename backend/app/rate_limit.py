from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable

from fastapi import HTTPException, Request, status

WINDOW_SECONDS = 60.0
MAX_TRACKED_CLIENTS = 10_000


class RateLimiter:
    """Sliding one-minute window per client, in memory."""

    def __init__(
        self, *, per_minute: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = per_minute
        self._clock = clock
        self._requests: dict[str, deque[float]] = {}

    def retry_after(self, client: str) -> int | None:
        """Count a request; return seconds to wait if the client is over the limit."""
        if self._limit <= 0:
            return None
        now = self._clock()
        if client not in self._requests and len(self._requests) >= MAX_TRACKED_CLIENTS:
            self._forget_idle(now)
        recent = self._requests.setdefault(client, deque())
        while recent and recent[0] <= now - WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= self._limit:
            return max(1, math.ceil(recent[0] + WINDOW_SECONDS - now))
        recent.append(now)
        return None

    def _forget_idle(self, now: float) -> None:
        self._requests = {
            client: recent
            for client, recent in self._requests.items()
            if recent and recent[-1] > now - WINDOW_SECONDS
        }


def client_address(request: Request, trusted_proxies: int) -> str:
    """The caller's address, read through the given number of trusted proxies.

    Each proxy appends the address it saw to X-Forwarded-For, so only the last
    `trusted_proxies` entries can be believed; anything before them is caller input.
    """
    if trusted_proxies > 0:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")
        hops = [hop.strip() for hop in forwarded if hop.strip()]
        if len(hops) >= trusted_proxies:
            return hops[-trusted_proxies]
    return request.client.host if request.client else "unknown"


async def limit_writes(request: Request) -> None:
    """Rate limit state-changing requests; reads and event streams stay free."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    container = request.app.state.container
    client = client_address(request, container.settings.trusted_proxies)
    wait = container.rate_limiter.retry_after(client)
    if wait is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many requests. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
