"""Fakes for every external service, plus a helper that wires the real app on them."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from app.config import Settings
from app.container import Container, assemble
from app.main import create_app
from integrations.arxiv import ArxivMetadata
from models.analysis import EvidenceQuote, PaperExtraction
from models.discovery import (
    CuratedCandidateAssessment,
    CurationBatchResult,
    SteeringPreferences,
)
from models.enums import ReviewVerdict
from models.session import SearchInterpretation
from models.survey import (
    FramingReviewResult,
    SectionReviewResult,
    SurveyAssemblyDraft,
    SurveyBrief,
    SurveySectionDraft,
    ThemeCluster,
    ThemeClusterBatch,
)
from persistence.database import DatabaseManager
from persistence.session_store import SessionStore
from persistence.usage_store import UsageBudget

PAPER_IDS = [f"p{i}" for i in range(6)]
SHORTLIST_IDS = PAPER_IDS[:4]
SEED_ID = "seed"


class FakeScholar:
    def __init__(self) -> None:
        self.fail_context_for: set[str] = set()
        # Arguments of each request for a paper's early citations.
        self.citation_calls: list[dict[str, Any]] = []
        self.unknown_seed = False
        # Newest citing papers that a much-cited seed has on top of the usual one.
        self.newest_citations: list[dict[str, Any]] = []
        self.seed_neighbours = True

    async def search(self, query: str, *, limit: int) -> list[dict[str, Any]]:
        return [
            {
                "paperId": pid,
                "externalIds": {"ArXiv": f"2401.0000{i}"},
                "title": f"Scholar title {pid}",
                "abstract": f"Abstract {pid}. We measure accuracy on Cora.",
                "year": 2020 + i,
                "citationCount": 10 * (i + 1),
                "authors": [{"name": f"Author {i}"}],
            }
            for i, pid in enumerate(PAPER_IDS)
        ]

    async def get_paper_context(self, paper_id: str) -> dict[str, Any]:
        if paper_id in self.fail_context_for:
            raise httpx.ConnectError("scholar down")
        if paper_id in ("ARXIV:2305.18290", SEED_ID):
            return self._seed_context()
        references = [{"paperId": "p0", "title": "t", "year": 2020, "citationCount": 1}]
        return {"references": references if paper_id == "p1" else [], "citations": []}

    def _seed_context(self) -> dict[str, Any]:
        if self.unknown_seed:
            request = httpx.Request("GET", "http://s2.test")
            raise httpx.HTTPStatusError(
                "404", request=request, response=httpx.Response(404, request=request)
            )
        linked = self.seed_neighbours
        return {
            "paperId": SEED_ID,
            "title": "Seed title",
            "year": 2023,
            "citationCount": 12000,
            "references": [_neighbour(0), _neighbour(1)] if linked else [],
            "citations": [
                *([_neighbour(2), _neighbour(3)] if linked else []),
                *self.newest_citations,
                {"paperId": "no-arxiv", "title": "Only in a journal"},
            ],
        }

    async def get_citations(self, paper_id: str, **window: int) -> list[dict[str, Any]]:
        self.citation_calls.append({"paper_id": paper_id, **window})
        return [_neighbour(4)]

    async def aclose(self) -> None:
        return None


def _neighbour(index: int) -> dict[str, Any]:
    return {
        "paperId": PAPER_IDS[index],
        "externalIds": {"ArXiv": f"2401.0000{index}"},
        "title": f"Scholar title {PAPER_IDS[index]}",
        "year": 2020 + index,
        "citationCount": 10 * (index + 1),
    }


class FakeArxiv:
    def __init__(self) -> None:
        self.error: Exception | None = None
        self.unknown_ids: set[str] = set()
        self.calls: list[list[str]] = []

    async def resolve_metadata(self, arxiv_ids: list[str]) -> dict[str, ArxivMetadata]:
        self.calls.append(list(arxiv_ids))
        if self.error is not None:
            raise self.error
        return {
            aid: ArxivMetadata(
                arxiv_id=aid,
                title=f"arXiv title {aid}",
                abstract=f"arXiv abstract {aid}. We measure accuracy on Cora.",
                year=2021,
                authors=["Ada", "Grace"],
            )
            for aid in arxiv_ids
            if aid not in self.unknown_ids
        }

    async def aclose(self) -> None:
        return None


class FakeFirecrawl:
    async def fetch_paper(self, url: str) -> dict[str, Any]:
        return {}

    async def aclose(self) -> None:
        return None


class FakeLLM:
    """Answers each schema with a fixture; failures and gates are set per test."""

    def __init__(self) -> None:
        self.themes = ["alpha", "beta"]
        self.picks = SHORTLIST_IDS
        self.verdict = ReviewVerdict.ACCEPT
        self.unsupported_claims: list[str] = []
        self.citation: str | None = None
        self.calls: list[str] = []
        self.prompts: list[tuple[str, str]] = []
        self.drafts = 0
        self.introduction = "intro"
        self.conclusion = "outro"
        # One (introduction, conclusion) pair of issue lists per review, then accept.
        self.framing_issues: list[tuple[list[str], list[str]]] = []
        self.fail_schemas: set[type] = set()
        self.fail_prompt_containing: str | None = None
        self.gate: asyncio.Event | None = None
        self.gated_schema: type | None = None

    async def generate_structured(
        self, *, schema_type: Any, user_prompt: str = "", **_: Any
    ) -> Any:
        self.calls.append(schema_type.__name__)
        self.prompts.append((schema_type.__name__, user_prompt))
        if self.gate is not None and schema_type is self.gated_schema:
            await self.gate.wait()
        if schema_type in self.fail_schemas or (
            schema_type is PaperExtraction
            and self.fail_prompt_containing
            and self.fail_prompt_containing in user_prompt
        ):
            raise RuntimeError("provider said: secret-detail")
        return self._answer(schema_type, user_prompt)

    async def aclose(self) -> None:
        return None

    def payloads(self, schema_type: type) -> list[dict[str, Any]]:
        """Decoded prompts sent for a schema, oldest first."""
        return [
            json.loads(prompt)
            for name, prompt in self.prompts
            if name == schema_type.__name__
        ]

    def _answer(self, schema_type: Any, user_prompt: str) -> Any:
        if schema_type is SearchInterpretation:
            return SearchInterpretation(
                normalized_topic="graph learning",
                search_angles=["gnn survey", "message passing", "graph transformers"],
            )
        if schema_type is SteeringPreferences:
            return SteeringPreferences(emphasize=["efficiency"])
        if schema_type is CurationBatchResult:
            return CurationBatchResult(
                shortlisted_papers=[
                    CuratedCandidateAssessment(
                        paper_id=pid,
                        score=0.9 - 0.1 * i,
                        rationale=f"relevant {pid}",
                        model_type="GNN",
                        dataset="cora",
                    )
                    for i, pid in enumerate(self.picks)
                ]
            )
        if schema_type is PaperExtraction:
            return PaperExtraction(
                core_claim="A fixture claim.",
                methodology=["message passing over graphs"],
                datasets=["cora"],
                metrics=["accuracy"],
                evidence=[
                    EvidenceQuote(
                        supports="A fixture claim.",
                        quote="We measure accuracy on Cora.",
                    )
                ],
            )
        if schema_type is SurveyBrief:
            return SurveyBrief(angle="Fixture angle", audience="reviewers")
        if schema_type is ThemeClusterBatch:
            return ThemeClusterBatch(
                clusters=[
                    ThemeCluster(
                        cluster_id=name,
                        title=name,
                        description=name,
                        paper_ids=[SHORTLIST_IDS[i]],
                    )
                    for i, name in enumerate(self.themes)
                ]
            )
        if schema_type is SurveySectionDraft:
            self.drafts += 1
            keys = ", ".join(p["key"] for p in json.loads(user_prompt)["papers"])
            return SurveySectionDraft(
                title="Section",
                content_markdown=f"draft {self.drafts} [{self.citation or keys}].",
            )
        if schema_type is SectionReviewResult:
            return SectionReviewResult(
                verdict=self.verdict,
                feedback="tighten",
                unsupported_claims=self.unsupported_claims,
            )
        if schema_type is SurveyAssemblyDraft:
            return SurveyAssemblyDraft(
                introduction=self.introduction, conclusion=self.conclusion
            )
        if schema_type is FramingReviewResult:
            introduction, conclusion = (
                self.framing_issues.pop(0) if self.framing_issues else ([], [])
            )
            return FramingReviewResult(
                introduction_issues=introduction, conclusion_issues=conclusion
            )
        raise AssertionError(f"Unexpected schema {schema_type}")


class Harness:
    """The real app running on fakes, driven over HTTP."""

    def __init__(self, tmp: Path, **settings: Any) -> None:
        self.tmp = tmp
        self.settings = {"write_requests_per_minute": 0, **settings}
        self.llm = FakeLLM()
        self.scholar = FakeScholar()
        self.arxiv = FakeArxiv()
        self.container: Container
        self.app: FastAPI
        self.client: httpx.AsyncClient

    async def build_container(self) -> Container:
        settings = Settings(
            _env_file=None,
            database_path=self.tmp / "app.db",
            analysis_paper_cap=3,
            discovery_shortlist_size=4,
            log_level="WARNING",
            log_format="text",
            **self.settings,
        )
        database = DatabaseManager(settings.database_path)
        await database.connect()
        await database.initialize()
        return assemble(
            settings=settings,
            database=database,
            store=SessionStore(database),
            semantic_scholar=self.scholar,  # type: ignore[arg-type]
            arxiv=self.arxiv,  # type: ignore[arg-type]
            firecrawl=FakeFirecrawl(),  # type: ignore[arg-type]
            llm=self.llm,  # type: ignore[arg-type]
            budget=UsageBudget(
                database, daily_token_limit=settings.llm_daily_token_limit
            ),
        )

    async def start(self) -> None:
        self.container = await self.build_container()
        self.app = create_app(self.container)
        self._lifespan = self.app.router.lifespan_context(self.app)
        await self._lifespan.__aenter__()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        )

    async def stop(self) -> None:
        await self.client.aclose()
        await self._lifespan.__aexit__(None, None, None)

    async def post(self, path: str, json: Any = None) -> httpx.Response:
        return await self.client.post(path, json=json)

    async def snapshot(self, session_id: str) -> dict[str, Any]:
        return (await self.client.get(f"/sessions/{session_id}")).json()

    async def new_session(self) -> str:
        return (await self.post("/sessions")).json()["session_id"]

    async def to_shortlist(self) -> str:
        sid = await self.new_session()
        await self.post(f"/sessions/{sid}/topic", {"topic": "graph learning"})
        await self.post(f"/sessions/{sid}/discovery/confirm")
        return sid

    async def to_analysed(self) -> str:
        sid = await self.to_shortlist()
        await self.client.put(
            f"/sessions/{sid}/discovery/approved-papers",
            json={"paper_ids": SHORTLIST_IDS[:3]},
        )
        await self.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        return sid
