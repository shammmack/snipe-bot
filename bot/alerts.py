"""Sends deals to you as Discord DMs. Each category can have its own Discord bot (its own DM chat),
or all categories can share one bot."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass

import requests

from .config import Category
from .deals import Deal

log = logging.getLogger(__name__)


SITE_NAMES = {"ebay": "eBay", "vinted": "Vinted"}


def site_name(source: str) -> str:
    return SITE_NAMES.get(source, source.title())


def price_breakdown(l) -> str:
    parts = []
    if l.fee:
        parts.append(f"£{l.fee:.2f} buyer fee")
    if l.postage:
        parts.append(f"{'~' if l.postage_estimated else ''}£{l.postage:.2f} postage")
    return f"£{l.price:.2f}" + (f" (£{l.item_price:.2f} + " + " + ".join(parts) + ")" if parts else "")


def build_message(deal: Deal, category: Category) -> dict:
    l = deal.listing
    site = site_name(l.source)
    fields = [
        {"name": "You pay", "value": price_breakdown(l), "inline": True},
        {"name": f"Sell price ({l.condition_group})",
         "value": f"£{deal.median:.2f} (estimate)" if deal.price_from == "estimate"
                  else f"£{deal.median:.2f} (usual on {site}, {deal.samples} listings)", "inline": True},
        {"name": "Est. profit", "value": f"£{deal.est_profit:.2f} ({deal.discount_pct:.0f}% under)", "inline": True},
        {"name": "Product", "value": deal.product or deal.item.name, "inline": True},
    ]
    for other, median in deal.elsewhere.items():
        fields.append({"name": f"Usual {l.condition_group} on {site_name(other)}", "value": f"£{median:.2f}", "inline": True})
    details = " · ".join(x for x in (l.brand, l.condition or l.condition_group.title()) if x)
    if details:
        fields.append({"name": "Details", "value": details, "inline": True})
    embed = {"title": l.title[:256], "url": l.url, "color": category.color, "fields": fields,
             "footer": {"text": site}}
    if deal.suspicious:
        embed["description"] = "⚠️ Unusually cheap: check photos, seller feedback and description before buying."
    if l.image:
        embed["thumbnail"] = {"url": l.image}
    return {"embeds": [embed]}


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
