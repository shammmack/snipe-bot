"""Loads the watchlist (settings, categories, items) and secrets from the environment."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, fields
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Category:
    key: str
    name: str          # name the Discord bot posts as, e.g. "Clothes Bot"
    color: int         # embed colour
    token_env: str     # env var holding the token of this category's Discord bot
    vinted_catalog_ids: tuple[int, ...] = ()  # Vinted categories to watch for this category's items
    vinted_search: str | None = None          # optional words to narrow the Vinted category search
    bot_of: str | None = None                 # use another category's Discord bot (e.g. builds -> pc)


@dataclass(frozen=True)
class Item:
    name: str
    query: str
    category: str
    must: tuple[str, ...]          # every one of these must appear in the title
    exclude: tuple[str, ...] = ()  # none of these may appear in the title
    min_price: float = 0.0
    max_price: float | None = None
    min_usual_price: float = 0.0        # ignore items whose usual price is below this
    discount_pct: float | None = None   # overrides settings.discount_pct
    min_profit: float | None = None     # overrides settings.min_profit


@dataclass
class Settings:
    marketplace: str = "EBAY_GB"
    currency: str = "GBP"
    country: str = "GB"
    scan_interval_s: int = 30
    baseline_interval_h: float = 24
    baseline_window_h: float = 48
    baseline_max_pages: int = 5
    max_query_chars: int = 100
    daily_call_limit: int = 5000
    min_samples: int = 5
    discount_pct: float = 25
    min_profit: float = 15
    resale_fee_pct: float = 13
    resale_postage: float = 4
    suspicious_discount_pct: float = 60
    global_exclude: tuple[str, ...] = ()
    vinted_enabled: bool = True
    vinted_domain: str = "www.vinted.co.uk"
    vinted_interval_s: int = 60
    vinted_baseline_pages: int = 30
    vinted_max_pages_per_check: int = 3
    history_days: int = 7
    detailed_categories: tuple[str, ...] = ("clothes",)  # record each listing title, to sort into products
    export_every_days: float = 7
    github_sync_minutes: float = 15     # save the product list to GitHub this often, if anything new was added
    first_export_after_days: float = 2
    vinted_buy_postage: float = 3.0
    vinted_request_gap_s: float = 3.0
    ebay_auctions: bool = True          # also watch eBay auctions that are about to end
    auction_interval_s: int = 300       # how often to look for auctions ending soon
    auction_window_min: float = 15      # alert on auctions ending within this many minutes
    auction_bid_markup_pct: float = 10  # estimated final price = current bid + this %
    auction_min_bids: int = 1           # ignore auctions with fewer bids (no bids = just the starting price)
    vinted_check_sellers: bool = True   # look at the seller's profile before alerting a Vinted deal
    fake_max_reviews: int = 0           # a seller with this many reviews or fewer...
    fake_max_items: int = 1             # ...and this many listings or fewer is treated as a likely fake
    build_category: str = "builds"      # the category of built PCs (valued by their parts)
    build_min_profit_pct: float = 20    # built PCs: profit must be at least this % of what you pay
    build_min_profit: float = 30        # ...and at least this many £
    build_vinted_postage: float = 20    # Vinted shows no postage: a PC costs about this to deliver
    build_details_per_day: int = 300    # eBay calls a day for reading built-PC descriptions


@dataclass(frozen=True)
class Secrets:
    ebay_client_id: str | None   # None until you have eBay keys: eBay is skipped
    ebay_client_secret: str | None
    db_path: str


def _color(value) -> int:
    if isinstance(value, int):
        return value
    text = str(value or "").strip().lstrip("#")
    return int(text, 16) if re.fullmatch(r"[0-9a-fA-F]{6}", text) else 0x5865F2


def load_watchlist(path: str | Path) -> tuple[Settings, dict[str, Category], list[Item]]:
    data = yaml.safe_load(Path(path).read_text()) or {}

    raw = dict(data.get("settings") or {})
    unknown = set(raw) - {f.name for f in fields(Settings)}
    if unknown:
        raise ValueError(f"Unknown settings in {path}: {', '.join(sorted(unknown))}")
    raw["global_exclude"] = tuple(raw.get("global_exclude") or ())
    if "detailed_categories" in raw:
        raw["detailed_categories"] = tuple(raw["detailed_categories"] or ())
    settings = Settings(**raw)

    categories: dict[str, Category] = {}
    for key, entry in (data.get("categories") or {}).items():
        entry = entry or {}
        key = str(key).strip().lower()
        if not re.fullmatch(r"[a-z0-9_]+", key):
            raise ValueError(f"Category key '{key}' may only use letters, digits and _")
        categories[key] = Category(
            key=key,
            name=str(entry.get("name") or f"{key.title()} Bot"),
            color=_color(entry.get("color")),
            token_env=f"DISCORD_BOT_TOKEN_{key.upper()}",
            vinted_catalog_ids=tuple(int(c) for c in (entry.get("vinted_catalog_ids") or ())),
            vinted_search=(str(entry["vinted_search"]).strip() or None) if entry.get("vinted_search") else None,
            bot_of=str(entry["use_bot_of"]).strip().lower() if entry.get("use_bot_of") else None,
        )

    items: list[Item] = []
    names: set[str] = set()
    for i, entry in enumerate(data.get("items") or [], start=1):
        items.append(_make_item(entry, {}, names, categories, f"item #{i}"))
    for g, group in enumerate(data.get("groups") or [], start=1):
        defaults = {k: v for k, v in group.items() if k not in ("items", "brands", "types")}
        for entry in group.get("items") or []:
            items.append(_make_item(entry, defaults, names, categories, f"group #{g}"))
        brands, types = group.get("brands") or {}, group.get("types") or {}
        for brand, brand_words in brands.items():
            for type_name, type_words in types.items():
                entry = {"name": f"{brand} {type_name}", "query": str(brand_words).split("|")[0],
                         "must": [str(brand_words), str(type_words)]}
                items.append(_make_item(entry, defaults, names, categories, f"group #{g}"))
    if not items:
        raise ValueError("Watchlist has no items")
    return settings, categories, items


_LIST_KEYS = ("exclude",)
_ITEM_KEYS = {"name", "query", "category", "must", "exclude", "min_price", "max_price",
              "min_usual_price", "discount_pct", "min_profit"}


def _make_item(entry, defaults: dict, names: set, categories: dict, where: str) -> Item:
    if isinstance(entry, str):
        entry = {"name": entry}
    merged = {**defaults, **entry}
    for key in _LIST_KEYS:  # lists add up: group excludes + item excludes
        merged[key] = list(defaults.get(key) or []) + list(entry.get(key) or [])
    unknown = set(merged) - _ITEM_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in {where}: {', '.join(sorted(unknown))}")
    name = str(merged.get("name") or merged.get("query") or "").strip()
    if not name:
        raise ValueError(f"An item in {where} has no name")
    if name in names:
        raise ValueError(f"Duplicate item name: {name}")
    names.add(name)
    category = str(merged.get("category") or "").strip().lower()
    if category not in categories:
        raise ValueError(f"Item '{name}' has unknown category '{category}'")
    query = str(merged.get("query") or name).strip().lower()

    def num(key):
        return float(merged[key]) if merged.get(key) is not None else None

    return Item(
        name=name,
        query=query,
        category=category,
        must=tuple(str(m) for m in (entry.get("must") or str(entry.get("query") or name).split())),
        exclude=tuple(str(x) for x in merged["exclude"]),
        min_price=num("min_price") or 0.0,
        max_price=num("max_price"),
        min_usual_price=num("min_usual_price") or 0.0,
        discount_pct=num("discount_pct"),
        min_profit=num("min_profit"),
    )


def load_wanted(path: str | Path, categories: dict[str, Category]) -> list[Item]:
    """Things you want for yourself (watchlist.yaml 'wanted:'): a phone notification whenever one is listed
    at or under max_price (postage included), whether or not it would make a profit."""
    data = yaml.safe_load(Path(path).read_text()) or {}
    out, names = [], set()
    for i, entry in enumerate(data.get("wanted") or [], start=1):
        item = _make_item(entry, {}, names, categories, f"wanted #{i}")
        if item.max_price is None:
            raise ValueError(f"Wanted '{item.name}' needs a max_price")
        out.append(item)
    return out


def discord_from_env(categories: dict[str, Category]):
    """Returns ({category key: DM}, DM for the weekly product list or None).
    DISCORD_USER_ID is who gets the DMs. Each category uses DISCORD_BOT_TOKEN_<CATEGORY>, or DISCORD_BOT_TOKEN
    if it has no bot of its own; the product list uses DISCORD_BOT_TOKEN_PRODUCTS, or DISCORD_BOT_TOKEN."""
    from .alerts import DM
    user = os.environ.get("DISCORD_USER_ID", "").strip()
    if not user:
        return {}, None
    fallback = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    dms = {}
    for key, cat in categories.items():
        token = os.environ.get(cat.token_env, "").strip()
        if not token and cat.bot_of in categories:
            token = os.environ.get(categories[cat.bot_of].token_env, "").strip()
        token = token or fallback
        if token:
            dms[key] = DM(token, user)
    products_token = os.environ.get("DISCORD_BOT_TOKEN_PRODUCTS", "").strip() or fallback
    return dms, (DM(products_token, user) if products_token else None)


def load_secrets() -> Secrets:
    cid = os.environ.get("EBAY_CLIENT_ID", "").strip() or None
    secret = os.environ.get("EBAY_CLIENT_SECRET", "").strip() or None
    if not (cid and secret):
        cid = secret = None
    return Secrets(cid, secret, os.environ.get("DB_PATH", "data/bot.db"))
