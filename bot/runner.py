"""The main loop: a 24h baseline of average prices, and a fast scan for new listings below them."""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from .config import Item, Settings
from .db import Store
from .deals import Deal, evaluate, in_bounds
from .ebay import EbayClient, RateLimited, build_queries
from .matcher import Matcher
from .stats import robust_median

log = logging.getLogger(__name__)
MAX_BACKOFF_S = 600


def plan_interval(settings: Settings, n_queries: int) -> tuple[int, float]:
    """Slows the scan down if the requested speed would go over eBay's daily call limit.
    Returns (scan interval in seconds, expected calls per day)."""
    baseline_calls = n_queries * settings.baseline_max_pages * (24 / settings.baseline_interval_h)
    budget = settings.daily_call_limit * 0.9 - baseline_calls  # keep 10% spare
    if budget <= 0:
        raise ValueError("The baseline scan alone would use the whole daily eBay call limit; lower baseline_max_pages.")
    interval = max(settings.scan_interval_s, math.ceil(n_queries * 86400 / budget))
    return interval, n_queries * 86400 / interval + baseline_calls


class Bot:
    def __init__(self, settings: Settings, items: list[Item], store: Store, ebay: EbayClient, alerter, now=time.time):
        self.settings, self.items, self.store, self.ebay, self.alerter, self.now = \
            settings, items, store, ebay, alerter, now
        self.matcher = Matcher(items, settings.global_exclude)
        self.queries = build_queries([i.query for i in items], settings.max_query_chars)

    def baseline_due(self) -> bool:
        last = self.store.get_meta("last_baseline")
        return last is None or self.now() - float(last) >= self.settings.baseline_interval_h * 3600

    def run_baseline(self) -> None:
        s = self.settings
        since = datetime.fromtimestamp(self.now(), timezone.utc) - timedelta(hours=s.baseline_window_h)
        prices: dict[str, list[float]] = defaultdict(list)
        ids = []
        for q in self.queries:
            for listing in self.ebay.search_recent(q, since, s.baseline_max_pages):
                ids.append(listing.id)
                item = self.matcher.match(listing.title)
                if item and in_bounds(listing.price, item):
                    prices[item.name].append(listing.price)
        now = self.now()
        for item in self.items:
            median, n = robust_median(prices.get(item.name, []))
            if median is None:
                log.warning("Baseline: no usable listings for %s in the last %sh", item.name, s.baseline_window_h)
                continue
            self.store.set_baseline(item.name, median, n, now)
            log.info("Baseline: %-24s median £%.2f from %d listings", item.name, median, n)
        self.store.mark_seen("ebay", ids, now)  # old listings shouldn't trigger alerts later
        self.store.prune_seen(now - 7 * 86400)
        self.store.set_meta("last_baseline", str(now))

    def run_scan(self) -> list[Deal]:
        warmup = not self.store.has_seen_any("ebay")  # first ever scan: just remember what's there
        deals = []
        for q in self.queries:
            listings, _ = self.ebay.search(q)
            new_ids = self.store.unseen("ebay", [l.id for l in listings])
            fresh = [l for l in listings if l.id in new_ids]
            self.store.mark_seen("ebay", new_ids, self.now())
            if warmup:
                continue
            for listing in fresh:
                item = self.matcher.match(listing.title)
                if not item:
                    continue
                deal = evaluate(listing, item, self.store.get_baseline(item.name), self.settings)
                if deal:
                    deals.append(deal)
                    self.alerter.send(deal)
        return deals

    def run_forever(self, stop: threading.Event, interval: int) -> None:
        log.info("Watching %d items with %d combined eBay search(es), every %ss", len(self.items), len(self.queries), interval)
        delay, scans = interval, 0
        while not stop.is_set():
            try:
                if self.baseline_due():
                    log.info("Updating baseline prices...")
                    self.run_baseline()
                self.run_scan()
                scans += 1
                if scans % 120 == 0:
                    log.info("Still running: %d scans, %d eBay calls since start", scans, self.ebay.calls)
                delay = interval
            except RateLimited as e:
                delay = max(min(delay * 2, MAX_BACKOFF_S), e.retry_after or 0)
                log.warning("%s; waiting %ss", e, delay)
            except Exception:
                delay = min(delay * 2, MAX_BACKOFF_S)
                log.exception("Scan failed; retrying in %ss", delay)
            stop.wait(delay)
        log.info("Stopped.")
