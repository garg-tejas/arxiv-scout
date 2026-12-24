from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings, get_settings
from app.container import Container, build_container
from app.dependencies import ContainerDep
from app.errors import register_error_handlers
from app.logging_setup import RequestIdMiddleware, configure_logging
from app.routes import sessions
from persistence.cleanup import cleanup_expired_sessions, run_periodic_cleanup

logger = logging.getLogger(__name__)


def warn_about_missing_keys(settings: Settings) -> None:
    for name, value in (
        ("ARXIV_SCOUT_HF_API_KEY", settings.hf_api_key),
        ("ARXIV_SCOUT_FIRECRAWL_API_KEY", settings.firecrawl_api_key),
        ("ARXIV_SCOUT_SEMANTIC_SCHOLAR_API_KEY", settings.semantic_scholar_api_key),
    ):
        if not value:
            logger.warning(
                "%s is not set; the related step will be limited or fail.", name
            )


def create_app(container: Container | None = None) -> FastAPI:
    """Build the app; pass a prebuilt container to run against fakes."""
    settings = container.settings if container else get_settings()
    configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active = container or await build_container(settings)
        cleanup: asyncio.Task[None] | None = None
        try:
            warn_about_missing_keys(settings)
            await cleanup_expired_sessions(active.store)
            recovered = await active.context.recover_interrupted()
            if recovered:
                logger.warning("Marked %d interrupted session(s) as failed", recovered)
            app.state.container = active
            cleanup = asyncio.create_task(run_periodic_cleanup(active.store))
            yield
        finally:
            if cleanup is not None:
                cleanup.cancel()
            await active.aclose()

    app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)
    register_error_handlers(app)
    app.include_router(sessions.router)

    @app.get("/health")
    async def health(container: ContainerDep, response: Response) -> dict[str, str]:
        try:
            await container.store.ping()
        except Exception:
            logger.exception("Health check failed")
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "unavailable"}
        return {"status": "ok"}

    return app


app = create_app()
