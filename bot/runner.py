"""The main loop. Each site (eBay, Vinted) runs on its own timer:
- baseline: every baseline_interval_h, collect recent listings and work out each item's usual price on that site
- scan: every few seconds, look at the newest listings and alert on ones well under the usual price
"""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone

from dataclasses import replace

from .config import Item, Settings
from .db import Store
from .deals import Deal, evaluate, in_bounds
from .matcher import Matcher
from .products import ProductMatcher, group_name
from .models import CONDITIONS, FAULTY, RateLimited, price_key
from .stats import robust_median

log = logging.getLogger(__name__)
MAX_BACKOFF_S = 900


def auction_calls(settings: Settings, n_queries: int) -> float:
    """eBay calls a day for the auction check (one page per search; a second only when there are lots)."""
    return n_queries * 86400 / settings.auction_interval_s if settings.ebay_auctions else 0.0


def plan_interval(settings: Settings, n_queries: int) -> tuple[int, float]:
    """Slows the eBay scan down if the requested speed would go over eBay's daily call limit.
    Returns (scan interval in seconds, expected calls per day, auctions included)."""
    baseline_calls = n_queries * settings.baseline_max_pages * (24 / settings.baseline_interval_h)
    baseline_calls += auction_calls(settings, n_queries) + settings.build_details_per_day
    budget = settings.daily_call_limit * 0.9 - baseline_calls  # keep 10% spare
    if budget <= 0:
        raise ValueError("The baseline scan alone would use the whole daily eBay call limit; lower baseline_max_pages.")
    interval = max(settings.scan_interval_s, math.ceil(n_queries * 86400 / budget))
    return interval, n_queries * 86400 / interval + baseline_calls


