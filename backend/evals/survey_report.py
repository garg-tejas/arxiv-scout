"""Grounding report for one finished session. No labels and no API keys needed.

    curl localhost:8000/sessions/<id> > session.json
    uv run python -m evals.survey_report session.json

These are automatic checks. They show whether statements are traceable, not whether
they are correct; that still needs a person reading the cited papers.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from models.session import SessionSnapshot
from services.citations import cited_keys

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[])")


def sentences(markdown: str) -> list[str]:
    prose = (line for line in markdown.splitlines() if not line.startswith("#"))
    return [s.strip() for line in prose for s in _SENTENCE_END.split(line) if s.strip()]


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def report(snapshot: SessionSnapshot) -> dict[str, object]:
    sections = snapshot.survey_sections
    document = snapshot.final_survey_document
    framing = document.framing_review if document else None
    analyses = snapshot.paper_analyses
    body = [s for section in sections for s in sentences(section.content_markdown)]
    kept = sum(len(a.evidence) for a in analyses)
    rejected = sum(a.rejected_quotes for a in analyses)
    dropped = sum(len(a.ungrounded_terms) for a in analyses)
    terms = sum(len(a.datasets) + len(a.metrics) + len(a.benchmarks) for a in analyses)
    return {
        "papers_analyzed": len(analyses),
        "papers_from_full_text": sum(
            a.analysis_quality == "full_text" for a in analyses
        ),
        "quotes_found_in_source_share": _share(kept, kept + rejected),
        "terms_found_in_source_share": _share(terms, terms + dropped),
        "sections": len(sections),
        "sections_accepted": sum(s.accepted for s in sections),
        "section_redrafts": sum(s.revision_count for s in sections),
        "open_issues": sum(len(s.open_issues) for s in sections),
        # Null when the introduction and conclusion were never reviewed.
        "introduction_and_conclusion_open_issues": (
            len(framing.introduction_issues) + len(framing.conclusion_issues)
            if framing
            else None
        ),
        "sentences_with_citation_share": _share(
            sum(bool(cited_keys(s)) for s in body), len(body)
        ),
    }


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    snapshot = SessionSnapshot.model_validate_json(Path(sys.argv[1]).read_text())
    if not snapshot.survey_sections:
        print("This session has no survey yet.")
        return 1
    print(json.dumps(report(snapshot), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
