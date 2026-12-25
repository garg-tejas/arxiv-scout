from __future__ import annotations

import json
import logging

import httpx

from integrations.firecrawl import FirecrawlClient
from integrations.llm import LLMRouter
from models.analysis import PaperAnalysis, PaperExtraction, SourceCoverage
from models.enums import AnalysisQuality, LLMRole
from models.papers import CuratedPaper
from prompts.analysis import (
    PAPER_ANALYZER_SYSTEM_PROMPT,
    build_paper_analyzer_user_prompt,
)
from services.analysis_source import prepare_analysis_source
from services.grounding import SourceText
from services.text import collapse_whitespace, dedupe_strings

logger = logging.getLogger(__name__)

MAX_EVIDENCE_QUOTES = 8
SECTION_HINTS = (
    "abstract",
    "introduction",
    "method",
    "approach",
    "results",
    "conclusion",
)


class AnalysisService:
    def __init__(
        self,
        *,
        firecrawl_client: FirecrawlClient,
        llm_router: LLMRouter,
        source_chars: int = 18000,
    ) -> None:
        self.firecrawl_client = firecrawl_client
        self.llm_router = llm_router
        self.source_chars = source_chars

    async def analyze_paper(self, paper: CuratedPaper) -> PaperAnalysis:
        full_text = None
        if paper.arxiv_id:
            full_text = await self._fetch_full_text(paper.arxiv_id)

        quality = self._classify_quality(full_text)
        source_text: str = (
            full_text
            if full_text and quality == AnalysisQuality.FULL_TEXT
            else self._fallback_text(paper)
        )
        truncated_text, source_coverage = prepare_analysis_source(
            source_text,
            "fetched_text"
            if quality == AnalysisQuality.FULL_TEXT
            else "title_abstract",
            limit=self.source_chars,
        )

        paper_metadata_json = json.dumps(self._build_paper_metadata(paper), indent=2)
        extraction = await self.llm_router.generate_structured(
            role=LLMRole.PAPER_ANALYZER,
            system_prompt=PAPER_ANALYZER_SYSTEM_PROMPT,
            user_prompt=build_paper_analyzer_user_prompt(
                paper_metadata_json=paper_metadata_json,
                quality=quality.value,
                truncated_text=truncated_text,
            ),
            schema_type=PaperExtraction,
        )
        analysis = PaperAnalysis(
            **extraction.model_dump(),
            paper_id=paper.paper_id,
            analysis_quality=quality,
            source_coverage=SourceCoverage(**source_coverage),
        )
        analysis.methodology = dedupe_strings(analysis.methodology, limit=4)
        analysis.limitations = dedupe_strings(analysis.limitations, limit=4)
        analysis.explicit_citations = dedupe_strings(
            analysis.explicit_citations, limit=20
        )
        if analysis.core_claim:
            analysis.core_claim = collapse_whitespace(analysis.core_claim)
        _keep_grounded(analysis, SourceText(f"{paper.title}\n{truncated_text}"))
        return analysis

    async def _fetch_full_text(self, arxiv_id: str) -> str | None:
        arxiv_url = f"https://arxiv.org/html/{arxiv_id}"
        try:
            payload = await self.firecrawl_client.fetch_paper(arxiv_url)
        except (httpx.HTTPError, ValueError):
            # One unreadable page must not fail the run; the abstract is used instead.
            logger.warning("Full-text fetch failed for %s", arxiv_id, exc_info=True)
            return None
        if not payload:
            return None

        markdown = (
            payload.get("markdown") or payload.get("content") or payload.get("text")
        )
        if isinstance(markdown, str):
            return markdown.strip()
        return None

    @staticmethod
    def _classify_quality(full_text: str | None) -> AnalysisQuality:
        if not full_text:
            return AnalysisQuality.ABSTRACT_ONLY
        text = full_text.lower()
        heading_hits = sum(1 for hint in SECTION_HINTS if hint in text)
        if len(full_text) >= 1500 and heading_hits >= 3:
            return AnalysisQuality.FULL_TEXT
        return AnalysisQuality.ABSTRACT_ONLY

    @staticmethod
    def _fallback_text(paper: CuratedPaper) -> str:
        return " ".join(part for part in [paper.title, paper.abstract or ""] if part)

    @staticmethod
    def _build_paper_metadata(paper: CuratedPaper) -> dict[str, object]:
        return {
            "paper_id": paper.paper_id,
            "arxiv_id": paper.arxiv_id,
            "title": paper.title,
            "year": paper.year,
            "citation_count": paper.citation_count,
            "authors": [author.name for author in paper.authors],
        }


def _keep_grounded(analysis: PaperAnalysis, source: SourceText) -> None:
    """Drop names and quotes the model returned that its input does not contain."""
    dropped: list[str] = []

    def grounded(terms: list[str]) -> list[str]:
        kept: list[str] = []
        for term in dedupe_strings(terms):
            (kept if source.mentions(term) else dropped).append(term)
        return kept

    analysis.datasets = grounded(analysis.datasets)
    analysis.metrics = grounded(analysis.metrics)
    analysis.benchmarks = grounded(analysis.benchmarks)
    analysis.ungrounded_terms = dropped

    quotes = analysis.evidence
    analysis.evidence = [q for q in quotes if source.contains_quote(q.quote)][
        :MAX_EVIDENCE_QUOTES
    ]
    analysis.rejected_quotes = sum(not source.contains_quote(q.quote) for q in quotes)
