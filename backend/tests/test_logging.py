import io
import json
import logging
import unittest

import httpx
from fastapi import FastAPI

from app.logging_setup import RequestIdMiddleware, configure_logging


class StructuredLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_logs_are_json_with_the_request_id(self):
        root = logging.getLogger()
        self.addCleanup(setattr, root, "handlers", root.handlers)
        self.addCleanup(root.setLevel, root.level)
        configure_logging("INFO")
        output = io.StringIO()
        root.handlers[0].setStream(output)

        app = FastAPI()
        app.add_middleware(RequestIdMiddleware)

        @app.get("/")
        async def index() -> None:
            try:
                raise ValueError("broken")
            except ValueError:
                logging.getLogger("scout").exception("Step %s failed", "one")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            await client.get("/", headers={"X-Request-ID": "abc"})

        entries = [json.loads(line) for line in output.getvalue().splitlines()]
        (entry,) = [e for e in entries if e["logger"] == "scout"]
        self.assertEqual(entry["request_id"], "abc")
        self.assertEqual(entry["level"], "ERROR")
        self.assertEqual(entry["message"], "Step one failed")
        self.assertIn("ValueError: broken", entry["exception"])


if __name__ == "__main__":
    unittest.main()
