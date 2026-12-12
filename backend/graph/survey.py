from __future__ import annotations

from typing import TypeVar

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel

from graph.state import AppGraphState
from models.analysis import MethodComparisonRow, PaperAnalysis
from models.citation import CitationGraph
from models.enums import ArtifactType, PhaseType, ReviewVerdict, StreamEventType
from models.events import StreamEvent
from models.papers import CuratedPaper
from models.session import SessionSnapshot
from models.survey import SurveyBrief, SurveySection, SurveySummary, ThemeCluster
from services.stream_service import StreamService
from services.survey_service import SurveyService

MAX_REDRAFTS = 2

ModelT = TypeVar("ModelT", bound=BaseModel)


def _load(state: AppGraphState, key: str, model: type[ModelT]) -> list[ModelT]:
    """Read a state list as models; callers and checkpoints may supply plain dicts."""
    return [model.model_validate(item) for item in state.get(key) or []]


def _citation_graph(state: AppGraphState) -> CitationGraph | None:
    graph = state.get("citation_graph")
    return CitationGraph.model_validate(graph) if graph else None


async def _prepare_survey_brief_node(
    state: AppGraphState,
    *,
    survey_service: SurveyService,
) -> AppGraphState:
    brief = state.get("survey_brief") or await survey_service.synthesize_brief(
        SessionSnapshot.model_validate(state.get("snapshot") or {})
    )
    return {"survey_brief": brief}


async def _cluster_themes_node(
    state: AppGraphState,
    *,
    survey_service: SurveyService,
) -> AppGraphState:
    clusters = await survey_service.cluster_themes(
        brief=SurveyBrief.model_validate(state.get("survey_brief")),
        papers=_load(state, "selected_papers", CuratedPaper),
        analyses=_load(state, "paper_analyses", PaperAnalysis),
        comparison_rows=_load(state, "method_comparison_table", MethodComparisonRow),
        citation_graph=_citation_graph(state),
    )
    return {
        "theme_clusters": clusters,
        "section_queue": [cluster.cluster_id for cluster in clusters],
    }


async def _draft_current_section_node(
    state: AppGraphState,
    *,
    survey_service: SurveyService,
) -> AppGraphState:
    current_id = state["section_queue"][0]
    clusters = {c.cluster_id: c for c in _load(state, "theme_clusters", ThemeCluster)}
    section = await survey_service.draft_section(
        cluster=clusters[current_id],
        papers=_load(state, "selected_papers", CuratedPaper),
        analyses=_load(state, "paper_analyses", PaperAnalysis),
        comparison_rows=_load(state, "method_comparison_table", MethodComparisonRow),
        brief=SurveyBrief.model_validate(state.get("survey_brief")),
        citation_graph=_citation_graph(state),
        revision_feedback=(state.get("revision_feedback_map") or {}).get(current_id),
        revision_count=(state.get("revision_count_map") or {}).get(current_id, 0),
    )
    # Replacing by key keeps a redrafted section in its original position.
    sections = {s.section_id: s for s in _load(state, "survey_sections", SurveySection)}
    sections[section.section_id] = section
    return {"survey_sections": list(sections.values())}


