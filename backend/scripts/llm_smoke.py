"""Send one real, structured request to a configured model. Needs the Hugging Face key."""

from __future__ import annotations

import argparse
import asyncio

from pydantic import BaseModel

from app.config import get_settings
from app.container import build_llm
from integrations.llm import LLMRole

# One role served by each configured model.
ROLES = {"primary": LLMRole.SEARCH, "secondary": LLMRole.SECTION_WRITER}


class SmokeResponse(BaseModel):
    status: str


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=ROLES, required=True)
    args = parser.parse_args()

    # Without the fallback, so that a dead route is not hidden by a working one.
    settings = get_settings().model_copy(update={"hf_fallback_model": None})
    llm = build_llm(settings)
    try:
        result = await llm.generate_structured(
            role=ROLES[args.model],
            user_prompt="This is a smoke test. Set status to 'ok'.",
            schema_type=SmokeResponse,
        )
    finally:
        await llm.aclose()
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    asyncio.run(main())
