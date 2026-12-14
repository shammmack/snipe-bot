from datetime import datetime, timezone

from bot.alerts import Alerter, build_message
from bot.config import Category, Item, Settings, load_watchlist
from bot.db import Store
from bot.deals import evaluate
from bot.ebay import Listing, build_queries, parse_listing
from bot.matcher import Matcher, normalize
from bot.runner import Bot, plan_interval
from bot.stats import robust_median

CATS = {"pc": Category("pc", "PC Parts Bot", 1, "DISCORD_WEBHOOK_PC"),
        "consoles": Category("consoles", "Console Bot", 2, "DISCORD_WEBHOOK_CONSOLES")}
GPU = Item("RTX 3060", "rtx 3060", "pc", ("rtx", "3060"), ("ti", "laptop"), 120, 350)
GPU_TI = Item("RTX 3060 Ti", "rtx 3060 ti", "pc", ("rtx", "3060", "ti"), ("laptop",), 150, 400)
RAM = Item("DDR4 16GB", "ddr4 16gb", "pc", ("ddr4", "16gb"), (), 15, 80)
PS5 = Item("PS5", "ps5 console", "consoles", ("ps5", "console"), ("digital",), 250, 500)
ITEMS = [GPU, GPU_TI, RAM, PS5]


def listing(i, title, price):
    return Listing("ebay", str(i), title, price, price, 0.0, f"https://ebay/{i}")


def test_normalize_handles_spacing_and_symbols():
    assert normalize("MSI GeForce RTX™3060 12GB") == normalize("msi geforce rtx 3060 12 gb")


def test_matcher_sorts_titles_to_items():
    m = Matcher(ITEMS, ["faulty", "box only"])
    assert m.match("MSI RTX 3060 Ventus 12GB") is GPU
    assert m.match("ASUS RTX 3060 Ti Dual") is GPU_TI
    assert m.match("Corsair Vengeance 16 GB DDR4 3200MHz") is RAM
    assert m.match("Sony PS5 Console Disc Edition") is PS5
    assert m.match("PS5 Digital Console") is None
    assert m.match("RTX 3060 box only") is None
    assert m.match("RTX 3060 laptop") is None
    assert m.match("Nike hoodie") is None


def test_robust_median_ignores_outliers():
    median, n = robust_median([200, 210, 220, 205, 215, 1, 9999])
    assert median == 210 and n == 5


def test_queries_combined_and_split_at_limit():
    assert build_queries(["rtx 3060", "ps5", "rtx 3060"], 100) == ["(rtx 3060, ps5)"]
    groups = build_queries(["aaaa bbbb"] * 1 + ["cccc dddd", "eeee ffff"], 25)
    assert all(len(g) <= 25 for g in groups) and len(groups) == 2


def test_budget_slows_scan_when_needed():
    s = Settings(scan_interval_s=30)
    assert plan_interval(s, 1)[0] == 30
    interval, calls = plan_interval(s, 3)
    assert interval > 30 and calls <= s.daily_call_limit * 0.9


def test_parse_listing_adds_postage():
    l = parse_listing({"itemId": "v1|1|0", "title": "RTX 3060", "price": {"value": "150.00", "currency": "GBP"},
                       "shippingOptions": [{"shippingCost": {"value": "4.99", "currency": "GBP"}}],
                       "itemWebUrl": "https://ebay.co.uk/itm/1"}, "GBP")
    assert l.price == 154.99
    assert parse_listing({"itemId": "x", "price": {"value": "1", "currency": "USD"}}, "GBP") is None


def test_evaluate_needs_discount_and_profit():
    s = Settings(discount_pct=25, min_profit=15, resale_fee_pct=0, resale_postage=0)
    assert evaluate(listing(1, "rtx 3060", 140), GPU, (200, 20), s).est_profit == 60
    assert evaluate(listing(1, "rtx 3060", 180), GPU, (200, 20), s) is None   # only 10% off
    assert evaluate(listing(1, "rtx 3060", 140), GPU, (200, 2), s) is None    # too few samples
    assert evaluate(listing(1, "rtx 3060", 50), GPU, (200, 20), s) is None    # under min_price


class FakeEbay:
    def __init__(self):
        self.calls, self.recent, self.newest = 0, [], []

    def search_recent(self, q, since, max_pages):
        return self.recent

    def search(self, q, **kw):
        return self.newest, False


class FakeAlerter:
    def __init__(self):
        self.sent = []

    def send(self, deal):
        self.sent.append(deal)


def test_full_flow_baseline_then_alerts_by_category():
    ebay, alerter = FakeEbay(), FakeAlerter()
    clock = [datetime(2026, 12, 14, tzinfo=timezone.utc).timestamp()]
    bot = Bot(Settings(resale_fee_pct=0, resale_postage=0), ITEMS, Store(":memory:"), ebay, alerter, now=lambda: clock[0])

    ebay.recent = [listing(i, f"RTX 3060 12GB #{i}", 200 + i) for i in range(10)] + \
                  [listing(100 + i, f"Sony PS5 Console {i}", 400 + i) for i in range(10)]
    assert bot.baseline_due()
    bot.run_baseline()
    assert not bot.baseline_due()
    assert bot.store.get_baseline("RTX 3060")[1] == 10

    ebay.newest = ebay.recent[:3] + [listing(500, "RTX 3060 bargain", 130), listing(501, "PS5 console", 280),
                                     listing(502, "RTX 3060 normal", 205)]
    deals = bot.run_scan()
    assert [d.listing.id for d in deals] == ["500", "501"]
    assert [d.item.category for d in deals] == ["pc", "consoles"]

    assert bot.run_scan() == []  # already seen: no repeat alerts
    clock[0] += 25 * 3600
    assert bot.baseline_due()


def test_first_scan_without_baseline_is_warmup():
    ebay, alerter = FakeEbay(), FakeAlerter()
    bot = Bot(Settings(), ITEMS, Store(":memory:"), ebay, alerter)
    ebay.newest = [listing(1, "RTX 3060", 10)]
    assert bot.run_scan() == []


class FakeResponse:
    status_code = 204


class FakeSession:
    def __init__(self):
        self.posts = []

    def post(self, url, json, timeout):
        self.posts.append((url, json))
        return FakeResponse()


def test_alerts_go_to_each_categorys_webhook_with_its_bot_name():
    session = FakeSession()
    alerter = Alerter(CATS, {"pc": "https://discord/pc", "consoles": "https://discord/consoles"}, session)
    s = Settings(resale_fee_pct=0, resale_postage=0)
    alerter.send(evaluate(listing(1, "RTX 3060", 140), GPU, (200, 20), s))
    alerter.send(evaluate(listing(2, "PS5 console", 280), PS5, (400, 20), s))
    assert [(u, p["username"]) for u, p in session.posts] == [
        ("https://discord/pc", "PC Parts Bot"), ("https://discord/consoles", "Console Bot")]


def test_sample_watchlist_loads():
    settings, categories, items = load_watchlist("watchlist.yaml")
    assert set(categories) == {"pc", "consoles", "clothes"}
    assert all(i.category in categories for i in items)
