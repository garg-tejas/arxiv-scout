import asyncio
import unittest

from pydantic import BaseModel

from integrations.llm import (
    LLMCompletion,
    LLMError,
    LLMRouter,
    PrimaryHFChatClient,
    SecondaryHFChatClient,
    StructuredLLMError,
)
from models.enums import LLMProvider, LLMRole


class Answer(BaseModel):
    value: int


class ScriptedPrimary(PrimaryHFChatClient):
    def __init__(self, replies: list[str], *, delay: float = 0.0) -> None:
        super().__init__(
            base_url="http://x", api_key="k", default_model="primary", timeout_seconds=1
        )
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.delay = delay
        self.running = 0
        self.peak = 0

    async def complete(self, *, messages, model=None, temperature=0.2, **_):
        self.prompts.append(messages[-1].content)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.running -= 1
        text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return LLMCompletion(
            text=text, provider=self.provider, model=model or "m", raw_response={}
        )


class Secondary(SecondaryHFChatClient):
    def __init__(self) -> None:
        super().__init__(
            base_url="http://x",
            api_key="k",
            default_model="secondary",
            timeout_seconds=1,
        )


def router(primary: ScriptedPrimary, **kwargs) -> LLMRouter:
    return LLMRouter(
        primary_client=primary, secondary_client=Secondary(), max_retries=2, **kwargs
    )


class RouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_json_is_retried_with_the_validation_error(self):
        primary = ScriptedPrimary(["not json", '{"value": "x"}', '{"value": 3}'])
        result = await router(primary).generate_structured(
            role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
        )
        self.assertEqual(result.value, 3)
        self.assertEqual(len(primary.prompts), 3)
        self.assertIn("failed schema validation", primary.prompts[1])

    async def test_gives_up_after_the_retry_budget(self):
        primary = ScriptedPrimary(["nope"])
        with self.assertRaises(StructuredLLMError):
            await router(primary).generate_structured(
                role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
            )
        self.assertEqual(len(primary.prompts), 3)

    async def test_roles_route_to_their_provider(self):
        llm = router(ScriptedPrimary(["{}"]))
        self.assertEqual(
            llm.get_route(LLMRole.SECTION_WRITER).provider, LLMProvider.SECONDARY
        )
        self.assertEqual(llm.get_route(LLMRole.SEARCH).provider, LLMProvider.PRIMARY)
        self.assertEqual(set(llm.role_routes), set(LLMRole))

    async def test_a_failed_call_switches_to_the_fallback_model(self):
        class DeadRoute(ScriptedPrimary):
            async def complete(self, *, messages, model=None, **kwargs):
                if model == "primary":
                    raise LLMError("provider gone")
                return await super().complete(messages=messages, model=model, **kwargs)

        async def ask(**kwargs):
            llm = router(DeadRoute(['{"value": 5}']), **kwargs)
            return await llm.generate_structured(
                role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
            )

        with self.assertLogs("integrations.llm", "WARNING"):
            self.assertEqual((await ask(fallback_model="backup")).value, 5)
        with self.assertRaises(LLMError):
            await ask()

    async def test_concurrent_calls_are_capped(self):
        primary = ScriptedPrimary(['{"value": 1}'], delay=0.02)
        llm = router(primary, max_concurrency=2)
        await asyncio.gather(
            *(
                llm.generate_structured(
                    role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
                )
                for _ in range(6)
            )
        )
        self.assertEqual(primary.peak, 2)


if __name__ == "__main__":
    unittest.main()