async def _review_current_section_node(
    state: AppGraphState,
    *,
    survey_service: SurveyService,
    stream_service: StreamService,
) -> AppGraphState:
    session_id = state.get("session_id") or ""
    queue = state["section_queue"]
    current_id = queue[0]
    clusters = {c.cluster_id: c for c in _load(state, "theme_clusters", ThemeCluster)}
    sections = {s.section_id: s for s in _load(state, "survey_sections", SurveySection)}
    section = sections[current_id]

    review = await survey_service.review_section(
        section=section,
        cluster=clusters[current_id],
        brief=SurveyBrief.model_validate(state.get("survey_brief")),
    )
    if review.verdict == ReviewVerdict.ACCEPT or section.revision_count >= MAX_REDRAFTS:
        section.accepted = True
        await stream_service.publish(
            StreamEvent(
                session_id=session_id,
                event_type=StreamEventType.ARTIFACT_READY,
                phase=PhaseType.SURVEY,
                artifact_type=ArtifactType.SURVEY_SECTION,
                message=f"Survey section ready: {section.title}.",
                data=section.model_dump(mode="json"),
            )
        )
        return {
            "survey_sections": list(sections.values()),
            "section_queue": queue[1:],
        }

    await stream_service.publish(
        StreamEvent(
            session_id=session_id,
            event_type=StreamEventType.NODE_UPDATE,
            phase=PhaseType.SURVEY,
            message=f"Section reviewer requested a revision for {section.title}.",
            data={"section_id": section.section_id, "feedback": review.feedback},
        )
    )
    return {
        "revision_feedback_map": {
            **(state.get("revision_feedback_map") or {}),
            current_id: review.feedback,
        },
        "revision_count_map": {
            **(state.get("revision_count_map") or {}),
            current_id: section.revision_count + 1,
        },
    }


async def _assemble_survey_node(
    state: AppGraphState,
    *,
    survey_service: SurveyService,
) -> AppGraphState:
    sections = _load(state, "survey_sections", SurveySection)
    document = await survey_service.assemble_document(
        brief=SurveyBrief.model_validate(state.get("survey_brief")),
        sections=sections,
        comparison_rows=_load(state, "method_comparison_table", MethodComparisonRow),
        papers=_load(state, "selected_papers", CuratedPaper),
        citation_graph=_citation_graph(state),
    )
    summary = SurveySummary(
        section_ids=[section.section_id for section in sections],
        completed=True,
        cluster_count=len(state.get("theme_clusters") or []),
        brief_ready=True,
        markdown_ready=True,
    )
    return {"final_survey_document": document, "survey_summary": summary}


def _entry_node(state: AppGraphState) -> str:
    # A queue supplied by the caller is a targeted revision: keep the existing themes.
    if state.get("section_queue"):
        return "draft_current_section"
    return "prepare_survey_brief"


def build_survey_graph(
    *,
    survey_service: SurveyService,
    stream_service: StreamService,
    checkpointer,
):
    workflow = StateGraph(AppGraphState)

    async def prepare_brief_node(state: AppGraphState) -> AppGraphState:
        return await _prepare_survey_brief_node(state, survey_service=survey_service)

    async def cluster_node(state: AppGraphState) -> AppGraphState:
        return await _cluster_themes_node(state, survey_service=survey_service)

    async def draft_node(state: AppGraphState) -> AppGraphState:
        return await _draft_current_section_node(state, survey_service=survey_service)

    async def review_node(state: AppGraphState) -> AppGraphState:
        return await _review_current_section_node(
            state,
            survey_service=survey_service,
            stream_service=stream_service,
        )

    async def assemble_node(state: AppGraphState) -> AppGraphState:
        return await _assemble_survey_node(state, survey_service=survey_service)

    workflow.add_node("prepare_survey_brief", prepare_brief_node)
    workflow.add_node("cluster_themes", cluster_node)
    workflow.add_node("draft_current_section", draft_node)
    workflow.add_node("review_current_section", review_node)
    workflow.add_node("assemble_survey", assemble_node)

    workflow.add_conditional_edges(
        START, _entry_node, ["prepare_survey_brief", "draft_current_section"]
    )
    workflow.add_edge("prepare_survey_brief", "cluster_themes")
    workflow.add_edge("cluster_themes", "draft_current_section")
    workflow.add_edge("draft_current_section", "review_current_section")
    workflow.add_conditional_edges(
        "review_current_section",
        lambda state: (
            "draft_current_section" if state.get("section_queue") else "assemble_survey"
        ),
        ["draft_current_section", "assemble_survey"],
    )
    workflow.add_edge("assemble_survey", END)

    return workflow.compile(checkpointer=checkpointer)
