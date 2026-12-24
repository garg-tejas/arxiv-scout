from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

import httpx

from integrations.semantic_scholar import SemanticScholarClient
from models.analysis import PaperAnalysis
from models.citation import CitationEdge, CitationGraph, CitationNode, LineagePath
from models.enums import CitationEdgeType, EvidenceLevel, GraphNodeRole
from models.papers import CuratedPaper

logger = logging.getLogger(__name__)

EdgeStore = dict[tuple[str, str, CitationEdgeType], CitationEdge]

HIGH_SIGNAL_MIN_CITATIONS = 25
HIGH_SIGNAL_PER_SEED = 2
MIN_SHARED_METHOD_TERMS = 3
SUMMARY_SENTENCE_LIMIT = 3

_STOPWORDS = frozenset(
    [
        "about",
        "after",
        "also",
        "based",
        "been",
        "both",
        "each",
        "from",
        "have",
        "into",
        "more",
        "most",
        "other",
        "over",
        "paper",
        "proposed",
        "propose",
        "results",
        "show",
        "shows",
        "such",
        "than",
        "that",
        "their",
        "then",
        "these",
        "this",
        "through",
        "using",
        "used",
        "uses",
        "very",
        "were",
        "what",
        "when",
        "which",
        "while",
        "with",
        "within",
        "approach",
        "method",
        "methods",
        "model",
        "models",
        "novel",
    ]
)
_TERM = re.compile(r"[a-z0-9][a-z0-9\-]+")


@dataclass(slots=True)
class ContextCandidate:
    """A paper one citation hop away from the selected papers."""

    paper_id: str
    title: str
    year: int | None = None
    citation_count: int = 0
    referenced_by: set[str] = field(default_factory=set)  # seeds that cite it
    cites: set[str] = field(default_factory=set)  # seeds it cites
    high_signal_seeds: set[str] = field(default_factory=set)

    @property
    def connected_seeds(self) -> set[str]:
        return self.referenced_by | self.cites


class CitationGraphService:
    def __init__(self, *, semantic_scholar_client: SemanticScholarClient) -> None:
        self.semantic_scholar_client = semantic_scholar_client

    async def build_graph(
        self, *, seed_papers: list[CuratedPaper], analyses: list[PaperAnalysis]
    ) -> CitationGraph:
        contexts = await self._fetch_contexts(seed_papers)
        return assemble_graph(seed_papers, analyses, contexts)

    async def _fetch_contexts(
        self, seed_papers: list[CuratedPaper]
    ) -> dict[str, dict[str, Any]]:
        async def fetch(paper: CuratedPaper) -> dict[str, Any]:
            try:
                return await self.semantic_scholar_client.get_paper_context(
                    paper.paper_id
                )
            except (httpx.HTTPError, ValueError):
                logger.warning(
                    "No citation context for %s; continuing without it",
                    paper.paper_id,
                    exc_info=True,
                )
                return {}

        results = await asyncio.gather(*(fetch(paper) for paper in seed_papers))
        return {
            paper.paper_id: context
            for paper, context in zip(seed_papers, results, strict=True)
        }


