import json
from datetime import datetime, timezone

from bot.alerts import Alerter, build_message
from bot.config import Category, Item, Settings, load_watchlist
from bot.db import Store
from bot.deals import evaluate
from bot.ebay import build_queries, condition_group as ebay_condition, parse_listing
from bot.matcher import Matcher, normalize
from bot.models import Listing, RateLimited
from bot.runner import Bot, plan_interval
from bot.stats import robust_median
from bot.vinted import Feed, VintedError, VintedSource, condition_group as vinted_condition, parse_catalog_page

CATS = {"pc": Category("pc", "PC Parts Bot", 1, "DISCORD_WEBHOOK_PC"),
        "consoles": Category("consoles", "Console Bot", 2, "DISCORD_WEBHOOK_CONSOLES")}
GPU = Item("RTX 3060", "rtx 3060", "pc", ("rtx", "3060"), ("ti", "laptop"), 120, 350)
GPU_TI = Item("RTX 3060 Ti", "rtx 3060 ti", "pc", ("rtx", "3060", "ti"), ("laptop",), 150, 400)
RAM = Item("DDR4 16GB", "ddr4 16gb", "pc", ("ddr4", "16gb"), (), 15, 80)
PS5 = Item("PS5", "ps5 console", "consoles", ("ps5|playstation 5",), ("digital",), 250, 500)
FLEECE = Item("Nike Tech Fleece", "nike tech fleece", "pc", ("nike", "tech", "fleece"))
ITEMS = [GPU, GPU_TI, RAM, PS5]
NO_FEES = dict(resale_fee_pct=0, resale_postage=0)


def listing(i, title, price, source="ebay"):
    return Listing(source, str(i), title, price, price, 0.0, f"https://{source}/{i}")


# ---------- matching & prices ----------

def test_normalize_handles_spacing_and_symbols():
    assert normalize("MSI GeForce RTX™3060 12GB") == normalize("msi geforce rtx 3060 12 gb")


def test_matcher_sorts_titles_to_items():
    m = Matcher(ITEMS, ["faulty", "box only"])
    assert m.match("MSI RTX 3060 Ventus 12GB") is GPU
    assert m.match("ASUS RTX 3060 Ti Dual") is GPU_TI
    assert m.match("Corsair Vengeance 16 GB DDR4 3200MHz") is RAM
    assert m.match("Sony PS5 Disc Edition") is PS5
    assert m.match("PlayStation 5 disc console boxed") is PS5
    assert m.match("PS5 Digital Console") is None
    assert m.match("RTX 3060 box only") is None
    assert m.match("RTX 3060 laptop") is None


def test_brand_counts_for_matching():
    vinted = Listing("vinted", "1", "Tech fleece hoodie black M", 50, 45, 3, "u", brand="Nike")
    assert Matcher([FLEECE]).match(vinted.match_text) is FLEECE


def test_robust_median_ignores_outliers():
    assert robust_median([200, 210, 220, 205, 215, 1, 9999]) == (210, 5)


def test_evaluate_needs_discount_and_profit():
    s = Settings(discount_pct=25, min_profit=15, **NO_FEES)
    assert evaluate(listing(1, "rtx 3060", 140), GPU, (200, 20), s).est_profit == 60
    assert evaluate(listing(1, "rtx 3060", 180), GPU, (200, 20), s) is None   # only 10% off
    assert evaluate(listing(1, "rtx 3060", 140), GPU, (200, 2), s) is None    # too few samples
    assert evaluate(listing(1, "rtx 3060", 50), GPU, (200, 20), s) is None    # under min_price


# ---------- eBay ----------

def test_queries_combined_and_split_at_limit():
    assert build_queries(["rtx 3060", "ps5", "rtx 3060"], 100) == ["(rtx 3060, ps5)"]
    groups = build_queries(["aaaa bbbb", "cccc dddd", "eeee ffff"], 25)
    assert all(len(g) <= 25 for g in groups) and len(groups) == 2


def test_budget_slows_ebay_scan_when_needed():
    s = Settings(scan_interval_s=30)
    assert plan_interval(s, 1)[0] == 30
    interval, calls = plan_interval(s, 3)
    assert interval > 30 and calls <= s.daily_call_limit * 0.9


