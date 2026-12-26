"""The real app, store and graphs driven over HTTP; only external services are fake."""

import asyncio
import tempfile
import unittest
from pathlib import Path

import httpx

from integrations.arxiv import parse_feed
from models.analysis import PaperExtraction
from models.discovery import CurationBatchResult
from models.enums import ArtifactType, ReviewVerdict
from models.session import SearchInterpretation
from models.survey import (
    FramingReviewResult,
    SectionReviewResult,
    SurveyAssemblyDraft,
    SurveyBrief,
    SurveySectionDraft,
    ThemeClusterBatch,
)
from persistence.cleanup import run_periodic_cleanup
from tests.support import SHORTLIST_IDS, Harness


class SessionFlowCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.h = Harness(Path(tmp.name))
        await self.h.start()
        self.addAsyncCleanup(self.h.stop)


class FullSessionTests(SessionFlowCase):
    async def test_session_runs_from_topic_to_approved_survey(self):
        h = self.h
        sid = await h.new_session()

        topic = await h.post(f"/sessions/{sid}/topic", {"topic": "graph learning"})
        self.assertEqual(topic.json()["current_checkpoint"], "topic_confirmation")

        confirm = await h.post(f"/sessions/{sid}/discovery/confirm")
        shortlist = confirm.json()
        self.assertEqual(shortlist["current_checkpoint"], "shortlist_review")
        self.assertEqual(
            [p["paper_id"] for p in shortlist["latest_shortlist"]], SHORTLIST_IDS
        )
        self.assertEqual(
            shortlist["latest_shortlist"][0]["title"], "arXiv title 2401.00000"
        )
        self.assertEqual(len(h.arxiv.calls), 1, "arXiv is queried once, in a batch")

        approved = await h.client.put(
            f"/sessions/{sid}/discovery/approved-papers",
            json={"paper_ids": SHORTLIST_IDS[:3]},
        )
        self.assertEqual(approved.json()["approved_papers"], SHORTLIST_IDS[:3])
        self.assertEqual(
            [p["paper_id"] for p in approved.json()["approved_paper_details"]],
            SHORTLIST_IDS[:3],
        )

        nudged = await h.post(
            f"/sessions/{sid}/discovery/nudge", {"text": "more on efficiency"}
        )
        self.assertEqual(
            nudged.json()["steering_preferences"]["emphasize"], ["efficiency"]
        )
        self.assertEqual(
            len(nudged.json()["approved_paper_details"]), 3, "approvals survive a nudge"
        )

        analysis = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        body = analysis.json()
        self.assertEqual(body["status"], "idle")
        self.assertEqual(body["allowed_actions"], ["start_survey", "start_analysis"])
        self.assertEqual(
            [a["paper_id"] for a in body["paper_analyses"]], SHORTLIST_IDS[:3]
        )
        self.assertEqual(body["analysis_summary"]["failed_paper_ids"], [])
        self.assertEqual(
            body["analysis_summary"]["degraded_paper_ids"], SHORTLIST_IDS[:3]
        )
        self.assertTrue(
            any(e["relation"] == "cites" for e in body["citation_graph"]["edges"])
        )

        brief = await h.post(f"/sessions/{sid}/survey/start", {})
        self.assertEqual(brief.json()["current_checkpoint"], "survey_brief")

        survey = await h.post(f"/sessions/{sid}/survey/start", {"skip": True})
        document = survey.json()["final_survey_document"]
        self.assertEqual(survey.json()["current_checkpoint"], "survey_review")
        self.assertIn("## Conclusion", document["markdown"])

        revised = await h.post(
            f"/sessions/{sid}/survey/revise",
            {"revisions": [{"section_id": "alpha", "feedback": "shorter"}]},
        )
        self.assertEqual(
            [s["section_id"] for s in revised.json()["survey_sections"]],
            [s["section_id"] for s in survey.json()["survey_sections"]],
        )

        done = await h.post(f"/sessions/{sid}/survey/approve")
        self.assertEqual(done.json()["status"], "completed")
        markdown = await h.client.get(f"/sessions/{sid}/survey.md")
        self.assertIn("## References", markdown.text)

        events = await h.container.store.get_events_after(sid, None)
        ids = [e.id for e in events]
        self.assertEqual(ids, sorted(ids))
        self.assertIn("artifact_ready", {e.event_type.value for e in events})

    async def test_more_papers_than_the_cap_asks_for_a_selection(self):
        h = self.h
        sid = await h.to_shortlist()
        await h.client.put(
            f"/sessions/{sid}/discovery/approved-papers",
            json={"paper_ids": SHORTLIST_IDS},
        )
        asked = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        self.assertEqual(asked.json()["current_checkpoint"], "analysis_selection")
        self.assertEqual(asked.json()["analysis_paper_cap"], 3)

        picked = await h.post(
            f"/sessions/{sid}/analysis/start", {"paper_ids": SHORTLIST_IDS[:2]}
        )
        self.assertEqual(len(picked.json()["paper_analyses"]), 2)

    async def test_one_failing_paper_does_not_fail_the_analysis(self):
        h = self.h
        h.llm.fail_prompt_containing = '"paper_id": "p1"'
        sid = await h.to_analysed()
        summary = (await h.snapshot(sid))["analysis_summary"]
        self.assertEqual(summary["failed_paper_ids"], ["p1"])
        self.assertEqual(summary["selected_paper_ids"], SHORTLIST_IDS[:3])
        snapshot = await h.snapshot(sid)
        self.assertEqual(
            [a["paper_id"] for a in snapshot["paper_analyses"]], ["p0", "p2"]
        )

    async def test_arxiv_and_citation_outages_degrade_instead_of_failing(self):
        h = self.h
        h.arxiv.error = httpx.ConnectError("arxiv down")
        h.scholar.fail_context_for = {"p0"}
        sid = await h.to_analysed()
        snapshot = await h.snapshot(sid)
        self.assertEqual(snapshot["status"], "idle")
        self.assertEqual(snapshot["latest_shortlist"][0]["title"], "Scholar title p0")

    async def test_every_paper_failing_is_an_error_that_can_be_retried(self):
        h = self.h
        h.llm.fail_schemas = {PaperExtraction}
        sid = await h.to_shortlist()
        await h.client.put(
            f"/sessions/{sid}/discovery/approved-papers", json={"paper_ids": ["p0"]}
        )
        failed = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        self.assertEqual(failed.status_code, 502)
        snapshot = await h.snapshot(sid)
        self.assertEqual(snapshot["status"], "error")
        self.assertIn("start_analysis", snapshot["allowed_actions"])

        h.llm.fail_schemas = set()
        retried = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        self.assertEqual(retried.status_code, 200)
        self.assertEqual(retried.json()["status"], "idle")


