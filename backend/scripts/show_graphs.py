from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings
from graph.analysis import build_analysis_graph
from graph.discovery import build_discovery_graph
from graph.survey import build_survey_graph
from integrations.arxiv import ArxivClient
from integrations.firecrawl import FirecrawlClient
from integrations.llm import LLMRouter, PrimaryHFChatClient, SecondaryHFChatClient
from integrations.semantic_scholar import SemanticScholarClient
from services.analysis_service import AnalysisService
from services.artifact_service import ArtifactService
from services.citation_graph_service import CitationGraphService
from services.discovery_service import DiscoveryService
from services.stream_service import StreamService
from services.survey_service import SurveyService


def _build_services():
    settings = get_settings()

    semantic_scholar_client = SemanticScholarClient(
        base_url=settings.semantic_scholar_base_url,
        api_key=settings.semantic_scholar_api_key,
        min_interval_seconds=settings.semantic_scholar_min_interval_seconds,
        max_retries=settings.semantic_scholar_max_retries,
        backoff_seconds=settings.semantic_scholar_backoff_seconds,
    )
    arxiv_client = ArxivClient(
        api_url=settings.arxiv_api_url,
        min_interval_seconds=settings.arxiv_min_interval_seconds,
        max_retries=settings.arxiv_max_retries,
        backoff_seconds=settings.arxiv_backoff_seconds,
    )
    firecrawl_client = FirecrawlClient(
        base_url=settings.firecrawl_base_url,
        api_key=settings.firecrawl_api_key,
    )
    primary_client = PrimaryHFChatClient(
        base_url=settings.hf_base_url,
        api_key=settings.hf_api_key,
        default_model=settings.hf_primary_model,
        timeout_seconds=settings.llm_timeout_seconds,
    )
    secondary_client = SecondaryHFChatClient(
        base_url=settings.hf_base_url,
        api_key=settings.hf_api_key,
        default_model=settings.hf_secondary_model,
        timeout_seconds=settings.llm_timeout_seconds,
    )
    llm_router = LLMRouter(
        primary_client=primary_client,
        secondary_client=secondary_client,
        max_retries=settings.llm_max_retries,
    )

    discovery_service = DiscoveryService(
        semantic_scholar_client=semantic_scholar_client,
        arxiv_client=arxiv_client,
        llm_router=llm_router,
        results_per_angle=settings.discovery_results_per_angle,
        shortlist_size=settings.discovery_shortlist_size,
    )
    analysis_service = AnalysisService(
        firecrawl_client=firecrawl_client,
        llm_router=llm_router,
    )
    citation_graph_service = CitationGraphService(
        semantic_scholar_client=semantic_scholar_client,
    )
    artifact_service = ArtifactService()
    survey_service = SurveyService(llm_router=llm_router)

    # This script only compiles graphs; publish/stream are never called here.
    stream_service = StreamService(session_store=None, heartbeat_seconds=15)  # type: ignore[arg-type]

    return {
        "semantic_scholar_client": semantic_scholar_client,
        "arxiv_client": arxiv_client,
        "firecrawl_client": firecrawl_client,
        "discovery_service": discovery_service,
        "analysis_service": analysis_service,
        "citation_graph_service": citation_graph_service,
        "artifact_service": artifact_service,
        "survey_service": survey_service,
        "stream_service": stream_service,
    }


def _get_drawable_graph(compiled_graph):
    if hasattr(compiled_graph, "get_graph"):
        return compiled_graph.get_graph()
    return compiled_graph


def _render_mermaid(compiled_graph) -> str:
    drawable = _get_drawable_graph(compiled_graph)

    for method_name in ("draw_mermaid", "to_mermaid"):
        method = getattr(drawable, method_name, None)
        if callable(method):
            result = method()
            if isinstance(result, str):
                return result

    return (
        "%% Mermaid rendering is not available on this installed LangGraph version.\n"
        "%% The graph compiled successfully, but no Mermaid export method was found."
    )


def _print_graph(
    name: str, compiled_graph, *, checkpoints: list[str], hitl_points: list[str]
) -> None:
    print(f"## {name}")
    print()
    print("### Mermaid")
    print("```mermaid")
    print(_render_mermaid(compiled_graph).rstrip())
    print("```")
    print()
    print(
        f"Checkpoints: {', '.join(checkpoints) if checkpoints else 'none inside this graph'}"
    )
    print(f"HITL points: {', '.join(hitl_points) if hitl_points else 'none'}")
    print()


async def _aclose_services(services: dict) -> None:
    await services["semantic_scholar_client"].aclose()
    await services["arxiv_client"].aclose()
    await services["firecrawl_client"].aclose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compile ArXiv Researcher LangGraphs and print Mermaid diagrams."
    )
    parser.add_argument(
        "--graph",
        choices=("all", "discovery", "analysis", "survey"),
        default="all",
        help="Which graph to show.",
    )
    args = parser.parse_args()

    services = _build_services()

    try:
        discovery_graph = build_discovery_graph(
            discovery_service=services["discovery_service"],
            checkpointer=None,
        )
        analysis_graph = build_analysis_graph(
            analysis_service=services["analysis_service"],
            citation_graph_service=services["citation_graph_service"],
            artifact_service=services["artifact_service"],
            stream_service=services["stream_service"],
            checkpointer=None,
        )
        survey_graph = build_survey_graph(
            survey_service=services["survey_service"],
            stream_service=services["stream_service"],
            checkpointer=None,
        )

        if args.graph in ("all", "discovery"):
            _print_graph(
                "Discovery",
                discovery_graph,
                checkpoints=["topic_confirmation", "shortlist_review"],
                hitl_points=["topic_confirmation", "shortlist_review"],
            )

        if args.graph in ("all", "analysis"):
            _print_graph(
                "Analysis",
                analysis_graph,
                checkpoints=[],
                hitl_points=[
                    "analysis_selection (session-level checkpoint, outside the graph)"
                ],
            )

        if args.graph in ("all", "survey"):
            _print_graph(
                "Survey",
                survey_graph,
                checkpoints=[],
                hitl_points=[
                    "survey_brief (session-level checkpoint before the graph)",
                    "survey_review (session-level checkpoint after the graph)",
                ],
            )
    finally:
        import asyncio

        asyncio.run(_aclose_services(services))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
