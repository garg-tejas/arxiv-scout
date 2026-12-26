from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

from integrations.llm import LLMRouter
from models.analysis import AnalysisSummary, MethodComparisonRow, PaperAnalysis
from models.citation import CitationGraph
from models.discovery import SteeringPreferences
from models.enums import AnalysisQuality, CitationEdgeType, LLMRole, ReviewVerdict
from models.papers import CuratedPaper
from models.survey import (
    FramingReview,
    FramingReviewResult,
    SectionReviewResult,
    SurveyAssemblyDraft,
    SurveyBrief,
    SurveyDocument,
    SurveySection,
    SurveySectionDraft,
    ThemeCluster,
    ThemeClusterBatch,
)
from prompts.survey import (
    FRAMING_REVIEWER_SYSTEM_PROMPT,
    SECTION_REVIEWER_SYSTEM_PROMPT,
    SECTION_WRITER_SYSTEM_PROMPT,
    SURVEY_ASSEMBLER_SYSTEM_PROMPT,
    SURVEY_ORCHESTRATOR_SYSTEM_PROMPT,
    THEMATIC_CLUSTERING_SYSTEM_PROMPT,
)
from services.citations import (
    citation_problems,
    drop_unknown_citations,
    paper_keys,
)
from services.text import collapse_whitespace, dedupe_strings

COMPARISON_ROWS_IN_PROMPT = 8
LINEAGE_LINES_PER_SECTION = 6
DEFAULT_SURVEY_TITLE = "ArXiv Literature Scout Survey"
FALLBACK_CLUSTER_ID = "general-method-directions"
_LINEAGE_RELATIONS = frozenset(
    {
        CitationEdgeType.EXTENDS,
        CitationEdgeType.CITES,
        CitationEdgeType.SHARED_FOUNDATION,
    }
)


@dataclass(frozen=True, slots=True)
class SurveyInputs:
    """Everything the survey is written from; produced by the analysis phase."""

    topic: str | None
    steering: SteeringPreferences
    analysis_summary: AnalysisSummary
    papers: list[CuratedPaper]
    analyses: list[PaperAnalysis]
    comparison_rows: list[MethodComparisonRow]
    citation_graph: CitationGraph | None


