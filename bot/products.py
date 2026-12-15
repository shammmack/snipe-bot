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


# Colours: the first one in a title is the product's colour. Similar names are merged.
COLOURS = {
    "black": "black", "white": "white", "cream": "cream", "ivory": "cream", "off white": "cream",
    "grey": "grey", "gray": "grey", "charcoal": "grey", "silver": "grey",
    "navy": "navy", "blue": "blue", "light blue": "light blue", "sky blue": "light blue", "royal blue": "blue",
    "red": "red", "burgundy": "burgundy", "maroon": "burgundy", "wine": "burgundy",
    "green": "green", "olive": "green", "khaki": "khaki", "forest green": "green", "bottle green": "green",
    "brown": "brown", "tan": "brown", "camel": "camel", "beige": "beige", "sand": "beige",
    "yellow": "yellow", "mustard": "yellow", "orange": "orange", "pink": "pink", "purple": "purple",
    "lilac": "purple", "multi": "multicolour", "multicolour": "multicolour", "multicolor": "multicolour",
    "camo": "camo", "camouflage": "camo", "taupe": "beige", "stone": "beige", "ecru": "cream",
    "teal": "green", "mint": "green", "coral": "orange", "rust": "orange", "gold": "yellow",
}

# Words that say nothing about which model it is (sizes, condition, filler, generic descriptions).
_NOISE = set("""
xxs xs s m l xl xxl xxxl 2xl 3xl small medium large extra size sizes uk eu us fits fit mens men man womens
women ladies unisex new used good great excellent condition vgc bnwt bnwot bnib nwt worn once twice
genuine authentic original official rare very and with the a in of for to is it on x only free postage
read details description see pics photos please offers offer bundle quick sale cheap price
logo embroidered small big classic plain slim regular relaxed oversized custom style brand designer
full half quarter 1 4 zip zipped zip up pullover crew neck colour color dark light rl
""".split())


def _without_phrases(words: list[str], phrases) -> list[str]:
    """Removes every occurrence of the given phrases (lists of words) from a list of words."""
    phrases = sorted((p for p in phrases if p), key=len, reverse=True)
    out, i = [], 0
    while i < len(words):
        for ph in phrases:
            if words[i:i + len(ph)] == ph:
                i += len(ph)
                break
        else:
            out.append(words[i])
            i += 1
    return out


def model_and_colour(title: str, item: Item | None = None, max_words: int = 3) -> tuple[str, str]:
    """('harrington', 'navy') for 'Ralph Lauren Harrington Jacket Navy M'. The model is what's left once
    the brand, the type of clothing, colours, sizes and filler are removed; it's '' when nothing is left."""
    item_phrases = []
    if item is not None:  # the item's own words (brand, type of clothing) aren't the model or the colour
        for term in item.must:
            item_phrases += [normalize(a).split() for a in term.split("|")]
    words = _without_phrases(normalize(title).split(), item_phrases)  # "stone island" isn't the colour stone
    colour = ""
    colour_phrases = sorted(COLOURS, key=lambda c: -len(c.split()))
    for i in range(len(words)):
        for c in colour_phrases:
            cw = c.split()
            if words[i:i + len(cw)] == cw:
                colour = COLOURS[c]
                break
        if colour:
            break
    drop = [c.split() for c in COLOURS]
    model, seen = [], set()
    for w in _without_phrases(words, drop):
        if w in _NOISE or w.isdigit() or w in seen or len(w) < 2:
            continue
        seen.add(w)
        model.append(w)
    return " ".join(model[:max_words]), colour


def group_name(title: str, item: Item | None = None) -> str:
    """How unsorted clothes are grouped in the product list: model + colour."""
    model, colour = model_and_colour(title, item)
    return f"{model or '(no model)'} · {colour or '(no colour)'}"


CSV_COLUMNS = ["row", "category", "item", "product_or_group", "condition", "sell_price_estimate",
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
            "product" if r["kind"] == "product" else "unsorted (model · colour)",
            r["category"], r["item"], r["product"], r["condition"],
            f"{estimate:.2f}" if estimate is not None else "",
            r["count"], f"{r['min_price']:.2f}", f"{r['total'] / r['count']:.2f}", f"{r['max_price']:.2f}",
            _day(r["first_seen"]), _day(r["last_seen"]), r["title"], r["url"],
        ])
    return buf.getvalue().encode("utf-8")


def _day_to_ts(day: str) -> float:
    try:
        return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def catalog_rows_from_csv(data: bytes) -> list[dict]:
    """Reads a product list CSV (as made by catalog_csv) back into catalog rows."""
    rows = []
    for r in csv.DictReader(io.StringIO(data.decode("utf-8-sig"))):
        try:
            kind = "product" if r["row"] == "product" else "title"
            count = int(r["times_seen"])
            item, product, cond = r["item"], r["product_or_group"], r["condition"]
            key = f"product|{product}|{cond}" if kind == "product" else f"title|{item}|{cond}|{product}"
            rows.append({"key": key, "kind": kind, "category": r["category"], "item": item, "product": product,
                         "condition": cond, "title": r["example_title"], "url": r["example_link"],
                         "count": count, "min_price": float(r["lowest"]), "max_price": float(r["highest"]),
                         "total": float(r["average"]) * count, "first_seen": _day_to_ts(r["first_seen"]),
                         "last_seen": _day_to_ts(r["last_seen"])})
        except (KeyError, ValueError):
            continue  # skip a damaged row rather than lose the rest
    return rows
