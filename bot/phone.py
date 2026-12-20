"""Phone notifications through the free ntfy app (https://ntfy.sh): install it, subscribe to your
topic, and set the same topic name in the NTFY_TOPIC variable. Used for your wanted list."""
from __future__ import annotations

import logging
import os

import requests

from .alerts import MARKETS, site_name
from .config import Item
from .models import Listing

log = logging.getLogger(__name__)


class Phone:
    def __init__(self, topic: str, server: str = "https://ntfy.sh", session=None, timeout: int = 20):
        self.topic, self.server = topic, server.rstrip("/")
        self.session = session or requests.Session()
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> "Phone | None":
        topic = os.environ.get("NTFY_TOPIC", "").strip()
        if not topic:
            return None
        return cls(topic, os.environ.get("NTFY_SERVER", "").strip() or "https://ntfy.sh")

    def send(self, payload: dict) -> bool:
        try:
            r = self.session.post(self.server, json={"topic": self.topic, **payload}, timeout=self.timeout)
        except requests.RequestException as e:
            log.warning("Phone notification failed: %s", e)
            return False
        if r.status_code >= 400:
            log.warning("Phone notification failed (%s): %s", r.status_code, r.text[:200])
            return False
        return True

    def wanted(self, listing: Listing, item: Item) -> bool:
        return self.send(wanted_payload(listing, item))


def wanted_payload(l: Listing, item: Item) -> dict:
    under = item.max_price - l.price
    lines = [f"£{l.price:.2f}" + (f" (incl. £{l.postage:.2f} postage)" if l.postage else "")
             + f" · £{under:.2f} under your £{item.max_price:.0f} max",
             f"{l.condition or l.condition_group.title()} · {MARKETS.get(l.source, site_name(l.source))}",
             l.title]
    if l.auction_bid is not None:
        lines.insert(1, f"Auction ending soon: bid £{l.auction_bid:.2f} now")
    payload = {"title": f"Wanted: {item.name} £{l.price:.0f}", "message": "\n".join(lines),
               "tags": ["dart"], "priority": 5, "click": l.url,
               "actions": [{"action": "view", "label": f"Open on {site_name(l.source)}", "url": l.url}]}
    if l.image:
        payload["attach"] = l.image
    return payload
