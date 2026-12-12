import unittest
from unittest import mock

import httpx

from integrations.arxiv import MAX_IDS_PER_REQUEST, ArxivClient, parse_feed
from integrations.http_retry import (
    MinimumIntervalGate,
    get_with_rate_limit_retries,
    retry_wait_seconds,
)

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.00001v2</id>
    <published>2024-01-02T00:00:00Z</published>
    <title>  A   Title
      Across Lines </title>
    <summary> An abstract. </summary>
    <author><name>Ada Lovelace</name></author>
    <author><name>Grace Hopper</name></author>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2401.00002v1</id>
    <title>No Date</title>
  </entry>
</feed>"""


def response(status: int, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status, headers=headers or {}, request=httpx.Request("GET", "http://x")
    )


class ParseFeedTests(unittest.TestCase):
    def test_entries_are_keyed_by_versionless_id_with_clean_text(self):
        papers = parse_feed(FEED)
        first = papers["2401.00001"]
        self.assertEqual(first.title, "A Title Across Lines")
        self.assertEqual(first.abstract, "An abstract.")
        self.assertEqual(first.year, 2024)
        self.assertEqual(first.authors, ["Ada Lovelace", "Grace Hopper"])
        self.assertIsNone(papers["2401.00002"].year)

    def test_feed_without_entries_is_empty(self):
        self.assertEqual(
            parse_feed('<feed xmlns="http://www.w3.org/2005/Atom"></feed>'), {}
        )


class ArxivBatchingTests(unittest.IsolatedAsyncioTestCase):
    async def test_ids_are_deduplicated_and_sent_in_batches(self):
        requests: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(dict(request.url.params))
            return httpx.Response(
                200, text='<feed xmlns="http://www.w3.org/2005/Atom"/>'
            )

        client = ArxivClient(api_url="http://arxiv.test/api", min_interval_seconds=0)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)

        ids = [f"2401.{i:05d}" for i in range(MAX_IDS_PER_REQUEST + 5)]
        await client.resolve_metadata([*ids, ids[0]])

        self.assertEqual(len(requests), 2)
        self.assertEqual(len(requests[0]["id_list"].split(",")), MAX_IDS_PER_REQUEST)
        self.assertEqual(requests[1]["max_results"], "5")


class RetryTests(unittest.IsolatedAsyncioTestCase):
    def test_retry_after_seconds_wins_over_backoff(self):
        wait = retry_wait_seconds(
            response(429, {"retry-after": "7"}), 0, backoff_seconds=1.5
        )
        self.assertEqual(wait, 7.0)

    def test_backoff_doubles_without_retry_after(self):
        self.assertEqual(retry_wait_seconds(response(429), 2, backoff_seconds=1.0), 4.0)

    async def run_with(self, statuses: list[int], *, max_retries: int = 2):
        sent = iter(statuses)

        async def send() -> httpx.Response:
            return response(next(sent))

        with mock.patch("integrations.http_retry.asyncio.sleep", new=mock.AsyncMock()):
            return await get_with_rate_limit_retries(
                send,
                gate=MinimumIntervalGate(0),
                max_retries=max_retries,
                backoff_seconds=0.1,
                label="test",
            )

    async def test_retries_rate_limits_then_succeeds(self):
        result = await self.run_with([429, 429, 200])
        self.assertEqual(result.status_code, 200)

    async def test_gives_up_after_max_retries(self):
        with self.assertRaises(httpx.HTTPStatusError):
            await self.run_with([429, 429, 429])

    async def test_other_errors_are_not_retried(self):
        with self.assertRaises(httpx.HTTPStatusError):
            await self.run_with([500, 200])


if __name__ == "__main__":
    unittest.main()
