from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

from models.clock import utc_now
from models.enums import (
    AllowedAction,
    ArtifactType,
    CheckpointType,
    PhaseType,
    SessionStatus,
    StreamEventType,
)
from models.events import StreamEvent
from models.session import SessionSnapshot
from persistence.session_store import SessionStore
from persistence.usage_store import BudgetExceededError, UsageBudget
from services.seed_paper import SeedPaperError
from services.stream_service import StreamService
from workflows import transitions
from workflows.errors import (
    SessionExecutionError,
    SessionNotFoundError,
    SessionTransitionError,
)

logger = logging.getLogger(__name__)

RESTART_MESSAGE = "The server restarted while this step was running. Please retry."


class SessionContext:
    """Shared plumbing for the phase workflows: storage, events, locking, failure."""

    def __init__(
        self,
        *,
        store: SessionStore,
        streams: StreamService,
        budget: UsageBudget,
        ttl_days: int,
        analysis_paper_cap: int,
    ) -> None:
        self.store = store
        self.streams = streams
        self.budget = budget
        self.ttl_days = ttl_days
        self.analysis_paper_cap = analysis_paper_cap
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )

    async def load(self, session_id: str) -> SessionSnapshot:
        snapshot = await self.store.get_session_snapshot(session_id)
        if snapshot is None:
            raise SessionNotFoundError(f"Session {session_id} was not found.")
        snapshot.analysis_paper_cap = self.analysis_paper_cap
        return snapshot

    async def persist(self, snapshot: SessionSnapshot) -> None:
        snapshot.last_updated_at = utc_now()
        await self.store.update_session_snapshot(
            snapshot,
            expires_at=snapshot.last_updated_at + timedelta(days=self.ttl_days),
        )

    @asynccontextmanager
    async def locked(self, session_id: str) -> AsyncIterator[SessionSnapshot]:
        """Hold the session's lock while reading and updating its snapshot."""
        lock = self._locks.get(session_id)
        if lock is None:
            lock = self._locks[session_id] = asyncio.Lock()
        async with lock:
            yield await self.load(session_id)

    async def claim(
        self,
        session_id: str,
        phase: PhaseType,
        *,
        actions: Iterable[AllowedAction] = (),
        validate: Callable[[SessionSnapshot], None] | None = None,
        pending: Iterable[ArtifactType] = (),
    ) -> SessionSnapshot:
        """Atomically check the session can run, then mark it RUNNING.

        `actions` are the offered actions this step answers; none means it can start
        from any idle state. Existing results stay until the step succeeds.

        A second request arriving while a step is running fails here instead of
        starting a duplicate run.
        """
        async with self.locked(session_id) as snapshot:
            if snapshot.status == SessionStatus.RUNNING:
                raise SessionTransitionError("Session is already running a step.")
            required = tuple(actions)
            if required:
                transitions.require_action(snapshot, *required)
            if validate is not None:
                validate(snapshot)
            await self.budget.ensure_available()
            transitions.begin(snapshot, phase, pending=pending)
            await self.persist(snapshot)
            return snapshot

    async def emit(
        self,
        snapshot: SessionSnapshot,
        event_type: StreamEventType,
        message: str,
        *,
        phase: PhaseType | None = None,
        checkpoint: CheckpointType = CheckpointType.NONE,
        artifact_type: ArtifactType | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        await self.streams.publish(
            StreamEvent(
                session_id=snapshot.session_id,
                event_type=event_type,
                phase=phase or snapshot.current_phase,
                checkpoint=checkpoint,
                artifact_type=artifact_type,
                message=message,
                data=data or {},
            )
        )

    async def emit_interrupt(self, snapshot: SessionSnapshot) -> None:
        interrupt = snapshot.pending_interrupt
        if interrupt is None:
            return
        await self.emit(
            snapshot,
            StreamEventType.INTERRUPT,
            interrupt.message,
            checkpoint=interrupt.checkpoint,
            data=interrupt.model_dump(mode="json"),
        )

    @asynccontextmanager
    async def guarded(
        self, snapshot: SessionSnapshot, *, message: str
    ) -> AsyncIterator[None]:
        """Turn any failure of the wrapped step into a recoverable ERROR state."""
        try:
            yield
        except asyncio.CancelledError:
            await asyncio.shield(self._record_failure(snapshot, RESTART_MESSAGE))
            raise
        except (BudgetExceededError, SeedPaperError) as exc:
            await self._record_failure(snapshot, str(exc))
            raise
        except Exception as exc:
            logger.exception("%s (session %s)", message, snapshot.session_id)
            await self._record_failure(snapshot, message)
            raise SessionExecutionError(message) from exc

    async def _record_failure(self, snapshot: SessionSnapshot, message: str) -> None:
        phase = snapshot.current_phase
        transitions.fail(snapshot)
        await self.persist(snapshot)
        await self.emit(snapshot, StreamEventType.ERROR, message, phase=phase)

    async def recover_interrupted(self) -> int:
        """Mark sessions left RUNNING by a previous process as failed."""
        recovered = 0
        for snapshot in await self.store.list_running():
            await self._record_failure(snapshot, RESTART_MESSAGE)
            recovered += 1
        return recovered
