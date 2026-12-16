"""eBay Browse API client (official API: https://developer.ebay.com/api-docs/buy/browse/overview.html)."""
from __future__ import annotations

import base64
import html
import logging
import re
import time
from urllib.parse import quote
from datetime import datetime, timedelta, timezone

import requests

from .models import FAULTY, NEW, USED, Listing, RateLimited, SourceError

log = logging.getLogger(__name__)

TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
ITEM_URL = "https://api.ebay.com/buy/browse/v1/item/"
SCOPE = "https://api.ebay.com/oauth/api_scope"
PAGE_SIZE = 200


class EbayError(SourceError):
    pass


def build_queries(queries: list[str], max_chars: int) -> list[str]:
    """Packs every watchlist query into as few eBay 'OR' searches as fit: (rtx 3060, ps5, ...)."""
    def render(parts):
        return parts[0] if len(parts) == 1 else "(" + ", ".join(parts) + ")"

    groups, current = [], []
    for q in dict.fromkeys(q.replace(",", " ").strip() for q in queries):
        if not q:
            continue
        if current and len(render(current + [q])) > max_chars:
            groups.append(render(current))
            current = [q]
        else:
            current.append(q)
    if current:
        groups.append(render(current))
    return groups


# eBay's own categories decide which of our categories a listing can be in, so a laptop with a
# "512GB SSD" isn't taken for an SSD, or a women's coat for a men's jacket.
CATEGORY_RULES = (
    ("pc", ("computer components & parts", "drives, storage & blank media", "solid state drives",
            "memory (ram)", "graphics/video cards", "cpus/processors")),
    ("consoles", ("video game consoles", "consoles")),
    ("clothes", ("men's clothing",)),
    ("builds", ("pc desktops & all-in-one computers", "desktops & all-in-ones", "pc desktops & all-in-ones")),
)
OTHER = "other"  # an eBay category we don't watch: matches no item


def our_category(summary: dict) -> str | None:
    names = {str(c.get("categoryName", "")).strip().lower() for c in summary.get("categories") or []
             if isinstance(c, dict)}
    if not names:
        return None  # eBay didn't say: match on the title alone
    for key, wanted in CATEGORY_RULES:
        if names & set(wanted):
            return key
    return OTHER


def condition_group(condition_id, label: str | None) -> str:
    """eBay condition ids: 1000 New, 1500 New other, 1750 New with defects, 2000-2750 Refurbished,
    3000-6000 Used, 7000 For parts or not working. Only 1000 (brand new) counts as new."""
    try:
        cid = int(condition_id)
    except (TypeError, ValueError):
        cid = None
    text = (label or "").lower()
    if cid == 7000 or "for parts" in text or "not working" in text:
        return FAULTY
    if cid == 1000 or (cid is None and (text in ("new", "brand new") or text.startswith("new with tags"))):
        return NEW  # sealed/brand new only: "new other" / open box sells as used
    return USED


def parse_listing(summary: dict, currency: str, bid_markup_pct: float = 10) -> Listing | None:
    """For an auction, the price is the estimated final price: the current bid + bid_markup_pct.
    An auction that also has Buy It Now is priced at the Buy It Now price (that's what you can pay now)."""
    options = summary.get("buyingOptions") or []
    auction = ("AUCTION" in options and bool(summary.get("currentBidPrice"))
               and not ("FIXED_PRICE" in options and summary.get("price")))
    price = (summary.get("currentBidPrice") if auction else summary.get("price")) or {}
    if price.get("currency") != currency or "itemId" not in summary:
        return None
    try:
        item_price = float(price["value"])
    except (KeyError, TypeError, ValueError):
        return None
    bid = None
    if auction:
        bid, item_price = item_price, round(item_price * (1 + bid_markup_pct / 100), 2)
    postage = 0.0
    for option in summary.get("shippingOptions") or []:
        cost = option.get("shippingCost") or {}
        try:
            postage = float(cost["value"])
            break
        except (KeyError, TypeError, ValueError):
            continue
    seller = summary.get("seller") or {}
    rating = None
    if seller.get("feedbackPercentage"):
        rating = f"{seller['feedbackPercentage']}%"
        if seller.get("feedbackScore") is not None:
            rating += f" ({int(seller['feedbackScore']):,})"
    image = (summary.get("image") or {}).get("imageUrl")
    images = tuple(u for u in [image] + [(i or {}).get("imageUrl") for i in summary.get("additionalImages") or []] if u)[:4]
    loc = summary.get("itemLocation") or {}
    location = " ".join(x for x in (loc.get("city"), loc.get("postalCode")) if x) or None
    return Listing(
        source="ebay",
        id=str(summary["itemId"]),
        title=summary.get("title", ""),
        price=round(item_price + postage, 2),
        item_price=item_price,
        postage=postage,
        url=summary.get("itemWebUrl", ""),
        image=image,
        images=images,
        seller=seller.get("username"),
        seller_rating=rating,
        seller_url=f"https://www.ebay.co.uk/usr/{seller['username']}" if seller.get("username") else None,
        listed_at=summary.get("itemCreationDate") or summary.get("itemOriginDate"),
        location=location,
        condition=summary.get("condition"),
        condition_group=condition_group(summary.get("conditionId"), summary.get("condition")),
        category=our_category(summary),
        auction_bid=bid,
        bids=int(summary.get("bidCount") or 0) if auction else None,
        ends_at=summary.get("itemEndDate") if auction else None,
    )


