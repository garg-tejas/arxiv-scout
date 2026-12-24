from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "ArXiv Literature Scout"
    debug: bool = False
    session_ttl_days: int = 7
    sse_heartbeat_seconds: int = 15
    database_path: Path = (
        Path(__file__).resolve().parents[1] / "data" / "arxiv_scout.db"
    )
    semantic_scholar_base_url: str = "https://api.semanticscholar.org/graph/v1"
    semantic_scholar_api_key: str | None = None
    semantic_scholar_min_interval_seconds: float = 5.0
    semantic_scholar_max_retries: int = 3
    semantic_scholar_backoff_seconds: float = 1.5
    arxiv_api_url: str = "https://export.arxiv.org/api/query"
    arxiv_min_interval_seconds: float = 3.0
    arxiv_max_retries: int = 3
    arxiv_backoff_seconds: float = 1.5
    firecrawl_base_url: str = "https://api.firecrawl.dev"
    firecrawl_api_key: str | None = None
    discovery_results_per_angle: int = 10
    discovery_shortlist_size: int = 12
    analysis_paper_cap: int = 8
    analysis_source_chars: int = Field(default=18000, gt=0)
    hf_base_url: str = "https://router.huggingface.co/v1"
    hf_api_key: str | None = None
    hf_primary_model: str = "openai/gpt-oss-120b:deepinfra"
    hf_secondary_model: str = "Qwen/Qwen3.5-9B:together"
    hf_fallback_model: str | None = "openai/gpt-oss-120b:groq"
    llm_timeout_seconds: float = 45.0
    llm_max_retries: int = 2
    llm_max_concurrency: int = 4
    # Zero disables either limit.
    llm_daily_token_limit: int = 2_000_000
    write_requests_per_minute: int = 30
    # Reverse proxies in front of the app whose X-Forwarded-For entry is trusted.
    trusted_proxies: int = Field(default=0, ge=0)
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"
    langsmith_tracing: bool = False
    langsmith_api_key: str | None = None
    langsmith_project: str = "arxiv-literature-scout"
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    model_config = SettingsConfigDict(
        env_prefix="ARXIV_SCOUT_",
        env_file=".env",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
