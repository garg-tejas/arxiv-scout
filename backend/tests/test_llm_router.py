import asyncio
import json
import unittest

import httpx
from openai import AsyncOpenAI
from pydantic import BaseModel

from integrations.llm import (
    ChatClient,
    LLMCompletion,
    LLMError,
    LLMRouter,
    StructuredLLMError,
)
from models.enums import LLMRole


class Answer(BaseModel):
    value: int


class ScriptedClient(ChatClient):
    def __init__(self, replies: list[str], *, delay: float = 0.0) -> None:
        super().__init__(base_url="http://x", api_key="k", timeout_seconds=1)
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.delay = delay
        self.running = 0
        self.peak = 0

    async def complete(self, *, messages, **_):
        self.prompts.append(messages[-1].content)
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.running -= 1
        text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return LLMCompletion(text=text)


def router(client: ScriptedClient, *, max_retries: int = 2, **kwargs) -> LLMRouter:
    return LLMRouter(
        client=client,
        primary_model="primary",
        secondary_model="secondary",
        max_retries=max_retries,
        **kwargs,
    )


class RouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_json_is_retried_with_the_validation_error(self):
        primary = ScriptedClient(["not json", '{"value": "x"}', '{"value": 3}'])
        result = await router(primary).generate_structured(
            role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
        )
        self.assertEqual(result.value, 3)
        self.assertEqual(len(primary.prompts), 3)
        self.assertIn("failed schema validation", primary.prompts[1])

    async def test_gives_up_after_the_retry_budget(self):
        primary = ScriptedClient(["nope"])
        with self.assertRaises(StructuredLLMError):
            await router(primary).generate_structured(
                role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
            )
        self.assertEqual(len(primary.prompts), 3)

    async def test_only_the_section_writer_uses_the_secondary_model(self):
        models = router(ScriptedClient(["{}"])).role_models
        self.assertEqual(models.pop(LLMRole.SECTION_WRITER), "secondary")
        self.assertEqual(set(models.values()), {"primary"})

    async def test_a_failed_call_switches_to_the_fallback_model(self):
        class DeadRoute(ScriptedClient):
            async def complete(self, *, messages, model, **kwargs):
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
        primary = ScriptedClient(['{"value": 1}'], delay=0.02)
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


class ChatClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_reply_without_choices_switches_to_the_fallback_model(self):
        replies = [{}, {"choices": None}, {"choices": []}, {"choices": [{}]}]

        def handler(request: httpx.Request) -> httpx.Response:
            if json.loads(request.content)["model"] == "primary":
                return httpx.Response(200, json=replies.pop(0))
            message = {"role": "assistant", "content": '{"value": 5}'}
            return httpx.Response(
                200, json={"choices": [{"index": 0, "message": message}]}
            )

        client = ChatClient(
            base_url="http://llm.test/v1", api_key="k", timeout_seconds=1
        )
        client.client = AsyncOpenAI(
            api_key="k",
            base_url=client.base_url,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        self.addAsyncCleanup(client.aclose)
        llm = router(client, fallback_model="backup")
        with self.assertLogs("integrations.llm", "WARNING"):
            for _ in range(4):
                answer = await llm.generate_structured(
                    role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
                )
                self.assertEqual(answer.value, 5)
        self.assertEqual(replies, [])

    async def test_the_schema_is_sent_and_text_and_tokens_are_read_back(self):
        requests: list[dict] = []
        contents = ['{"value": 1}', [{"type": "text", "text": '{"value": 2}'}], None]

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            message = {"role": "assistant", "content": contents[len(requests) - 1]}
            return httpx.Response(
                200,
                json={
                    "choices": [{"index": 0, "message": message}],
                    "usage": {"total_tokens": 7},
                },
            )

        client = ChatClient(
            base_url="http://llm.test/v1", api_key="k", timeout_seconds=1
        )
        client.client = AsyncOpenAI(
            api_key="k",
            base_url=client.base_url,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        self.addAsyncCleanup(client.aclose)
        llm = router(client, max_retries=0)
        for value in (1, 2):
            answer = await llm.generate_structured(
                role=LLMRole.SEARCH,
                system_prompt="Be brief.",
                user_prompt="q",
                schema_type=Answer,
            )
            self.assertEqual(answer.value, value)
        with self.assertRaisesRegex(LLMError, "empty content"):
            await llm.generate_structured(
                role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
            )

        self.assertEqual(requests[0]["model"], "primary")
        system, user = requests[0]["messages"]
        self.assertIn('"value"', system["content"])
        self.assertTrue(system["content"].endswith("Be brief."))
        self.assertEqual(user, {"role": "user", "content": "q"})
