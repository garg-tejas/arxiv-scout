"""Survey flow through the real service, graph, store and checkpointer; only the LLM is faked."""

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from graph.survey import build_survey_graph
from models.analysis import MethodComparisonRow, PaperAnalysis
from models.enums import AllowedAction, ReviewVerdict, SessionStatus
from models.papers import CuratedPaper
from models.survey import (
    SectionReviewResult,
    SurveyAssemblyDraft,
    SurveyBrief,
    SurveyRevisionRequest,
    SurveyRevisionRequestItem,
    SurveySectionDraft,
    ThemeCluster,
    ThemeClusterBatch,
)
from persistence.database import DatabaseManager
from persistence.session_store import SessionStore
from services.artifact_service import ArtifactService
from services.revision_service import RevisionService
from services.session_service import SessionExecutionError, SessionService
from services.stream_service import StreamService
from services.survey_service import SurveyService


class FakeRouter:
    def __init__(self):
        self.themes = ["alpha", "beta"]
        self.verdict = ReviewVerdict.ACCEPT
        self.calls: list[str] = []
        self.fail_on: type | None = None
        self.drafts = 0

    async def generate_structured(self, *, schema_type, **kwargs):
        self.calls.append(schema_type.__name__)
        if schema_type is self.fail_on:
            raise RuntimeError("provider said: secret-detail")
        if schema_type is SurveyBrief:
            return SurveyBrief(angle="Fixture angle", audience="reviewers")
        if schema_type is ThemeClusterBatch:
            return ThemeClusterBatch(
                clusters=[
                    ThemeCluster(
                        cluster_id=name,
                        title=name,
                        description=name,
                        paper_ids=[f"p{i}"],
                    )
                    for i, name in enumerate(self.themes)
                ]
            )
        if schema_type is SurveySectionDraft:
            self.drafts += 1
            return SurveySectionDraft(
                title="Section", content_markdown=f"draft {self.drafts}"
            )
        if schema_type is SectionReviewResult:
            return SectionReviewResult(verdict=self.verdict, feedback="tighten")
        return SurveyAssemblyDraft(introduction="intro", conclusion="outro")


class SurveyFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        database = DatabaseManager(Path(tmp.name) / "app.db")
        await database.connect()
        await database.initialize()
        self.addAsyncCleanup(database.close)

        saver = AsyncSqliteSaver.from_conn_string(str(Path(tmp.name) / "graph.db"))
        checkpointer = await saver.__aenter__()
        self.addAsyncCleanup(saver.__aexit__, None, None, None)

        self.router = FakeRouter()
        self.store = SessionStore(database)
        streams = StreamService(session_store=self.store, heartbeat_seconds=1)
        survey = SurveyService(llm_router=self.router)
        self.service = SessionService(
            session_store=self.store,
            artifact_service=ArtifactService(),
            analysis_service=None,
            citation_graph_service=None,
            discovery_service=None,
            stream_service=streams,
            revision_service=RevisionService(),
            survey_service=survey,
            ttl_days=7,
            analysis_paper_cap=8,
            discovery_graph=None,
            analysis_graph=None,
            survey_graph=build_survey_graph(
                survey_service=survey, stream_service=streams, checkpointer=checkpointer
            ),
        )
        self.session_id = await self._analysed_session()

    async def _analysed_session(self) -> str:
        snapshot = await self.service.create_session()
        papers = [CuratedPaper(paper_id=f"p{i}", title=f"Paper {i}") for i in range(4)]
        snapshot.latest_shortlist = papers
        snapshot.analysis_summary.completed = True
        snapshot.analysis_summary.selected_paper_ids = [p.paper_id for p in papers]
        snapshot.paper_analyses = [PaperAnalysis(paper_id=p.paper_id) for p in papers]
        snapshot.method_comparison_table = [
            MethodComparisonRow(paper_id=p.paper_id, title=p.title) for p in papers
        ]
        await self.store.update_session_snapshot(
            snapshot, expires_at=snapshot.last_updated_at + timedelta(days=7)
        )
        return snapshot.session_id

    async def _start(self, brief=None):
        return await self.service.start_survey(self.session_id, brief=brief, skip=True)

    async def _revise(self, section_id):
        request = SurveyRevisionRequest(
            revisions=[
                SurveyRevisionRequestItem(section_id=section_id, feedback="shorter")
            ]
        )
        return await self.service.revise_survey(self.session_id, request)

    @staticmethod
    def _ids(snapshot):
        return [section.section_id for section in snapshot.survey_sections]

    async def test_generates_a_document(self):
        snapshot = await self._start()
        self.assertEqual(snapshot.status, SessionStatus.WAITING_FOR_INPUT)
        self.assertEqual(
            self._ids(snapshot), ["alpha", "beta", "general-method-directions"]
        )
        self.assertIn("## Conclusion", snapshot.final_survey_document.markdown)

    async def test_revision_redrafts_only_the_target_and_keeps_order(self):
        before = await self._start()
        self.router.calls.clear()
        self.router.themes = ["renamed", "changed"]

        after = await self._revise("alpha")

        self.assertEqual(self._ids(after), self._ids(before))
        self.assertNotIn("ThemeClusterBatch", self.router.calls)
        self.assertEqual(self.router.calls.count("SurveySectionDraft"), 1)
        self.assertNotEqual(
            after.survey_sections[0].content_markdown,
            before.survey_sections[0].content_markdown,
        )
        self.assertEqual(
            after.survey_sections[1].content_markdown,
            before.survey_sections[1].content_markdown,
        )

    async def test_rerun_discards_previous_sections(self):
        await self._start()
        self.router.themes = ["gamma", "delta"]
        snapshot = await self._start()
        self.assertEqual(
            self._ids(snapshot), ["gamma", "delta", "general-method-directions"]
        )

    async def test_reviewer_can_force_at_most_two_redrafts_per_section(self):
        self.router.verdict = ReviewVerdict.REVISE
        snapshot = await self._start()
        self.assertEqual(
            [s.revision_count for s in snapshot.survey_sections], [2, 2, 2]
        )
        self.assertEqual(self.router.calls.count("SurveySectionDraft"), 9)

    async def test_failure_can_be_retried_and_hides_provider_detail(self):
        for stage in (SurveyBrief, SurveySectionDraft):
            self.router.fail_on = stage
            with self.assertRaises(SessionExecutionError):
                await self._start()
            snapshot = await self.service.get_session_snapshot(self.session_id)
            self.assertEqual(snapshot.status, SessionStatus.ERROR)
            self.assertEqual(snapshot.allowed_actions, [AllowedAction.START_SURVEY])
            events = await self.store.get_events_after(self.session_id, None)
            self.assertNotIn("secret-detail", str(events))

        self.router.fail_on = None
        self.assertEqual((await self._start()).status, SessionStatus.WAITING_FOR_INPUT)


if __name__ == "__main__":
    unittest.main()
