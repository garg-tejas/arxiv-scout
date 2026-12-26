"""Starting a session from an arXiv paper instead of a topic."""

import unittest

import httpx

from integrations.semantic_scholar import CITATIONS_PER_PAGE, SemanticScholarClient
from models.discovery import CurationBatchResult
from models.papers import PaperMetadata
from models.session import SearchInterpretation
from services.seed_paper import (
    NEIGHBOURS_PER_SIDE,
    SeedPaperError,
    parse_arxiv_id,
    rank_neighbours,
)
from tests.support import SEED_ID
from tests.test_session_flow import SessionFlowCase

LINK = "https://arxiv.org/abs/2305.18290"


class ArxivIdTests(unittest.TestCase):
    def test_links_and_ids_are_reduced_to_a_version_free_id(self):
        for reference, expected in {
            "2305.18290": "2305.18290",
            " arXiv:2305.18290v3 ": "2305.18290",
            "https://arxiv.org/abs/2305.18290v2": "2305.18290",
            "http://www.arxiv.org/pdf/2305.18290.pdf": "2305.18290",
            "arxiv.org/pdf/2305.18290v1.pdf?download=1": "2305.18290",
            "https://arxiv.org/html/2305.18290v3#S2": "2305.18290",
            "https://export.arxiv.org/abs/0704.0001/": "0704.0001",
            "https://arxiv.org/abs/hep-th/9901001": "hep-th/9901001",
            "math.GT/0309136": "math/0309136",
        }.items():
            with self.subTest(reference):
                self.assertEqual(parse_arxiv_id(reference), expected)

    def test_anything_else_is_refused_with_an_example(self):
        for reference in (
            "direct preference optimization",
            "https://openreview.net/forum?id=HPuSIXJaa9",
            "https://arxiv.org.evil.test/abs/2305.18290",
            "https://evil.test/?u=arxiv.org/abs/2305.18290",
            "https://arxiv.org/list/cs.CL/recent",
            "2313.18290",
            "2305.18290 2305.18291",
            "10.1000/182",
            "",
        ):
            with (
                self.subTest(reference),
                self.assertRaisesRegex(SeedPaperError, "not an arXiv link or ID"),
            ):
                parse_arxiv_id(reference)


def neighbour(number: int, title: str, citations: int | None) -> dict:
    return {
        "paperId": f"s{number}",
        "externalIds": {"ArXiv": f"2401.{number:05d}"},
        "title": title,
        "citationCount": citations,
    }


class RankingTests(unittest.TestCase):
    SEED = PaperMetadata(
        paper_id="s", arxiv_id="2305.18290", title="Direct Preference Optimization"
    )

    def test_shared_title_words_outrank_a_more_cited_but_unrelated_paper(self):
        references, citations = rank_neighbours(
            self.SEED,
            [],
            [
                neighbour(1, "Some Technical Report", 4000),
                neighbour(2, "Diffusion Alignment by Preference Optimization", 1000),
                neighbour(3, "Preference Optimization, Again", None),
            ],
        )
        self.assertEqual(references, {})
        self.assertEqual([p["paperId"] for p in citations.values()], ["s2", "s1", "s3"])

    def test_the_seed_repeats_and_papers_outside_arxiv_are_left_out(self):
        itself = {**neighbour(9, "Seed", 1), "externalIds": {"ArXiv": "2305.18290"}}
        shared = neighbour(1, "Shared", 5)
        references, citations = rank_neighbours(
            self.SEED,
            [itself, shared, {"paperId": None, "title": None, "externalIds": None}],
            [shared, neighbour(2, "Later", 1)],
        )
        self.assertEqual(list(references), ["2401.00001"])
        self.assertEqual(list(citations), ["2401.00002"])

    def test_each_side_is_capped_so_one_cannot_crowd_out_the_other(self):
        many = [neighbour(i, "Paper", i) for i in range(NEIGHBOURS_PER_SIDE + 5)]
        references, citations = rank_neighbours(
            self.SEED, [neighbour(999, "Reference", 0)], many
        )
        self.assertEqual(len(references), 1)
        self.assertEqual(len(citations), NEIGHBOURS_PER_SIDE)