def item_text(item: dict) -> str:
    """Item specifics ("Graphics Processing Type: NVIDIA GeForce RTX 4070") plus the description, as text."""
    specifics = [f"{a.get('name')}: {a.get('value')}" for a in item.get("localizedAspects") or [] if isinstance(a, dict)]
    desc = item.get("description") or item.get("shortDescription") or ""
    desc = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", desc)
    desc = html.unescape(re.sub(r"<[^>]+>", " ", desc))
    return "\n".join(specifics + [desc])


class DailyCap:
    """Counts calls per day (UTC) and says when the day's allowance is used up."""

    def __init__(self, per_day: int, today=lambda: time.strftime("%Y-%m-%d", time.gmtime())):
        self.per_day, self.today, self.day, self.used = per_day, today, None, 0

    def take(self) -> bool:
        if self.day != self.today():
            self.day, self.used = self.today(), 0
        if self.used >= self.per_day:
            return False
        self.used += 1
        return True


class EbayClient:
    def __init__(self, client_id, client_secret, *, marketplace="EBAY_GB", country="GB",
                 currency="GBP", session=None, timeout=20, bid_markup_pct: float = 10):
        self.client_id, self.client_secret = client_id, client_secret
        self.marketplace, self.country, self.currency = marketplace, country, currency
        self.session = session or requests.Session()
        self.timeout = timeout
        self.bid_markup_pct = bid_markup_pct
        self.calls = 0
        self._token: str | None = None
        self._token_expiry = 0.0

    def _get_token(self) -> str:
        if self._token and time.time() < self._token_expiry - 120:
            return self._token
        auth = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        r = self.session.post(
            TOKEN_URL,
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "client_credentials", "scope": SCOPE},
            timeout=self.timeout)
        if r.status_code != 200:
            raise EbayError(f"eBay login failed ({r.status_code}): {r.text[:300]}")
        body = r.json()
        self._token = body["access_token"]
        self._token_expiry = time.time() + int(body.get("expires_in", 7200))
        return self._token

    def _filter(self, since: datetime | None) -> str:
        parts = ["buyingOptions:{FIXED_PRICE|BEST_OFFER}",  # auctions only via EbayAuctionSource (ending soon)
                 f"itemLocationCountry:{self.country}",
                 f"priceCurrency:{self.currency}"]
        if since:
            parts.append(f"itemStartDate:[{since.strftime('%Y-%m-%dT%H:%M:%S.000Z')}..]")
        return ",".join(parts)

    def search(self, q: str, *, since: datetime | None = None, offset: int = 0) -> tuple[list[Listing], bool]:
        """Newest listings first. Returns (listings, has_more_pages)."""
        return self._search({"q": q, "sort": "newlyListed", "limit": PAGE_SIZE, "offset": offset,
                             "filter": self._filter(since)})

    def search_ending(self, q: str, before: datetime, offset: int = 0) -> tuple[list[Listing], bool]:
        """Auctions ending soonest first, only those ending before `before`."""
        flt = ",".join(["buyingOptions:{AUCTION}", f"itemLocationCountry:{self.country}",
                        f"priceCurrency:{self.currency}",
                        f"itemEndDate:[..{before.strftime('%Y-%m-%dT%H:%M:%S.000Z')}]"])
        return self._search({"q": q, "sort": "endingSoonest", "limit": PAGE_SIZE, "offset": offset, "filter": flt})

    def describe(self, item_id: str) -> str | None:
        """The listing's item specifics and description as plain text (one extra eBay call)."""
        for attempt in range(2):
            r = self.session.get(ITEM_URL + quote(item_id, safe=""), timeout=self.timeout,
                                 headers={"Authorization": f"Bearer {self._get_token()}",
                                          "X-EBAY-C-MARKETPLACE-ID": self.marketplace})
            self.calls += 1
            if r.status_code == 401 and attempt == 0:
                self._token = None
                continue
            break
        if r.status_code == 429:
            raise RateLimited("eBay")
        if r.status_code >= 400:
            log.warning("eBay item details failed (%s) for %s", r.status_code, item_id)
            return None
        return item_text(r.json())

    def _search(self, params: dict) -> tuple[list[Listing], bool]:
        for attempt in range(2):
            r = self.session.get(
                SEARCH_URL, params=params, timeout=self.timeout,
                headers={"Authorization": f"Bearer {self._get_token()}",
                         "X-EBAY-C-MARKETPLACE-ID": self.marketplace})
            self.calls += 1
            if r.status_code == 401 and attempt == 0:
                self._token = None  # token expired early; log in again once
                continue
            break
        if r.status_code == 429:
            retry = r.headers.get("Retry-After")
            raise RateLimited("eBay", float(retry) if retry and retry.isdigit() else None)
        if r.status_code >= 400:
            raise EbayError(f"eBay search failed ({r.status_code}): {r.text[:300]}")
        body = r.json()
        listings = [l for s in body.get("itemSummaries") or []
                    if (l := parse_listing(s, self.currency, self.bid_markup_pct))]
        return listings, bool(body.get("next"))

    def search_recent(self, q: str, since: datetime, max_pages: int) -> list[Listing]:
        out: list[Listing] = []
        for page in range(max_pages):
            listings, more = self.search(q, since=since, offset=page * PAGE_SIZE)
            out.extend(listings)
            if not more:
                break
        return out


