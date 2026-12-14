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
    webhook_env: str   # env var holding this category's Discord webhook URL
    vinted_catalog_ids: tuple[int, ...] = ()  # Vinted categories to watch for this category's items
    vinted_search: str | None = None          # optional words to narrow the Vinted category search


@dataclass(frozen=True)
class Item:
    name: str
    query: str
    category: str
    must: tuple[str, ...]          # every one of these must appear in the title
    exclude: tuple[str, ...] = ()  # none of these may appear in the title
    min_price: float = 0.0
    max_price: float | None = None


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
    vinted_baseline_pages: int = 5
    vinted_buy_postage: float = 3.0
    vinted_request_gap_s: float = 3.0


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
            webhook_env=f"DISCORD_WEBHOOK_{key.upper()}",
            vinted_catalog_ids=tuple(int(c) for c in (entry.get("vinted_catalog_ids") or ())),
            vinted_search=(str(entry["vinted_search"]).strip() or None) if entry.get("vinted_search") else None,
        )

    items: list[Item] = []
    names: set[str] = set()
    for i, entry in enumerate(data.get("items") or [], start=1):
        query = str(entry.get("query", "")).strip()
        if not query:
            raise ValueError(f"Item #{i} has no query")
        name = str(entry.get("name") or query)
        if name in names:
            raise ValueError(f"Duplicate item name: {name}")
        names.add(name)
        category = str(entry.get("category") or "").strip().lower()
        if category not in categories:
            raise ValueError(f"Item '{name}' has unknown category '{category}'")
        max_price = entry.get("max_price")
        items.append(Item(
            name=name,
            query=query,
            category=category,
            must=tuple(entry.get("must") or query.split()),
            exclude=tuple(entry.get("exclude") or ()),
            min_price=float(entry.get("min_price") or 0),
            max_price=float(max_price) if max_price is not None else None,
        ))
    if not items:
        raise ValueError("Watchlist has no items")
    return settings, categories, items


def webhooks_from_env(categories: dict[str, Category]) -> dict[str, str]:
    """Maps category key -> webhook URL. DISCORD_WEBHOOK_URL is the fallback for any category without its own."""
    fallback = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    out = {}
    for key, cat in categories.items():
        url = os.environ.get(cat.webhook_env, "").strip() or fallback
        if url:
            out[key] = url
    return out


def load_secrets() -> Secrets:
    cid = os.environ.get("EBAY_CLIENT_ID", "").strip() or None
    secret = os.environ.get("EBAY_CLIENT_SECRET", "").strip() or None
    if not (cid and secret):
        cid = secret = None
    return Secrets(cid, secret, os.environ.get("DB_PATH", "data/bot.db"))
