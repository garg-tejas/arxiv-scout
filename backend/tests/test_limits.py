import tempfile
import unittest
from pathlib import Path

from starlette.requests import Request

from app.rate_limit import RateLimiter, client_address
from integrations.llm import LLMError, LLMRouter
from models.enums import LLMRole
from persistence.usage_store import BudgetExceededError, UsageBudget
from tests.support import Harness
from tests.test_llm_router import Answer, ScriptedPrimary, Secondary


def request(forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "headers": headers, "client": ("10.0.0.1", 1)})


class RateLimiterTests(unittest.TestCase):
    def test_window_slides_and_clients_are_separate(self):
        now = [0.0]
        limiter = RateLimiter(per_minute=2, clock=lambda: now[0])
        self.assertIsNone(limiter.retry_after("a"))
        now[0] = 30
        self.assertIsNone(limiter.retry_after("a"))
        self.assertEqual(limiter.retry_after("a"), 30)
        self.assertIsNone(limiter.retry_after("b"))
        now[0] = 61
        self.assertIsNone(limiter.retry_after("a"))

    def test_forwarded_addresses_are_ignored_unless_a_proxy_is_trusted(self):
        spoofed = request("1.1.1.1, 2.2.2.2")
        self.assertEqual(client_address(spoofed, 0), "10.0.0.1")
        self.assertEqual(client_address(spoofed, 1), "2.2.2.2")
        self.assertEqual(client_address(request(), 1), "10.0.0.1")


class LimitCase(unittest.IsolatedAsyncioTestCase):
    async def harness(self, **settings) -> Harness:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        h = Harness(Path(tmp.name), **settings)
        await h.start()
        self.addAsyncCleanup(h.stop)
        return h


class ApiLimitTests(LimitCase):
    async def test_writes_over_the_limit_get_429_while_reads_continue(self):
        h = await self.harness(write_requests_per_minute=2)
        sid = await h.new_session()
        await h.post("/sessions")
        limited = await h.post("/sessions")
        self.assertEqual(limited.status_code, 429)
        self.assertGreaterEqual(int(limited.headers["retry-after"]), 1)
        self.assertEqual((await h.client.get(f"/sessions/{sid}")).status_code, 200)

    async def test_used_up_budget_blocks_new_work_and_keeps_the_session(self):
        h = await self.harness(llm_daily_token_limit=100)
        sid = await h.to_shortlist()
        before = await h.snapshot(sid)
        await h.container.context.budget.record(100)
        blocked = await h.post(f"/sessions/{sid}/discovery/nudge", {"text": "newer"})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("daily LLM budget", blocked.json()["detail"])
        self.assertEqual(await h.snapshot(sid), before)

    async def test_budget_running_out_mid_analysis_stops_the_run(self):
        h = await self.harness()
        sid = await h.to_shortlist()
        await h.client.put(
            f"/sessions/{sid}/discovery/approved-papers", json={"paper_ids": ["p0"]}
        )

        async def exhausted(**_):
            raise BudgetExceededError("The daily LLM budget is used up.")

        h.llm.generate_structured = exhausted
        stopped = await h.post(f"/sessions/{sid}/analysis/start", {"paper_ids": []})
        self.assertEqual(stopped.status_code, 429)
        snapshot = await h.snapshot(sid)
        self.assertIn("start_analysis", snapshot["allowed_actions"])


class UsageBudgetTests(LimitCase):
    async def test_an_empty_reply_still_counts_against_the_budget(self):
        h = await self.harness()
        budget = h.container.context.budget

        class Silent(ScriptedPrimary):
            async def complete(self, **kwargs):
                completion = await super().complete(**kwargs)
                completion.total_tokens = 5000
                return completion

        llm = LLMRouter(
            primary_client=Silent([""]),
            secondary_client=Secondary(),
            max_retries=0,
            budget=budget,
        )
        with self.assertRaises(LLMError):
            await llm.generate_structured(
                role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
            )
        self.assertEqual(await budget.tokens_today(), 5000)

    async def test_router_records_tokens_and_stops_at_the_limit(self):
        h = await self.harness()
        budget = UsageBudget(h.container.database, daily_token_limit=100)

        class Metered(ScriptedPrimary):
            async def complete(self, **kwargs):
                completion = await super().complete(**kwargs)
                completion.total_tokens = 60
                return completion

        client = Metered(['{"value": 1}'])
        llm = LLMRouter(
            primary_client=client,
            secondary_client=Secondary(),
            max_retries=0,
            budget=budget,
        )

        async def ask():
            await llm.generate_structured(
                role=LLMRole.SEARCH, user_prompt="q", schema_type=Answer
            )

        await ask()
        await ask()
        self.assertEqual(await budget.tokens_today(), 120)
        with self.assertRaises(BudgetExceededError):
            await ask()
        self.assertEqual(len(client.prompts), 2)
        reopened = UsageBudget(h.container.database, daily_token_limit=100)
        self.assertEqual(await reopened.tokens_today(), 120)


if __name__ == "__main__":
    unittest.main()
