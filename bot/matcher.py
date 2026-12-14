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
        # each "must" term may list alternatives: "ps5|playstation 5"
        self._items = [
            (item,
             [alts for alts in ([a for a in (normalize(x) for x in term.split("|")) if a] for term in item.must) if alts],
             [x for x in (normalize(x) for x in item.exclude) if x])
            for item in items
        ]

    def match_listing(self, listing) -> Item | None:
        return self.match(listing.match_text, listing.category)

    def match(self, title: str, category: str | None = None) -> Item | None:
        padded = f" {normalize(title)} "
        if any(f" {g} " in padded for g in self._global):
            return None
        best, best_score = None, -1
        for item, must, exclude in self._items:
            if category and item.category != category:
                continue
            if not must or not all(any(f" {a} " in padded for a in alts) for alts in must):
                continue
            if any(f" {x} " in padded for x in exclude):
                continue
            score = sum(min(len(a.split()) for a in alts) for alts in must)  # most specific item wins
            if score > best_score:
                best, best_score = item, score
        return best
