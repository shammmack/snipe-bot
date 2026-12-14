"""Posts deals to Discord: each category goes to its own webhook, under its own bot name."""
from __future__ import annotations

import logging
import time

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
    return {"username": category.name, "embeds": [embed]}


class Alerter:
    def __init__(self, categories: dict[str, Category], webhooks: dict[str, str], session=None):
        self.categories, self.webhooks = categories, webhooks
        self.session = session or requests.Session()

    def send(self, deal: Deal) -> None:
        category = self.categories[deal.item.category]
        log.info("[%s] %s DEAL £%.2f (usual £%.2f, ~£%.2f profit): %s %s", category.name, site_name(deal.listing.source),
                 deal.listing.price, deal.median, deal.est_profit, deal.listing.title, deal.listing.url)
        url = self.webhooks.get(category.key)
        if url:
            self.post(url, build_message(deal, category))

    def post_file(self, url: str, filename: str, data: bytes, message: str, username: str = "Product List") -> bool:
        """Posts a file (e.g. the weekly product list) to a Discord webhook."""
        import json as _json
        try:
            r = self.session.post(url, data={"payload_json": _json.dumps({"username": username, "content": message})},
                                  files={"files[0]": (filename, data)}, timeout=60)
        except requests.RequestException as e:
            log.warning("Discord file upload failed: %s", e)
            return False
        if r.status_code >= 400:
            log.warning("Discord rejected the file (%s): %s", r.status_code, r.text[:200])
            return False
        return True

    def post(self, url: str, payload: dict) -> bool:
        for _ in range(3):
            try:
                r = self.session.post(url, json=payload, timeout=15)
            except requests.RequestException as e:
                log.warning("Discord post failed: %s", e)
                return False
            if r.status_code == 429:  # Discord rate limit: wait as told, then retry
                try:
                    wait = float(r.json().get("retry_after", 1))
                except ValueError:
                    wait = 1.0
                time.sleep(min(wait, 10))
                continue
            if r.status_code >= 400:
                log.warning("Discord rejected the message (%s): %s", r.status_code, r.text[:200])
                return False
            return True
        return False
