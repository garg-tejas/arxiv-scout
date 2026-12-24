"""Does discovery find papers that a published survey cites?

The survey's own reference list, read from Semantic Scholar, is the ground truth, so
nothing is labelled by hand. Runs the real discovery step: needs the app's API keys.

    uv run python -m evals.discovery_recall 2312.10997 "retrieval-augmented generation"

A survey cites far more papers than a 12-paper shortlist can hold, so precision (how
much of the shortlist the survey also cites) says more than recall. Papers newer than
the survey count as misses.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Collection

from app.config import get_settings
from app.container import build_container
from models.discovery import SteeringPreferences


def score(found: Collection[str], relevant: Collection[str]) -> dict[str, object]:
    found, relevant = set(found), set(relevant)
    hits = len(found & relevant)
    return {
        "shortlisted": len(found),
        "survey_references": len(relevant),
        "hits": hits,
        "precision": round(hits / len(found), 3) if found else None,
        "recall": round(hits / len(relevant), 3) if relevant else None,
    }


async def evaluate(survey_arxiv_id: str, topic: str) -> dict[str, object]:
    container = await build_container(get_settings())
    try:
        context = await container.semantic_scholar.get_paper_context(
            f"ARXIV:{survey_arxiv_id}"
        )
        relevant = {
            r["paperId"] for r in context.get("references") or [] if r.get("paperId")
        }
        interpretation = await container.discovery.interpret_topic(topic)
        shortlist, _ = await container.discovery.build_shortlist(
            topic=topic, interpretation=interpretation, steering=SteeringPreferences()
        )
        found = {p.paper_id for p in shortlist if p.arxiv_id != survey_arxiv_id}
        return {"survey": survey_arxiv_id, "topic": topic, **score(found, relevant)}
    finally:
        await container.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("survey_arxiv_id")
    parser.add_argument("topic")
    args = parser.parse_args()
    result = asyncio.run(evaluate(args.survey_arxiv_id, args.topic))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
