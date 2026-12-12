from __future__ import annotations

from collections.abc import Iterable


def collapse_whitespace(value: str) -> str:
    return " ".join(value.split())


def dedupe_strings(
    values: Iterable[str],
    *,
    limit: int | None = None,
    lowercase: bool = False,
) -> list[str]:
    """Collapse whitespace, drop blanks and case-insensitive duplicates, keep order."""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        cleaned = collapse_whitespace(value)
        if lowercase:
            cleaned = cleaned.lower()
        key = cleaned.lower()
        if not cleaned or key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
        if limit is not None and len(result) >= limit:
            break
    return result
