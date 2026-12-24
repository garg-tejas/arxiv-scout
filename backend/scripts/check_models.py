"""Check that the configured models are served on the public Hugging Face router.

Needs no API key. Exits 1 if a configured `model:provider` route is not live.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402


def route_problem(route: str, listing: dict[str, Any]) -> str | None:
    """Why the route cannot be used, or None when the listing says it is live."""
    model_id, _, provider = route.partition(":")
    model = next((m for m in listing["data"] if m["id"] == model_id), None)
    if model is None:
        return f"{model_id} is not on the router"
    live = {p["provider"] for p in model["providers"] if p.get("status") == "live"}
    if provider and provider not in live:
        return f"{provider} does not serve {model_id}; live: {', '.join(sorted(live))}"
    return None


def main() -> int:
    settings = get_settings()
    response = httpx.get(f"{settings.hf_base_url.rstrip('/')}/models", timeout=30.0)
    response.raise_for_status()
    listing = response.json()
    routes = dict.fromkeys(
        route
        for route in (
            settings.hf_primary_model,
            settings.hf_secondary_model,
            settings.hf_fallback_model,
        )
        if route
    )
    failed = False
    for route in routes:
        problem = route_problem(route, listing)
        failed = failed or problem is not None
        print(
            f"{'FAIL' if problem else 'ok  '} {route}{f' - {problem}' if problem else ''}"
        )
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