def assemble_graph(
    seed_papers: list[CuratedPaper],
    analyses: list[PaperAnalysis],
    contexts_by_seed: dict[str, dict[str, Any]],
) -> CitationGraph:
    """Build the citation graph from fetched one-hop context. Pure and deterministic."""
    seeds = {paper.paper_id: paper for paper in seed_papers}
    analysis_by_id = {analysis.paper_id: analysis for analysis in analyses}
    high_signal = _high_signal_ids(contexts_by_seed)

    candidates: dict[str, ContextCandidate] = {}
    cite_edges: EdgeStore = {}
    direct_extensions: EdgeStore = {}

    for seed_id, payload in contexts_by_seed.items():
        for reference in payload.get("references") or []:
            ref_id = reference.get("paperId")
            if not ref_id:
                continue
            if ref_id in seeds:
                _add_edge(
                    cite_edges,
                    seed_id,
                    ref_id,
                    CitationEdgeType.CITES,
                    EvidenceLevel.DIRECT,
                )
                if _is_direct_extension(
                    seeds[seed_id],
                    seeds[ref_id],
                    analysis_by_id.get(seed_id),
                    analysis_by_id.get(ref_id),
                ):
                    _add_edge(
                        direct_extensions,
                        seed_id,
                        ref_id,
                        CitationEdgeType.EXTENDS,
                        EvidenceLevel.DIRECT,
                    )
                continue
            candidate = _candidate(candidates, reference)
            candidate.referenced_by.add(seed_id)
            if ref_id in high_signal:
                candidate.high_signal_seeds.add(seed_id)

        for citation in payload.get("citations") or []:
            citing_id = citation.get("paperId")
            if not citing_id:
                continue
            if citing_id in seeds:
                _add_edge(
                    cite_edges,
                    seed_id,
                    citing_id,
                    CitationEdgeType.CITED_BY,
                    EvidenceLevel.DIRECT,
                )
                continue
            candidate = _candidate(candidates, citation)
            candidate.cites.add(seed_id)
            if citing_id in high_signal:
                candidate.high_signal_seeds.add(seed_id)

    retained = {
        paper_id: candidate
        for paper_id, candidate in candidates.items()
        if _is_retained(candidate)
    }
    for candidate in retained.values():
        for seed_id in candidate.referenced_by:
            _add_edge(
                cite_edges,
                seed_id,
                candidate.paper_id,
                CitationEdgeType.CITES,
                EvidenceLevel.DIRECT,
            )
        for seed_id in candidate.cites:
            _add_edge(
                cite_edges,
                seed_id,
                candidate.paper_id,
                CitationEdgeType.CITED_BY,
                EvidenceLevel.DIRECT,
            )

    lineage_paths: list[LineagePath] = []
    shared_edges = _shared_foundations(retained, lineage_paths)
    inferred_extensions = _inferred_extensions(
        retained, seeds, analysis_by_id, lineage_paths
    )

    return CitationGraph(
        seed_nodes=[
            CitationNode(
                node_id=paper.paper_id,
                title=paper.title,
                role=GraphNodeRole.SEED,
                paper_id=paper.paper_id,
            )
            for paper in seed_papers
        ],
        context_nodes=[
            CitationNode(
                node_id=candidate.paper_id,
                title=candidate.title,
                role=GraphNodeRole.CONTEXT,
                paper_id=candidate.paper_id,
            )
            for candidate in retained.values()
        ],
        edges=[
            *cite_edges.values(),
            *shared_edges.values(),
            *direct_extensions.values(),
            *inferred_extensions.values(),
        ],
        lineage_paths=lineage_paths,
        narrative_summary=_narrative_summary(
            list(direct_extensions.values()),
            list(inferred_extensions.values()),
            lineage_paths,
            seeds,
            retained,
        ),
    )


def has_method_overlap(
    first: PaperAnalysis | None, second: PaperAnalysis | None
) -> bool:
    """True when two analyses share a dataset/benchmark or several method terms."""
    if first is None or second is None:
        return False
    if _evaluation_targets(first) & _evaluation_targets(second):
        return True
    shared = _method_terms(first.methodology) & _method_terms(second.methodology)
    return len(shared) >= MIN_SHARED_METHOD_TERMS


def _evaluation_targets(analysis: PaperAnalysis) -> set[str]:
    return {
        item.strip().lower()
        for item in (*analysis.datasets, *analysis.benchmarks)
        if item.strip()
    }


def _method_terms(methodology: list[str]) -> set[str]:
    return {
        term
        for line in methodology
        for term in _TERM.findall(line.lower())
        if len(term) > 3 and term not in _STOPWORDS
    }


def _is_direct_extension(
    citing: CuratedPaper,
    cited: CuratedPaper,
    citing_analysis: PaperAnalysis | None,
    cited_analysis: PaperAnalysis | None,
) -> bool:
    return _cites_forward_in_time(citing, cited) and has_method_overlap(
        citing_analysis, cited_analysis
    )


def _cites_forward_in_time(citing: CuratedPaper, cited: CuratedPaper) -> bool:
    if citing.year and cited.year:
        return citing.year >= cited.year
    return True


def _add_edge(
    store: EdgeStore,
    source: str,
    target: str,
    relation: CitationEdgeType,
    evidence: EvidenceLevel,
) -> None:
    key = (source, target, relation)
    if key not in store:
        store[key] = CitationEdge(
            edge_id=f"{relation.value}:{source}:{target}",
            source=source,
            target=target,
            relation=relation,
            evidence_level=evidence,
        )


def _candidate(
    candidates: dict[str, ContextCandidate], paper: dict[str, Any]
) -> ContextCandidate:
    paper_id = paper["paperId"]
    if paper_id not in candidates:
        candidates[paper_id] = ContextCandidate(
            paper_id=paper_id,
            title=paper.get("title") or paper_id,
            year=paper.get("year"),
            citation_count=paper.get("citationCount") or 0,
        )
    return candidates[paper_id]


