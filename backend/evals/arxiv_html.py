"""Fetch arXiv HTML papers as Markdown-style text, politely and with a disk cache.

Used by the evaluation only. The app reads papers through Firecrawl, whose Markdown
differs in detail (tables, maths) but has the same headings.
"""

from __future__ import annotations

import re
import time
from html.parser import HTMLParser
from pathlib import Path

import httpx

CRAWL_DELAY_SECONDS = 15  # from https://arxiv.org/robots.txt
_HIDDEN = {"script", "style", "math", "nav", "header", "footer", "button", "svg"}
_BLOCKS = {"p", "div", "section", "li", "tr", "table", "figure", "article"}


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._hidden: list[str] = []
        self._in_article = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "article":
            self._in_article = True
        if tag in _HIDDEN:
            self._hidden.append(tag)
        elif re.fullmatch(r"h[1-6]", tag):
            self.parts.append(f"\n{'#' * int(tag[1])} ")
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self._hidden and tag == self._hidden[-1]:
            self._hidden.pop()
        elif re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n")
        elif tag == "article":
            self._in_article = False

    def handle_data(self, data: str) -> None:
        if self._in_article and not self._hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def to_text(html: str) -> str:
    reader = _Reader()
    reader.feed(html)
    lines = (" ".join(line.split()) for line in "".join(reader.parts).splitlines())
    return "\n".join(line for line in lines if line.strip("# "))


class PaperCache:
    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._last_request = 0.0

    def text(self, arxiv_id: str) -> str | None:
        """The paper's text, or None when arXiv has no HTML version of it."""
        path = self._directory / f"{arxiv_id.replace('/', '_')}.html"
        if not path.exists():
            time.sleep(
                max(0.0, CRAWL_DELAY_SECONDS - (time.monotonic() - self._last_request))
            )
            response = httpx.get(
                f"https://arxiv.org/html/{arxiv_id}", timeout=60, follow_redirects=True
            )
            self._last_request = time.monotonic()
            if response.status_code != httpx.codes.NOT_FOUND:
                response.raise_for_status()
            self._directory.mkdir(parents=True, exist_ok=True)
            missing = response.status_code == httpx.codes.NOT_FOUND
            path.write_text("" if missing else response.text, encoding="utf-8")
        html = path.read_text(encoding="utf-8")
        return to_text(html) or None if html else None
