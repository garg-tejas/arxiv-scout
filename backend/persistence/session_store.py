from __future__ import annotations

import json
import logging
from datetime import datetime

import aiosqlite
from pydantic import ValidationError

from models.events import StreamEvent
from models.session import SessionSnapshot
from persistence.database import DatabaseManager

logger = logging.getLogger(__name__)


class SessionStore:
    def __init__(self, database: DatabaseManager) -> None:
        self.database = database

    async def create_session(
        self,
        snapshot: SessionSnapshot,
        *,
        created_at: datetime,
        expires_at: datetime,
    ) -> None:
        await self.database.connection.execute(
            """
            INSERT INTO sessions (session_id, snapshot_json, created_at, updated_at, expires_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                snapshot.session_id,
                snapshot.model_dump_json(),
                created_at.isoformat(),
                snapshot.last_updated_at.isoformat(),
                expires_at.isoformat(),
            ),
        )
        await self.database.connection.commit()

    async def get_session_snapshot(self, session_id: str) -> SessionSnapshot | None:
        cursor = await self.database.connection.execute(
            "SELECT session_id, snapshot_json FROM sessions WHERE session_id = ?",
            (session_id,),
        )
        row = await cursor.fetchone()
        return None if row is None else _parse(row)

    async def update_session_snapshot(
        self,
        snapshot: SessionSnapshot,
        *,
        expires_at: datetime,
    ) -> None:
        await self.database.connection.execute(
            """
            UPDATE sessions
            SET snapshot_json = ?, updated_at = ?, expires_at = ?
            WHERE session_id = ?
            """,
            (
                snapshot.model_dump_json(),
                snapshot.last_updated_at.isoformat(),
                expires_at.isoformat(),
                snapshot.session_id,
            ),
        )
        await self.database.connection.commit()

    async def append_event(self, event: StreamEvent) -> StreamEvent:
        cursor = await self.database.connection.execute(
            """
            INSERT INTO session_events (session_id, event_type, payload_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                event.session_id,
                event.event_type.value,
                event.model_dump_json(),
                event.occurred_at.isoformat(),
            ),
        )
        await self.database.connection.commit()
        event.id = cursor.lastrowid
        return event

    async def get_events_after(
        self,
        session_id: str,
        last_event_id: int | None,
    ) -> list[StreamEvent]:
        if last_event_id is None:
            query = """
                SELECT id, payload_json
                FROM session_events
                WHERE session_id = ?
                ORDER BY id ASC
            """
            params: tuple[str | int, ...] = (session_id,)
        else:
            query = """
                SELECT id, payload_json
                FROM session_events
                WHERE session_id = ? AND id > ?
                ORDER BY id ASC
            """
            params = (session_id, last_event_id)

        cursor = await self.database.connection.execute(query, params)
        rows = await cursor.fetchall()
        events: list[StreamEvent] = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            payload["id"] = row["id"]
            events.append(StreamEvent.model_validate(payload))
        return events

    async def list_running(self) -> list[SessionSnapshot]:
        cursor = await self.database.connection.execute(
            """
            SELECT session_id, snapshot_json
            FROM sessions
            WHERE CASE WHEN json_valid(snapshot_json)
                THEN json_extract(snapshot_json, '$.status') = 'running'
                ELSE 0 END
            """
        )
        snapshots = (_parse(row) for row in await cursor.fetchall())
        return [snapshot for snapshot in snapshots if snapshot is not None]

    async def ping(self) -> None:
        await self.database.connection.execute("SELECT 1")

    async def delete_expired_sessions(self, cutoff: datetime) -> int:
        cursor = await self.database.connection.execute(
            "DELETE FROM sessions WHERE expires_at < ?",
            (cutoff.isoformat(),),
        )
        await self.database.connection.commit()
        return cursor.rowcount or 0


def _parse(row: aiosqlite.Row) -> SessionSnapshot | None:
    """A snapshot written by an incompatible version reads as missing, not a crash."""
    try:
        return SessionSnapshot.model_validate_json(row["snapshot_json"])
    except ValidationError:
        logger.warning("Session %s cannot be read; ignoring it", row["session_id"])
        return None