class FailureAndConcurrencyTests(SessionFlowCase):
    async def test_failed_step_returns_to_its_checkpoint_without_leaking_detail(self):
        h = self.h
        sid = await h.new_session()
        await h.post(f"/sessions/{sid}/topic", {"topic": "graph learning"})
        h.llm.fail_schemas = {CurationBatchResult}

        failed = await h.post(f"/sessions/{sid}/discovery/confirm")
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn("secret-detail", failed.text)
        snapshot = await h.snapshot(sid)
        self.assertEqual(snapshot["status"], "error")
        self.assertEqual(snapshot["current_checkpoint"], "topic_confirmation")
        self.assertEqual(snapshot["allowed_actions"], ["confirm_topic"])
        events = await h.container.store.get_events_after(sid, None)
        self.assertNotIn("secret-detail", str(events))

        h.llm.fail_schemas = set()
        retried = await h.post(f"/sessions/{sid}/discovery/confirm")
        self.assertEqual(retried.json()["current_checkpoint"], "shortlist_review")

    async def test_failed_nudge_keeps_shortlist_and_steering(self):
        h = self.h
        sid = await h.to_shortlist()
        before = await h.snapshot(sid)
        h.llm.fail_schemas = {CurationBatchResult}
        failed = await h.post(
            f"/sessions/{sid}/discovery/nudge", {"text": "efficiency"}
        )
        self.assertEqual(failed.status_code, 502)
        after = await h.snapshot(sid)
        self.assertEqual(after["latest_shortlist"], before["latest_shortlist"])
        self.assertEqual(after["steering_preferences"], before["steering_preferences"])
        self.assertIn("start_analysis", after["allowed_actions"])

    async def test_second_submit_while_running_is_rejected(self):
        h = self.h
        sid = await h.new_session()
        h.llm.gate = asyncio.Event()
        h.llm.gated_schema = SearchInterpretation

        first = asyncio.create_task(
            h.post(f"/sessions/{sid}/topic", {"topic": "graph learning"})
        )
        for _ in range(100):
            if (await h.snapshot(sid))["status"] == "running":
                break
            await asyncio.sleep(0.01)
        second = await h.post(f"/sessions/{sid}/topic", {"topic": "another topic"})
        self.assertEqual(second.status_code, 409)

        h.llm.gate.set()
        self.assertEqual((await first).status_code, 200)
        self.assertEqual(h.llm.calls.count("SearchInterpretation"), 1)

    async def test_sessions_left_running_by_a_crash_are_recovered(self):
        h = self.h
        sid = await h.to_shortlist()
        snapshot = await h.container.context.load(sid)
        from models.enums import PhaseType
        from workflows import transitions

        transitions.begin(snapshot, PhaseType.ANALYSIS)
        await h.container.context.persist(snapshot)

        self.assertEqual(await h.container.context.recover_interrupted(), 1)
        recovered = await h.snapshot(sid)
        self.assertEqual(recovered["status"], "error")
        self.assertIn("start_analysis", recovered["allowed_actions"])

    async def test_wrong_state_and_unknown_session_map_to_http_errors(self):
        h = self.h
        sid = await h.new_session()
        self.assertEqual(
            (await h.post(f"/sessions/{sid}/discovery/confirm")).status_code,
            409,
        )
        self.assertEqual(
            (await h.post(f"/sessions/{sid}/survey/approve")).status_code, 409
        )
        self.assertEqual((await h.client.get("/sessions/nope")).status_code, 404)
        self.assertEqual(
            (await h.post("/sessions/nope/topic", {"topic": "graph"})).status_code, 404
        )
        self.assertEqual(
            (await h.post(f"/sessions/{sid}/topic", {"topic": "x"})).status_code, 422
        )

    async def test_health_reports_database_state(self):
        h = self.h
        self.assertEqual((await h.client.get("/health")).json(), {"status": "ok"})
        await h.container.database.close()
        self.assertEqual((await h.client.get("/health")).status_code, 503)


