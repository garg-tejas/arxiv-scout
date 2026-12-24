from __future__ import annotations

from datetime import UTC, datetime

from persistence.database import DatabaseManager


class BudgetExceededError(RuntimeError):
    """Today's LLM token budget is used up."""


class UsageBudget:
    """Counts LLM tokens per UTC day in SQLite and refuses work over the limit.

    The count survives restarts. Calls already in flight when the limit is reached
    still finish, so the overshoot is bounded by the LLM concurrency cap.
    """

    def __init__(self, database: DatabaseManager, *, daily_token_limit: int) -> None:
        self._database = database
        self._limit = daily_token_limit

    async def ensure_available(self) -> None:
        if self._limit > 0 and await self.tokens_today() >= self._limit:
            raise BudgetExceededError(
                "The daily LLM budget is used up. It resets at 00:00 UTC."
            )

    async def record(self, tokens: int) -> None:
        await self._database.connection.execute(
            """
            INSERT INTO llm_usage (day, calls, tokens) VALUES (?, 1, ?)
            ON CONFLICT(day) DO UPDATE SET
                calls = calls + 1, tokens = tokens + excluded.tokens
            """,
            (_today(), tokens),
        )
        await self._database.connection.commit()

    async def tokens_today(self) -> int:
        cursor = await self._database.connection.execute(
            "SELECT tokens FROM llm_usage WHERE day = ?", (_today(),)
        )
        row = await cursor.fetchone()
        return int(row["tokens"]) if row else 0


def _today() -> str:
    return datetime.now(UTC).date().isoformat()
