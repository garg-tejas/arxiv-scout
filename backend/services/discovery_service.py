from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any

import httpx

from integrations.arxiv import ArxivClient, ArxivMetadata
from integrations.llm import LLMRouter
from integrations.semantic_scholar import CITATIONS_PER_PAGE, SemanticScholarClient
from models.discovery import CurationBatchResult, SteeringPreferences
from models.enums import LLMRole
from models.papers import Author, CuratedPaper, MethodExtractionRow, PaperMetadata
from models.session import SearchInterpretation
from prompts.curation import CURATION_AGENT_SYSTEM_PROMPT, SEED_PAPER_INSTRUCTIONS
from prompts.search import SEARCH_AGENT_SYSTEM_PROMPT, build_search_user_prompt
from prompts.steering import STEERING_AGENT_SYSTEM_PROMPT, build_steering_user_prompt
from services.seed_paper import SeedPaperError, arxiv_id_of, rank_neighbours
from services.text import collapse_whitespace, dedupe_strings

logger = logging.getLogger(__name__)

MIN_SEARCH_ANGLES = 3
MAX_SEARCH_ANGLES = 4
ABSTRACT_PROMPT_CHARS = 900
EARLY_CITATION_PAGES = 5
SEED_RATIONALE = "The paper you started from."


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
        merged = await self.llm_router.generate_structured(
            role=LLMRole.STEERING,
            system_prompt=STEERING_AGENT_SYSTEM_PROMPT,
            user_prompt=build_steering_user_prompt(
                json.dumps(current.model_dump(mode="json"), indent=2), nudge_text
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
        batch = await self._curate(
            {
                "topic": topic,
                "normalized_topic": interpretation.normalized_topic,
                "search_angles": interpretation.search_angles,
            },
            steering,
            candidates,
        )
        shortlist, rows = self._finalize_shortlist(candidates, batch)
        if not shortlist:
            raise DiscoveryError("Curation picked none of the candidate papers.")
        return shortlist, rows

    async def find_seed_paper(self, arxiv_id: str) -> PaperMetadata:
        """Metadata of the paper to start from, known to have usable neighbours."""
        try:
            enriched = (await self.arxiv_client.resolve_metadata([arxiv_id])).get(
                arxiv_id
            )
        except (httpx.HTTPError, ValueError):
            logger.warning("arXiv lookup failed; using Semantic Scholar", exc_info=True)
            enriched = None
        else:
            if enriched is None:
                raise SeedPaperError(
                    f"arXiv has no paper {arxiv_id}. Check the link or ID."
                )
        context = await self._seed_context(f"ARXIV:{arxiv_id}")
        seed = _to_paper(arxiv_id, context, enriched)
        references, citations = rank_neighbours(
            seed, context.get("references") or [], context.get("citations") or []
        )
        if not references and not citations:
            raise SeedPaperError(
                f"Semantic Scholar lists no arXiv papers that '{seed.title}' cites or "
                "is cited by, so there is nothing to build on. Start from a topic."
            )
        return seed

    async def build_seed_shortlist(
        self, *, seed: PaperMetadata, steering: SteeringPreferences
    ) -> tuple[list[CuratedPaper], list[MethodExtractionRow]]:
        """Curate what the seed cites and what cites it; the seed itself stays first."""
        context = await self._seed_context(seed.paper_id)
        citing = context.get("citations") or []
        if seed.year and len(citing) >= CITATIONS_PER_PAGE:
            citing = [*citing, *await self._early_citations(seed.paper_id, seed.year)]
        references, citations = rank_neighbours(
            seed, context.get("references") or [], citing
        )
        neighbours = {**references, **citations}
        enrichment = await self._resolve_arxiv(list(neighbours))
        papers = [
            _to_paper(arxiv_id, raw, enrichment.get(arxiv_id))
            for arxiv_id, raw in neighbours.items()
        ]
        relations = {
            paper.paper_id: "cited by the seed paper"
            if paper.arxiv_id in references
            else "cites the seed paper"
            for paper in papers
        }
        batch = await self._curate(
            {"seed_paper": _paper_payload(seed)},
            steering,
            [seed, *papers],
            relations=relations,
            instructions=SEED_PAPER_INSTRUCTIONS,
        )
        shortlist, rows = self._finalize_shortlist(papers, batch, pinned=seed)
        if len(shortlist) < 2:
            raise DiscoveryError("Curation picked none of the candidate papers.")
        return shortlist, rows

    async def _seed_context(self, paper_id: str) -> dict[str, Any]:
        try:
            return await self.semantic_scholar_client.get_paper_context(paper_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != httpx.codes.NOT_FOUND:
                raise
            raise SeedPaperError(
                "Semantic Scholar does not know this paper yet, so what it cites and "
                "what cites it cannot be looked up. Start from a topic instead."
            ) from exc

    async def _early_citations(self, paper_id: str, year: int) -> list[dict[str, Any]]:
        """For a much-cited paper the context holds only the newest citing papers,
        which nobody cites yet; add those from its first two years."""
        try:
            return await self.semantic_scholar_client.get_citations(
                paper_id,
                first_year=year,
                last_year=year + 1,
                max_pages=EARLY_CITATION_PAGES,
            )
        except (httpx.HTTPError, ValueError):
            logger.warning("Early citations failed; using the newest", exc_info=True)
            return []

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
            arxiv_id = arxiv_id_of(raw)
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
        intent: dict[str, Any],
        steering: SteeringPreferences,
        papers: list[PaperMetadata],
        *,
        relations: Mapping[str, str] | None = None,
        instructions: str = "",
    ) -> CurationBatchResult:
        payload = {
            **intent,
            "steering_preferences": steering.model_dump(mode="json"),
            "shortlist_size": self.shortlist_size,
            "candidate_papers": [
                {
                    **_paper_payload(paper),
                    **(
                        {"relation_to_seed": relations.get(paper.paper_id, "seed")}
                        if relations
                        else {}
                    ),
                }
                for paper in papers
            ],
        }
        return await self.llm_router.generate_structured(
            role=LLMRole.CURATION,
            system_prompt=CURATION_AGENT_SYSTEM_PROMPT + instructions,
            user_prompt=json.dumps(payload, indent=2),
            schema_type=CurationBatchResult,
        )

    def _finalize_shortlist(
        self,
        papers: list[PaperMetadata],
        batch: CurationBatchResult,
        *,
        pinned: PaperMetadata | None = None,
    ) -> tuple[list[CuratedPaper], list[MethodExtractionRow]]:
        """The best picks, after the pinned paper whether or not it was picked."""
        by_id = {paper.paper_id: paper for paper in papers}
        if pinned:
            by_id[pinned.paper_id] = pinned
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
        )
        if pinned:
            first = CuratedPaper(**pinned.model_dump(), rationale=SEED_RATIONALE)
            ranked = [first, *(p for p in ranked if p.paper_id != pinned.paper_id)]
        ranked = ranked[: self.shortlist_size]
        return ranked, [
            rows.get(p.paper_id) or MethodExtractionRow(paper_id=p.paper_id)
            for p in ranked
        ]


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


def _paper_payload(paper: PaperMetadata) -> dict[str, Any]:
    return {
        "paper_id": paper.paper_id,
        "title": paper.title,
        "abstract": _truncate(paper.abstract, ABSTRACT_PROMPT_CHARS),
        "year": paper.year,
        "citation_count": paper.citation_count,
        "authors": [author.name for author in paper.authors[:8]],
    }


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