class SurveyService:
    def __init__(self, *, llm_router: LLMRouter) -> None:
        self.llm_router = llm_router

    async def synthesize_brief(self, inputs: SurveyInputs) -> SurveyBrief:
        payload = {
            "topic": inputs.topic,
            "steering_preferences": inputs.steering.model_dump(mode="json"),
            "analysis_summary": inputs.analysis_summary.model_dump(mode="json"),
            "method_comparison_table": [
                {
                    "paper_id": row.paper_id,
                    "title": row.title,
                    "model_type": row.model_type,
                    "datasets": row.datasets,
                    "metrics": row.metrics,
                    "primary_limitation": row.primary_limitation,
                }
                for row in inputs.comparison_rows[:COMPARISON_ROWS_IN_PROMPT]
            ],
            "citation_graph_summary": (
                inputs.citation_graph.narrative_summary
                if inputs.citation_graph
                else None
            ),
        }
        brief = await self.llm_router.generate_structured(
            role=LLMRole.SURVEY_ORCHESTRATOR,
            system_prompt=SURVEY_ORCHESTRATOR_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, indent=2),
            schema_type=SurveyBrief,
        )
        return _normalize_brief(
            brief, fallback_topic=inputs.topic or "approved arXiv paper set"
        )

    async def cluster_themes(
        self, inputs: SurveyInputs, brief: SurveyBrief
    ) -> list[ThemeCluster]:
        payload = {
            "brief": brief.model_dump(mode="json"),
            "papers": [
                {"paper_id": p.paper_id, "title": p.title, "year": p.year}
                for p in inputs.papers
            ],
            "analyses": [
                {
                    "paper_id": a.paper_id,
                    "core_claim": a.core_claim,
                    "datasets": a.datasets,
                    "metrics": a.metrics,
                    "methodology": a.methodology[:3],
                }
                for a in inputs.analyses
            ],
            "comparison_rows": [
                {
                    "paper_id": row.paper_id,
                    "model_type": row.model_type,
                    "datasets": row.datasets,
                    "metrics": row.metrics,
                }
                for row in inputs.comparison_rows
            ],
            "citation_edges": _edge_payload(inputs.citation_graph),
        }
        batch = await self.llm_router.generate_structured(
            role=LLMRole.THEMATIC_CLUSTERING,
            system_prompt=THEMATIC_CLUSTERING_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, indent=2),
            schema_type=ThemeClusterBatch,
        )
        return _normalize_clusters(batch.clusters, inputs.papers)

    async def draft_section(
        self,
        inputs: SurveyInputs,
        brief: SurveyBrief,
        cluster: ThemeCluster,
        *,
        previous: SurveySection | None = None,
        revision_feedback: str | None = None,
        revision_count: int = 0,
    ) -> SurveySection:
        """Write the section, or edit `previous` according to the feedback."""
        papers = {p.paper_id: p for p in inputs.papers}
        ordered_ids = _by_year(cluster.paper_ids, inputs)
        payload = {
            "brief": brief.model_dump(mode="json"),
            "theme": {"title": cluster.title, "description": cluster.description},
            "papers": _paper_payload(ordered_ids, inputs),
            "cluster_lineage": _lineage_lines(
                ordered_ids, inputs.citation_graph, papers
            ),
            "previous_draft": (
                {"title": previous.title, "content_markdown": previous.content_markdown}
                if previous
                else None
            ),
            "revision_feedback": revision_feedback,
        }
        draft = await self.llm_router.generate_structured(
            role=LLMRole.SECTION_WRITER,
            system_prompt=SECTION_WRITER_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, indent=2),
            schema_type=SurveySectionDraft,
        )
        title = collapse_whitespace(draft.title) or cluster.title
        body = draft.content_markdown.strip()
        if not body.startswith("## "):
            body = f"## {title}\n\n{body}"
        return SurveySection(
            section_id=cluster.cluster_id,
            title=title,
            content_markdown=body,
            paper_ids=ordered_ids,
            revision_count=revision_count,
            accepted=False,
        )

    async def review_section(
        self,
        inputs: SurveyInputs,
        brief: SurveyBrief,
        cluster: ThemeCluster,
        section: SurveySection,
    ) -> list[str]:
        """Problems left in the section; an empty list means it is accepted.

        Citations are checked in code; the model judges support and quality against
        the same evidence the writer had.
        """
        payload = {
            "brief": brief.model_dump(mode="json"),
            "theme": {"title": cluster.title, "description": cluster.description},
            "papers": _paper_payload(section.paper_ids, inputs),
            "section": {
                "title": section.title,
                "content_markdown": section.content_markdown,
            },
        }
        review = await self.llm_router.generate_structured(
            role=LLMRole.SECTION_REVIEWER,
            system_prompt=SECTION_REVIEWER_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, indent=2),
            schema_type=SectionReviewResult,
        )
        keys = section_keys(inputs, section)
        problems = citation_problems(
            section.content_markdown, known=keys, required=keys
        )
        problems += [
            f"Not supported by the cited paper: {claim}"
            for claim in dedupe_strings(review.unsupported_claims)
        ]
        if review.verdict == ReviewVerdict.REVISE:
            problems.append(
                collapse_whitespace(review.feedback)
                or "The reviewer asked for changes."
            )
        return problems

    async def draft_framing(
        self,
        inputs: SurveyInputs,
        brief: SurveyBrief,
        sections: list[SurveySection],
        *,
        previous: SurveyAssemblyDraft | None = None,
        issues: FramingReviewResult | None = None,
    ) -> SurveyAssemblyDraft:
        """Write the introduction and conclusion, or fix the parts of `previous` that
        have issues. A part without issues is kept word for word."""
        payload = {
            **_framing_evidence(inputs, brief, sections),
            "previous_draft": previous.model_dump(mode="json") if previous else None,
            "revision_feedback": issues.model_dump(mode="json") if issues else None,
        }
        draft = await self.llm_router.generate_structured(
            role=LLMRole.SURVEY_ASSEMBLER,
            system_prompt=SURVEY_ASSEMBLER_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, indent=2),
            schema_type=SurveyAssemblyDraft,
        )
        introduction = _unescape_newlines(draft.introduction or "").strip()
        conclusion = _unescape_newlines(draft.conclusion or "").strip()
        if previous and issues:
            if not issues.introduction_issues:
                introduction = previous.introduction or ""
            if not issues.conclusion_issues:
                conclusion = previous.conclusion or ""
        return SurveyAssemblyDraft(introduction=introduction, conclusion=conclusion)

    async def review_framing(
        self,
        inputs: SurveyInputs,
        brief: SurveyBrief,
        sections: list[SurveySection],
        framing: SurveyAssemblyDraft,
    ) -> FramingReviewResult:
        """Problems left in the introduction and conclusion.

        As for sections, citations are checked in code and the model judges support
        against the evidence the writer had.
        """
        payload = {
            **_framing_evidence(inputs, brief, sections),
            "introduction": framing.introduction,
            "conclusion": framing.conclusion,
        }
        review = await self.llm_router.generate_structured(
            role=LLMRole.FRAMING_REVIEWER,
            system_prompt=FRAMING_REVIEWER_SYSTEM_PROMPT,
            user_prompt=json.dumps(payload, indent=2),
            schema_type=FramingReviewResult,
        )
        known = paper_keys(inputs.papers).values()

        def problems(text: str | None, reported: list[str]) -> list[str]:
            if not text:
                return ["The text is missing."]
            return [
                *citation_problems(text, known=known, required=()),
                *dedupe_strings(reported),
            ]

        return FramingReviewResult(
            introduction_issues=problems(
                framing.introduction, review.introduction_issues
            ),
            conclusion_issues=problems(framing.conclusion, review.conclusion_issues),
        )

    def assemble_document(
        self,
        inputs: SurveyInputs,
        brief: SurveyBrief,
        sections: list[SurveySection],
        framing: SurveyAssemblyDraft,
        review: FramingReview,
    ) -> SurveyDocument:
        keys = paper_keys(inputs.papers)
        known = set(keys.values())
        introduction, conclusion = (
            drop_unknown_citations(text or "", known)
            for text in (framing.introduction, framing.conclusion)
        )
        references = [
            _reference_line(keys[paper.paper_id], paper) for paper in inputs.papers
        ]
        title = (brief.angle or "").strip() or DEFAULT_SURVEY_TITLE
        markdown = "\n".join(
            [
                f"# {title}",
                "",
                _with_review_note(
                    f"## Introduction\n{introduction}", review.introduction_issues
                ),
                "",
                *[
                    _with_review_note(section.content_markdown, section.open_issues)
                    for section in sections
                ],
                "",
                "## Method Comparison Table",
                _comparison_table(inputs.comparison_rows),
                "",
                _with_review_note(
                    f"## Conclusion\n{conclusion}", review.conclusion_issues
                ),
                "",
                "## References",
                *references,
            ]
        ).strip()
        return SurveyDocument(
            title=title,
            introduction=introduction or None,
            sections=sections,
            conclusion=conclusion or None,
            framing_review=review,
            references=references,
            markdown=markdown,
        )