class CitationPagingTests(unittest.IsolatedAsyncioTestCase):
    async def test_pages_are_followed_up_to_the_limit(self):
        requests: list[httpx.URL] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request.url)
            page = len(requests)
            return httpx.Response(
                200,
                json={"next": page * 1000, "data": [{"citingPaper": {"n": page}}]},
            )

        client = SemanticScholarClient(
            base_url="http://s2.test", min_interval_seconds=0
        )
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        found = await client.get_citations(
            "abc", first_year=2023, last_year=2024, max_pages=2
        )
        self.assertEqual(found, [{"n": 1}, {"n": 2}])
        self.assertEqual(requests[0].path, "/paper/abc/citations")
        self.assertEqual(requests[0].params["publicationDateOrYear"], "2023:2024")
        self.assertEqual([r.params["offset"] for r in requests], ["0", "1000"])


class SeedPaperFlowTests(SessionFlowCase):
    async def _start(self, paper: str = LINK) -> tuple[str, httpx.Response]:
        sid = await self.h.new_session()
        return sid, await self.h.post(f"/sessions/{sid}/paper", {"paper": paper})

    async def test_session_runs_from_a_paper_to_an_approved_survey(self):
        h = self.h
        sid, started = await self._start()
        body = started.json()
        self.assertEqual(body["current_checkpoint"], "topic_confirmation")
        self.assertEqual(body["allowed_actions"], ["confirm_topic"])
        self.assertEqual(body["seed_paper"]["arxiv_id"], "2305.18290")
        self.assertEqual(body["topic"], "arXiv title 2305.18290")
        self.assertEqual(body["latest_shortlist"], [])

        confirmed = (await h.post(f"/sessions/{sid}/discovery/confirm")).json()
        self.assertEqual(confirmed["current_checkpoint"], "shortlist_review")
        ids = [p["paper_id"] for p in confirmed["latest_shortlist"]]
        self.assertEqual(ids, [SEED_ID, "p0", "p1", "p2"])
        self.assertEqual(
            [r["paper_id"] for r in confirmed["preliminary_method_table"]], ids
        )
        self.assertEqual(confirmed["approved_papers"], [], "approval stays with you")
        self.assertNotIn(SearchInterpretation.__name__, h.llm.calls)

        await h.client.put(
            f"/sessions/{sid}/discovery/approved-papers", json={"paper_ids": ids[:3]}
        )
        await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        await h.post(f"/sessions/{sid}/survey/start", {"skip": True})
        done = await h.post(f"/sessions/{sid}/survey/approve")
        self.assertEqual(done.json()["status"], "completed")
        self.assertIn(
            "arXiv:2305.18290", done.json()["final_survey_document"]["markdown"]
        )

    async def test_curator_is_told_how_each_candidate_relates_to_the_seed(self):
        h = self.h
        sid, _ = await self._start()
        await h.post(f"/sessions/{sid}/discovery/confirm")
        (payload,) = h.llm.payloads(CurationBatchResult)
        self.assertEqual(payload["seed_paper"]["paper_id"], SEED_ID)
        self.assertEqual(
            {p["paper_id"]: p["relation_to_seed"] for p in payload["candidate_papers"]},
            {
                SEED_ID: "seed",
                "p0": "cited by the seed paper",
                "p1": "cited by the seed paper",
                "p2": "cites the seed paper",
                "p3": "cites the seed paper",
            },
        )
        self.assertEqual(h.scholar.citation_calls, [])

    async def test_seed_stays_first_after_a_nudge(self):
        h = self.h
        sid, _ = await self._start()
        await h.post(f"/sessions/{sid}/discovery/confirm")
        h.llm.picks = ["p3", SEED_ID]
        nudged = await h.post(f"/sessions/{sid}/discovery/nudge", {"text": "efficient"})
        self.assertEqual(
            [p["paper_id"] for p in nudged.json()["latest_shortlist"]], [SEED_ID, "p3"]
        )
        payload = h.llm.payloads(CurationBatchResult)[-1]
        self.assertEqual(payload["steering_preferences"]["emphasize"], ["efficiency"])

    async def test_much_cited_seed_also_offers_papers_from_its_first_years(self):
        h = self.h
        h.scholar.newest_citations = [{"paperId": "new"}] * CITATIONS_PER_PAGE
        sid, _ = await self._start()
        await h.post(f"/sessions/{sid}/discovery/confirm")
        (call,) = h.scholar.citation_calls
        self.assertEqual(
            (call["paper_id"], call["first_year"], call["last_year"]),
            (SEED_ID, 2021, 2022),
        )
        (payload,) = h.llm.payloads(CurationBatchResult)
        self.assertIn("p4", [p["paper_id"] for p in payload["candidate_papers"]])

    async def test_bad_link_is_refused_and_changes_nothing(self):
        h = self.h
        sid = await h.to_shortlist()
        before = await h.snapshot(sid)
        refused = await h.post(
            f"/sessions/{sid}/paper", {"paper": "https://example.com/paper"}
        )
        self.assertEqual(refused.status_code, 422)
        self.assertIn("not an arXiv link or ID", refused.json()["detail"])
        self.assertEqual(await h.snapshot(sid), before)

    async def test_paper_unknown_to_arxiv_says_so_and_keeps_earlier_work(self):
        h = self.h
        sid = await h.to_shortlist()
        before = await h.snapshot(sid)
        h.arxiv.unknown_ids = {"2305.99999"}
        refused = await h.post(f"/sessions/{sid}/paper", {"paper": "2305.99999"})
        self.assertEqual(refused.status_code, 422)
        self.assertIn("arXiv has no paper 2305.99999", refused.json()["detail"])
        after = await h.snapshot(sid)
        self.assertEqual(after["latest_shortlist"], before["latest_shortlist"])
        self.assertIsNone(after["seed_paper"])
        self.assertIn("start_analysis", after["allowed_actions"])

    async def test_paper_without_usable_citation_data_says_so(self):
        h = self.h
        h.scholar.unknown_seed = True
        _, unknown = await self._start()
        self.assertEqual(unknown.status_code, 422)
        self.assertIn("Semantic Scholar does not know", unknown.json()["detail"])

        h.scholar.unknown_seed, h.scholar.seed_neighbours = False, False
        _, alone = await self._start()
        self.assertEqual(alone.status_code, 422)
        self.assertIn("nothing to build on", alone.json()["detail"])

    async def test_arxiv_outage_falls_back_and_scholar_outage_can_be_retried(self):
        h = self.h
        h.arxiv.error = httpx.ConnectError("arxiv down")
        _, started = await self._start()
        self.assertEqual(started.json()["seed_paper"]["title"], "Seed title")

        h.scholar.fail_context_for = {"ARXIV:2305.18290"}
        sid, failed = await self._start()
        self.assertEqual(failed.status_code, 502)
        self.assertIn("try again", failed.json()["detail"])
        h.scholar.fail_context_for = set()
        retried = await h.post(f"/sessions/{sid}/paper", {"paper": LINK})
        self.assertEqual(retried.status_code, 200)

    async def test_a_new_topic_replaces_the_seed(self):
        h = self.h
        sid, _ = await self._start()
        body = (
            await h.post(f"/sessions/{sid}/topic", {"topic": "graph learning"})
        ).json()
        self.assertIsNone(body["seed_paper"])
        confirmed = await h.post(f"/sessions/{sid}/discovery/confirm")
        self.assertNotIn(
            SEED_ID, [p["paper_id"] for p in confirmed.json()["latest_shortlist"]]
        )
