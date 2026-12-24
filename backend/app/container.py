from __future__ import annotations

import os
from dataclasses import dataclass

from app.config import Settings
from app.rate_limit import RateLimiter
from graph.analysis import AnalysisPipeline
from graph.survey import SurveyPipeline
from integrations.arxiv import ArxivClient
from integrations.firecrawl import FirecrawlClient
from integrations.llm import LLMRouter, PrimaryHFChatClient, SecondaryHFChatClient
from integrations.semantic_scholar import SemanticScholarClient
from persistence.database import DatabaseManager
from persistence.session_store import SessionStore
from persistence.usage_store import UsageBudget
from services.analysis_service import AnalysisService
from services.artifact_service import ArtifactService
from services.citation_graph_service import CitationGraphService
from services.discovery_service import DiscoveryService
from services.revision_service import RevisionService
from services.session_service import SessionService
from services.stream_service import StreamService
from services.survey_service import SurveyService
from workflows.analysis import AnalysisWorkflow
from workflows.context import SessionContext
from workflows.discovery import DiscoveryWorkflow
from workflows.survey import SurveyWorkflow


@dataclass(slots=True)
class Container:
    """The wired application: built once at startup, closed at shutdown."""

    settings: Settings
    database: DatabaseManager
    store: SessionStore
    streams: StreamService
    context: SessionContext
    sessions: SessionService
    discovery: DiscoveryService
    semantic_scholar: SemanticScholarClient
    arxiv: ArxivClient
    firecrawl: FirecrawlClient
    llm: LLMRouter
    rate_limiter: RateLimiter

    async def aclose(self) -> None:
        await self.llm.aclose()
        await self.semantic_scholar.aclose()
        await self.arxiv.aclose()
        await self.firecrawl.aclose()
        await self.database.close()


async def build_container(settings: Settings) -> Container:
    _enable_tracing(settings)
    database = DatabaseManager(settings.database_path)
    await database.connect()
    await database.initialize()
    store = SessionStore(database)
    budget = UsageBudget(database, daily_token_limit=settings.llm_daily_token_limit)

    semantic_scholar = SemanticScholarClient(
        base_url=settings.semantic_scholar_base_url,
        api_key=settings.semantic_scholar_api_key,
        min_interval_seconds=settings.semantic_scholar_min_interval_seconds,
        max_retries=settings.semantic_scholar_max_retries,
        backoff_seconds=settings.semantic_scholar_backoff_seconds,
    )
    arxiv = ArxivClient(
        api_url=settings.arxiv_api_url,
        min_interval_seconds=settings.arxiv_min_interval_seconds,
        max_retries=settings.arxiv_max_retries,
        backoff_seconds=settings.arxiv_backoff_seconds,
    )
    firecrawl = FirecrawlClient(
        base_url=settings.firecrawl_base_url, api_key=settings.firecrawl_api_key
    )
    llm = LLMRouter(
        primary_client=PrimaryHFChatClient(
            base_url=settings.hf_base_url,
            api_key=settings.hf_api_key,
            default_model=settings.hf_primary_model,
            timeout_seconds=settings.llm_timeout_seconds,
        ),
        secondary_client=SecondaryHFChatClient(
            base_url=settings.hf_base_url,
            api_key=settings.hf_api_key,
            default_model=settings.hf_secondary_model,
            timeout_seconds=settings.llm_timeout_seconds,
        ),
        max_retries=settings.llm_max_retries,
        fallback_model=settings.hf_fallback_model,
        budget=budget,
        max_concurrency=settings.llm_max_concurrency,
    )
    return assemble(
        settings=settings,
        database=database,
        store=store,
        semantic_scholar=semantic_scholar,
        arxiv=arxiv,
        firecrawl=firecrawl,
        llm=llm,
        budget=budget,
    )


def assemble(
    *,
    settings: Settings,
    database: DatabaseManager,
    store: SessionStore,
    semantic_scholar: SemanticScholarClient,
    arxiv: ArxivClient,
    firecrawl: FirecrawlClient,
    llm: LLMRouter,
    budget: UsageBudget,
) -> Container:
    """Wire services from already-built clients, so tests can pass fakes."""
    streams = StreamService(store, heartbeat_seconds=settings.sse_heartbeat_seconds)
    context = SessionContext(
        store=store,
        streams=streams,
        budget=budget,
        ttl_days=settings.session_ttl_days,
    )
    artifacts = ArtifactService()
    discovery_service = DiscoveryService(
        semantic_scholar_client=semantic_scholar,
        arxiv_client=arxiv,
        llm_router=llm,
        results_per_angle=settings.discovery_results_per_angle,
        shortlist_size=settings.discovery_shortlist_size,
    )
    analysis_pipeline = AnalysisPipeline(
        analysis_service=AnalysisService(
            firecrawl_client=firecrawl,
            llm_router=llm,
            source_chars=settings.analysis_source_chars,
        ),
        citation_graph_service=CitationGraphService(
            semantic_scholar_client=semantic_scholar
        ),
        artifact_service=artifacts,
        stream_service=streams,
    )
    survey_pipeline = SurveyPipeline(
        survey_service=SurveyService(llm_router=llm), stream_service=streams
    )
    sessions = SessionService(
        context=context,
        artifacts=artifacts,
        discovery=DiscoveryWorkflow(context=context, service=discovery_service),
        analysis=AnalysisWorkflow(
            context=context,
            pipeline=analysis_pipeline,
            paper_cap=settings.analysis_paper_cap,
        ),
        survey=SurveyWorkflow(
            context=context, pipeline=survey_pipeline, revisions=RevisionService()
        ),
    )
    return Container(
        settings=settings,
        database=database,
        store=store,
        streams=streams,
        context=context,
        sessions=sessions,
        discovery=discovery_service,
        semantic_scholar=semantic_scholar,
        arxiv=arxiv,
        firecrawl=firecrawl,
        llm=llm,
        rate_limiter=RateLimiter(per_minute=settings.write_requests_per_minute),
    )


def _enable_tracing(settings: Settings) -> None:
    if not (settings.langsmith_tracing and settings.langsmith_api_key):
        return
    os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
    os.environ.setdefault("LANGCHAIN_ENDPOINT", "https://api.smith.langchain.com")
    os.environ.setdefault("LANGCHAIN_API_KEY", settings.langsmith_api_key)
    os.environ.setdefault("LANGCHAIN_PROJECT", settings.langsmith_project)
