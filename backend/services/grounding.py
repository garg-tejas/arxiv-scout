"""Checks that text extracted by a model really appears in the text it was given."""

from __future__ import annotations

import re
import unicodedata

MIN_QUOTE_CHARS = 20
MAX_NAME_WORDS = 4
_NOT_WORD = re.compile(r"[\W_]+")
_PARENTHESES = re.compile(r"[()]")


def normalize(text: str) -> str:
    """Case, spacing and punctuation differences do not make a quote wrong."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _NOT_WORD.sub(" ", folded).strip()


class SourceText:
    def __init__(self, text: str) -> None:
        words = normalize(text).split()
        self._words = f" {' '.join(words)} "
        # "MS MARCO" and "MSMARCO" are the same name: index short runs of words
        # with their spaces removed.
        self._joined = {
            "".join(words[i : i + size])
            for size in range(1, MAX_NAME_WORDS + 1)
            for i in range(len(words) - size + 1)
        }

    def contains_quote(self, quote: str) -> bool:
        needle = normalize(quote)
        return len(needle) >= MIN_QUOTE_CHARS and f" {needle} " in self._words

    def mentions(self, term: str) -> bool:
        """True if the term appears; "Natural Questions (NQ)" matches either name."""
        names = [term, *_PARENTHESES.split(term)]
        return any(self._mentions_name(normalize(name)) for name in names)

    def _mentions_name(self, name: str) -> bool:
        if not name:
            return False
        return f" {name} " in self._words or name.replace(" ", "") in self._joined
