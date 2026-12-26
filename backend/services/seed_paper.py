"""Starting discovery from one paper: reading its arXiv link, ranking its neighbours."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

from models.papers import PaperMetadata
from services.citation_graph_service import method_terms

NEIGHBOURS_PER_SIDE = 40

_LINK = re.compile(
    r"(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/([^?#]+)", re.I
)
_ID = re.compile(
    r"(\d{2}(?:0[1-9]|1[0-2])\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?", re.I
)


class SeedPaperError(ValueError):
    """The paper cannot be used to start from. The message is shown to the user."""


def parse_arxiv_id(reference: str) -> str:
    """The version-free arXiv id in a link or a bare id."""
    text = reference.strip()
    link = _LINK.match(text)
    text = link[1] if link else re.sub(r"^arxiv:\s*", "", text, flags=re.I)
    match = _ID.fullmatch(text.rstrip("/").removesuffix(".pdf"))
    if match is None:
        raise SeedPaperError(
            "That is not an arXiv link or ID. Use a link such as "
            "https://arxiv.org/abs/2305.18290 or an ID such as 2305.18290."
        )
    # arXiv looks up math/0309136 but not the older spelling math.GT/0309136.
    return re.sub(r"\.[a-z]{2}/", "/", match[1].lower())


def arxiv_id_of(paper: dict[str, Any]) -> str | None:
    return (paper.get("externalIds") or {}).get("ArXiv")


def rank_neighbours(
    seed: PaperMetadata,
    references: Iterable[dict[str, Any]],
    citations: Iterable[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """The arXiv papers the seed cites, and those citing it, best first, by arXiv id.

    Citations alone would put general tools and large technical reports on top, so a
    paper also gains from title words it shares with the seed's title and abstract.
    """
    seed_terms = method_terms([seed.title, seed.abstract or ""])

    def score(paper: dict[str, Any]) -> float:
        shared = len(method_terms([paper.get("title") or ""]) & seed_terms)
        return (1 + shared) * math.log(2 + (paper.get("citationCount") or 0))

    seen = {seed.arxiv_id}

    def best(papers: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for paper in sorted(papers, key=score, reverse=True):
            arxiv_id = arxiv_id_of(paper)
            if len(found) == NEIGHBOURS_PER_SIDE:
                break
            if arxiv_id and arxiv_id not in seen:
                seen.add(arxiv_id)
                found[arxiv_id] = paper
        return found

    return best(references), best(citations)
