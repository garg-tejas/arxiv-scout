from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from integrations.arxiv import ArxivClient, ArxivMetadata
from integrations.llm import LLMRouter
from integrations.semantic_scholar import SemanticScholarClient
from models.discovery import CurationBatchResult, SteeringPreferences
from models.enums import LLMRole
from models.papers import Author, CuratedPaper, MethodExtractionRow, PaperMetadata
from models.session import SearchInterpretation
from prompts.curation import CURATION_AGENT_SYSTEM_PROMPT, build_curation_user_prompt
from prompts.search import SEARCH_AGENT_SYSTEM_PROMPT, build_search_user_prompt
from prompts.steering import STEERING_AGENT_SYSTEM_PROMPT, build_steering_user_prompt
from services.text import collapse_whitespace, dedupe_strings

logger = logging.getLogger(__name__)

MIN_SEARCH_ANGLES = 3
MAX_SEARCH_ANGLES = 4
ABSTRACT_PROMPT_CHARS = 900


class DiscoveryError(RuntimeError):
    """The model returned a discovery result that cannot be used."""


class DiscoveryService:
    def __init__(
        self,
        *,
        semantic_scholar_client: SemanticScholarClient,
        arxiv_client: ArxivClient,
        llm_router: LLMRouter,
        results_per_angle: int,
        shortlist_size: int,
    ) -> None:
        self.semantic_scholar_client = semantic_scholar_client
        self.arxiv_client = arxiv_client
        self.llm_router = llm_router
        self.results_per_angle = results_per_angle
        self.shortlist_size = shortlist_size

    async def interpret_topic(self, topic: str) -> SearchInterpretation:
        interpretation = await self.llm_router.generate_structured(
            role=LLMRole.SEARCH,
            system_prompt=SEARCH_AGENT_SYSTEM_PROMPT,
            user_prompt=build_search_user_prompt(collapse_whitespace(topic)),
            schema_type=SearchInterpretation,
        )
        normalized_topic = collapse_whitespace(interpretation.normalized_topic or "")
        angles = dedupe_strings(interpretation.search_angles)
        if not (
            normalized_topic and MIN_SEARCH_ANGLES <= len(angles) <= MAX_SEARCH_ANGLES
        ):
            raise DiscoveryError(
                f"Topic interpretation needs {MIN_SEARCH_ANGLES}-{MAX_SEARCH_ANGLES} "
                f"distinct search angles; got {len(angles)}."
            )
        return SearchInterpretation(
            normalized_topic=normalized_topic, search_angles=angles
        )

    async def merge_steering_preferences(
        self, *, current: SteeringPreferences, nudge_text: str
    ) -> SteeringPreferences:
        nudge = collapse_whitespace(nudge_text)
        if not nudge:
            raise DiscoveryError("Nudge text cannot be empty.")
        merged = await self.llm_router.generate_structured(
            role=LLMRole.STEERING,
            system_prompt=STEERING_AGENT_SYSTEM_PROMPT,
            user_prompt=build_steering_user_prompt(
                json.dumps(current.model_dump(mode="json"), indent=2), nudge
            ),
            schema_type=SteeringPreferences,
        )
        return _normalize_preferences(merged)

    async def build_shortlist(
        self,
        *,
        topic: str,
        interpretation: SearchInterpretation,
        steering: SteeringPreferences,
    ) -> tuple[list[CuratedPaper], list[MethodExtractionRow]]:
        candidates = await self._fetch_candidates(interpretation, steering)
        batch = await self._curate(topic, interpretation, steering, candidates)
        shortlist, rows = self._finalize_shortlist(candidates, batch)
        if not shortlist:
            raise DiscoveryError("Curation picked none of the candidate papers.")
        return shortlist, rows

    async def _fetch_candidates(
        self, interpretation: SearchInterpretation, steering: SteeringPreferences
    ) -> list[PaperMetadata]:
        queries = _build_queries(interpretation, steering)
        results = await asyncio.gather(
            *(
                self.semantic_scholar_client.search(q, limit=self.results_per_angle)
                for q in queries
            ),
            return_exceptions=True,
        )
        failures = [r for r in results if isinstance(r, BaseException)]
        for failure in failures:
            # One failed angle narrows the pool; it does not end discovery.
            if not isinstance(failure, (httpx.HTTPError, ValueError)):
                raise failure
            logger.warning("A search angle failed: %r", failure)
        if len(failures) == len(results):
            raise DiscoveryError("Every search failed.") from failures[0]
        by_arxiv_id: dict[str, dict[str, Any]] = {}
        for raw in (
            item
            for result in results
            if not isinstance(result, BaseException)
            for item in result
        ):
            arxiv_id = _extract_arxiv_id(raw)
            if arxiv_id and arxiv_id not in by_arxiv_id:
                by_arxiv_id[arxiv_id] = raw
        if not by_arxiv_id:
            raise DiscoveryError("No arXiv papers matched the search angles.")
        enrichment = await self._resolve_arxiv(list(by_arxiv_id))
        return [
            _to_paper(arxiv_id, raw, enrichment.get(arxiv_id))
            for arxiv_id, raw in by_arxiv_id.items()
        ]

    async def _resolve_arxiv(self, arxiv_ids: list[str]) -> dict[str, ArxivMetadata]:
        try:
            return await self.arxiv_client.resolve_metadata(arxiv_ids)
        except (httpx.HTTPError, ValueError):
            logger.warning(
                "arXiv enrichment failed; using Semantic Scholar metadata",
                exc_info=True,
            )
            return {}

    async def _curate(
        self,
        topic: str,
        interpretation: SearchInterpretation,
        steering: SteeringPreferences,
        papers: list[PaperMetadata],
    ) -> CurationBatchResult:
        payload = {
            "topic": topic,
            "normalized_topic": interpretation.normalized_topic,
            "search_angles": interpretation.search_angles,
            "steering_preferences": steering.model_dump(mode="json"),
            "shortlist_size": self.shortlist_size,
            "candidate_papers": [
                {
                    "paper_id": paper.paper_id,
                    "title": paper.title,
                    "abstract": _truncate(paper.abstract, ABSTRACT_PROMPT_CHARS),
                    "year": paper.year,
                    "citation_count": paper.citation_count,
                    "authors": [author.name for author in paper.authors[:8]],
                }
                for paper in papers
            ],
        }
        return await self.llm_router.generate_structured(
            role=LLMRole.CURATION,
            system_prompt=CURATION_AGENT_SYSTEM_PROMPT,
            user_prompt=build_curation_user_prompt(json.dumps(payload, indent=2)),
            schema_type=CurationBatchResult,
        )

    def _finalize_shortlist(
        self, papers: list[PaperMetadata], batch: CurationBatchResult
    ) -> tuple[list[CuratedPaper], list[MethodExtractionRow]]:
        by_id = {paper.paper_id: paper for paper in papers}
        curated: dict[str, CuratedPaper] = {}
        rows: dict[str, MethodExtractionRow] = {}
        for pick in batch.shortlisted_papers:
            paper = by_id.get(pick.paper_id)
            if paper is None or pick.paper_id in curated:
                continue
            curated[pick.paper_id] = CuratedPaper(
                **paper.model_dump(),
                score=round(pick.score, 4),
                rationale=pick.rationale.strip(),
            )
            rows[pick.paper_id] = MethodExtractionRow(
                paper_id=pick.paper_id,
                model_type=pick.model_type,
                dataset=pick.dataset,
                metrics=dedupe_strings(pick.metrics),
                benchmarks=dedupe_strings(pick.benchmarks),
            )
        ranked = sorted(
            curated.values(),
            key=lambda p: (p.score or 0.0, p.citation_count or 0, p.year or 0),
            reverse=True,
        )[: self.shortlist_size]
        return ranked, [rows[paper.paper_id] for paper in ranked]