class PreservedWorkTests(SessionFlowCase):
    """A step that fails, or is not on offer, must not cost the user earlier work."""

    async def test_failed_new_topic_keeps_the_current_shortlist_usable(self):
        h = self.h
        sid = await h.to_shortlist()
        before = await h.snapshot(sid)
        h.llm.fail_schemas = {SearchInterpretation}
        failed = await h.post(f"/sessions/{sid}/topic", {"topic": "another topic"})
        self.assertEqual(failed.status_code, 502)

        after = await h.snapshot(sid)
        for field in ("topic", "latest_shortlist", "allowed_actions"):
            self.assertEqual(after[field], before[field])
        self.assertEqual(after["artifact_status"], before["artifact_status"])

        h.llm.fail_schemas = set()
        nudged = await h.post(
            f"/sessions/{sid}/discovery/nudge", {"text": "efficiency"}
        )
        self.assertEqual(nudged.status_code, 200)

    async def test_failed_new_topic_during_survey_review_stays_on_the_survey(self):
        h = self.h
        sid = await h.to_analysed()
        await h.post(f"/sessions/{sid}/survey/start", {"skip": True})
        h.llm.fail_schemas = {SearchInterpretation}
        await h.post(f"/sessions/{sid}/topic", {"topic": "another topic"})
        after = await h.snapshot(sid)
        self.assertEqual(after["current_phase"], "survey")
        self.assertEqual(after["current_checkpoint"], "survey_review")
        self.assertIsNotNone(after["final_survey_document"])

    async def test_analysis_can_be_repeated_and_a_failed_repeat_keeps_the_first(self):
        h = self.h
        sid = await h.to_analysed()
        first = await h.snapshot(sid)
        h.llm.fail_schemas = {PaperExtraction}
        failed = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        self.assertEqual(failed.status_code, 502)
        after = await h.snapshot(sid)
        for field in ("paper_analyses", "analysis_summary", "allowed_actions"):
            self.assertEqual(after[field], first[field])
        h.llm.fail_schemas = set()
        again = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        self.assertEqual(again.status_code, 200)

    async def test_failed_regeneration_keeps_the_survey_under_review(self):
        h = self.h
        sid = await h.to_analysed()
        await h.post(f"/sessions/{sid}/survey/start", {"skip": True})
        h.llm.fail_schemas = {ThemeClusterBatch}
        failed = await h.post(f"/sessions/{sid}/survey/start", {"skip": True})
        self.assertEqual(failed.status_code, 502)
        self.assertEqual(
            (await h.post(f"/sessions/{sid}/survey/approve")).status_code, 200
        )

    async def test_actions_that_are_not_offered_cannot_replace_an_approved_survey(self):
        h = self.h
        sid = await h.to_analysed()
        await h.post(f"/sessions/{sid}/survey/start", {"skip": True})
        await h.post(f"/sessions/{sid}/survey/approve")
        for path, body in (
            ("analysis/start", {"paper_ids": []}),
            ("analysis/start", {"paper_ids": ["p0"]}),
            ("survey/start", {}),
            ("survey/start", {"skip": True}),
        ):
            rejected = await h.post(f"/sessions/{sid}/{path}", body)
            self.assertEqual(rejected.status_code, 409, path)
        snapshot = await h.snapshot(sid)
        self.assertEqual(snapshot["status"], "completed")
        self.assertIsNotNone(snapshot["final_survey_document"])


