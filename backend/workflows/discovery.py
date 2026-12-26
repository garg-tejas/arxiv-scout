from __future__ import annotations

from models.discovery import SteeringPreferences
from models.enums import (
    AllowedAction,
    ArtifactStatusValue,
    ArtifactType,
    CheckpointType,
    PhaseType,
    StreamEventType,
)
from models.papers import CuratedPaper, MethodExtractionRow
from models.session import SessionSnapshot
from services.discovery_service import DiscoveryService
from services.seed_paper import parse_arxiv_id
from services.text import collapse_whitespace
from workflows import transitions
from workflows.context import SessionContext
from workflows.errors import SessionTransitionError

SHORTLIST_ARTIFACTS = (
    ArtifactType.SHORTLIST,
    ArtifactType.PRELIMINARY_METHOD_TABLE,
)


class DiscoveryWorkflow:
    def __init__(self, *, context: SessionContext, service: DiscoveryService) -> None:
        self._ctx = context
        self._service = service

    async def start_topic(self, session_id: str, topic: str) -> SessionSnapshot:
        normalized = collapse_whitespace(topic)

        def validate(_: SessionSnapshot) -> None:
            if not normalized:
                raise SessionTransitionError("Topic cannot be empty.")

        snapshot = await self._ctx.claim(
            session_id,
            PhaseType.DISCOVERY,
            validate=validate,
            pending=ArtifactType,
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.PHASE_STARTED,
            "Discovery topic interpretation started.",
            data={"topic": normalized},
        )
        async with self._ctx.guarded(
            snapshot, message="Discovery topic interpretation failed."
        ):
            interpretation = await self._service.interpret_topic(normalized)
            transitions.reset_discovery(snapshot, normalized)
            snapshot.search_interpretation = interpretation
            transitions.set_artifacts(
                snapshot,
                [ArtifactType.SEARCH_INTERPRETATION],
                ArtifactStatusValue.READY,
            )
            transitions.wait_for_input(
                snapshot,
                phase=PhaseType.DISCOVERY,
                checkpoint=CheckpointType.TOPIC_CONFIRMATION,
                message=transitions.TOPIC_CONFIRMATION_MESSAGE,
                actions=[AllowedAction.CONFIRM_TOPIC],
            )
            await self._ctx.persist(snapshot)
        await self._ctx.emit(
            snapshot,
            StreamEventType.ARTIFACT_READY,
            "Search interpretation is ready for confirmation.",
            checkpoint=CheckpointType.TOPIC_CONFIRMATION,
            artifact_type=ArtifactType.SEARCH_INTERPRETATION,
            data=interpretation.model_dump(mode="json"),
        )
        await self._ctx.emit_interrupt(snapshot)
        return snapshot

    async def start_paper(self, session_id: str, reference: str) -> SessionSnapshot:
        arxiv_id = parse_arxiv_id(reference)
        snapshot = await self._ctx.claim(
            session_id, PhaseType.DISCOVERY, pending=ArtifactType
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.PHASE_STARTED,
            f"Looking up arXiv:{arxiv_id}.",
            data={"arxiv_id": arxiv_id},
        )
        async with self._ctx.guarded(
            snapshot, message="Looking up the paper failed. Please try again."
        ):
            seed = await self._service.find_seed_paper(arxiv_id)
            transitions.reset_discovery(snapshot, seed.title, seed)
            transitions.wait_for_input(
                snapshot,
                phase=PhaseType.DISCOVERY,
                checkpoint=CheckpointType.TOPIC_CONFIRMATION,
                message=transitions.SEED_CONFIRMATION_MESSAGE,
                actions=[AllowedAction.CONFIRM_TOPIC],
            )
            await self._ctx.persist(snapshot)
        await self._ctx.emit_interrupt(snapshot)
        return snapshot

    async def confirm_topic(self, session_id: str) -> SessionSnapshot:
        snapshot = await self._ctx.claim(
            session_id,
            PhaseType.DISCOVERY,
            actions=[AllowedAction.CONFIRM_TOPIC],
            pending=SHORTLIST_ARTIFACTS,
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.NODE_UPDATE,
            "Starting point confirmed. Discovery fetch is running.",
            data={"topic": snapshot.topic},
        )
        async with self._ctx.guarded(snapshot, message="Discovery fetch failed."):
            shortlist, rows = await self._shortlist(
                snapshot, snapshot.steering_preferences
            )
            await self._save_shortlist(snapshot, shortlist, rows)
        await self._announce_shortlist(
            snapshot, "Curated shortlist is ready for review."
        )
        return snapshot

    async def nudge(self, session_id: str, text: str) -> SessionSnapshot:
        nudge_text = collapse_whitespace(text)

        def validate(_: SessionSnapshot) -> None:
            if not nudge_text:
                raise SessionTransitionError("Nudge text cannot be empty.")

        snapshot = await self._ctx.claim(
            session_id,
            PhaseType.DISCOVERY,
            actions=[AllowedAction.NUDGE_DISCOVERY],
            validate=validate,
            pending=SHORTLIST_ARTIFACTS,
        )
        async with self._ctx.guarded(snapshot, message="Discovery steering failed."):
            steering = await self._service.merge_steering_preferences(
                current=snapshot.steering_preferences, nudge_text=nudge_text
            )
            await self._ctx.emit(
                snapshot,
                StreamEventType.NODE_UPDATE,
                "Discovery steering updated. Regenerating shortlist.",
                data={
                    "nudge_text": nudge_text,
                    "steering_preferences": steering.model_dump(mode="json"),
                },
            )
            shortlist, rows = await self._shortlist(snapshot, steering)
            snapshot.steering_preferences = steering
            await self._save_shortlist(snapshot, shortlist, rows)
        await self._announce_shortlist(
            snapshot, "Updated shortlist is ready after applying the steering nudge."
        )
        return snapshot

    async def update_approved_papers(
        self, session_id: str, paper_ids: list[str]
    ) -> SessionSnapshot:
        async with self._ctx.locked(session_id) as snapshot:
            transitions.require_action(snapshot, AllowedAction.UPDATE_APPROVED_PAPERS)
            pool = {
                paper.paper_id: paper
                for paper in (
                    *snapshot.approved_paper_details,
                    *snapshot.latest_shortlist,
                )
            }
            approved: list[CuratedPaper] = []
            for raw_id in paper_ids:
                paper_id = raw_id.strip()
                if not paper_id or any(p.paper_id == paper_id for p in approved):
                    continue
                if paper_id not in pool:
                    raise SessionTransitionError(
                        f"Paper '{paper_id}' is not in the current shortlist or prior approvals."
                    )
                approved.append(pool[paper_id])
            snapshot.approved_paper_details = approved
            snapshot.approved_papers = [paper.paper_id for paper in approved]
            await self._ctx.persist(snapshot)
        await self._ctx.emit(
            snapshot,
            StreamEventType.NODE_UPDATE,
            "Approved paper list updated.",
            phase=PhaseType.DISCOVERY,
            checkpoint=CheckpointType.SHORTLIST_REVIEW,
            data={"approved_papers": snapshot.approved_papers},
        )
        return snapshot

    async def _shortlist(
        self, snapshot: SessionSnapshot, steering: SteeringPreferences
    ) -> tuple[list[CuratedPaper], list[MethodExtractionRow]]:
        if snapshot.seed_paper is not None:
            return await self._service.build_seed_shortlist(
                seed=snapshot.seed_paper, steering=steering
            )
        if snapshot.search_interpretation is None:
            raise SessionTransitionError("Session has no interpreted topic.")
        return await self._service.build_shortlist(
            topic=snapshot.topic or "",
            interpretation=snapshot.search_interpretation,
            steering=steering,
        )

    async def _save_shortlist(
        self,
        snapshot: SessionSnapshot,
        shortlist: list[CuratedPaper],
        rows: list[MethodExtractionRow],
    ) -> None:
        snapshot.latest_shortlist = shortlist
        snapshot.preliminary_method_table = rows
        transitions.set_artifacts(
            snapshot, SHORTLIST_ARTIFACTS, ArtifactStatusValue.READY
        )
        transitions.wait_for_input(
            snapshot,
            phase=PhaseType.DISCOVERY,
            checkpoint=CheckpointType.SHORTLIST_REVIEW,
            message=transitions.SHORTLIST_REVIEW_MESSAGE,
            actions=transitions.SHORTLIST_ACTIONS,
        )
        await self._ctx.persist(snapshot)

    async def _announce_shortlist(
        self, snapshot: SessionSnapshot, message: str
    ) -> None:
        checkpoint = CheckpointType.SHORTLIST_REVIEW
        await self._ctx.emit(
            snapshot,
            StreamEventType.ARTIFACT_READY,
            message,
            checkpoint=checkpoint,
            artifact_type=ArtifactType.SHORTLIST,
            data={
                "papers": [p.model_dump(mode="json") for p in snapshot.latest_shortlist]
            },
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.ARTIFACT_READY,
            "Preliminary method extraction table is ready.",
            checkpoint=checkpoint,
            artifact_type=ArtifactType.PRELIMINARY_METHOD_TABLE,
            data={
                "rows": [
                    r.model_dump(mode="json") for r in snapshot.preliminary_method_table
                ]
            },
        )
        await self._ctx.emit_interrupt(snapshot)
