from __future__ import annotations

import logging
import operator
from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from models.analysis import MethodComparisonRow, PaperAnalysis
from models.citation import CitationGraph
from models.enums import ArtifactType, PhaseType, StreamEventType
from models.events import StreamEvent
from models.papers import CuratedPaper
from persistence.usage_store import BudgetExceededError
from services.analysis_service import AnalysisService
from services.artifact_service import ArtifactService
from services.citation_graph_service import CitationGraphService, assemble_graph
from services.stream_service import StreamService

logger = logging.getLogger(__name__)


class AnalysisState(TypedDict, total=False):
    session_id: str
    papers: list[CuratedPaper]
    analyses: Annotated[list[PaperAnalysis], operator.add]
    failed_paper_ids: Annotated[list[str], operator.add]
    citation_contexts: dict[str, dict[str, Any]]
    citation_graph: CitationGraph
    comparison_table: list[MethodComparisonRow]


class PaperTask(TypedDict):
    session_id: str
    paper: CuratedPaper


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    analyses: list[PaperAnalysis]
    failed_paper_ids: list[str]
    citation_graph: CitationGraph
    comparison_table: list[MethodComparisonRow]


class AnalysisPipeline:
    """Analyzes papers in parallel, then derives the citation graph and table.

    Citation context does not depend on the analyses, so it is fetched alongside them.

    A paper whose analysis fails is reported in `failed_paper_ids` and does not
    stop the others.
    """

    def __init__(
        self,
        *,
        analysis_service: AnalysisService,
        citation_graph_service: CitationGraphService,
        artifact_service: ArtifactService,
        stream_service: StreamService,
    ) -> None:
        self._analysis = analysis_service
        self._citations = citation_graph_service
        self._artifacts = artifact_service
        self._streams = stream_service
        self.graph = self._build()

    async def run(self, session_id: str, papers: list[CuratedPaper]) -> AnalysisResult:
        state = await self.graph.ainvoke({"session_id": session_id, "papers": papers})
        position = {paper.paper_id: index for index, paper in enumerate(papers)}
        return AnalysisResult(
            analyses=sorted(
                state.get("analyses", []), key=lambda a: position[a.paper_id]
            ),
            failed_paper_ids=sorted(
                state.get("failed_paper_ids", []), key=position.__getitem__
            ),
            citation_graph=state["citation_graph"],
            comparison_table=state["comparison_table"],
        )

    def _build(self):
        workflow = StateGraph(AnalysisState)
        # LangGraph's overloads do not accept a node that takes a Send payload.
        analyze_paper: Any = self._analyze_paper
        workflow.add_node("analyze_paper", analyze_paper, input_schema=PaperTask)
        workflow.add_node("fetch_citations", self._fetch_citations)
        workflow.add_node("build_citation_graph", self._build_citation_graph)
        workflow.add_node("build_comparison_table", self._build_comparison_table)

        workflow.add_conditional_edges(START, self._fan_out, ["analyze_paper"])
        workflow.add_edge(START, "fetch_citations")
        workflow.add_edge("analyze_paper", "build_citation_graph")
        workflow.add_edge("analyze_paper", "build_comparison_table")
        workflow.add_edge("build_citation_graph", END)
        workflow.add_edge("build_comparison_table", END)
        return workflow.compile()

    @staticmethod
    def _fan_out(state: AnalysisState) -> list[Send]:
        return [
            Send("analyze_paper", {"session_id": state["session_id"], "paper": paper})
            for paper in state["papers"]
        ]

    async def _analyze_paper(self, task: PaperTask, /) -> AnalysisState:
        paper = task["paper"]
        try:
            analysis = await self._analysis.analyze_paper(paper)
        except BudgetExceededError:
            raise  # not this paper's fault; stop the run
        except Exception:  # isolate one paper's failure from the rest of the run
            logger.exception("Analysis failed for paper %s", paper.paper_id)
            return {"failed_paper_ids": [paper.paper_id]}
        await self._streams.publish(
            StreamEvent(
                session_id=task["session_id"],
                event_type=StreamEventType.ARTIFACT_READY,
                phase=PhaseType.ANALYSIS,
                artifact_type=ArtifactType.PAPER_ANALYSIS,
                message=f"Analysis ready for {paper.title}.",
                data=analysis.model_dump(mode="json"),
            )
        )
        return {"analyses": [analysis]}

    async def _fetch_citations(self, state: AnalysisState) -> AnalysisState:
        contexts = await self._citations.fetch_contexts(state["papers"])
        return {"citation_contexts": contexts}

    async def _build_citation_graph(self, state: AnalysisState) -> AnalysisState:
        analyzed = {a.paper_id for a in state.get("analyses", [])}
        seeds = [p for p in state["papers"] if p.paper_id in analyzed]
        contexts = state["citation_contexts"]
        graph = assemble_graph(
            seeds,
            state.get("analyses", []),
            {p.paper_id: contexts[p.paper_id] for p in seeds},
        )
        return {"citation_graph": graph}

    async def _build_comparison_table(self, state: AnalysisState) -> AnalysisState:
        table = self._artifacts.build_method_comparison_table(
            papers=state["papers"], analyses=state.get("analyses", [])
        )
        return {"comparison_table": table}
