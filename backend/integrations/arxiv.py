from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import partial

import httpx

from integrations.http_retry import MinimumIntervalGate, get_with_rate_limit_retries

ATOM_NAMESPACE = {"atom": "http://www.w3.org/2005/Atom"}
# Holds every candidate of a default discovery run (8 queries, 10 results each).
MAX_IDS_PER_REQUEST = 100
_VERSION_SUFFIX = re.compile(r"v\d+$")


@dataclass(frozen=True, slots=True)
class ArxivMetadata:
    arxiv_id: str
    title: str | None
    abstract: str | None
    year: int | None
    authors: list[str] = field(default_factory=list)


class ArxivClient:
    def __init__(
        self,
        *,
        api_url: str,
        min_interval_seconds: float = 3.0,
        max_retries: int = 3,
        backoff_seconds: float = 1.5,
    ) -> None:
        self.api_url = api_url
        self.max_retries = max(max_retries, 0)
        self.backoff_seconds = max(backoff_seconds, 0.1)
        self._client = httpx.AsyncClient(timeout=20.0)
        self._gate = MinimumIntervalGate(min_interval_seconds)

    async def resolve_metadata(self, arxiv_ids: list[str]) -> dict[str, ArxivMetadata]:
        """Look up papers in batches; ids arXiv does not return are absent."""
        unique_ids = list(dict.fromkeys(arxiv_ids))
        found: dict[str, ArxivMetadata] = {}
        for start in range(0, len(unique_ids), MAX_IDS_PER_REQUEST):
            batch = unique_ids[start : start + MAX_IDS_PER_REQUEST]
            response = await get_with_rate_limit_retries(
                partial(
                    self._client.get,
                    self.api_url,
                    params={"id_list": ",".join(batch), "max_results": len(batch)},
                ),
                gate=self._gate,
                max_retries=self.max_retries,
                backoff_seconds=self.backoff_seconds,
                label="arXiv",
            )
            found.update(parse_feed(response.text))
        return found

    async def aclose(self) -> None:
        await self._client.aclose()


def parse_feed(xml_text: str) -> dict[str, ArxivMetadata]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        # A SyntaxError by type, which callers handling bad data would not expect.
        raise ValueError("arXiv returned an unreadable feed.") from exc
    papers: dict[str, ArxivMetadata] = {}
    for entry in root.findall("atom:entry", ATOM_NAMESPACE):
        entry_id = _text(entry, "atom:id")
        if not entry_id:
            continue
        arxiv_id = _VERSION_SUFFIX.sub("", entry_id.rsplit("/abs/", 1)[-1])
        published = _text(entry, "atom:published")
        papers[arxiv_id] = ArxivMetadata(
            arxiv_id=arxiv_id,
            title=_text(entry, "atom:title"),
            abstract=_text(entry, "atom:summary"),
            year=int(published[:4]) if published else None,
            authors=[
                name.text.strip()
                for name in entry.findall("atom:author/atom:name", ATOM_NAMESPACE)
                if name.text
            ],
        )
    return papers


def _text(entry: ET.Element, path: str) -> str | None:
    node = entry.find(path, ATOM_NAMESPACE)
    if node is None or node.text is None:
        return None
    return " ".join(node.text.split())
