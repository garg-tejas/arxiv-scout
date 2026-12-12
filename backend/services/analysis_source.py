"""Deterministic prompt-source preparation, without clients or model imports."""

import hashlib


def prepare_analysis_source(text: str, kind: str, limit: int = 18000):
    if kind not in ("fetched_text", "title_abstract"):
        raise ValueError("Unsupported source kind")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("Source limit must be a positive integer")
    normalized = " ".join(text.split())
    provided = normalized[:limit].rstrip()
    return provided, {
        "source_kind": kind,
        "source_characters": len(normalized),
        "provided_characters": len(provided),
        "truncated": len(normalized) > limit,
        "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "provided_sha256": hashlib.sha256(provided.encode("utf-8")).hexdigest(),
    }
