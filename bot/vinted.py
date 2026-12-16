"""Vinted: reads the newest listings from a category's search page.

Vinted has no public API. Its website builds search results into the page as data
(Next.js "flight" chunks), so we load the same page a browser does and read that data.
If Vinted changes its site, parse_catalog_page raises VintedError("layout changed").
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, replace

import requests

from .models import FAULTY, NEW, USED, Listing, RateLimited, SourceError

log = logging.getLogger(__name__)

_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')
_ITEMS_MARKER = '"items":{"items":'
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-GB,en;q=0.9",
}


class VintedError(SourceError):
    pass


@dataclass(frozen=True)
class Feed:
    """One Vinted search page to watch: newest listings in these categories (optionally narrowed by search words)."""
    catalog_ids: tuple[int, ...]
    search_text: str | None = None
    category: str | None = None  # the watchlist category this feed is for

    def params(self, page: int = 1) -> list[tuple[str, str]]:
        params = [("catalog[]", str(c)) for c in self.catalog_ids]
        if self.search_text:
            params.append(("search_text", self.search_text))
        params.append(("order", "newest_first"))
        if page > 1:
            params.append(("page", str(page)))
        return params


def condition_group(label: str | None) -> str:
    """Vinted conditions: New with tags / New without tags / Very good / Good / Satisfactory.
    Only 'New with tags' counts as new: 'new without tags' is usually opened or tried, and sells as used."""
    text = (label or "").lower()
    if text.startswith("new with tags"):
        return NEW
    if any(w in text for w in ("not fully functional", "for parts", "faulty", "damaged")):
        return FAULTY
    return USED


def _money(obj) -> float | None:
    try:
        return float(obj["amount"]) if obj and obj.get("currencyCode") == "GBP" else None
    except (KeyError, TypeError, ValueError):
        return None


def _flight(html: str) -> str:
    return "".join(json.loads(c) for c in _CHUNK.findall(html))


@dataclass(frozen=True)
class Seller:
    login: str | None
    reviews: int      # feedback count
    items: int        # listings for sale right now
    sold: int = 0


def parse_member_page(html: str, user_id: str) -> Seller | None:
    """Reads a seller's review count and number of listings from their profile page."""
    flight = _flight(html)
    m = re.search(r'\{"id":%s,"(?:anon_id|login)"' % re.escape(str(user_id)), flight)
    if not m:
        return None
    try:
        user, _ = json.JSONDecoder().raw_decode(flight, m.start())
        return Seller(user.get("login"), int(user.get("feedback_count") or 0), int(user.get("item_count") or 0),
                      int(user.get("given_item_count") or 0))
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def parse_item_description(html: str) -> str | None:
    m = re.search(r'"description":"((?:[^"\\]|\\.)*)"', _flight(html))
    return json.loads(f'"{m.group(1)}"') if m else None


def parse_catalog_page(html: str, domain: str, buy_postage: float, category: str | None = None) -> list[Listing]:
    flight = _flight(html)
    start = flight.find(_ITEMS_MARKER)
    if start < 0:
        raise VintedError("Vinted page layout changed: no listings found in the page data")
    try:
        items, _ = json.JSONDecoder().raw_decode(flight, start + len(_ITEMS_MARKER))
    except json.JSONDecodeError as e:
        raise VintedError(f"Vinted page layout changed: {e}") from e

    out = []
    for entry in items:
        p = (entry or {}).get("productItem") or {}
        price, total = _money(p.get("price")), _money(p.get("totalItemPrice"))
        if not p.get("id") or price is None or total is None:
            continue
        box = p.get("itemBox") or {}
        user = p.get("user") if isinstance(p.get("user"), dict) else {}
        out.append(Listing(
            source="vinted",
            id=str(p["id"]),
            title=p.get("title") or "",
            price=round(total + buy_postage, 2),
            item_price=price,
            postage=buy_postage,
            postage_estimated=True,
            fee=round(total - price, 2),
            url=f"https://{domain}{p.get('url', '')}",
            image=p.get("thumbnailUrl"),
            images=tuple(ph["url"] for ph in (p.get("photos") or []) if isinstance(ph, dict) and ph.get("url"))[:4],
            seller_url=f"https://{domain}/member/{user['id']}" if user.get("id") else None,
            business=user.get("isBusiness") if isinstance(user.get("isBusiness"), bool) else None,
            likes=p.get("favouriteCount") if isinstance(p.get("favouriteCount"), int) else None,
            brand=box.get("firstLine") or None,
            condition=box.get("secondLine") or None,
            condition_group=condition_group(box.get("secondLine")),
            category=category,
        ))
    return out


