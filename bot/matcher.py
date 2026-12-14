"""Sorts a listing title back to the watchlist item it belongs to."""
from __future__ import annotations

import re

from .config import Item

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_LETTER_DIGIT = re.compile(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])")


def normalize(text: str) -> str:
    """'RTX3060 16GB' and 'rtx 3060 16 gb' both become 'rtx 3060 16 gb'."""
    text = _NON_ALNUM.sub(" ", text.lower())
    text = _LETTER_DIGIT.sub(" ", text)
    return " ".join(text.split())


class Matcher:
    def __init__(self, items: list[Item], global_exclude=()):
        self._global = [g for g in (normalize(x) for x in global_exclude) if g]
        self._items = [
            (item,
             [m for m in (normalize(x) for x in item.must) if m],
             [x for x in (normalize(x) for x in item.exclude) if x])
            for item in items
        ]

    def match(self, title: str) -> Item | None:
        padded = f" {normalize(title)} "
        if any(f" {g} " in padded for g in self._global):
            return None
        best, best_score = None, -1
        for item, must, exclude in self._items:
            if not must or not all(f" {m} " in padded for m in must):
                continue
            if any(f" {x} " in padded for x in exclude):
                continue
            score = sum(len(m.split()) for m in must)  # most specific item wins
            if score > best_score:
                best, best_score = item, score
        return best