def test_ebay_listing_adds_postage():
    l = parse_listing({"itemId": "v1|1|0", "title": "RTX 3060", "price": {"value": "150.00", "currency": "GBP"},
                       "shippingOptions": [{"shippingCost": {"value": "4.99", "currency": "GBP"}}],
                       "itemWebUrl": "https://ebay.co.uk/itm/1"}, "GBP")
    assert l.price == 154.99
    assert parse_listing({"itemId": "x", "price": {"value": "1", "currency": "USD"}}, "GBP") is None


# ---------- Vinted ----------

def vinted_page(items):
    """A page shaped like Vinted's: listings inside a Next.js flight chunk."""
    flight = '0:{"other":1}\n5:["$","div",null,{"items":{"items":' + json.dumps(items) + ',"uiState":"SUCCESS"}}]'
    return f'<html><script>self.__next_f.push([1,{json.dumps(flight)}])</script></html>'


def vinted_item(id_, title, price, total, brand="PlayStation", condition="Very good"):
    return {"id": id_, "productItem": {
        "id": id_, "title": title, "url": f"/items/{id_}-x",
        "price": {"amount": f"{price:.2f}", "currencyCode": "GBP"},
        "totalItemPrice": {"amount": f"{total:.2f}", "currencyCode": "GBP"},
        "thumbnailUrl": "https://img/1.webp", "itemBox": {"firstLine": brand, "secondLine": condition}}}


def test_vinted_page_parsed_with_buyer_fee_and_postage():
    [l] = parse_catalog_page(vinted_page([vinted_item(7, "PS5 Disc Edition", 300, 315.70)]), "www.vinted.co.uk", 3.0)
    assert (l.source, l.id, l.item_price, l.fee, l.postage, l.price) == ("vinted", "7", 300, 15.70, 3.0, 318.70)
    assert l.url == "https://www.vinted.co.uk/items/7-x" and l.brand == "PlayStation" and l.condition == "Very good"


def test_vinted_layout_change_is_reported():
    try:
        parse_catalog_page("<html>nothing here</html>", "www.vinted.co.uk", 3.0)
        assert False
    except VintedError as e:
        assert "layout changed" in str(e)


def test_vinted_feed_url_uses_newest_first():
    assert Feed((3025,)).params() == [("catalog[]", "3025"), ("order", "newest_first")]
    assert ("page", "2") in Feed((1, 2), "nike").params(2)


class FakeVintedClient:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def catalog(self, feed, page=1):
        self.calls.append((feed.catalog_ids, page))
        return self.pages.get((feed.catalog_ids, page), [])


def test_vinted_source_pauses_between_page_loads():
    sleeps = []
    client = FakeVintedClient({((1,), 1): [listing(1, "a", 1, "vinted")], ((2,), 1): [listing(2, "b", 1, "vinted")]})
    src = VintedSource(client, [Feed((1,)), Feed((2,))], 60, baseline_pages=3, gap_s=3, sleep=sleeps.append)
    assert [l.id for l in src.scan()] == ["1", "2"] and sleeps == [3]
    src.baseline(None)
    assert client.calls[2:] == [((1,), 1), ((1,), 2), ((2,), 1), ((2,), 2)]  # stops at an empty page


# ---------- the main loop ----------

class FakeSource:
    def __init__(self, name):
        self.name, self.interval_s, self.recent, self.newest = name, 30, [], []

    def baseline(self, since):
        return self.recent

    def scan(self):
        return self.newest


class FakeAlerter:
    def __init__(self):
        self.sent = []

    def send(self, deal):
        self.sent.append(deal)


def make_bot(*sources, now=None):
    return Bot(Settings(**NO_FEES), ITEMS, Store(":memory:"), list(sources), FakeAlerter(),
               now=now or (lambda: 1_800_000_000.0))


def test_full_flow_baseline_then_alerts_by_category():
    ebay = FakeSource("ebay")
    clock = [datetime(2026, 12, 14, tzinfo=timezone.utc).timestamp()]
    bot = make_bot(ebay, now=lambda: clock[0])
    ebay.recent = [listing(i, f"RTX 3060 12GB #{i}", 200 + i) for i in range(10)] + \
                  [listing(100 + i, f"Sony PS5 Disc {i}", 400 + i) for i in range(10)]
    assert bot.baseline_due(ebay)
    bot.run_baseline(ebay)
    assert not bot.baseline_due(ebay)
    assert bot.store.get_baseline("ebay", "RTX 3060 (used)")[1] == 10

    ebay.newest = ebay.recent[:3] + [listing(500, "RTX 3060 bargain", 130), listing(501, "PS5 disc", 280),
                                     listing(502, "RTX 3060 normal", 205)]
    deals = bot.run_scan(ebay)
    assert [d.listing.id for d in deals] == ["500", "501"]
    assert [d.item.category for d in deals] == ["pc", "consoles"]
    assert bot.run_scan(ebay) == []  # already seen: no repeat alerts
    clock[0] += 25 * 3600
    assert bot.baseline_due(ebay)


