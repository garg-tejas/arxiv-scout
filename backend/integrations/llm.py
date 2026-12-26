from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from typing import Any, Protocol, TypeVar

from openai import AsyncOpenAI
from pydantic import TypeAdapter, ValidationError

from models.enums import LLMRole

logger = logging.getLogger(__name__)

SchemaT = TypeVar("SchemaT")

TEMPERATURE = 0.1


class LLMError(RuntimeError):
    """Raised when an LLM provider call fails."""


class StructuredLLMError(LLMError):
    """Raised when structured output cannot be validated after retries."""


@dataclass(slots=True)
class LLMMessage:
    role: str
    content: str


@dataclass(slots=True)
class LLMCompletion:
    text: str
    total_tokens: int = 0


class TokenBudget(Protocol):
    async def ensure_available(self) -> None:
        """Raise when no more tokens may be used."""

    async def record(self, tokens: int) -> None: ...


class ChatClient:
    """An OpenAI-compatible chat endpoint; every configured model is served by it."""

    def __init__(
        self, *, base_url: str, api_key: str | None, timeout_seconds: float
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.client: AsyncOpenAI | None = None

    def _get_client(self) -> AsyncOpenAI:
        if self.client is None:
            if not self.api_key:
                raise LLMError("The LLM client is not configured with an API key.")
            self.client = AsyncOpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout_seconds,
            )
        return self.client

    async def aclose(self) -> None:
        if self.client is not None:
            await self.client.close()

    async def complete(
        self,
        *,
        messages: list[LLMMessage],
        model: str,
        json_schema: dict[str, Any],
    ) -> LLMCompletion:
        schema_instruction = (
            "You MUST respond with valid JSON that conforms to the following JSON schema:\n"
            f"```json\n{json.dumps(json_schema, indent=2)}\n```\n"
            "Respond ONLY with the JSON object, no additional text."
        )
        request_messages = [asdict(message) for message in messages]
        if request_messages[0]["role"] == "system":
            request_messages[0]["content"] = (
                f"{schema_instruction}\n\n{request_messages[0]['content']}"
            )
        else:
            request_messages.insert(
                0, {"role": "system", "content": schema_instruction}
            )
        request: dict[str, Any] = {
            "model": model,
            "messages": request_messages,
            "temperature": TEMPERATURE,
            "response_format": {"type": "json_object"},
        }

        try:
            completion = await self._get_client().chat.completions.create(**request)
        except Exception as exc:
            logger.error("LLM call failed (model=%s): %s", model, exc)
            raise LLMError(f"{model} completion request failed: {exc}") from exc

        try:
            content = completion.choices[0].message.content
        # Gateways can answer 200 with `choices` missing (None) or empty.
        except (AttributeError, IndexError, TypeError) as exc:
            raise LLMError(
                f"{model} returned no completion choices: {completion}"
            ) from exc

        return LLMCompletion(
            text=_coerce_message_content(content),
            total_tokens=completion.usage.total_tokens if completion.usage else 0,
        )


SECONDARY_ROLES = frozenset({LLMRole.SECTION_WRITER})


class LLMRouter:
    def __init__(
        self,
        *,
        client: ChatClient,
        primary_model: str,
        secondary_model: str,
        max_retries: int,
        max_concurrency: int = 4,
        fallback_model: str | None = None,
        budget: TokenBudget | None = None,
    ) -> None:
        self.client = client
        self.max_retries = max_retries
        self.fallback_model = fallback_model or None
        self._budget = budget
        self._slots = asyncio.Semaphore(max_concurrency)
        self.role_models: dict[LLMRole, str] = {
            role: secondary_model if role in SECONDARY_ROLES else primary_model
            for role in LLMRole
        }

    async def aclose(self) -> None:
        await self.client.aclose()

    async def _complete(self, *, model: str, **request: Any) -> LLMCompletion:
        """Call the model, switching once to the fallback model if the call fails."""
        async with self._slots:
            if self._budget is not None:
                await self._budget.ensure_available()
            try:
                return await self._attempt(model=model, **request)
            except LLMError:
                if self.fallback_model is None or self.fallback_model == model:
                    raise
                logger.warning("%s failed; trying %s", model, self.fallback_model)
                return await self._attempt(model=self.fallback_model, **request)

    async def _attempt(self, *, model: str, **request: Any) -> LLMCompletion:
        completion = await self.client.complete(model=model, **request)
        # Recorded first: an empty reply can still have used thousands of tokens.
        if self._budget is not None:
            await self._budget.record(completion.total_tokens)
        if not completion.text:
            raise LLMError(f"{model} returned empty content.")
        return completion

    async def generate_structured(
        self,
        *,
        role: LLMRole,
        user_prompt: str,
        schema_type: type[SchemaT],
        system_prompt: str | None = None,
    ) -> SchemaT:
        adapter: TypeAdapter[SchemaT] = TypeAdapter(schema_type)
        schema = adapter.json_schema()
        model = self.role_models[role]
        attempt_prompt = user_prompt
        validation_error: ValidationError | None = None

        for attempt in range(self.max_retries + 1):
            completion = await self._complete(
                messages=_build_messages(
                    system_prompt=system_prompt, user_prompt=attempt_prompt
                ),
                model=model,
                json_schema=schema,
            )
            try:
                return adapter.validate_json(completion.text)
            except ValidationError as exc:
                validation_error = exc
                if attempt >= self.max_retries:
                    break
                attempt_prompt = (
                    f"{user_prompt}\n\n"
                    "Your previous response failed schema validation. "
                    "Return only valid JSON matching the schema.\n\n"
                    f"Validation error:\n{exc}"
                )

        error_msg = f"Structured output validation failed after retry attempts: {validation_error}"
        logger.error(
            "Structured output exhausted retries for role %s (model=%s): %s",
            role.value,
            model,
            error_msg,
        )
        raise StructuredLLMError(error_msg)


def _build_messages(*, system_prompt: str | None, user_prompt: str) -> list[LLMMessage]:
    messages: list[LLMMessage] = []
    if system_prompt:
        messages.append(LLMMessage(role="system", content=system_prompt))
    messages.append(LLMMessage(role="user", content=user_prompt))
    return messages


def _coerce_message_content(content: Any) -> str:
    """The SDK types content as text but does not check what a gateway sends."""
    if isinstance(content, list):
        content = "".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return str(content).strip() if content is not None else ""
