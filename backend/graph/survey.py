from __future__ import annotations

import operator
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from models.enums import ArtifactType, PhaseType, StreamEventType
from models.events import StreamEvent
from models.survey import (
    FramingReview,
    SurveyBrief,
    SurveyDocument,
    SurveySection,
    ThemeCluster,
)
from services.citations import drop_unknown_citations
from services.stream_service import StreamService
from services.survey_service import SurveyInputs, SurveyService, section_keys

MAX_REDRAFTS = 2


class SurveyState(TypedDict, total=False):
    session_id: str
    inputs: SurveyInputs
    brief: SurveyBrief
    clusters: list[ThemeCluster]
    # Section id -> reader feedback; non-empty means "revise these sections only".
    feedback: dict[str, str]
    sections: Annotated[dict[str, SurveySection], operator.or_]
    document: SurveyDocument


class SectionTask(TypedDict):
    session_id: str
    inputs: SurveyInputs
    brief: SurveyBrief
    cluster: ThemeCluster
    feedback: str | None
    previous: SurveySection | None


@dataclass(frozen=True, slots=True)
class SurveyResult:
    brief: SurveyBrief
    clusters: list[ThemeCluster]
    sections: list[SurveySection]
    document: SurveyDocument


class SurveyPipeline:
    """Writes the survey: brief, themes, one drafted-and-reviewed section per theme
    (in parallel), then a reviewed introduction and conclusion around them.

    `revise` re-runs only the named sections against the existing themes.
    """

    def __init__(
        self, *, survey_service: SurveyService, stream_service: StreamService
    ) -> None:
        self._survey = survey_service
        self._streams = stream_service
        self.graph = self._build()

    async def generate(
        self,
        session_id: str,
        inputs: SurveyInputs,
        brief: SurveyBrief | None,
    ) -> SurveyResult:
        initial: SurveyState = {"session_id": session_id, "inputs": inputs}
        if brief is not None:
            initial["brief"] = brief
        return _result(await self.graph.ainvoke(initial))

    async def revise(
        self,
        session_id: str,
        inputs: SurveyInputs,
        brief: SurveyBrief,
        clusters: list[ThemeCluster],
        sections: list[SurveySection],
        feedback: dict[str, str],
    ) -> SurveyResult:
        state = await self.graph.ainvoke(
            {
                "session_id": session_id,
                "inputs": inputs,
                "brief": brief,
                "clusters": clusters,
                "sections": {section.section_id: section for section in sections},
                "feedback": feedback,
            }
        )
        return _result(state)

    def _build(self):
        workflow = StateGraph(SurveyState)
        workflow.add_node("prepare_brief", self._prepare_brief)
        workflow.add_node("cluster_themes", self._cluster_themes)
        # LangGraph's overloads do not accept a node that takes a Send payload.
        write_section: Any = self._write_section
        workflow.add_node("write_section", write_section, input_schema=SectionTask)
        workflow.add_node("assemble", self._assemble)

        workflow.add_conditional_edges(
            START, self._entry, ["prepare_brief", "write_section"]
        )
        workflow.add_edge("prepare_brief", "cluster_themes")
        workflow.add_conditional_edges(
            "cluster_themes", self._dispatch_all, ["write_section"]
        )
        workflow.add_edge("write_section", "assemble")
        workflow.add_edge("assemble", END)
        return workflow.compile()

    @staticmethod
    def _entry(state: SurveyState) -> str | list[Send]:
        if not state.get("feedback"):
            return "prepare_brief"
        clusters = {c.cluster_id: c for c in state["clusters"]}
        return [
            _section_task(state, clusters[section_id], feedback)
            for section_id, feedback in state["feedback"].items()
        ]

    @staticmethod
    def _dispatch_all(state: SurveyState) -> list[Send]:
        return [_section_task(state, cluster, None) for cluster in state["clusters"]]

    async def _prepare_brief(self, state: SurveyState) -> SurveyState:
        brief = state.get("brief") or await self._survey.synthesize_brief(
            state["inputs"]
        )
        return {"brief": brief}

    async def _cluster_themes(self, state: SurveyState) -> SurveyState:
        clusters = await self._survey.cluster_themes(state["inputs"], state["brief"])
        return {"clusters": clusters}

    async def _write_section(self, task: SectionTask, /) -> SurveyState:
        inputs, brief, cluster = task["inputs"], task["brief"], task["cluster"]
        reader_feedback = task["feedback"]
        section = await self._survey.draft_section(
            inputs,
            brief,
            cluster,
            previous=task["previous"],
            revision_feedback=reader_feedback,
        )
        while True:
            problems = await self._survey.review_section(
                inputs, brief, cluster, section
            )
            if not problems or section.revision_count >= MAX_REDRAFTS:
                break
            review = "\n".join(f"- {problem}" for problem in problems)
            feedback = (
                f"{reader_feedback}\n\nReviewer:\n{review}"
                if reader_feedback
                else review
            )
            section = await self._survey.draft_section(
                inputs,
                brief,
                cluster,
                previous=section,
                revision_feedback=feedback,
                revision_count=section.revision_count + 1,
            )
        section.accepted = not problems
        section.open_issues = problems
        section.content_markdown = drop_unknown_citations(
            section.content_markdown, section_keys(inputs, section)
        )
        await self._streams.publish(
            StreamEvent(
                session_id=task["session_id"],
                event_type=StreamEventType.ARTIFACT_READY,
                phase=PhaseType.SURVEY,
                artifact_type=ArtifactType.SURVEY_SECTION,
                message=f"Survey section ready: {section.title}.",
                data=section.model_dump(mode="json"),
            )
        )
        return {"sections": {section.section_id: section}}

    async def _assemble(self, state: SurveyState) -> SurveyState:
        inputs, brief = state["inputs"], state["brief"]
        sections = _ordered_sections(state)
        framing = await self._survey.draft_framing(inputs, brief, sections)
        issues = await self._survey.review_framing(inputs, brief, sections, framing)
        redrafts = 0
        # One redraft; what is still wrong after it is shown to the reader.
        if issues.introduction_issues or issues.conclusion_issues:
            framing = await self._survey.draft_framing(
                inputs, brief, sections, previous=framing, issues=issues
            )
            issues = await self._survey.review_framing(inputs, brief, sections, framing)
            redrafts = 1
        review = FramingReview(revision_count=redrafts, **issues.model_dump())
        document = self._survey.assemble_document(
            inputs, brief, sections, framing, review
        )
        return {"document": document}


def _section_task(
    state: SurveyState, cluster: ThemeCluster, feedback: str | None
) -> Send:
    task: SectionTask = {
        "session_id": state["session_id"],
        "inputs": state["inputs"],
        "brief": state["brief"],
        "cluster": cluster,
        "feedback": feedback,
        "previous": state.get("sections", {}).get(cluster.cluster_id),
    }
    return Send("write_section", task)


def _ordered_sections(state: SurveyState) -> list[SurveySection]:
    """Sections in theme order, whichever order they finished in."""
    return [state["sections"][cluster.cluster_id] for cluster in state["clusters"]]


def _result(state: SurveyState) -> SurveyResult:
    return SurveyResult(
        brief=state["brief"],
        clusters=state["clusters"],
        sections=_ordered_sections(state),
        document=state["document"],
    )
