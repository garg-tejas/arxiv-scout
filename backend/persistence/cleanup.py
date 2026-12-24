from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from persistence.session_store import SessionStore

logger = logging.getLogger(__name__)

CLEANUP_INTERVAL_SECONDS = 3600


async def cleanup_expired_sessions(session_store: SessionStore) -> int:
    return await session_store.delete_expired_sessions(datetime.now(UTC))


async def run_periodic_cleanup(
    session_store: SessionStore, *, interval_seconds: float = CLEANUP_INTERVAL_SECONDS
) -> None:
    """Delete expired sessions until cancelled."""
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await cleanup_expired_sessions(session_store)
        except Exception:  # keep the loop alive; the next pass retries
            logger.exception("Session cleanup failed")