class Bot:
    def __init__(self, settings: Settings, items: list[Item], store: Store, sources: list, alerter, now=time.time,
                 products=(), exporter=None, syncer=None, builds=None, wanted=(), phone=None):
        self.settings, self.items, self.store, self.sources, self.alerter, self.now = \
            settings, items, store, sources, alerter, now
        self.products = ProductMatcher(list(products))
        self.exporter = exporter  # called with no arguments when the weekly product list is due
        self.syncer = syncer      # called with no arguments to save the product list to GitHub
        self.matcher = Matcher(items, settings.global_exclude)
        self.builds = builds      # BuildValuer: values built PCs by their parts
        self.wanted = Matcher(list(wanted), settings.global_exclude) if wanted else None  # your own wanted list
        self.phone = phone        # Phone: push notifications for the wanted list
        from .ebay import DailyCap
        self._details = {src.name: DailyCap(settings.build_details_per_day if src.name.startswith("ebay")
                                            else settings.build_details_per_day * 2) for src in sources}
        self._delay = {src.name: src.interval_s for src in sources}

    def baseline_due(self, source) -> bool:
        last = self.store.get_meta(f"last_baseline:{source.name}")
        return last is None or self.now() - float(last) >= self.settings.baseline_interval_h * 3600

    def run_baseline(self, source) -> None:
        s = self.settings
        since = datetime.fromtimestamp(self.now(), timezone.utc) - timedelta(hours=s.baseline_window_h)
        listings = source.baseline(since)
        now = self.now()
        self._record(source, listings, now)
        # usual price = every matching listing seen in the last history_days (baseline pulls + scans)
        prices = self.store.history_prices(source.name, now - s.history_days * 86400)
        ready = waiting = 0
        for item in self.items:
            for cond in CONDITIONS:
                key = price_key(item.name, cond)
                median, n = robust_median(prices.get(key, []))
                if median is None:
                    continue
                self.store.set_baseline(source.name, key, median, n, now)
                if n >= s.min_samples:
                    ready += 1
                    log.info("[%s] usual price: %-34s £%.2f from %d listings", source.name, key, median, n)
                else:
                    waiting += 1
        log.info("[%s] %d price tags ready, %d still collecting listings (need %d each)",
                 source.name, ready, waiting, s.min_samples)
        self.store.mark_seen(source.name, [l.id for l in listings], now)  # old listings shouldn't alert later
        self.store.prune_seen(now - 7 * 86400)
        self.store.prune_history(now - max(30, s.history_days) * 86400)
        self.store.set_meta(f"last_baseline:{source.name}", str(now))

    def _record(self, source, listings, now: float) -> None:
        matched = {}
        for listing in listings:
            if listing.condition_group == FAULTY or listing.auction_bid is not None:
                continue  # a current bid isn't a sale price
            item = self.matcher.match_listing(listing)
            if item and item.category != self.settings.build_category and in_bounds(listing.price, item):
                matched[listing.id] = (listing, item)  # built PCs aren't part of the usual prices
        added = self.store.add_history(
            source.name, [(l.id, price_key(i.name, l.condition_group), l.price) for l, i in matched.values()], now)
        for lid in added:
            self._catalog(*matched[lid], now)

    def _catalog(self, listing, item, now: float) -> None:
        """Adds the listing to the product catalog: under its product, or (for detailed categories)
        as an unsorted title waiting to be made into a product."""
        cond = listing.condition_group
        product = self.products.match(item, listing.match_text)
        specific = product is not None and bool(product.must)
        if not specific and item.category in self.settings.detailed_categories:
            sig = group_name(listing.title, item)
            self.store.add_to_catalog(f"title|{item.name}|{cond}|{sig}", "title", item.category, item.name, sig,
                                      cond, listing.title, listing.url, listing.price, now)
        else:
            name = product.name if product else item.name
            self.store.add_to_catalog(f"product|{name}|{cond}", "product", item.category, item.name, name,
                                      cond, listing.title, listing.url, listing.price, now)

    def run_scan(self, source) -> list[Deal]:
        warmup = not self.store.has_seen_any(source.name)  # first ever scan: just remember what's there
        listings = list({l.id: l for l in source.scan()}.values())
        new_ids = self.store.unseen(source.name, [l.id for l in listings])
        self.store.mark_seen(source.name, new_ids, self.now())
        if getattr(source, "record_prices", True):
            self._record(source, [l for l in listings if l.id in new_ids], self.now())
        if warmup:
            return []
        deals = []
        for listing in listings:
            if listing.id not in new_ids or listing.condition_group == FAULTY:
                continue
            self._wanted(source, listing)  # your own wanted list: a phone notification, separate from deals
            item = self.matcher.match_listing(listing)
            if not item:
                continue
            if item.category == self.settings.build_category:
                deal = self.evaluate_build(source, listing, item)
                if deal and hasattr(source, "vet"):
                    deal = source.vet(deal)
                if deal:
                    deals.append(deal)
                    self.alerter.send(deal)
                continue
            prices_from = getattr(source, "price_source", source.name)
            baselines = self.store.get_baselines(price_key(item.name, listing.condition_group))
            elsewhere = {src: med for src, (med, n) in baselines.items()
                         if src != prices_from and n >= self.settings.min_samples}
            product = self.products.match(item, listing.match_text)
            deal = evaluate(listing, item, baselines.get(prices_from), self.settings, elsewhere, product)
            if deal and hasattr(source, "vet"):
                deal = source.vet(deal)  # e.g. Vinted: look at the seller, skip likely fakes
            if deal:
                deals.append(deal)
                self.alerter.send(deal)
        if source.name == "ebay_auction":
            log.info("[ebay_auction] %d new to check, %d good deals sent", len(new_ids), len(deals))
        return deals

    def _wanted(self, source, listing) -> bool:
        """Something on your wanted list at or under your max price (postage included): tell your phone."""
        if not self.wanted:
            return False
        item = self.wanted.match_listing(listing)
        if not item or listing.price > item.max_price:
            return False
        if hasattr(source, "vet"):  # Vinted: skip likely fake sellers
            deal = source.vet(Deal(listing, item, item.max_price, 0, 0, 0, False))
            if deal is None:
                return False
            listing = deal.listing
        log.info("WANTED %s £%.2f (your max £%.2f): %s %s", item.name, listing.price, item.max_price,
                 listing.title, listing.url)
        if self.phone:
            self.phone.wanted(listing, item)
        else:
            log.warning("WANTED found, but no phone notifications set up: add NTFY_TOPIC in Railway")
        return True

    def evaluate_build(self, source, listing, item) -> Deal | None:
        """A built PC: reads the specs (title, then description) and adds up the parts."""
        s = self.settings
        if self.builds is None or not in_bounds(listing.price, item):
            return None
        if listing.postage_estimated and listing.source == "vinted":  # a PC costs more to post than clothes
            extra = s.build_vinted_postage - listing.postage
            listing = replace(listing, postage=s.build_vinted_postage, price=round(listing.price + extra, 2))
        quick = self.builds.value(listing.title)
        # eBay calls are limited: only read the description when the title already shows a graphics card
        # and the parts in the title are worth at least half the price
        worth_reading = listing.source == "vinted" or (quick.has("GPU") and quick.total >= listing.price * 0.5)
        description = None
        if worth_reading and hasattr(source, "describe") and self._details[source.name].take():
            try:
                description = source.describe(listing)
            except Exception as e:
                log.warning("[%s] couldn't read the description of %s: %s", source.name, listing.url, e)
        value = self.builds.value(listing.title, description or "") if description else quick
        if not value.has("GPU"):  # the graphics card is most of a gaming PC's value: no known card, no deal
            return None
        resale = value.total * (1 - s.resale_fee_pct / 100) - s.resale_postage * len(value.parts)
        profit = resale - listing.price
        pct = profit / listing.price * 100 if listing.price else 0
        if pct < s.build_min_profit_pct or profit < s.build_min_profit:
            return None
        discount = (1 - listing.price / value.total) * 100
        return Deal(listing, item, value.total, 0, round(discount, 1), round(profit, 2),
                    suspicious=discount >= s.suspicious_discount_pct, product="Gaming PC", price_from="parts",
                    parts=tuple(value.parts), description_read=bool(description))

    def tick(self, source) -> float:
        """Runs one check for a site. Returns seconds until its next check."""
        try:
            if getattr(source, "record_prices", True) and self.baseline_due(source):
                log.info("[%s] updating usual prices...", source.name)
                self.run_baseline(source)
            self.run_scan(source)
            self._delay[source.name] = source.interval_s
        except RateLimited as e:
            delay = max(min(self._delay[source.name] * 2, MAX_BACKOFF_S), e.retry_after or 0)
            self._delay[source.name] = delay
            log.warning("[%s] %s; slowing down, next check in %.0fs", source.name, e, delay)
        except Exception:
            delay = min(self._delay[source.name] * 2, MAX_BACKOFF_S)
            self._delay[source.name] = delay
            log.exception("[%s] check failed; retrying in %.0fs", source.name, delay)
        return self._delay[source.name]

    def export_due(self) -> bool:
        last = self.store.get_meta("last_export")
        if last is None:  # first list comes a couple of days after the very first start
            first_start = float(self.store.get_meta("first_start") or self.now())
            return self.now() - first_start >= self.settings.first_export_after_days * 86400
        return self.now() - float(last) >= self.settings.export_every_days * 86400

    def maybe_export(self) -> None:
        if self.exporter and self.export_due():
            try:
                self.exporter()
                self.store.set_meta("last_export", str(self.now()))
            except Exception:
                log.exception("Weekly product list failed; will retry next check")

    def maybe_sync(self) -> None:
        """Saves the product list to GitHub every github_sync_minutes if new products were added
        (and at least once a day, so counts and prices stay fresh)."""
        if not self.syncer:
            return
        now = self.now()
        last = float(self.store.get_meta("last_sync") or 0)
        if now - last < self.settings.github_sync_minutes * 60:
            return
        size = self.store.catalog_size()
        if size == int(self.store.get_meta("last_sync_size") or -1) and now - last < 86400:
            return
        try:
            self.syncer()
            self.store.set_meta("last_sync_size", str(size))
        except Exception:
            log.exception("Saving the product list to GitHub failed; will retry")
        self.store.set_meta("last_sync", str(now))

    def run_forever(self, stop: threading.Event) -> None:
        if self.store.get_meta("first_start") is None:
            self.store.set_meta("first_start", str(self.now()))
        for src in self.sources:
            log.info("Watching %s every %ss", src.name, src.interval_s)
        next_run = {src.name: 0.0 for src in self.sources}
        while not stop.is_set():
            for src in self.sources:
                if stop.is_set():
                    break
                if time.monotonic() >= next_run[src.name]:
                    next_run[src.name] = time.monotonic() + self.tick(src)
                    self.maybe_export()
                    self.maybe_sync()
            stop.wait(max(0.5, min(next_run.values()) - time.monotonic()))
        log.info("Stopped.")

