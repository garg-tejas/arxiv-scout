from __future__ import annotations

from graph.survey import SurveyPipeline, SurveyResult
from models.enums import (
    AllowedAction,
    ArtifactStatusValue,
    ArtifactType,
    CheckpointType,
    PhaseType,
    SessionStatus,
    StreamEventType,
)
from models.session import SessionSnapshot
from models.survey import SurveyBrief, SurveyRevisionRequest, SurveySummary
from services.revision_service import RevisionService
from services.survey_service import SurveyInputs
from workflows import transitions
from workflows.context import SessionContext
from workflows.errors import SessionTransitionError


def survey_inputs(snapshot: SessionSnapshot) -> SurveyInputs:
    selected = set(snapshot.analysis_summary.selected_paper_ids)
    analyzed = {a.paper_id for a in snapshot.paper_analyses}
    papers = [
        p
        for p in snapshot.approved_paper_details
        if p.paper_id in selected and p.paper_id in analyzed
    ]
    return SurveyInputs(
        topic=snapshot.topic,
        steering=snapshot.steering_preferences,
        analysis_summary=snapshot.analysis_summary,
        papers=papers,
        analyses=snapshot.paper_analyses,
        comparison_rows=snapshot.method_comparison_table,
        citation_graph=snapshot.citation_graph,
    )


def _require_analysis(snapshot: SessionSnapshot) -> None:
    if not snapshot.analysis_summary.completed or not snapshot.paper_analyses:
        raise SessionTransitionError(
            "Complete analysis before starting survey generation."
        )


def _require_review(snapshot: SessionSnapshot) -> None:
    if (
        snapshot.current_checkpoint != CheckpointType.SURVEY_REVIEW
        or snapshot.final_survey_document is None
    ):
        raise SessionTransitionError("Session is not waiting at final survey review.")


