"""Sends deals to you as Discord DMs. Each category can have its own Discord bot (its own DM chat),
or all categories can share one bot."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote_plus

import requests

from .config import Category
from .deals import Deal

log = logging.getLogger(__name__)


def _auction_tag(l) -> str:
    if l.auction_bid is None:
        return ""
    return "🔨 AUCTION ENDING: " if l.source == "ebay_auction" else "🆕 NEW AUCTION: "


SITE_NAMES = {"ebay": "eBay", "ebay_auction": "eBay", "vinted": "Vinted"}


def site_name(source: str) -> str:
    return SITE_NAMES.get(source, source.title())


def price_breakdown(l) -> str:
    parts = []
    if l.fee:
        parts.append(f"£{l.fee:.2f} buyer fee")
    if l.postage:
        parts.append(f"{'~' if l.postage_estimated else ''}£{l.postage:.2f} postage")
    return f"£{l.price:.2f}" + (f" (£{l.item_price:.2f} + " + " + ".join(parts) + ")" if parts else "")


MARKETS = {"ebay": "eBay UK", "ebay_auction": "eBay UK (auction)", "vinted": "Vinted UK"}
_TIERS = ("Mid-range", "Top version", "Fast", "Slow", "6000MHz+", "3000-3200MHz")


def _unix(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def search_words(deal: Deal) -> str:
    """What to search for on eBay Sold / Vinted: the product (e.g. 'Moncler Maya Jacket'), or the
    watchlist item when the product is just a price tier (e.g. 'RTX 5080 Top version' -> 'RTX 5080')."""
    if deal.product and not any(t in deal.product for t in _TIERS):
        return deal.product
    return deal.item.name


def buttons(deal: Deal) -> list[dict]:
    l, q = deal.listing, quote_plus(search_words(deal))
    buy = "🔨 Bid on eBay" if l.auction_bid is not None else f"⚡ Buy on {site_name(l.source)}"
    links = [(buy, l.url),
             ("eBay Sold", f"https://www.ebay.co.uk/sch/i.html?_nkw={q}&LH_Sold=1&LH_Complete=1"),
             ("Vinted", f"https://www.vinted.co.uk/catalog?search_text={q}&order=newest_first")]
    if l.seller_url:
        links.append(("Seller", l.seller_url))
    return [{"type": 1, "components": [{"type": 2, "style": 5, "label": label, "url": url}
                                       for label, url in links if url]}]


def build_message(deal: Deal, category: Category, now: float | None = None) -> dict:
    l = deal.listing
    now = int(now if now is not None else time.time())
    listed = _unix(l.listed_at)
    if l.source == "vinted":
        who = "Business seller" if l.business else "Private seller" if l.business is False else "Seller"
        author = " · ".join(x for x in (who, l.seller, l.seller_rating) if x) + (f" · ❤️ {l.likes}" if l.likes else "")
    else:
        author = " · ".join(x for x in (l.seller, l.seller_rating) if x) or site_name(l.source)
    sell = f"£{deal.median:.2f}" + ("" if deal.price_from == "estimate" else f" (usual, {deal.samples} listings)")
    postage = "Free" if not l.postage else f"{'~' if l.postage_estimated else ''}£{l.postage:.2f}"
    ends = _unix(l.ends_at)
    if l.auction_bid is not None:
        bids = f"{l.bids} bid{'s' if l.bids != 1 else ''}" if l.bids is not None else "bids"
        when = ("⏰ Ends", f"<t:{ends}:R>" if ends else "soon")
        pct = f"+{(l.item_price / l.auction_bid - 1) * 100:.0f}%" if l.auction_bid else ""
        post = f" + £{l.postage:.2f} post" if l.postage else ""
        pay = ("💰 Est. final price", f"£{l.price:.2f}\n(bid £{l.auction_bid:.2f} {pct}{post}, {bids})")
    else:
        when = ("⏳ Listed" if listed else "⏳ Found", f"<t:{listed or now}:R>")
        pay = ("💰 You pay", f"£{l.price:.2f}" + (f"\n(£{l.item_price:.2f} + £{l.fee:.2f} fee)" if l.fee else ""))
    fields = [
        when,
        ("🏷️ Product", deal.product or deal.item.name),
        ("💎 Condition", l.condition or l.condition_group.title()),
        pay,
        (f"📈 Sell price ({l.condition_group})", sell) if not deal.parts else ("📈 Parts value", f"£{deal.median:.2f}"),
        ("🤑 Est. profit", f"£{deal.est_profit:.2f}\n({deal.discount_pct:.0f}% under)") if not deal.parts else
        ("🤑 Est. profit", f"£{deal.est_profit:.2f}\n({deal.est_profit / l.price * 100:.0f}% profit)"),
        ("🚚 Postage", postage),
        ("🏢 Brand" if l.brand else "📍 Location", l.brand or l.location or "–"),
        ("🌍 Market", MARKETS.get(l.source, site_name(l.source))),
    ]
    for other, median in deal.elsewhere.items():
        fields.append((f"🔁 Usual on {site_name(other)}", f"£{median:.2f}"))
    if deal.parts:
        fields.append(("🧩 Parts (used, sold separately)", "\n".join(f"{p.label} · £{p.value:.0f}" for p in deal.parts)))
    embed = {
        "author": {"name": author[:256]},
        "title": (_auction_tag(l) + l.title)[:256], "url": l.url,
        "color": category.color,
        "fields": [{"name": n, "value": str(v)[:1024], "inline": not n.startswith("🧩")} for n, v in fields],
        "footer": {"text": category.name},
        "timestamp": datetime.fromtimestamp(now, timezone.utc).isoformat(),
    }
    notes = []
    if l.auction_bid is not None:
        notes.append("🔨 Auction ending soon: bids usually jump at the end, so set your own maximum bid."
                     if l.source == "ebay_auction" else
                     "🆕 Auction just started: the price will rise as people bid. Watch it and set your own "
                     "maximum bid. You'll get another alert near the end if it's still a good deal.")
    if deal.parts:
        notes.append("🖥️ Built PC: profit is after ~£4 postage to resell each part. "
                     + ("Specs read from the description." if deal.description_read
                        else "Specs from the title only: check the description.")
                     + ("" if any(p.kind == "CPU" for p in deal.parts) else " CPU not recognised (counted as £0)."))
    if deal.suspicious:
        notes.append("⚠️ Unusually cheap: check photos, seller feedback and description before buying.")
    if notes:
        embed["description"] = "\n".join(notes)
    photos = list(dict.fromkeys(l.images or ((l.image,) if l.image else ())))[:4]
    embeds = [embed]
    if photos:  # Discord shows up to 4 embeds with the same link as one photo grid
        embed["image"] = {"url": photos[0]}
        embeds += [{"url": l.url, "image": {"url": u}} for u in photos[1:]]
    return {"embeds": embeds, "components": buttons(deal)}


API = "https://discord.com/api/v10"


@dataclass(frozen=True)
class DM:
    """Who sends (a bot's token) and who receives (your Discord user id)."""
    token: str
    user_id: str


class Discord:
    """The few Discord API calls needed to DM someone as a bot."""

    def __init__(self, session=None, sleep=time.sleep):
        self.session = session or requests.Session()
        self.sleep = sleep
        self._channels: dict[DM, str] = {}

    def _request(self, dm: DM, path: str, **kwargs):
        headers = {"Authorization": f"Bot {dm.token}"}
        for _ in range(3):
            try:
                r = self.session.post(f"{API}{path}", headers=headers, timeout=60, **kwargs)
            except requests.RequestException as e:
                log.warning("Discord request failed: %s", e)
                return None
            if r.status_code == 429:  # rate limited: wait as told, then retry
                try:
                    wait = float(r.json().get("retry_after", 1))
                except ValueError:
                    wait = 1.0
                self.sleep(min(wait, 10))
                continue
            if r.status_code == 401:
                log.warning("Discord says the bot token is wrong (check the DISCORD_BOT_TOKEN variables)")
            elif r.status_code == 403 or (r.status_code == 400 and "50007" in r.text):
                log.warning("Discord won't let the bot DM you: the bot must be in a server you're in, "
                            "and that server must allow DMs from members (%s)", r.text[:150])
            elif r.status_code >= 400:
                log.warning("Discord rejected the request (%s): %s", r.status_code, r.text[:200])
            return r
        return None

    def channel(self, dm: DM) -> str | None:
        if dm not in self._channels:
            r = self._request(dm, "/users/@me/channels", json={"recipient_id": dm.user_id})
            if r is None or r.status_code >= 400:
                return None
            self._channels[dm] = r.json()["id"]
        return self._channels[dm]

    def send(self, dm: DM, payload: dict, file: tuple[str, bytes] | None = None) -> bool:
        channel = self.channel(dm)
        if channel is None:
            return False
        if file:
            r = self._request(dm, f"/channels/{channel}/messages", data={"payload_json": json.dumps(payload)},
                              files={"files[0]": file})
        else:
            r = self._request(dm, f"/channels/{channel}/messages", json=payload)
        return r is not None and r.status_code < 400


class Alerter:
    def __init__(self, categories: dict[str, Category], dms: dict[str, DM], products_dm: DM | None = None,
                 discord: Discord | None = None):
        self.categories, self.dms, self.products_dm = categories, dms, products_dm
        self.discord = discord or Discord()

    def send(self, deal: Deal) -> None:
        category = self.categories[deal.item.category]
        log.info("[%s] %s DEAL £%.2f (usual £%.2f, ~£%.2f profit): %s %s", category.name, site_name(deal.listing.source),
                 deal.listing.price, deal.median, deal.est_profit, deal.listing.title, deal.listing.url)
        dm = self.dms.get(category.key)
        if dm:
            self.discord.send(dm, build_message(deal, category))

    def send_file(self, filename: str, data: bytes, message: str) -> bool:
        if not self.products_dm:
            return False
        return self.discord.send(self.products_dm, {"content": message}, (filename, data))
