"""Usage:
  python -m bot              run the bot
  python -m bot check        show what's watched where, and request rates
  python -m bot test-alert   send a sample message to every category's Discord channel
  python -m bot export       post the product list to Discord now (and save it as data/products.csv)
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path

from .alerts import Alerter, build_message
from .config import Category, Item, Settings, load_secrets, load_watchlist, webhooks_from_env
from .db import Store
from .deals import Deal
from .ebay import EbayClient, EbaySource, build_queries
from .models import Listing
from .products import catalog_csv, load_products
from .runner import Bot, plan_interval
from .vinted import Feed, VintedClient, VintedSource


def vinted_feeds(categories: dict[str, Category]) -> list[Feed]:
    feeds = []
    for cat in categories.values():
        if cat.vinted_catalog_ids:
            feed = Feed(cat.vinted_catalog_ids, cat.vinted_search, cat.key)
            if feed not in feeds:
                feeds.append(feed)
    return feeds


def build_sources(settings: Settings, categories, items, secrets, log) -> list:
    sources = []
    if secrets.ebay_client_id:
        queries = build_queries([i.query for i in items], settings.max_query_chars)
        interval, _ = plan_interval(settings, len(queries))
        client = EbayClient(secrets.ebay_client_id, secrets.ebay_client_secret, marketplace=settings.marketplace,
                            country=settings.country, currency=settings.currency)
        sources.append(EbaySource(client, queries, interval, settings.baseline_max_pages))
    else:
        log.warning("eBay is off: set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET to turn it on")
    feeds = vinted_feeds(categories)
    if settings.vinted_enabled and feeds:
        client = VintedClient(settings.vinted_domain, buy_postage=settings.vinted_buy_postage)
        sources.append(VintedSource(client, feeds, settings.vinted_interval_s, settings.vinted_baseline_pages,
                                    settings.vinted_request_gap_s,
                                    max_pages_per_check=settings.vinted_max_pages_per_check))
    elif settings.vinted_enabled:
        log.warning("Vinted is off: no category has vinted_catalog_ids")
    return sources


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bot")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "test-alert", "export"])
    parser.add_argument("--watchlist", default=os.environ.get("WATCHLIST_PATH", "watchlist.yaml"))
    parser.add_argument("--products", default=os.environ.get("PRODUCTS_PATH", "products.yaml"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("bot")

    settings, categories, items = load_watchlist(args.watchlist)
    products = load_products(args.products, items)
    webhooks = webhooks_from_env(categories)
    secrets = load_secrets()
    products_webhook = os.environ.get("DISCORD_WEBHOOK_PRODUCTS", "").strip()

    if args.command == "check":
        priced = sum(1 for p in products if p.sell_new or p.sell_used)
        print(f"{len(items)} items in {len(categories)} categories; {len(products)} products, {priced} with sell prices")
        for cat in categories.values():
            names = ", ".join(i.name for i in items if i.category == cat.key) or "(no items)"
            hook = "webhook set" if cat.key in webhooks else f"no webhook: set {cat.webhook_env}"
            print(f"  {cat.name} [{hook}]: {names}")
        queries = build_queries([i.query for i in items], settings.max_query_chars)
        interval, calls = plan_interval(settings, len(queries))
        print(f"\neBay ({'on' if secrets.ebay_client_id else 'off: no keys yet'}): {len(queries)} combined search(es), "
              f"every {interval}s, about {calls:,.0f} of {settings.daily_call_limit:,} calls a day")
        for q in queries:
            print(f"  {q}")
        feeds = vinted_feeds(categories)
        if settings.vinted_enabled and feeds:
            per_day = len(feeds) * 86400 / settings.vinted_interval_s
            print(f"\nVinted (on): {len(feeds)} page load(s) every {settings.vinted_interval_s}s, about {per_day:,.0f} a day")
            for f in feeds:
                print(f"  https://{settings.vinted_domain}/catalog?" + "&".join(f"{k}={v}" for k, v in f.params()))
        else:
            print("\nVinted (off)")
        return 0

    alerter = Alerter(categories, webhooks)
    for cat in categories.values():
        if cat.key not in webhooks:
            log.warning("%s has no Discord webhook (set %s or DISCORD_WEBHOOK_URL); its deals will only be logged",
                        cat.name, cat.webhook_env)

    if args.command == "test-alert":
        for cat in categories.values():
            if cat.key not in webhooks:
                continue
            item = next((i for i in items if i.category == cat.key), Item("Example", "example", cat.key, ("example",)))
            listing = Listing("vinted", "0", f"TEST: {item.name}, this is a sample alert", 84.75, 75.0, 3.0,
                              "https://www.vinted.co.uk/", fee=6.75, postage_estimated=True)
            deal = Deal(listing, item, 120.0, 14, 29.4, 20.25, False, {"ebay": 135.0})
            ok = alerter.post(webhooks[cat.key], build_message(deal, cat))
            print(f"{cat.name}: {'sent' if ok else 'FAILED'}")
        return 0

    store = Store(secrets.db_path)

    def export() -> None:
        rows = store.catalog_rows()
        data = catalog_csv(rows, products)
        out = Path(secrets.db_path).parent / "products.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        unsorted = sum(1 for r in rows if r["kind"] == "title")
        log.info("Product list: %d rows (%d unsorted titles) saved to %s", len(rows), unsorted, out)
        if not products_webhook:
            log.warning("Set DISCORD_WEBHOOK_PRODUCTS to get the weekly product list in Discord")
            return
        message = (f"Weekly product list ({day}): {len(rows)} rows, {unsorted} unsorted titles. "
                   "Send this file to Claude to get sell price estimates added.")
        if not alerter.post_file(products_webhook, f"products-{day}.csv", data, message):
            raise RuntimeError("could not post the product list to Discord")

    if args.command == "export":
        export()
        return 0

    sources = build_sources(settings, categories, items, secrets, log)
    if not sources:
        raise SystemExit("Nothing to watch: add eBay keys or Vinted categories.")
    bot = Bot(settings, items, store, sources, alerter, products=products, exporter=export)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())  # Railway sends this on redeploy
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    bot.run_forever(stop)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
