from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import httpx

from integrations.http_retry import MinimumIntervalGate, get_with_rate_limit_retries

logger = logging.getLogger(__name__)

SEARCH_FIELDS = "paperId,title,abstract,year,citationCount,authors,externalIds,url"
CONTEXT_FIELDS = ",".join(
    [
        "paperId",
        "title",
        "abstract",
        "year",
        "citationCount",
        "authors",
        *(
            f"{relation}.{name}"
            for relation in ("references", "citations")
            for name in ("paperId", "title", "year", "citationCount", "externalIds")
        ),
    ]
)
CITATION_FIELDS = "paperId,title,year,citationCount,externalIds"
# The most citing papers Semantic Scholar returns in one reply.
CITATIONS_PER_PAGE = 1000


class SemanticScholarClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        min_interval_seconds: float = 1.1,
        max_retries: int = 3,
        backoff_seconds: float = 1.5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.max_retries = max(max_retries, 0)
        self.backoff_seconds = max(backoff_seconds, 0.1)

        headers = {"User-Agent": "ArXiv-Literature-Scout/0.1.0"}
        if api_key:
            headers["x-api-key"] = api_key
        self._client = httpx.AsyncClient(timeout=20.0, headers=headers)
        self._gate = MinimumIntervalGate(min_interval_seconds, overlap=True)

    async def search(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        response = await self._get(
            "/paper/search",
            {"query": query, "limit": limit, "fields": SEARCH_FIELDS},
        )
        return response.json().get("data", [])

    async def get_paper_context(self, paper_id: str) -> dict[str, Any]:
        """The paper, its references, and its newest citing papers (1,000 at most)."""
        response = await self._get(
            f"/paper/{quote(paper_id, safe='')}", {"fields": CONTEXT_FIELDS}
        )
        return response.json()

    async def get_citations(
        self, paper_id: str, *, first_year: int, last_year: int, max_pages: int
    ) -> list[dict[str, Any]]:
        """Papers citing this one that were published in the given years."""
        found: list[dict[str, Any]] = []
        offset = 0
        for _ in range(max_pages):
            response = await self._get(
                f"/paper/{quote(paper_id, safe='')}/citations",
                {
                    "fields": CITATION_FIELDS,
                    "publicationDateOrYear": f"{first_year}:{last_year}",
                    "limit": CITATIONS_PER_PAGE,
                    "offset": offset,
                },
            )
            page = response.json()
            found += [item["citingPaper"] for item in page.get("data") or []]
            if not page.get("next"):
                break
            offset = page["next"]
        return found

    async def _get(self, path: str, params: dict[str, str | int]) -> httpx.Response:
        async def send() -> httpx.Response:
            response = await self._client.get(f"{self.base_url}{path}", params=params)
            if response.status_code == httpx.codes.FORBIDDEN:
                logger.error(
                    "Semantic Scholar returned 403. Without an API key requests must "
                    "be spaced at least 5 seconds apart; set "
                    "ARXIV_SCOUT_SEMANTIC_SCHOLAR_API_KEY to raise the limits."
                )
            return response

        return await get_with_rate_limit_retries(
            send,
            gate=self._gate,
            max_retries=self.max_retries,
            backoff_seconds=self.backoff_seconds,
            label=f"Semantic Scholar {path.split('/')[1]}",
        )

    async def aclose(self) -> None:
        await self._client.aclose()