class DiscoveryResilienceTests(SessionFlowCase):
    async def test_one_failed_search_angle_does_not_end_discovery(self):
        h = self.h
        search, calls = h.scholar.search, []

        async def flaky(query, *, limit):
            calls.append(query)
            if len(calls) == 1:
                raise httpx.ConnectError("one angle down")
            return await search(query, limit=limit)

        h.scholar.search = flaky
        snapshot = await h.snapshot(await h.to_shortlist())
        self.assertEqual(snapshot["current_checkpoint"], "shortlist_review")
        self.assertEqual(len(snapshot["latest_shortlist"]), 4)

    async def test_no_candidates_returns_to_the_topic_without_calling_the_curator(self):
        h = self.h

        async def nothing(query, *, limit):
            return []

        h.scholar.search = nothing
        snapshot = await h.snapshot(await h.to_shortlist())
        self.assertEqual(snapshot["status"], "error")
        self.assertEqual(snapshot["current_checkpoint"], "topic_confirmation")
        self.assertNotIn(CurationBatchResult.__name__, h.llm.calls)

    async def test_curation_without_usable_picks_is_an_error_not_an_empty_shortlist(
        self,
    ):
        h = self.h
        for picks in ([], ["invented"]):
            h.llm.picks = picks
            snapshot = await h.snapshot(await h.to_shortlist())
            self.assertEqual(snapshot["status"], "error")
            self.assertEqual(snapshot["allowed_actions"], ["confirm_topic"])

    async def test_an_unreadable_arxiv_reply_falls_back_to_semantic_scholar(self):
        h = self.h

        async def html_page(arxiv_ids):
            return parse_feed("<html><p>Down for maintenance<br></html>")

        h.arxiv.resolve_metadata = html_page
        snapshot = await h.snapshot(await h.to_shortlist())
        self.assertEqual(snapshot["current_checkpoint"], "shortlist_review")
        self.assertEqual(snapshot["latest_shortlist"][0]["title"], "Scholar title p0")

    async def test_a_lost_event_after_the_save_keeps_the_shortlist_actionable(self):
        h = self.h
        publish = h.container.streams.publish

        async def lossy(event):
            if event.artifact_type == ArtifactType.SHORTLIST:
                raise RuntimeError("event write failed")
            return await publish(event)

        h.container.streams.publish = lossy
        with self.assertRaises(RuntimeError):
            await h.to_shortlist()
        [(sid,)] = await h.container.database.connection.execute_fetchall(
            "SELECT session_id FROM sessions"
        )
        snapshot = await h.snapshot(sid)
        self.assertEqual(snapshot["status"], "waiting_for_input")
        self.assertIn("start_analysis", snapshot["allowed_actions"])