def _with_review_note(part: str, issues: list[str]) -> str:
    """Say under the heading of a part that failed review what is still wrong."""
    if not issues:
        return part
    heading, _, body = part.partition("\n")
    note = [
        "> **This part did not pass automated review.** Open issues:",
        ">",
        *(f"> - {collapse_whitespace(issue)}" for issue in issues),
    ]
    return "\n".join([heading, "", *note, "", body.lstrip("\n")])


def _unescape_newlines(text: str) -> str:
    """Turn newlines a model wrote as backslash-n into real ones.

    A single backslash-n before a lowercase letter is left alone: it is TeX (\\nabla).
    """
    return re.sub(r"(?:\\n){2,}|\\n(?![a-z])", lambda m: "\n" * (len(m[0]) // 2), text)


def section_keys(inputs: SurveyInputs, section: SurveySection) -> list[str]:
    """Citation keys of the papers the section was written from."""
    keys = paper_keys(inputs.papers)
    return [keys[pid] for pid in section.paper_ids if pid in keys]


def _normalize_brief(brief: SurveyBrief, *, fallback_topic: str) -> SurveyBrief:
    return SurveyBrief(
        angle=collapse_whitespace(brief.angle or fallback_topic),
        audience=collapse_whitespace(brief.audience or "research readers"),
        emphasis=dedupe_strings(brief.emphasis, limit=4),
        comparisons=dedupe_strings(brief.comparisons, limit=4),
    )


def _normalize_clusters(
    clusters: list[ThemeCluster], papers: list[CuratedPaper]
) -> list[ThemeCluster]:
    """Keep each valid paper in its first cluster, give clusters unique ids, and
    collect unassigned papers into a fallback cluster."""
    valid_ids = {paper.paper_id for paper in papers}
    assigned: set[str] = set()
    taken_ids: set[str] = set()
    normalized: list[ThemeCluster] = []

    def unique_id(base: str) -> str:
        candidate, suffix = base, 2
        while candidate in taken_ids:
            candidate, suffix = f"{base}-{suffix}", suffix + 1
        taken_ids.add(candidate)
        return candidate

    for index, cluster in enumerate(clusters, start=1):
        paper_ids = [
            pid for pid in cluster.paper_ids if pid in valid_ids and pid not in assigned
        ]
        if not paper_ids:
            continue
        assigned.update(paper_ids)
        normalized.append(
            ThemeCluster(
                cluster_id=unique_id(
                    _slugify(cluster.cluster_id or cluster.title or f"theme-{index}")
                ),
                title=collapse_whitespace(cluster.title) or f"Theme {index}",
                description=collapse_whitespace(cluster.description),
                paper_ids=paper_ids,
            )
        )

    unassigned = [p.paper_id for p in papers if p.paper_id not in assigned]
    if unassigned:
        normalized.append(
            ThemeCluster(
                cluster_id=unique_id(FALLBACK_CLUSTER_ID),
                title="General Method Directions",
                description=(
                    "This cluster groups papers that were not cleanly assigned to a "
                    "more specific theme."
                    if normalized
                    else "This cluster groups the approved papers into one general "
                    "theme."
                ),
                paper_ids=unassigned,
            )
        )
    return normalized


def _by_year(paper_ids: Iterable[str], inputs: SurveyInputs) -> list[str]:
    papers = {p.paper_id: p for p in inputs.papers}
    return sorted(paper_ids, key=lambda pid: (papers[pid].year or 0, papers[pid].title))


def _framing_evidence(
    inputs: SurveyInputs, brief: SurveyBrief, sections: list[SurveySection]
) -> dict[str, object]:
    """What the writer and the reviewer of the introduction and conclusion both see."""
    return {
        "brief": brief.model_dump(mode="json"),
        "papers": _paper_payload(
            _by_year((p.paper_id for p in inputs.papers), inputs), inputs
        ),
        "sections": [
            {
                "title": s.title,
                "content_markdown": s.content_markdown,
                "open_issues": s.open_issues,
            }
            for s in sections
        ],
        "citation_graph_summary": (
            inputs.citation_graph.narrative_summary if inputs.citation_graph else None
        ),
    }


def _paper_payload(
    ordered_ids: list[str], inputs: SurveyInputs
) -> list[dict[str, object]]:
    papers = {p.paper_id: p for p in inputs.papers}
    keys = paper_keys(inputs.papers)
    analyses = {a.paper_id: a for a in inputs.analyses}
    rows = {r.paper_id: r for r in inputs.comparison_rows}
    payload: list[dict[str, object]] = []
    for paper_id in ordered_ids:
        paper, analysis = papers[paper_id], analyses[paper_id]
        row = rows.get(paper_id)
        payload.append(
            {
                "key": keys[paper_id],
                "title": paper.title,
                "year": paper.year,
                "model_type": row.model_type if row else None,
                "core_claim": analysis.core_claim,
                "methodology": analysis.methodology,
                "datasets": analysis.datasets,
                "metrics": analysis.metrics,
                "benchmarks": analysis.benchmarks,
                "limitations": analysis.limitations,
                "quotes": [quote.quote for quote in analysis.evidence],
            }
        )
    return payload


def _edge_payload(graph: CitationGraph | None) -> list[dict[str, str]]:
    """Edges between the surveyed papers; context papers can add hundreds more."""
    if graph is None:
        return []
    seeds = {node.node_id for node in graph.seed_nodes}
    return [
        {
            "source": edge.source,
            "target": edge.target,
            "relation": edge.relation.value,
            "evidence_level": edge.evidence_level.value,
        }
        for edge in graph.edges
        if edge.source in seeds and edge.target in seeds
    ]


def _lineage_lines(
    paper_ids: list[str],
    graph: CitationGraph | None,
    papers: dict[str, CuratedPaper],
) -> list[str]:
    if graph is None:
        return ["No citation graph was available for this theme."]
    members = set(paper_ids)
    lines = [
        f"{papers[edge.source].title} {edge.relation.value.replace('_', ' ')} "
        f"{papers[edge.target].title} ({edge.evidence_level.value} evidence)."
        for edge in graph.edges
        if edge.source in members
        and edge.target in members
        and edge.relation in _LINEAGE_RELATIONS
    ]
    return lines[:LINEAGE_LINES_PER_SECTION] or [
        "No strong within-cluster lineage was identified; the papers are grouped "
        "primarily by thematic similarity."
    ]


def _reference_line(key: str, paper: CuratedPaper) -> str:
    if paper.arxiv_id:
        return (
            f"- [{key}] {paper.title} ([arXiv:{paper.arxiv_id}]"
            f"(https://arxiv.org/abs/{paper.arxiv_id}))"
        )
    return f"- [{key}] {paper.title}"


def _comparison_table(rows: list[MethodComparisonRow]) -> str:
    header = (
        "| Paper | Quality | Model | Datasets | Metrics | Limitation |\n"
        "| --- | --- | --- | --- | --- | --- |"
    )
    if not rows:
        return f"{header}\n| No analyzed papers | - | - | - | - | - |"
    body = [
        "| "
        + " | ".join(
            _cell(value)
            for value in (
                row.title,
                "Title + abstract"
                if row.analysis_quality is AnalysisQuality.ABSTRACT_ONLY
                else "Fetched text",
                row.model_type or "Unknown",
                ", ".join(row.datasets) or "None",
                ", ".join(row.metrics) or "None",
                row.primary_limitation or "None",
            )
        )
        + " |"
        for row in rows
    ]
    return "\n".join([header, *body])


def _cell(value: str) -> str:
    return collapse_whitespace(value).replace("|", "\\|")


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "cluster"
