from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from models.clock import utc_now
from models.enums import StreamEventType
from models.session import SessionSnapshot
from models.survey import SurveyBrief, SurveyRevisionRequest
from services.artifact_service import ArtifactService
from workflows.analysis import AnalysisWorkflow
from workflows.context import SessionContext
from workflows.discovery import DiscoveryWorkflow
from workflows.survey import SurveyWorkflow


class SessionService:
    """The API's entry point: creates sessions and routes each action to its phase."""

    def __init__(
        self,
        *,
        context: SessionContext,
        artifacts: ArtifactService,
        discovery: DiscoveryWorkflow,
        analysis: AnalysisWorkflow,
        survey: SurveyWorkflow,
    ) -> None:
        self._ctx = context
        self._artifacts = artifacts
        self._discovery = discovery
        self._analysis = analysis
        self._survey = survey

    async def create_session(self) -> SessionSnapshot:
        now = utc_now()
        snapshot = SessionSnapshot(
            session_id=str(uuid4()),
            artifact_status=self._artifacts.build_initial_artifact_status(),
            last_updated_at=now,
        )
        await self._ctx.store.create_session(
            snapshot,
            created_at=now,
            expires_at=now + timedelta(days=self._ctx.ttl_days),
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.NODE_UPDATE,
            "Session created.",
            data={"status": snapshot.status.value},
        )
        return snapshot

    async def get_session_snapshot(self, session_id: str) -> SessionSnapshot:
        return await self._ctx.load(session_id)

    async def start_topic_interpretation(
        self, session_id: str, topic: str
    ) -> SessionSnapshot:
        return await self._discovery.start_topic(session_id, topic)

    async def start_from_paper(self, session_id: str, paper: str) -> SessionSnapshot:
        return await self._discovery.start_paper(session_id, paper)

    async def confirm_topic_interpretation(self, session_id: str) -> SessionSnapshot:
        return await self._discovery.confirm_topic(session_id)

    async def update_approved_papers(
        self, session_id: str, paper_ids: list[str]
    ) -> SessionSnapshot:
        return await self._discovery.update_approved_papers(session_id, paper_ids)

    async def apply_discovery_nudge(
        self, session_id: str, text: str
    ) -> SessionSnapshot:
        return await self._discovery.nudge(session_id, text)

    async def start_analysis(
        self, session_id: str, paper_ids: list[str]
    ) -> SessionSnapshot:
        return await self._analysis.start(session_id, paper_ids)

    async def start_survey(
        self, session_id: str, *, brief: SurveyBrief | None, skip: bool
    ) -> SessionSnapshot:
        return await self._survey.start(session_id, brief=brief, skip=skip)

    async def revise_survey(
        self, session_id: str, request: SurveyRevisionRequest
    ) -> SessionSnapshot:
        return await self._survey.revise(session_id, request)

    async def approve_survey(self, session_id: str) -> SessionSnapshot:
        return await self._survey.approve(session_id)

    async def get_survey_markdown(self, session_id: str) -> str:
        return await self._survey.markdown(session_id)