class StoredSessionTests(SessionFlowCase):
    async def _insert(self, sid: str, snapshot_json: str, expires_at: str = "2999"):
        connection = self.h.container.database.connection
        await connection.execute(
            "INSERT INTO sessions VALUES (?, ?, '2026', '2026', ?)",
            (sid, snapshot_json, expires_at),
        )
        await connection.commit()

    async def test_an_unreadable_session_is_missing_instead_of_blocking_startup(self):
        await self._insert(
            "old", '{"session_id": "old", "status": "running", "topic": 1}'
        )
        await self._insert("cut", '{"session_id": "cut", "sta')
        self.assertEqual(await self.h.container.context.recover_interrupted(), 0)
        self.assertEqual((await self.h.client.get("/sessions/old")).status_code, 404)

    async def test_expired_sessions_are_removed_while_the_server_runs(self):
        await self._insert("gone", '{"session_id": "gone"}', expires_at="2000")
        task = asyncio.create_task(
            run_periodic_cleanup(self.h.container.store, interval_seconds=0.01)
        )
        self.addCleanup(task.cancel)
        for _ in range(100):
            if (await self.h.client.get("/sessions/gone")).status_code == 404:
                return
            await asyncio.sleep(0.01)
        self.fail("expired session was not removed")


class StreamTests(SessionFlowCase):
    async def test_reconnecting_replays_missed_events_then_continues_live(self):
        h = self.h
        sid = await h.to_shortlist()
        stored = [e.id for e in await h.container.store.get_events_after(sid, None)]
        stream = h.container.streams.stream(sid, stored[1])
        self.addAsyncCleanup(stream.aclose)

        async def next_id() -> int:
            chunk = await asyncio.wait_for(anext(stream), timeout=2)
            return int(chunk.decode().split("\n", 1)[0].removeprefix("id: "))

        self.assertEqual([await next_id() for _ in stored[2:]], stored[2:])
        await h.client.put(
            f"/sessions/{sid}/discovery/approved-papers", json={"paper_ids": ["p0"]}
        )
        self.assertGreater(await next_id(), stored[-1])

    async def test_publishing_without_listeners_keeps_nothing_in_memory(self):
        await self.h.to_shortlist()
        self.assertEqual(len(self.h.container.streams._subscribers), 0)