def test_each_site_has_its_own_usual_price_and_shows_the_others():
    ebay, vinted = FakeSource("ebay"), FakeSource("vinted")
    bot = make_bot(ebay, vinted)
    ebay.recent = [listing(i, "RTX 3060", 250) for i in range(10)]
    vinted.recent = [listing(100 + i, "RTX 3060", 200, "vinted") for i in range(10)]
    bot.run_baseline(ebay)
    bot.run_baseline(vinted)
    vinted.newest = [listing(900, "RTX 3060 quick sale", 140, "vinted")]
    [deal] = bot.run_scan(vinted)
    assert deal.median == 200 and deal.elsewhere == {"ebay": 250}


def test_first_scan_without_history_is_warmup():
    src = FakeSource("vinted")
    bot = make_bot(src)
    src.newest = [listing(1, "RTX 3060", 10, "vinted")]
    assert bot.run_scan(src) == []


def test_rate_limit_slows_only_that_site():
    class Limited(FakeSource):
        def scan(self):
            raise RateLimited("Vinted", 120)
    ebay, vinted = FakeSource("ebay"), Limited("vinted")
    bot = make_bot(ebay, vinted)
    bot.store.set_meta("last_baseline:vinted", str(1_800_000_000.0))
    bot.store.set_meta("last_baseline:ebay", str(1_800_000_000.0))
    assert bot.tick(vinted) == 120
    assert bot.tick(ebay) == 30


# ---------- Discord ----------

class FakeResponse:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeDiscordSession:
    """Pretends to be Discord: opening a DM channel returns an id per bot+user; messages succeed."""
    def __init__(self, responses=None):
        self.calls, self.responses = [], list(responses or [])

    def post(self, url, headers, timeout, json=None, data=None, files=None):
        self.calls.append((url.replace("https://discord.com/api/v10", ""), headers["Authorization"], json, data, files))
        if self.responses:
            return self.responses.pop(0)
        if url.endswith("/users/@me/channels"):
            return FakeResponse(200, {"id": f"dm-{headers['Authorization'][-2:]}-{json['recipient_id']}"})
        return FakeResponse(200, {"id": "msg"})


def test_each_category_dms_you_from_its_own_bot():
    from bot.alerts import DM, Discord
    session = FakeDiscordSession()
    dms = {"pc": DM("token-pc", "123"), "consoles": DM("token-co", "123")}
    alerter = Alerter(CATS, dms, discord=Discord(session))
    s = Settings(**NO_FEES)
    alerter.send(evaluate(listing(1, "RTX 3060", 140), GPU, (200, 20), s))
    alerter.send(evaluate(listing(2, "RTX 3060", 150), GPU, (200, 20), s))
    alerter.send(evaluate(listing(3, "PS5 disc", 280, "vinted"), PS5, (400, 20), s))
    assert [(path, auth) for path, auth, *_ in session.calls] == [
        ("/users/@me/channels", "Bot token-pc"),          # open the DM once per bot...
        ("/channels/dm-pc-123/messages", "Bot token-pc"),
        ("/channels/dm-pc-123/messages", "Bot token-pc"),  # ...then reuse it
        ("/users/@me/channels", "Bot token-co"),
        ("/channels/dm-co-123/messages", "Bot token-co"),
    ]
    assert session.calls[0][2] == {"recipient_id": "123"}
    assert session.calls[4][2]["embeds"][0]["footer"]["text"] == "Console Bot"


def test_weekly_file_is_sent_as_an_attachment():
    from bot.alerts import DM, Discord
    session = FakeDiscordSession()
    alerter = Alerter(CATS, {}, DM("token-pl", "123"), discord=Discord(session))
    assert alerter.send_file("products.csv", b"a,b\n", "Weekly product list")
    path, _, _, data, files = session.calls[1]
    assert path == "/channels/dm-pl-123/messages"
    assert json.loads(data["payload_json"]) == {"content": "Weekly product list"}
    assert files == {"files[0]": ("products.csv", b"a,b\n")}