class VintedClient:
    def __init__(self, domain: str = "www.vinted.co.uk", *, buy_postage: float = 3.0, session=None, timeout: int = 30):
        self.domain, self.buy_postage, self.timeout = domain, buy_postage, timeout
        self.session = session or requests.Session()
        self.session.headers.update(HEADERS)
        self.calls = 0

    def catalog(self, feed: Feed, page: int = 1) -> list[Listing]:
        r = self.session.get(f"https://{self.domain}/catalog", params=feed.params(page), timeout=self.timeout)
        self.calls += 1
        if r.status_code in (403, 429):
            retry = r.headers.get("Retry-After")
            raise RateLimited("Vinted", float(retry) if retry and retry.isdigit() else None)
        if r.status_code >= 400:
            raise VintedError(f"Vinted returned {r.status_code}")
        return parse_catalog_page(r.text, self.domain, self.buy_postage, feed.category)

    def describe(self, url: str) -> str | None:
        r = self.session.get(url, timeout=self.timeout)
        self.calls += 1
        if r.status_code >= 400:
            return None
        return parse_item_description(r.text)

    def seller(self, user_id: str) -> Seller | None:
        r = self.session.get(f"https://{self.domain}/member/{user_id}", timeout=self.timeout)
        self.calls += 1
        if r.status_code >= 400:
            return None
        return parse_member_page(r.text, user_id)


class VintedSource:
    """Each check loads page 1 (newest first) of every feed, pausing between page loads."""
    name = "vinted"

    def __init__(self, client: VintedClient, feeds: list[Feed], interval_s: int, baseline_pages: int,
                 gap_s: float = 3.0, sleep=time.sleep, max_pages_per_check: int = 3,
                 check_sellers: bool = True, fake_max_reviews: int = 0, fake_max_items: int = 1):
        self.client, self.feeds, self.interval_s = client, feeds, interval_s
        self.baseline_pages, self.gap_s, self.sleep = baseline_pages, gap_s, sleep
        self.max_pages_per_check = max_pages_per_check
        self.check_sellers, self.fake_max_reviews, self.fake_max_items = check_sellers, fake_max_reviews, fake_max_items
        self._newest: dict[Feed, int] = {}  # highest listing id seen per feed
        self._loads = 0

    def _load(self, feed: Feed, page: int) -> list[Listing]:
        if self._loads:
            self.sleep(self.gap_s)
        self._loads += 1
        return self.client.catalog(feed, page)

    @staticmethod
    def _top_id(listings) -> int:
        return max((int(l.id) for l in listings if l.id.isdigit()), default=0)

    def scan(self) -> list[Listing]:
        """Page 1 of each feed. If (nearly) every listing on a page is newer than anything seen last time,
        listings may have been missed, so the next page is loaded too (up to max_pages_per_check)."""
        out: list[Listing] = []
        for feed in self.feeds:
            last_top = self._newest.get(feed)
            got: list[Listing] = []
            for page in range(1, self.max_pages_per_check + 1):
                listings = self._load(feed, page)
                got.extend(listings)
                if not listings or last_top is None:
                    break
                newer = sum(1 for l in listings if l.id.isdigit() and int(l.id) > last_top)
                if newer < 0.9 * len(listings):
                    break
                if page == self.max_pages_per_check:
                    log.warning("[vinted] more new listings than %d pages per check for %s; "
                                "some may be missed (check more often or split the category)",
                                self.max_pages_per_check, feed.catalog_ids)
            self._newest[feed] = max(self._newest.get(feed, 0), self._top_id(got))
            out.extend(got)
        return out

    def _pages(self, pages: int) -> list[Listing]:
        out: list[Listing] = []
        for feed in self.feeds:
            for page in range(1, pages + 1):
                listings = self._load(feed, page)
                out.extend(listings)
                if not listings:
                    break
        return out

    def baseline(self, since) -> list[Listing]:
        # Vinted search results carry no listing date, so the baseline is the newest N pages per feed.
        return self._pages(self.baseline_pages)

    def describe(self, listing) -> str | None:
        self.sleep(self.gap_s)
        return self.client.describe(listing.url)

    def vet(self, deal):
        """Before alerting: looks at the seller. Fake listings are usually a new account with no reviews
        and a single listing, so those are skipped. Otherwise the alert shows the seller's reviews."""
        l = deal.listing
        if not self.check_sellers or not l.seller_url:
            return deal
        user_id = l.seller_url.rstrip("/").rsplit("/", 1)[-1]
        try:
            self.sleep(self.gap_s)
            seller = self.client.seller(user_id)
        except Exception as e:  # can't check: alert anyway rather than miss a deal
            log.warning("[vinted] couldn't load the seller's profile (%s); alerting without the check", e)
            return deal
        if seller is None:
            log.warning("[vinted] couldn't read the seller's profile for %s; alerting without the check", l.url)
            return deal
        if seller.reviews <= self.fake_max_reviews and seller.items <= self.fake_max_items:
            log.info("[vinted] skipped a likely fake listing (seller has %d reviews, %d listing(s)): £%.2f %s %s",
                     seller.reviews, seller.items, l.price, l.title, l.url)
            return None
        rating = f"⭐ {seller.reviews:,} review{'s' if seller.reviews != 1 else ''} · {seller.items} listings"
        return replace(deal, listing=replace(l, seller=seller.login, seller_rating=rating))
