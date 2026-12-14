"""Usage:
  python -m bot              run the bot
  python -m bot check        show the combined searches and the eBay call budget
  python -m bot test-alert   send a sample message to every category's Discord channel
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import threading

from .alerts import Alerter, build_message
from .config import Item, load_secrets, load_watchlist, webhooks_from_env
from .db import Store
from .deals import Deal
from .ebay import EbayClient, Listing, build_queries
from .runner import Bot, plan_interval


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bot")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "test-alert"])
    parser.add_argument("--watchlist", default=os.environ.get("WATCHLIST_PATH", "watchlist.yaml"))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("bot")

    settings, categories, items = load_watchlist(args.watchlist)
    queries = build_queries([i.query for i in items], settings.max_query_chars)
    interval, calls = plan_interval(settings, len(queries))
    webhooks = webhooks_from_env(categories)

    if args.command == "check":
        print(f"{len(items)} items in {len(categories)} categories")
        for cat in categories.values():
            names = ", ".join(i.name for i in items if i.category == cat.key) or "(no items)"
            hook = "webhook set" if cat.key in webhooks else f"no webhook: set {cat.webhook_env}"
            print(f"  {cat.name} [{hook}]: {names}")
        print(f"\n{len(queries)} combined eBay search(es):")
        for q in queries:
            print(f"  {q}")
        print(f"\nScan every {interval}s, about {calls:,.0f} of {settings.daily_call_limit:,} eBay calls a day")
        if interval > settings.scan_interval_s:
            print(f"  (slowed from {settings.scan_interval_s}s to stay under the limit)")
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
            listing = Listing("ebay", "0", f"TEST: {item.name}, this is a sample alert", 80.0, 75.0, 5.0,
                              "https://www.ebay.co.uk/")
            ok = alerter.post(webhooks[cat.key], build_message(Deal(listing, item, 120.0, 14, 33.3, 20.6, False), cat))
            print(f"{cat.name}: {'sent' if ok else 'FAILED'}")
        return 0

    secrets = load_secrets()
    ebay = EbayClient(secrets.ebay_client_id, secrets.ebay_client_secret, marketplace=settings.marketplace,
                      country=settings.country, currency=settings.currency)
    bot = Bot(settings, items, Store(secrets.db_path), ebay, alerter)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())  # Railway sends this on redeploy
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    bot.run_forever(stop, interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
