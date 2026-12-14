"""Posts deals to Discord: each category goes to its own webhook, under its own bot name."""
from __future__ import annotations

import logging
import time

import requests

from .config import Category
from .deals import Deal

log = logging.getLogger(__name__)


def build_message(deal: Deal, category: Category) -> dict:
    l = deal.listing
    fields = [
        {"name": "Price", "value": f"£{l.price:.2f}" + (f" (incl. £{l.postage:.2f} postage)" if l.postage else ""), "inline": True},
        {"name": "Usual price", "value": f"£{deal.median:.2f} ({deal.samples} listings)", "inline": True},
        {"name": "Est. profit", "value": f"£{deal.est_profit:.2f} ({deal.discount_pct:.0f}% under)", "inline": True},
        {"name": "Item", "value": deal.item.name, "inline": True},
        {"name": "Site", "value": l.source.title(), "inline": True},
    ]
    if l.condition:
        fields.append({"name": "Condition", "value": l.condition, "inline": True})
    embed = {"title": l.title[:256], "url": l.url, "color": category.color, "fields": fields}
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
        log.info("[%s] DEAL £%.2f (usual £%.2f, ~£%.2f profit): %s %s", category.name, deal.listing.price,
                 deal.median, deal.est_profit, deal.listing.title, deal.listing.url)
        url = self.webhooks.get(category.key)
        if url:
            self.post(url, build_message(deal, category))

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
