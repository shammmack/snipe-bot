"""Usage:
  python -m bot              run the bot
  python -m bot check        show what's watched where, and request rates
  python -m bot test-alert   send a sample DM from every category's Discord bot
  python -m bot export       post the product list to Discord now (and save it as data/products.csv)
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import os
import signal
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

from .alerts import Alerter, build_message
from .builds import load_builds
from .config import Category, Item, Settings, discord_from_env, load_secrets, load_wanted, load_watchlist
from .phone import Phone
from .db import Store
from .deals import Deal
from .ebay import EbayAuctionSource, EbayClient, EbaySource, build_queries
from .models import Listing
from .github import GitHubFile
from .products import catalog_csv, catalog_rows_from_csv, load_products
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
                            country=settings.country, currency=settings.currency,
                            bid_markup_pct=settings.auction_bid_markup_pct)
        sources.append(EbaySource(client, queries, interval, settings.baseline_max_pages))
        if settings.ebay_auctions:
            sources.append(EbayAuctionSource(client, queries, settings.auction_interval_s,
                                             settings.auction_window_min, settings.auction_min_bids))
    else:
        log.warning("eBay is off: set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET to turn it on")
    feeds = vinted_feeds(categories)
    if settings.vinted_enabled and feeds:
        client = VintedClient(settings.vinted_domain, buy_postage=settings.vinted_buy_postage)
        sources.append(VintedSource(client, feeds, settings.vinted_interval_s, settings.vinted_baseline_pages,
                                    settings.vinted_request_gap_s,
                                    max_pages_per_check=settings.vinted_max_pages_per_check,
                                    check_sellers=settings.vinted_check_sellers,
                                    fake_max_reviews=settings.fake_max_reviews,
                                    fake_max_items=settings.fake_max_items))
    elif settings.vinted_enabled:
        log.warning("Vinted is off: no category has vinted_catalog_ids")
    return sources


def sample_deal(cat: Category, items: list[Item]) -> Deal:
    item = next((i for i in items if i.category == cat.key), Item("Example", "example", cat.key, ("example",)))
    listing = Listing("vinted", "0", f"TEST: {item.name}, this is what a deal looks like", 84.75, 75.0, 3.0,
                      "https://www.vinted.co.uk/", fee=6.75, postage_estimated=True, condition="Very good",
                      business=False, likes=3)
    return Deal(listing, item, 120.0, 14, 29.4, 20.25, False, {}, price_from="estimate")


def discord_startup_check(store, alerter, categories, dms, products_dm, log, items=()) -> None:
    """Checks every Discord bot at startup. The first time a bot works, it DMs you to say it's online
    (once per bot token, so restarts don't spam you); the logs say OK or what's wrong."""
    bots = [(cat.name, dms[cat.key]) for cat in categories.values() if cat.key in dms]
    if products_dm:
        bots.append(("Weekly product list", products_dm))
    for name, dm in bots:
        key = "discord_hello_" + hashlib.sha256(f"{dm.token}:{dm.user_id}".encode()).hexdigest()[:16]
        if store.get_meta(key):
            ok = alerter.discord.channel(dm) is not None  # already said hello: just check it still works
        else:
            ok = alerter.discord.send(dm, {"content": f"✅ **{name}** bot is online. Deals will arrive here."})
            if ok:
                store.set_meta(key, "1")
        cat = next((c for c in categories.values() if c.name == name), None)
        preview = "discord_preview_v2_" + key[len("discord_hello_"):]
        if ok and cat and not store.get_meta(preview):  # show the deal layout once
            if alerter.discord.send(dm, build_message(sample_deal(cat, list(items)), cat)):
                store.set_meta(preview, "1")
        if ok:
            log.info("Discord: OK, the %s bot can DM you", name)
        else:
            log.error("Discord: NOT WORKING for the %s bot (see the line just above for why)", name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bot")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "test-alert", "export"])
    parser.add_argument("--watchlist", default=os.environ.get("WATCHLIST_PATH", "watchlist.yaml"))
    parser.add_argument("--products", default=os.environ.get("PRODUCTS_PATH", "products.yaml"))
    parser.add_argument("--builds", default=os.environ.get("BUILDS_PATH", "builds.yaml"))
    args = parser.parse_args(argv)
    # stdout, so Railway shows normal messages in normal colours (it paints everything on stderr red)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    log = logging.getLogger("bot")

    settings, categories, items = load_watchlist(args.watchlist)
    products = load_products(args.products, items)
    builds = load_builds(args.builds, products, items)
    wanted = load_wanted(args.watchlist, categories)
    phone = Phone.from_env()
    for w in wanted:
        log.info("Wanted: %s at or under £%.2f (incl. postage), phone notifications %s", w.name, w.max_price,
                 "ON" if phone else "OFF: set NTFY_TOPIC")
    dms, products_dm = discord_from_env(categories)
    secrets = load_secrets()

    if args.command == "check":
        priced = sum(1 for p in products if p.sell_new or p.sell_used)
        print(f"{len(items)} items in {len(categories)} categories; {len(products)} products, {priced} with sell prices")
        for cat in categories.values():
            names = ", ".join(i.name for i in items if i.category == cat.key) or "(no items)"
            dm = "DMs you" if cat.key in dms else f"no bot yet: set DISCORD_USER_ID and {cat.token_env} or DISCORD_BOT_TOKEN"
            print(f"  {cat.name} [{dm}]: {names}")
        print(f"  Weekly product list [{'DMs you' if products_dm else 'no bot yet: set DISCORD_BOT_TOKEN_PRODUCTS or DISCORD_BOT_TOKEN'}]")
        queries = build_queries([i.query for i in items], settings.max_query_chars)
        interval, calls = plan_interval(settings, len(queries))
        print(f"\neBay ({'on' if secrets.ebay_client_id else 'off: no keys yet'}): {len(queries)} combined search(es), "
              f"every {interval}s, about {calls:,.0f} of {settings.daily_call_limit:,} calls a day")
        for q in queries:
            print(f"  {q}")
        if settings.ebay_auctions:
            print(f"  + auctions ending within {settings.auction_window_min:g} min, checked every "
                  f"{settings.auction_interval_s}s (estimated final price = bid + {settings.auction_bid_markup_pct:g}%)")
        feeds = vinted_feeds(categories)
        if settings.vinted_enabled and feeds:
            per_day = len(feeds) * 86400 / settings.vinted_interval_s
            print(f"\nVinted (on): {len(feeds)} page load(s) every {settings.vinted_interval_s}s, about {per_day:,.0f} a day")
            for f in feeds:
                print(f"  https://{settings.vinted_domain}/catalog?" + "&".join(f"{k}={v}" for k, v in f.params()))
        else:
            print("\nVinted (off)")
        return 0

    alerter = Alerter(categories, dms, products_dm)
    if not os.environ.get("DISCORD_USER_ID", "").strip():
        log.warning("DISCORD_USER_ID isn't set, so no DMs will be sent; deals will only be logged")
    for cat in categories.values():
        if os.environ.get("DISCORD_USER_ID") and cat.key not in dms:
            log.warning("%s has no Discord bot (set %s or DISCORD_BOT_TOKEN); its deals will only be logged",
                        cat.name, cat.token_env)

    if args.command == "test-alert":
        for cat in categories.values():
            if cat.key not in dms:
                print(f"{cat.name}: no bot set up")
                continue
            ok = alerter.discord.send(dms[cat.key], build_message(sample_deal(cat, items), cat))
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
        if not products_dm:
            log.warning("Set DISCORD_USER_ID and DISCORD_BOT_TOKEN_PRODUCTS (or DISCORD_BOT_TOKEN) to get the "
                        "weekly product list in your Discord DMs")
            return
        message = (f"Weekly product list ({day}): {len(rows)} rows, {unsorted} unsorted titles. "
                   "Send this file to Claude to get sell price estimates added.")
        if not alerter.send_file(f"products-{day}.csv", data, message):
            raise RuntimeError("could not post the product list to Discord")

    syncer = None
    gh_token, gh_repo = os.environ.get("GITHUB_TOKEN", "").strip(), os.environ.get("GITHUB_REPO", "").strip()
    if gh_token and gh_repo:
        gh_file = GitHubFile(gh_token, gh_repo, os.environ.get("GITHUB_BRANCH", "product-list").strip(), "products.csv")

        restored = {"done": False}

        def syncer() -> None:
            # First load what's already on GitHub, so a restart (or a lost database) never shrinks the list.
            # If GitHub can't be read, nothing is written either.
            if not restored["done"]:
                saved_csv = gh_file.read()
                if saved_csv:
                    n = store.restore_catalog(catalog_rows_from_csv(saved_csv))
                    if n:
                        log.info("Loaded %d products from the product list on GitHub", n)
                restored["done"] = True
            rows = store.catalog_rows()
            saved = gh_file.write(catalog_csv(rows, products),
                                  f"Product list: {len(rows)} rows "
                                  f"({sum(1 for r in rows if r['kind'] == 'title')} unsorted)")
            if saved:
                log.info("Product list saved to GitHub: %s, branch %s (%d rows)", gh_repo, gh_file.branch, len(rows))
    else:
        log.info("Product list isn't saved to GitHub (set GITHUB_TOKEN and GITHUB_REPO to turn it on)")

    if args.command == "export":
        export()
        if syncer:
            syncer()
        return 0

    sources = build_sources(settings, categories, items + wanted, secrets, log)
    if not sources:
        raise SystemExit("Nothing to watch: add eBay keys or Vinted categories.")
    discord_startup_check(store, alerter, categories, dms, products_dm, log, items)
    if phone and wanted:
        names = ", ".join(f"{w.name} under £{w.max_price:.0f}" for w in wanted)
        ok = phone.send({"title": "Snipe bot is watching for you", "message": f"Looking for: {names}", "tags": ["eyes"]})
        log.info("Phone notifications: %s", "OK, sent a test notification" if ok else "NOT WORKING (see warning above)")
    if syncer:  # test GitHub straight away, so a problem shows at the top of the logs
        try:
            syncer()
            store.set_meta("last_sync_size", str(store.catalog_size()))
            log.info("GitHub: OK, the product list is saved to %s, branch %s", gh_repo, gh_file.branch)
        except Exception as e:
            log.error("GitHub: NOT WORKING: %s", e)
    bot = Bot(settings, items, store, sources, alerter, products=products, exporter=export, syncer=syncer,
              builds=builds, wanted=wanted, phone=phone)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())  # Railway sends this on redeploy
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    bot.run_forever(stop)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
