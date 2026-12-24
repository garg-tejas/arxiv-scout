"""Paper keys ([P1]) used in survey prose, and the checks that keep them honest."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable

from models.papers import CuratedPaper

# [P1], [P1, P2] and stray numeric references such as [12]; not Markdown links.
_MARKER = re.compile(r"[ \t]?\[(P?\d+(?:\s*[,;]\s*P?\d+)*)\](?!\()")


def paper_keys(papers: Iterable[CuratedPaper]) -> dict[str, str]:
    """Map each paper id to its citation key, in reference-list order."""
    return {paper.paper_id: f"P{i}" for i, paper in enumerate(papers, start=1)}


def cited_keys(text: str) -> list[str]:
    """Keys cited in the text, in order of first use."""
    return list(
        dict.fromkeys(
            key for match in _MARKER.finditer(text) for key in _split(match.group(1))
        )
    )


def citation_problems(
    text: str, *, known: Collection[str], required: Collection[str]
) -> list[str]:
    """Citations that point at no supplied paper, and supplied papers left uncited."""
    cited = cited_keys(text)
    unknown = [key for key in cited if key not in known]
    uncited = [key for key in required if key not in cited]
    problems = []
    if unknown:
        problems.append(f"Cites papers that were not supplied: {', '.join(unknown)}.")
    if uncited:
        problems.append(f"Never cites: {', '.join(uncited)}.")
    return problems


def drop_unknown_citations(text: str, known: Collection[str]) -> str:
    """Remove markers for papers that were not supplied; keep the valid ones."""

    def rewrite(match: re.Match[str]) -> str:
        keys = _split(match.group(1))
        valid = [key for key in keys if key in known]
        if len(valid) == len(keys):
            return match.group(0)
        lead = match.group(0)[: match.group(0).index("[")]
        return f"{lead}[{', '.join(valid)}]" if valid else ""

    return _MARKER.sub(rewrite, text)


def _split(group: str) -> list[str]:
    return [key.strip() for key in re.split(r"[,;]", group)]