class SurveyBehaviourTests(SessionFlowCase):
    async def _start(self, sid, **body):
        return (
            await self.h.post(f"/sessions/{sid}/survey/start", body or {"skip": True})
        ).json()

    @staticmethod
    def _ids(snapshot):
        return [s["section_id"] for s in snapshot["survey_sections"]]

    async def test_revision_redrafts_only_the_target_and_keeps_order(self):
        h = self.h
        sid = await h.to_analysed()
        before = await self._start(sid)
        h.llm.calls.clear()
        h.llm.themes = ["renamed", "changed"]

        after = (
            await h.post(
                f"/sessions/{sid}/survey/revise",
                {"revisions": [{"section_id": "alpha", "feedback": "shorter"}]},
            )
        ).json()

        self.assertEqual(self._ids(after), self._ids(before))
        self.assertNotIn(ThemeClusterBatch.__name__, h.llm.calls)
        self.assertEqual(h.llm.calls.count(SurveySectionDraft.__name__), 1)
        self.assertNotEqual(
            after["survey_sections"][0]["content_markdown"],
            before["survey_sections"][0]["content_markdown"],
        )
        self.assertEqual(
            after["survey_sections"][1]["content_markdown"],
            before["survey_sections"][1]["content_markdown"],
        )

    async def test_rerun_discards_previous_sections(self):
        h = self.h
        sid = await h.to_analysed()
        await self._start(sid)
        h.llm.themes = ["gamma", "delta"]
        again = await self._start(sid)
        self.assertEqual(self._ids(again)[:2], ["gamma", "delta"])

    async def test_reviewer_forces_at_most_two_redrafts_per_section(self):
        h = self.h
        h.llm.verdict = ReviewVerdict.REVISE
        sid = await h.to_analysed()
        survey = await self._start(sid)
        self.assertTrue(
            all(s["revision_count"] == 2 for s in survey["survey_sections"])
        )
        self.assertEqual(
            h.llm.calls.count("SurveySectionDraft"), 3 * len(survey["survey_sections"])
        )

    async def test_writer_revises_its_draft_against_the_papers_the_reviewer_sees(self):
        h = self.h
        h.llm.verdict = ReviewVerdict.REVISE
        sid = await h.to_analysed()
        await self._start(sid)

        first, *redrafts = [
            p
            for p in h.llm.payloads(SurveySectionDraft)
            if p["theme"]["title"] == "alpha"
        ]
        self.assertIsNone(first["previous_draft"])
        self.assertEqual(len(redrafts), 2)
        for payload in redrafts:
            self.assertIn("draft", payload["previous_draft"]["content_markdown"])
            self.assertIn("tighten", payload["revision_feedback"])
        for payload in h.llm.payloads(SectionReviewResult):
            for paper in payload["papers"]:
                self.assertEqual(paper["core_claim"], "A fixture claim.")
                self.assertEqual(paper["quotes"], ["We measure accuracy on Cora."])

    async def test_reader_revision_edits_the_current_section(self):
        h = self.h
        sid = await h.to_analysed()
        before = await self._start(sid)
        h.llm.prompts.clear()
        await h.post(
            f"/sessions/{sid}/survey/revise",
            {"revisions": [{"section_id": "alpha", "feedback": "shorter"}]},
        )
        (payload,) = h.llm.payloads(SurveySectionDraft)
        self.assertEqual(
            payload["previous_draft"]["content_markdown"],
            before["survey_sections"][0]["content_markdown"],
        )
        self.assertEqual(payload["revision_feedback"], "shorter")

    async def test_introduction_and_conclusion_are_written_from_the_sections(self):
        h = self.h
        survey = await self._start(await h.to_analysed())
        (payload,) = h.llm.payloads(SurveyAssemblyDraft)
        self.assertEqual(
            [s["content_markdown"] for s in payload["sections"]],
            [s["content_markdown"] for s in survey["survey_sections"]],
        )

    async def test_conclusion_with_a_false_claim_is_redrafted_once_and_fixed(self):
        h = self.h
        h.llm.framing_issues = [([], ["P3 is not an early paper: it is from 2026."])]
        written = [("intro one", "P3 came first."), ("intro two", "P3 came last.")]
        answer = h.llm._answer

        def in_turn(schema_type, user_prompt):
            if schema_type is SurveyAssemblyDraft:
                introduction, conclusion = written.pop(0)
                return SurveyAssemblyDraft(
                    introduction=introduction, conclusion=conclusion
                )
            return answer(schema_type, user_prompt)

        h.llm._answer = in_turn
        survey = await self._start(await h.to_analysed())
        document = survey["final_survey_document"]
        self.assertEqual(document["conclusion"], "P3 came last.")
        self.assertEqual(
            document["introduction"], "intro one", "a part that passed is not rewritten"
        )
        self.assertEqual(document["framing_review"]["revision_count"], 1)
        self.assertNotIn("did not pass", document["markdown"])

        first, redraft = h.llm.payloads(SurveyAssemblyDraft)
        self.assertIsNone(first["previous_draft"])
        self.assertEqual(redraft["previous_draft"]["conclusion"], "P3 came first.")
        self.assertIn("2026", redraft["revision_feedback"]["conclusion_issues"][0])

    async def test_framing_is_reviewed_against_the_evidence_the_writer_had(self):
        h = self.h
        await self._start(await h.to_analysed())
        (written_from,) = h.llm.payloads(SurveyAssemblyDraft)
        (reviewed,) = h.llm.payloads(FramingReviewResult)
        for name in ("brief", "papers", "sections", "citation_graph_summary"):
            self.assertEqual(reviewed[name], written_from[name])
        self.assertEqual(len(reviewed["papers"]), 3)
        for paper in reviewed["papers"]:
            self.assertEqual(paper["year"], 2021)
            self.assertEqual(paper["quotes"], ["We measure accuracy on Cora."])
        self.assertEqual(
            (reviewed["introduction"], reviewed["conclusion"]), ("intro", "outro")
        )

    async def test_framing_still_failing_after_one_redraft_keeps_its_issues(self):
        h = self.h
        h.llm.framing_issues = [([], ["wrong order"])] * 3
        sid = await h.to_analysed()
        survey = await self._start(sid)
        self.assertEqual(h.llm.calls.count("SurveyAssemblyDraft"), 2)
        self.assertEqual(h.llm.calls.count("FramingReviewResult"), 2)
        document = survey["final_survey_document"]
        self.assertEqual(
            document["framing_review"],
            {
                "introduction_issues": [],
                "conclusion_issues": ["wrong order"],
                "revision_count": 1,
            },
        )
        await h.post(f"/sessions/{sid}/survey/approve")
        markdown = (await h.client.get(f"/sessions/{sid}/survey.md")).text
        self.assertEqual(markdown.count("did not pass automated review"), 1)
        conclusion = markdown.split("## Conclusion\n", 1)[1]
        self.assertIn("> - wrong order\n\noutro", conclusion)

    async def test_invented_citations_and_missing_text_in_the_framing_are_issues(self):
        h = self.h
        h.llm.introduction, h.llm.conclusion = "As shown [P1, P99].", ""
        document = (await self._start(await h.to_analysed()))["final_survey_document"]
        review = document["framing_review"]
        self.assertIn("P99", review["introduction_issues"][0])
        self.assertEqual(review["conclusion_issues"], ["The text is missing."])
        self.assertEqual(document["introduction"], "As shown [P1].")

    async def test_revising_a_section_reviews_the_framing_again(self):
        h = self.h
        h.llm.framing_issues = [([], ["wrong order"])] * 2
        sid = await h.to_analysed()
        await self._start(sid)
        revised = await h.post(
            f"/sessions/{sid}/survey/revise",
            {"revisions": [{"section_id": "alpha", "feedback": "shorter"}]},
        )
        document = revised.json()["final_survey_document"]
        self.assertEqual(document["framing_review"]["conclusion_issues"], [])
        self.assertNotIn("did not pass", document["markdown"])

    async def test_newlines_written_as_backslash_n_become_real_ones(self):
        h = self.h
        h.llm.introduction = r"One.\n\nnext \nabla.\nTwo."
        survey = await self._start(await h.to_analysed())
        document = survey["final_survey_document"]
        self.assertEqual(document["introduction"], "One.\n\nnext \\nabla.\nTwo.")
        self.assertIn(document["introduction"], document["markdown"])

    async def test_a_section_the_reviewer_keeps_rejecting_is_not_accepted(self):
        h = self.h
        h.llm.unsupported_claims = ["Beats every baseline."]
        survey = await self._start(await h.to_analysed())
        for section in survey["survey_sections"]:
            self.assertFalse(section["accepted"])
            self.assertEqual(section["revision_count"], 2)
            self.assertIn("Beats every baseline.", section["open_issues"][0])
        markdown = survey["final_survey_document"]["markdown"]
        self.assertEqual(
            markdown.count("did not pass automated review"),
            len(survey["survey_sections"]),
        )
        note = markdown.split("## Section\n", 1)[1].split("draft", 1)[0]
        self.assertIn("> - Not supported by the cited paper: Beats every", note)

    async def test_accepted_sections_have_no_open_issues(self):
        survey = await self._start(await self.h.to_analysed())
        for section in survey["survey_sections"]:
            self.assertTrue(section["accepted"])
            self.assertEqual(section["open_issues"], [])
        document = survey["final_survey_document"]
        self.assertIn("- [P1] ", document["markdown"])
        self.assertNotIn("did not pass", document["markdown"])
        self.assertEqual(
            document["framing_review"],
            {"introduction_issues": [], "conclusion_issues": [], "revision_count": 0},
        )

    async def test_invented_citations_are_rejected_and_removed(self):
        h = self.h
        h.llm.citation = "P99"
        survey = await self._start(await h.to_analysed())
        for section in survey["survey_sections"]:
            self.assertFalse(section["accepted"])
            self.assertIn("P99", section["open_issues"][0])
            self.assertNotIn("P99", section["content_markdown"])
        self.assertNotIn("[P99", survey["final_survey_document"]["markdown"])

    async def test_failed_survey_can_be_restarted(self):
        h = self.h
        sid = await h.to_analysed()
        for stage in (SurveyBrief, SurveySectionDraft):
            h.llm.fail_schemas = {stage}
            failed = await h.post(f"/sessions/{sid}/survey/start", {"skip": True})
            self.assertEqual(failed.status_code, 502)
            snapshot = await h.snapshot(sid)
            self.assertEqual(snapshot["status"], "error")
            self.assertEqual(
                snapshot["allowed_actions"], ["start_survey", "start_analysis"]
            )
        h.llm.fail_schemas = set()
        self.assertEqual(
            (await self._start(sid))["current_checkpoint"], "survey_review"
        )

    async def test_papers_can_be_analyzed_again_from_the_brief_checkpoint(self):
        h = self.h
        sid = await h.to_analysed()
        await h.post(f"/sessions/{sid}/survey/start", {})
        h.llm.fail_schemas = {PaperExtraction}
        await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        failed = await h.snapshot(sid)
        self.assertEqual(failed["current_phase"], "survey")
        self.assertEqual(failed["current_checkpoint"], "survey_brief")

        h.llm.fail_schemas = set()
        again = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        self.assertEqual(again.status_code, 200)

    async def test_two_notes_for_one_section_both_reach_the_writer(self):
        h = self.h
        sid = await h.to_analysed()
        await self._start(sid)
        await h.post(
            f"/sessions/{sid}/survey/revise",
            {
                "revisions": [
                    {"section_id": "alpha", "feedback": "shorter"},
                    {"section_id": "alpha", "feedback": "name the datasets"},
                ]
            },
        )
        feedback = h.llm.payloads(SurveySectionDraft)[-1]["revision_feedback"]
        self.assertIn("shorter", feedback)
        self.assertIn("name the datasets", feedback)

    async def test_failed_revision_keeps_the_survey_under_review(self):
        h = self.h
        sid = await h.to_analysed()
        await self._start(sid)
        h.llm.fail_schemas = {SurveySectionDraft}
        failed = await h.post(
            f"/sessions/{sid}/survey/revise",
            {"revisions": [{"section_id": "alpha", "feedback": "shorter"}]},
        )
        self.assertEqual(failed.status_code, 502)
        snapshot = await h.snapshot(sid)
        self.assertEqual(snapshot["current_checkpoint"], "survey_review")
        self.assertIsNotNone(snapshot["final_survey_document"])