class EbaySource:
    """One combined search per check; the baseline pages through the last N hours."""
    name = "ebay"

    def __init__(self, client: EbayClient, queries: list[str], interval_s: int, baseline_pages: int):
        self.client, self.queries, self.interval_s, self.baseline_pages = client, queries, interval_s, baseline_pages

    def scan(self) -> list[Listing]:
        out: list[Listing] = []
        for q in self.queries:
            out.extend(self.client.search(q)[0])
        return [l for l in out if l.auction_bid is None]  # only ending-soon auctions are wanted

    def describe(self, listing: Listing) -> str | None:
        return self.client.describe(listing.id)

    def baseline(self, since: datetime) -> list[Listing]:
        out: list[Listing] = []
        for q in self.queries:
            out.extend(self.client.search_recent(q, since, self.baseline_pages))
        return out


class EbayAuctionSource:
    """eBay auctions about to end. A current bid isn't a real price, so these never go into the usual
    prices: they're compared with the product's sell price or eBay's usual price."""
    name = "ebay_auction"
    price_source = "ebay"    # whose usual prices to compare with
    record_prices = False    # don't add auction bids to the price history or product list

    def __init__(self, client: EbayClient, queries: list[str], interval_s: int, window_min: float,
                 min_bids: int = 1, now=None, max_pages: int = 2):
        self.client, self.queries, self.interval_s = client, queries, interval_s
        self.window_min, self.min_bids, self.max_pages = window_min, min_bids, max_pages
        self.now = now or (lambda: datetime.now(timezone.utc))

    def scan(self) -> list[Listing]:
        before = self.now() + timedelta(minutes=self.window_min)
        out: list[Listing] = []
        for q in self.queries:
            for page in range(self.max_pages):
                listings, more = self.client.search_ending(q, before, offset=page * PAGE_SIZE)
                out.extend(listings)
                if not more:
                    break
        keep = [l for l in out if l.auction_bid is not None and (l.bids or 0) >= self.min_bids]
        log.info("[ebay_auction] %d auctions ending in the next %g min, %d with %d+ bids",
                 len(out), self.window_min, len(keep), self.min_bids)
        return keep

    def baseline(self, since) -> list[Listing]:
        return []

    def describe(self, listing: Listing) -> str | None:
        return self.client.describe(listing.id)
