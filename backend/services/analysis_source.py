"""Deterministic prompt-source preparation, without clients or model imports.

Papers rarely fit the prompt. Cutting from the start loses results, limitations and
conclusions, so a paper with headings is given a character budget per kind of section.
"""

import hashlib
import re
from dataclasses import dataclass

_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*$", re.MULTILINE)
_SKIPPED = re.compile(
    r"\b(references|bibliography|acknowledge?ments?|appendix|appendices|"
    r"supplementary|author contributions?)\b",
    re.IGNORECASE,
)
_KINDS = (
    (
        "closing",
        re.compile(r"\b(limitations?|conclu\w+|discussion|future work)\b", re.I),
    ),
    (
        "results",
        re.compile(
            r"\b(results?|experiment\w*|evaluation|ablation\w*|analysis)\b", re.I
        ),
    ),
    ("opening", re.compile(r"\b(abstract|introduction)\b", re.I)),
)
# Shares of the budget; what one kind does not use goes to the others.
_SHARES = {"opening": 0.2, "method": 0.3, "results": 0.25, "closing": 0.25}
_CUT = " [...]"
_MIN_HEADINGS = 3


@dataclass
class Section:
    text: str
    kind: str
    size: int = 0


def prepare_analysis_source(text: str, kind: str, limit: int = 18000):
    if kind not in ("fetched_text", "title_abstract"):
        raise ValueError("Unsupported source kind")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("Source limit must be a positive integer")
    normalized = normalize_source(text)
    if len(normalized) <= limit:
        provided, selection = normalized, "complete"
    else:
        sections = split_sections(normalized)
        if sections:
            provided, selection = _select(sections, limit), "section_budget"
        else:
            provided, selection = normalized[:limit].rstrip(), "head"
    return provided, {
        "source_kind": kind,
        "selection": selection,
        "source_characters": len(normalized),
        "provided_characters": len(provided),
        "truncated": len(normalized) > limit,
        "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "provided_sha256": hashlib.sha256(provided.encode("utf-8")).hexdigest(),
    }


def normalize_source(text: str) -> str:
    """Collapse spacing; keep line breaks only around headings."""
    parts: list[str] = []
    position = 0
    for heading in _HEADING.finditer(text):
        parts.append(" ".join(text[position : heading.start()].split()))
        parts.append(" ".join(heading.group(0).split()))
        position = heading.end()
    parts.append(" ".join(text[position:].split()))
    return "\n".join(part for part in parts if part)


def split_sections(text: str) -> list[Section]:
    """Split at headings, dropping references and appendices.

    Subsections inherit their parent's kind unless their own title names one.
    """
    headings = list(_HEADING.finditer(text))
    if len(headings) < _MIN_HEADINGS:
        return []
    sections = [Section(text[: headings[0].start()].strip(), "opening")]
    levels = [_level(heading) for heading in headings]
    # A lone top-level heading is the paper's title, which may itself say
    # "analysis" or "evaluation"; it says nothing about the sections below it.
    titled = levels[0] == min(levels) and levels.count(levels[0]) == 1
    parents: list[tuple[int, str]] = []
    ends = [*(heading.start() for heading in headings[1:]), len(text)]
    for index, (heading, level, end) in enumerate(
        zip(headings, levels, ends, strict=True)
    ):
        if index == 0 and titled:
            sections.append(Section(text[heading.start() : end].strip(), "opening"))
            continue
        while parents and parents[-1][0] >= level:
            parents.pop()
        inherited = parents[-1][1] if parents else None
        kind = _kind(heading.group(1), inherited)
        parents.append((level, kind))
        if kind != "skipped":
            sections.append(Section(text[heading.start() : end].strip(), kind))
    return [section for section in sections if section.text]


def _kind(title: str, inherited: str | None) -> str:
    if inherited == "skipped" or _SKIPPED.search(title):
        return "skipped"
    for kind, pattern in _KINDS:
        # "Limitations of prior work" under background is not the paper's own.
        if pattern.search(title) and not (kind == "closing" and inherited == "method"):
            return kind
    return inherited or "method"


def _level(heading: re.Match[str]) -> int:
    return len(heading.group(0)) - len(heading.group(0).lstrip("#"))


def _select(sections: list[Section], limit: int) -> str:
    """Fit the sections into the limit, keeping document order."""
    room = limit - len(sections)  # separators
    needs = {
        kind: sum(len(s.text) for s in sections if s.kind == kind) for kind in _SHARES
    }
    budgets = _allocate(needs, _SHARES, max(room, 0))
    for kind, budget in budgets.items():
        members = {str(i): s for i, s in enumerate(sections) if s.kind == kind}
        sizes = _allocate(
            {key: len(s.text) for key, s in members.items()},
            dict.fromkeys(members, 1.0),
            budget,
        )
        for key, section in members.items():
            section.size = sizes[key]
    return "\n".join(filter(None, (_cut(s) for s in sections)))[:limit].rstrip()


def _allocate(
    needs: dict[str, int], shares: dict[str, float], total: int
) -> dict[str, int]:
    """Split `total` by share, passing on whatever an item does not need."""
    granted = dict.fromkeys(needs, 0)
    open_items = {key for key, need in needs.items() if need > 0}
    while open_items and total > 0:
        weight = sum(shares[key] for key in open_items)
        offers = {key: int(total * shares[key] / weight) for key in open_items}
        filled = {key for key in open_items if needs[key] <= offers[key]}
        if not filled:
            granted.update(offers)
            break
        for key in filled:
            granted[key] = needs[key]
            total -= needs[key]
        open_items -= filled
    return granted


def _cut(section: Section) -> str:
    if section.size >= len(section.text):
        return section.text
    if section.size <= len(_CUT):
        return ""
    return section.text[: section.size - len(_CUT)].rstrip() + _CUT