def _high_signal_ids(contexts_by_seed: dict[str, dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for payload in contexts_by_seed.values():
        related = [
            item
            for item in (
                *(payload.get("references") or []),
                *(payload.get("citations") or []),
            )
            if item.get("paperId")
        ]
        related.sort(key=lambda item: item.get("citationCount") or 0, reverse=True)
        ids.update(
            item["paperId"]
            for item in related[:HIGH_SIGNAL_PER_SEED]
            if (item.get("citationCount") or 0) >= HIGH_SIGNAL_MIN_CITATIONS
        )
    return ids


def _is_retained(candidate: ContextCandidate) -> bool:
    shared_across_seeds = len(candidate.connected_seeds) >= 2
    high_signal = (
        bool(candidate.high_signal_seeds)
        and candidate.citation_count >= HIGH_SIGNAL_MIN_CITATIONS
    )
    return shared_across_seeds or high_signal


def _shared_foundations(
    retained: dict[str, ContextCandidate], lineage_paths: list[LineagePath]
) -> EdgeStore:
    edges: EdgeStore = {}
    for candidate in retained.values():
        for first, second in combinations(sorted(candidate.referenced_by), 2):
            _add_edge(
                edges,
                first,
                second,
                CitationEdgeType.SHARED_FOUNDATION,
                EvidenceLevel.INFERRED,
            )
            lineage_paths.append(
                LineagePath(
                    node_ids=[first, candidate.paper_id, second],
                    edge_ids=[
                        f"{CitationEdgeType.CITES.value}:{first}:{candidate.paper_id}",
                        f"{CitationEdgeType.CITES.value}:{second}:{candidate.paper_id}",
                    ],
                    evidence_level=EvidenceLevel.INFERRED,
                    summary=(
                        f"{first} and {second} share foundational context in "
                        f"{candidate.paper_id}."
                    ),
                )
            )
    return edges


def _inferred_extensions(
    retained: dict[str, ContextCandidate],
    seeds: dict[str, CuratedPaper],
    analysis_by_id: dict[str, PaperAnalysis],
    lineage_paths: list[LineagePath],
) -> EdgeStore:
    """Link seeds joined by a context paper: citer -> context -> cited.

    The citer builds on the cited seed, so the edge runs citer -> cited.
    """
    edges: EdgeStore = {}
    for candidate in retained.values():
        for citer in sorted(candidate.referenced_by & seeds.keys()):
            for cited in sorted(candidate.cites & seeds.keys()):
                if citer == cited:
                    continue
                if not _cites_forward_in_time(seeds[citer], seeds[cited]):
                    continue
                if not has_method_overlap(
                    analysis_by_id.get(citer), analysis_by_id.get(cited)
                ):
                    continue
                _add_edge(
                    edges,
                    citer,
                    cited,
                    CitationEdgeType.EXTENDS,
                    EvidenceLevel.INFERRED,
                )
                lineage_paths.append(
                    LineagePath(
                        node_ids=[citer, candidate.paper_id, cited],
                        edge_ids=[
                            f"{CitationEdgeType.CITES.value}:{citer}:{candidate.paper_id}",
                            f"{CitationEdgeType.CITED_BY.value}:{cited}:{candidate.paper_id}",
                        ],
                        evidence_level=EvidenceLevel.INFERRED,
                        summary=(
                            f"{seeds[citer].title} appears to extend ideas connected "
                            f"through {candidate.title} from {seeds[cited].title}."
                        ),
                    )
                )
    return edges


def _narrative_summary(
    direct: list[CitationEdge],
    inferred: list[CitationEdge],
    lineage_paths: list[LineagePath],
    seeds: dict[str, CuratedPaper],
    retained: dict[str, ContextCandidate],
) -> str:
    parts: list[str] = []
    if direct:
        parts.append(
            "Direct lineage: "
            + " ".join(
                f"{seeds[e.source].title} cites {seeds[e.target].title} and "
                "shares its evaluation data or method terms."
                for e in direct[:SUMMARY_SENTENCE_LIMIT]
            )
        )
    if inferred:
        parts.append(
            "Inferred lineage: "
            + " ".join(
                f"{seeds[e.source].title} shows inferred method continuity with "
                f"{seeds[e.target].title}."
                for e in inferred[:SUMMARY_SENTENCE_LIMIT]
            )
        )
    connecting = [c for c in retained.values() if len(c.connected_seeds) >= 2]
    context = connecting or list(retained.values())
    if context:
        titles = ", ".join(c.title for c in context[:SUMMARY_SENTENCE_LIMIT])
        connects = ", which connect multiple approved papers" if connecting else ""
        parts.append(f"Retained one-hop context nodes include {titles}{connects}.")
    if not parts and lineage_paths:
        parts.append(lineage_paths[0].summary)
    return " ".join(parts) or (
        "No strong citation lineage was identified among the selected papers."
    )


__all__ = ["CitationGraphService", "assemble_graph", "has_method_overlap"]