def test_discord_rate_limit_waits_and_retries_and_setup_errors_dont_crash():
    from bot.alerts import DM, Discord
    waits = []
    session = FakeDiscordSession([FakeResponse(200, {"id": "c1"}), FakeResponse(429, {"retry_after": 2.5})])
    assert Discord(session, sleep=waits.append).send(DM("t", "1"), {"content": "hi"})
    assert waits == [2.5] and len(session.calls) == 3
    blocked = FakeDiscordSession([FakeResponse(403, {"code": 50007, "message": "Cannot send messages to this user"})])
    assert not Discord(blocked).send(DM("t", "1"), {"content": "hi"})


def test_vinted_alert_shows_fee_and_estimated_postage():
    l = Listing("vinted", "1", "PS5", 318.70, 300, 3.0, "u", fee=15.70, postage_estimated=True)
    deal = evaluate(l, PS5, (450, 20), Settings(**NO_FEES), {"ebay": 470})
    fields = {f["name"]: f["value"] for f in build_message(deal, CATS["consoles"], now=1000)["embeds"][0]["fields"]}
    assert fields["💰 You pay"] == "£318.70\n(£300.00 + £15.70 fee)"
    assert fields["🚚 Postage"] == "~£3.00"
    assert fields["📈 Sell price (used)"] == "£450.00 (usual, 20 listings)"
    assert fields["🔁 Usual on eBay"] == "£470.00"
    assert fields["⏳ Found"] == "<t:1000:R>"
    assert fields["🌍 Market"] == "Vinted UK"


def test_alert_has_photo_grid_and_link_buttons():
    l = Listing("ebay", "1", "Asus ROG Strix RTX 3060", 200, 200, 0, "https://ebay/itm/1",
                images=("https://i/1", "https://i/2", "https://i/3"), seller="bob", seller_rating="99.9% (3,471)",
                seller_url="https://www.ebay.co.uk/usr/bob", listed_at="2026-12-15T09:00:00.000Z")
    deal = evaluate(l, GPU, (340, 20), Settings(**NO_FEES))
    msg = build_message(deal, CATS["pc"])
    main, *extra = msg["embeds"]
    assert main["author"]["name"] == "bob · 99.9% (3,471)"
    assert main["image"]["url"] == "https://i/1"
    assert [e["image"]["url"] for e in extra] == ["https://i/2", "https://i/3"]
    assert all(e["url"] == l.url for e in extra)  # same link = one photo grid in Discord
    fields = {f["name"]: f["value"] for f in main["fields"]}
    assert fields["⏳ Listed"] == "<t:1797325200:R>"
    labels = [b["label"] for b in msg["components"][0]["components"]]
    assert labels == ["⚡ Buy on eBay", "eBay Sold", "Vinted", "Seller"]
    assert "LH_Sold=1" in msg["components"][0]["components"][1]["url"]


def test_sample_watchlist_loads():
    settings, categories, items = load_watchlist("watchlist.yaml")
    assert set(categories) == {"pc", "consoles", "clothes", "builds"}
    assert categories["builds"].bot_of == "pc"
    assert categories["consoles"].vinted_catalog_ids == (3025,)
    assert all(i.category in categories for i in items)


def test_usual_price_builds_up_from_scans_over_days():
    src = FakeSource("vinted")
    clock = [1_800_000_000.0]
    bot = make_bot(src, now=lambda: clock[0])
    src.recent = [listing(i, "RTX 3060", 200) for i in range(3)]     # day 1 pull: too few listings
    bot.run_baseline(src)
    assert bot.store.get_baseline("vinted", "RTX 3060 (used)") == (200, 3)
    src.newest = [listing(100 + i, "RTX 3060", 210) for i in range(4)]  # scans spot 4 more
    bot.run_scan(src)
    clock[0] += 86400
    src.recent = []
    bot.run_baseline(src)                                            # day 2: history counts
    assert bot.store.get_baseline("vinted", "RTX 3060 (used)")[1] == 7
    clock[0] += 8 * 86400
    bot.run_baseline(src)                                            # older than history_days: dropped
    assert bot.store.get_baseline("vinted", "RTX 3060 (used)") == (210, 7)  # no fresh data: keeps the last one


def test_cheap_items_skipped_by_min_usual_price():
    item = Item("GTX 1060", "gtx", "pc", ("1060",), min_usual_price=100)
    s = Settings(**NO_FEES)
    assert evaluate(listing(1, "GTX 1060", 30), item, (80, 20), s) is None
    assert evaluate(listing(1, "GTX 1060", 60), item, (120, 20), s) is not None


