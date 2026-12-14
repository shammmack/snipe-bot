"""The product file: what things sell for.

products.yaml (in the repo) lists products with an estimated sell price for new and used. Each product
belongs to a watchlist item:
  - a product with the same name as a watchlist item is the price for that whole item (e.g. RTX 3060);
  - a product with `item` and `must` is a more specific model inside an item
    (e.g. "Ralph Lauren Harrington Jacket" inside "Ralph Lauren Jacket", must: [harrington]).

The bot also keeps a catalog of everything it has seen (in its database, never deleted) and posts it
as a CSV each week, so new products can be priced and added to products.yaml.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .config import Item
from .matcher import normalize
from .models import NEW, USED


@dataclass(frozen=True)
class Product:
    name: str
    item: str                     # the watchlist item it belongs to
    must: tuple[str, ...] = ()    # extra words that pick this product out within the item
    exclude: tuple[str, ...] = ()
    sell_new: float | None = None
    sell_used: float | None = None

    def sell_price(self, condition_group: str) -> float | None:
        return self.sell_new if condition_group == NEW else self.sell_used if condition_group == USED else None


def load_products(path: str | Path, items: list[Item]) -> list[Product]:
    path = Path(path)
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text()) or {}
    item_names = {i.name for i in items}
    products, seen = [], set()
    for n, entry in enumerate(data.get("products") or [], start=1):
        name = str(entry.get("name") or "").strip()
        if not name:
            raise ValueError(f"Product #{n} in {path} has no name")
        if name in seen:
            raise ValueError(f"Duplicate product in {path}: {name}")
        seen.add(name)
        item = str(entry.get("item") or name)
        if item not in item_names:
            raise ValueError(f"Product '{name}' belongs to '{item}', which isn't a watchlist item")

        def price(key):
            v = entry.get(key)
            return float(v) if v not in (None, "") else None

        products.append(Product(name, item, tuple(str(m) for m in entry.get("must") or ()),
                                tuple(str(x) for x in entry.get("exclude") or ()),
                                price("sell_new"), price("sell_used")))
    return products


class ProductMatcher:
    def __init__(self, products: list[Product]):
        self.by_item: dict[str, list[tuple[Product, list[list[str]], list[str]]]] = {}
        for p in products:
            must = [[a for a in (normalize(x) for x in term.split("|")) if a] for term in p.must]
            exclude = [x for x in (normalize(x) for x in p.exclude) if x]
            self.by_item.setdefault(p.item, []).append((p, [m for m in must if m], exclude))

    def match(self, item: Item, text: str) -> Product | None:
        """The most specific product of this item whose words are all in the text."""
        padded = f" {normalize(text)} "
        best, best_score = None, -1
        for product, must, exclude in self.by_item.get(item.name, ()):
            if not all(any(f" {a} " in padded for a in alts) for alts in must):
                continue
            if any(f" {x} " in padded for x in exclude):
                continue
            score = sum(min(len(a.split()) for a in alts) for alts in must)
            if score > best_score:
                best, best_score = product, score
        return best


# Words that say nothing about which product it is (sizes, colours, condition, filler).
_NOISE = set("""
xxs xs s m l xl xxl xxxl 2xl 3xl small medium large extra size sizes uk eu us fits fit mens men man womens
women ladies unisex new used good great excellent condition vgc bnwt bnwot bnib nwt worn once twice
genuine authentic original official rare very and with the a in of for to is it on x only free postage
black white grey gray navy blue red green yellow orange pink purple brown beige cream khaki olive
burgundy maroon tan charcoal multi multicolour multicolor colour color light dark
""".split())


def title_signature(title: str, max_words: int = 8) -> str:
    words, seen = [], set()
    for w in normalize(title).split():
        if w in _NOISE or w.isdigit() or w in seen:
            continue
        seen.add(w)
        words.append(w)
    return " ".join(words[:max_words])


CSV_COLUMNS = ["row", "category", "item", "product_or_title", "condition", "sell_price_estimate",
               "times_seen", "lowest", "average", "highest", "first_seen", "last_seen", "example_title", "example_link"]


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def catalog_csv(rows, products: list[Product]) -> bytes:
    """rows: catalog rows from the database. Product rows get their current sell price estimate."""
    prices = {p.name: p for p in products}
    buf = io.StringIO()
    out = csv.writer(buf)
    out.writerow(CSV_COLUMNS)
    for r in rows:
        p = prices.get(r["product"]) if r["kind"] == "product" else None
        estimate = p.sell_price(r["condition"]) if p else None
        out.writerow([
            "product" if r["kind"] == "product" else "unsorted title",
            r["category"], r["item"], r["product"], r["condition"],
            f"{estimate:.2f}" if estimate is not None else "",
            r["count"], f"{r['min_price']:.2f}", f"{r['total'] / r['count']:.2f}", f"{r['max_price']:.2f}",
            _day(r["first_seen"]), _day(r["last_seen"]), r["title"], r["url"],
        ])
    return buf.getvalue().encode("utf-8")
