from __future__ import annotations

from graph.analysis import AnalysisPipeline
from models.analysis import AnalysisSummary
from models.enums import (
    AllowedAction,
    AnalysisQuality,
    ArtifactStatusValue,
    ArtifactType,
    CheckpointType,
    PhaseType,
    SessionStatus,
    StreamEventType,
)
from models.papers import CuratedPaper
from models.session import SessionSnapshot
from workflows import transitions
from workflows.context import SessionContext
from workflows.errors import SessionExecutionError, SessionTransitionError

PENDING_ARTIFACTS = (*transitions.ANALYSIS_ARTIFACTS, *transitions.SURVEY_ARTIFACTS)


class AnalysisWorkflow:
    def __init__(
        self,
        *,
        context: SessionContext,
        pipeline: AnalysisPipeline,
        paper_cap: int,
    ) -> None:
        self._ctx = context
        self._pipeline = pipeline
        self._cap = paper_cap

    async def start(self, session_id: str, paper_ids: list[str]) -> SessionSnapshot:
        requested = list(dict.fromkeys(p.strip() for p in paper_ids if p.strip()))
        if not requested:
            snapshot = await self._ask_for_selection(session_id)
            if snapshot is not None:
                return snapshot

        selected: list[CuratedPaper] = []

        def validate(snapshot: SessionSnapshot) -> None:
            selected[:] = self._resolve(snapshot, requested)

        snapshot = await self._ctx.claim(
            session_id,
            PhaseType.ANALYSIS,
            validate=validate,
            prepare=lambda s: self._prepare(s, selected),
            pending=PENDING_ARTIFACTS,
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.PHASE_STARTED,
            "Paper analysis started.",
            data={"paper_ids": [p.paper_id for p in selected]},
        )
        async with self._ctx.guarded(snapshot, message="Analysis pipeline failed."):
            result = await self._pipeline.run(session_id, selected)
            if not result.analyses:
                raise SessionExecutionError("No paper could be analyzed.")
            self._apply(snapshot, result)
            await self._ctx.persist(snapshot)
        await self._publish(snapshot, result)
        return snapshot

    async def _ask_for_selection(self, session_id: str) -> SessionSnapshot | None:
        """Over the cap with no selection: ask the user to pick; otherwise None."""
        async with self._ctx.locked(session_id) as snapshot:
            if snapshot.status == SessionStatus.RUNNING:
                raise SessionTransitionError("Session is already running a step.")
            if not snapshot.approved_papers:
                raise SessionTransitionError(
                    "At least one approved paper is required before analysis can start."
                )
            if len(snapshot.approved_papers) <= self._cap:
                return None
            transitions.reset_analysis(snapshot)
            transitions.wait_for_input(
                snapshot,
                phase=PhaseType.ANALYSIS,
                checkpoint=CheckpointType.ANALYSIS_SELECTION,
                message=f"Select up to {self._cap} approved papers to analyze.",
                actions=[AllowedAction.SELECT_ANALYSIS_PAPERS],
            )
            await self._ctx.persist(snapshot)
        await self._ctx.emit_interrupt(snapshot)
        return snapshot

    def _resolve(
        self, snapshot: SessionSnapshot, requested: list[str]
    ) -> list[CuratedPaper]:
        if not snapshot.approved_papers:
            raise SessionTransitionError(
                "At least one approved paper is required before analysis can start."
            )
        ids = requested or list(snapshot.approved_papers)
        if len(ids) > self._cap:
            raise SessionTransitionError(
                f"Analysis accepts at most {self._cap} paper IDs per run."
            )
        outside = [pid for pid in ids if pid not in snapshot.approved_papers]
        if outside:
            raise SessionTransitionError(
                f"Selected paper IDs are not in the approved set: {', '.join(outside)}"
            )
        details = {p.paper_id: p for p in snapshot.approved_paper_details}
        missing = [pid for pid in ids if pid not in details]
        if missing:
            raise SessionTransitionError(
                f"Missing metadata for approved paper(s): {', '.join(missing)}"
            )
        return [details[pid] for pid in ids]

    @staticmethod
    def _prepare(snapshot: SessionSnapshot, selected: list[CuratedPaper]) -> None:
        transitions.reset_analysis(snapshot)
        snapshot.analysis_summary = AnalysisSummary(
            selected_paper_ids=[p.paper_id for p in selected]
        )

    @staticmethod
    def _apply(snapshot: SessionSnapshot, result) -> None:
        graph = result.citation_graph
        snapshot.paper_analyses = result.analyses
        snapshot.method_comparison_table = result.comparison_table
        snapshot.citation_graph = graph
        snapshot.analysis_summary = AnalysisSummary(
            selected_paper_ids=snapshot.analysis_summary.selected_paper_ids,
            completed=True,
            degraded_paper_ids=[
                a.paper_id
                for a in result.analyses
                if a.analysis_quality != AnalysisQuality.FULL_TEXT
            ],
            failed_paper_ids=result.failed_paper_ids,
            comparison_row_count=len(result.comparison_table),
            retained_context_node_count=len(graph.context_nodes),
            lineage_path_count=len(graph.lineage_paths),
            citation_graph_summary=graph.narrative_summary,
        )
        transitions.set_artifacts(
            snapshot, transitions.ANALYSIS_ARTIFACTS, ArtifactStatusValue.READY
        )
        transitions.settle(
            snapshot,
            phase=PhaseType.ANALYSIS,
            status=SessionStatus.IDLE,
            actions=[AllowedAction.START_SURVEY],
        )

    async def _publish(self, snapshot: SessionSnapshot, result) -> None:
        summary = snapshot.analysis_summary
        await self._ctx.emit(
            snapshot,
            StreamEventType.ARTIFACT_READY,
            "Citation graph and lineage summary are ready.",
            artifact_type=ArtifactType.CITATION_GRAPH,
            data=result.citation_graph.model_dump(mode="json"),
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.ARTIFACT_READY,
            "Method comparison table is ready.",
            artifact_type=ArtifactType.METHOD_COMPARISON_TABLE,
            data={"rows": [r.model_dump(mode="json") for r in result.comparison_table]},
        )
        await self._ctx.emit(
            snapshot,
            StreamEventType.PHASE_COMPLETED,
            "Per-paper analysis completed.",
            data=summary.model_dump(mode="json"),
        )
