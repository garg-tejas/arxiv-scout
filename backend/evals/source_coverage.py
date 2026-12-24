"""How much of each part of a paper reaches the model?

Compares cutting a paper from the start with the section budget the app uses, on the
papers listed in `papers.json`. Needs network access but no API keys or labels:

    uv run python -m evals.source_coverage

It measures the model's input, not the quality of what the model extracts from it.
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import mean

from evals.arxiv_html import PaperCache
from services.analysis_source import normalize_source, split_sections
from services.analysis_source import prepare_analysis_source as prepare

HERE = Path(__file__).parent
LIMIT = 18000
KINDS = ("opening", "method", "results", "closing")


def coverage(full_text: str, provided: str) -> dict[str, float]:
    """Share of each kind of section, by characters, present in the provided text."""
    totals = dict.fromkeys(KINDS, 0)
    kept = dict.fromkeys(KINDS, 0)
    position = 0
    for section in split_sections(normalize_source(full_text)):
        totals[section.kind] += len(section.text)
        shared, position = _shared_prefix(section.text, provided, position)
        kept[section.kind] += shared
    return {kind: kept[kind] / totals[kind] for kind in KINDS if totals[kind]}


def _shared_prefix(section: str, provided: str, start: int) -> tuple[int, int]:
    """Length of the section's opening found in `provided` at or after `start`."""
    at = provided.find(section[:60], start)
    if at < 0:
        return 0, start
    size = 0
    for ours, theirs in zip(section, provided[at:], strict=False):
        if ours != theirs:
            break
        size += 1
    return size, at + size


def compare(texts: dict[str, str], limit: int = LIMIT) -> dict[str, object]:
    long_papers = {
        pid: text
        for pid, text in texts.items()
        if len(normalize_source(text)) > limit
        and split_sections(normalize_source(text))
    }
    rows = []
    for text in long_papers.values():
        head = coverage(text, normalize_source(text)[:limit])
        budget = coverage(text, prepare(text, "fetched_text", limit)[0])
        rows.append((head, budget))

    def summary(kind: str) -> dict[str, float | int]:
        pairs = [(h[kind], b[kind]) for h, b in rows if kind in h]
        if not pairs:
            return {"papers": 0}
        return {
            "papers": len(pairs),
            "head_mean_share": round(mean(h for h, _ in pairs), 3),
            "budget_mean_share": round(mean(b for _, b in pairs), 3),
            "head_papers_with_any": sum(h > 0 for h, _ in pairs),
            "budget_papers_with_any": sum(b > 0 for _, b in pairs),
        }

    return {
        "limit_characters": limit,
        "papers_with_html": len(texts),
        "papers_over_limit": len(long_papers),
        "by_section_kind": {kind: summary(kind) for kind in KINDS},
    }


def main() -> None:
    listing = json.loads((HERE / "papers.json").read_text())
    cache = PaperCache(HERE / ".cache")
    texts = {pid: text for pid in listing["arxiv_ids"] if (text := cache.text(pid))}
    result = {"papers_listed": len(listing["arxiv_ids"]), **compare(texts)}
    path = HERE / "results" / "source_coverage.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