def test_vinted_loads_more_pages_only_when_a_whole_page_is_new():
    pages = {}
    client = FakeVintedClient(pages)
    src = VintedSource(client, [Feed((1,))], 60, 1, gap_s=0, sleep=lambda s: None, max_pages_per_check=3)
    pages[((1,), 1)] = [listing(i, "x", 1, "vinted") for i in range(100, 110)]
    src.scan()
    assert len(client.calls) == 1                  # first check: just page 1
    pages[((1,), 1)] = [listing(i, "x", 1, "vinted") for i in range(200, 210)]   # all newer
    pages[((1,), 2)] = [listing(i, "x", 1, "vinted") for i in range(105, 115)]   # reaches old ones
    src.scan()
    assert client.calls[1:] == [((1,), 1), ((1,), 2)]
    pages[((1,), 1)] = [listing(i, "x", 1, "vinted") for i in range(205, 215)]   # half new
    src.scan()
    assert client.calls[3:] == [((1,), 1)]



def test_condition_groups_from_each_site():
    assert [vinted_condition(c) for c in ("New with tags", "New without tags", "Very good", "Good", "Satisfactory")] \
        == ["new", "used", "used", "used", "used"]  # new without tags sells as used
    assert ebay_condition(1000, "New") == "new"
    assert ebay_condition(None, "New with tags") == "new"
    assert ebay_condition(1500, "Opened – never used") == "used"
    assert ebay_condition(1500, "New without tags") == "used"
    assert ebay_condition(3000, "Used") == "used"
    assert ebay_condition(2500, "Refurbished") == "used"
    assert ebay_condition(7000, "For parts or not working") == "faulty"
    assert ebay_condition(None, "For parts or not working") == "faulty"


def cond_listing(i, price, cond, source="vinted"):
    return Listing(source, str(i), "RTX 3060", price, price, 0, "u", condition_group=cond)


def test_new_and_used_have_separate_usual_prices_and_faulty_is_ignored():
    src = FakeSource("vinted")
    bot = make_bot(src)
    src.recent = [cond_listing(i, 300, "new") for i in range(6)] + \
                 [cond_listing(100 + i, 200, "used") for i in range(6)] + \
                 [cond_listing(200 + i, 50, "faulty") for i in range(6)]
    bot.run_baseline(src)
    assert bot.store.get_baseline("vinted", "RTX 3060 (new)") == (300, 6)
    assert bot.store.get_baseline("vinted", "RTX 3060 (used)") == (200, 6)
    src.newest = [cond_listing(900, 210, "new"),     # new at 210: 30% under new price -> deal
                  cond_listing(901, 190, "used"),    # used at 190: barely under used price -> no deal
                  cond_listing(902, 60, "faulty")]   # faulty: never alerts
    deals = bot.run_scan(src)
    assert [(d.listing.id, d.median) for d in deals] == [("900", 300)]


def test_ebay_category_keeps_laptops_out_of_ssds():
    from bot.ebay import our_category
    cat = lambda *names: {"categories": [{"categoryId": str(i), "categoryName": n} for i, n in enumerate(names)]}
    assert our_category(cat("Computers/Tablets & Networking", "Laptops & Netbooks", "PC Laptops & Netbooks")) == "other"
    assert our_category(cat("Computers/Tablets & Networking", "Computer Components & Parts", "Solid State Drives")) == "pc"
    assert our_category(cat("Video Games & Consoles", "Video Game Consoles")) == "consoles"
    assert our_category(cat("Clothes, Shoes & Accessories", "Men", "Men's Clothing", "Hoodies & Sweatshirts")) == "clothes"
    assert our_category(cat("Clothes, Shoes & Accessories", "Women", "Women's Clothing", "Coats, Jackets & Waistcoats")) == "other"
    assert our_category({}) is None
    s, cats, items = load_watchlist("watchlist.yaml")
    m = Matcher(items)
    laptop = parse_listing({"itemId": "1", "title": "Dell XPS 13 Laptop 16GB RAM 512GB SSD", "conditionId": "3000",
                            "price": {"value": "400", "currency": "GBP"}, **cat("Computers/Tablets & Networking", "Laptops & Netbooks")}, "GBP")
    assert m.match_listing(laptop) is None