class SurveyWorkflow:
    def __init__(
        self,
        *,
        context: SessionContext,
        pipeline: SurveyPipeline,
        revisions: RevisionService,
    ) -> None:
        self._ctx = context
        self._pipeline = pipeline
        self._revisions = revisions

    async def start(
        self, session_id: str, *, brief: SurveyBrief | None, skip: bool
    ) -> SessionSnapshot:
        if brief is None and not skip:
            return await self._ask_for_brief(session_id)

        snapshot = await self._ctx.claim(
            session_id,
            PhaseType.SURVEY,
            validate=_require_analysis,
            prepare=transitions.reset_survey,
            pending=transitions.SURVEY_ARTIFACTS,
        )
        await self._ctx.emit(
            snapshot, StreamEventType.PHASE_STARTED, "Survey generation started."
        )
        async with self._ctx.guarded(snapshot, message="Survey generation failed."):
            result = await self._pipeline.generate(
                session_id, survey_inputs(snapshot), brief
            )
            await self._publish_result(snapshot, result)
        await self._announce_review(snapshot)
        return snapshot

    async def revise(
        self, session_id: str, request: SurveyRevisionRequest
    ) -> SessionSnapshot:
        try:
            feedback = self._revisions.validate_revisions(request)
        except ValueError as exc:
            raise SessionTransitionError(str(exc)) from exc

        def validate(snapshot: SessionSnapshot) -> None:
            _require_review(snapshot)
            known = {s.section_id for s in snapshot.survey_sections}
            unknown = sorted(set(feedback) - known)
            if unknown:
                raise SessionTransitionError(
                    f"Unknown survey section IDs: {', '.join(unknown)}"
                )
            if snapshot.survey_brief is None:
                raise SessionTransitionError("Survey brief is missing.")

        snapshot = await self._ctx.claim(
            session_id,
            PhaseType.SURVEY,
            validate=validate,
            pending=(ArtifactType.SURVEY_SECTION, ArtifactType.FINAL_SURVEY_MARKDOWN),
        )
        brief = snapshot.survey_brief
        await self._ctx.emit(
            snapshot,
            StreamEventType.NODE_UPDATE,
            "Targeted survey section revision started.",
            data={"section_ids": list(feedback)},
        )
        async with self._ctx.guarded(snapshot, message="Survey revision failed."):
            if brief is None:
                raise SessionTransitionError("Survey brief is missing.")
            result = await self._pipeline.revise(
                session_id,
                survey_inputs(snapshot),
                brief,
                snapshot.theme_clusters,
                snapshot.survey_sections,
                feedback,
            )
            await self._publish_result(snapshot, result)
        await self._announce_review(snapshot)
        return snapshot

    async def approve(self, session_id: str) -> SessionSnapshot:
        async with self._ctx.locked(session_id) as snapshot:
            if snapshot.status == SessionStatus.RUNNING:
                raise SessionTransitionError("Session is already running a step.")
            if (
                snapshot.final_survey_document is None
                or snapshot.current_checkpoint != CheckpointType.SURVEY_REVIEW
            ):
                raise SessionTransitionError(
                    "Session is not waiting for final survey approval."
                )
            transitions.settle(
                snapshot,
                phase=PhaseType.SURVEY,
                status=SessionStatus.COMPLETED,
                actions=[AllowedAction.DOWNLOAD_SURVEY_MARKDOWN],
            )
            await self._ctx.persist(snapshot)
        await self._ctx.emit(
            snapshot,
            StreamEventType.PHASE_COMPLETED,
            "Survey approved and finalized.",
            data={"section_ids": snapshot.survey_summary.section_ids},
        )
        return snapshot

    async def markdown(self, session_id: str) -> str:
        snapshot = await self._ctx.load(session_id)
        if snapshot.final_survey_document is None:
            raise SessionTransitionError("Survey markdown is not ready yet.")
        return snapshot.final_survey_document.markdown

    async def _ask_for_brief(self, session_id: str) -> SessionSnapshot:
        async with self._ctx.locked(session_id) as snapshot:
            if snapshot.status == SessionStatus.RUNNING:
                raise SessionTransitionError("Session is already running a step.")
            _require_analysis(snapshot)
            transitions.wait_for_input(
                snapshot,
                phase=PhaseType.SURVEY,
                checkpoint=CheckpointType.SURVEY_BRIEF,
                message=transitions.SURVEY_BRIEF_MESSAGE,
                actions=transitions.SURVEY_BRIEF_ACTIONS,
            )
            await self._ctx.persist(snapshot)
        await self._ctx.emit_interrupt(snapshot)
        return snapshot

    async def _publish_result(
        self, snapshot: SessionSnapshot, result: SurveyResult
    ) -> None:
        snapshot.survey_brief = result.brief
        snapshot.theme_clusters = result.clusters
        snapshot.survey_sections = result.sections
        snapshot.final_survey_document = result.document
        snapshot.survey_summary = SurveySummary(
            section_ids=[s.section_id for s in result.sections],
            completed=True,
            cluster_count=len(result.clusters),
            brief_ready=True,
            markdown_ready=True,
        )
        transitions.set_artifacts(
            snapshot, transitions.SURVEY_ARTIFACTS, ArtifactStatusValue.READY
        )
        transitions.wait_for_input(
            snapshot,
            phase=PhaseType.SURVEY,
            checkpoint=CheckpointType.SURVEY_REVIEW,
            message=transitions.SURVEY_REVIEW_MESSAGE,
            actions=transitions.SURVEY_REVIEW_ACTIONS,
        )
        await self._ctx.persist(snapshot)

    async def _announce_review(self, snapshot: SessionSnapshot) -> None:
        document = snapshot.final_survey_document
        await self._ctx.emit(
            snapshot,
            StreamEventType.ARTIFACT_READY,
            "Final survey markdown is ready for review.",
            checkpoint=CheckpointType.SURVEY_REVIEW,
            artifact_type=ArtifactType.FINAL_SURVEY_MARKDOWN,
            data={"markdown": document.markdown if document else ""},
        )
        await self._ctx.emit_interrupt(snapshot)