def _normalize_preferences(preferences: SteeringPreferences) -> SteeringPreferences:
    exclude = dedupe_strings(preferences.exclude, lowercase=True)
    blocked = set(exclude)
    return SteeringPreferences(
        include=[
            v
            for v in dedupe_strings(preferences.include, lowercase=True)
            if v not in blocked
        ],
        exclude=exclude,
        emphasize=[
            v
            for v in dedupe_strings(preferences.emphasize, lowercase=True)
            if v not in blocked
        ],
    )


def _extract_arxiv_id(candidate: dict[str, Any]) -> str | None:
    external_ids = candidate.get("externalIds") or {}
    arxiv_id = external_ids.get("ArXiv") or external_ids.get("Arxiv")
    if arxiv_id:
        return arxiv_id.strip()
    url = candidate.get("url") or ""
    if "arxiv.org/" not in url:
        return None
    suffix = url.split("arxiv.org/", maxsplit=1)[1]
    if not suffix.startswith(("abs/", "pdf/")):
        return None
    reference = suffix.split("/", maxsplit=1)[1].split("?", maxsplit=1)[0]
    return reference.removesuffix(".pdf")


def _to_paper(
    arxiv_id: str, raw: dict[str, Any], enriched: ArxivMetadata | None
) -> PaperMetadata:
    authors = [Author(name=a.get("name", "Unknown")) for a in raw.get("authors") or []]
    paper = PaperMetadata(
        paper_id=raw.get("paperId") or arxiv_id,
        arxiv_id=arxiv_id,
        title=raw.get("title") or "",
        abstract=raw.get("abstract"),
        authors=authors,
        year=raw.get("year"),
        citation_count=raw.get("citationCount"),
    )
    if enriched is not None:
        paper.title = enriched.title or paper.title
        paper.abstract = enriched.abstract or paper.abstract
        paper.year = enriched.year or paper.year
        if enriched.authors:
            paper.authors = [Author(name=name) for name in enriched.authors]
    return paper


def _build_queries(
    interpretation: SearchInterpretation, preferences: SteeringPreferences
) -> list[str]:
    base = interpretation.normalized_topic or ""
    steered = [
        f"{base} {phrase}"
        for phrase in (*preferences.emphasize[:2], *preferences.include[:2])
    ]
    return dedupe_strings([*interpretation.search_angles, *steered])


def _truncate(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    normalized = collapse_whitespace(text)
    if len(normalized) <= limit:
        return normalized
    return normalized[:limit].rstrip() + "..."
