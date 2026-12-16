import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from bot.alerts import build_message
from bot.config import Category, Item, Settings, load_watchlist
from bot.db import Store
from bot.deals import Deal
from bot.ebay import EbayAuctionSource, parse_listing
from bot.matcher import Matcher
from bot.models import Listing
from bot.runner import Bot, plan_interval
from bot.vinted import Seller, VintedSource, parse_member_page

GPU = Item("RTX 3060", "rtx 3060", "pc", ("rtx", "3060"), (), 50, 600)
CAT = Category("pc", "PC Parts Bot", 1, "X")
NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)


def auction_summary(i=1, bid="100.00", bids=5, post="0.00"):
    return {"itemId": f"v1|{i}|0", "title": "MSI RTX 3060 12GB", "buyingOptions": ["AUCTION"],
            "currentBidPrice": {"value": bid, "currency": "GBP"}, "bidCount": bids,
            "price": {"value": "0.99", "currency": "GBP"}, "itemEndDate": "2026-12-16T12:10:00.000Z",
            "shippingOptions": [{"shippingCost": {"value": post, "currency": "GBP"}}],
            "itemWebUrl": "https://ebay/1", "conditionId": "3000", "condition": "Used"}


def test_auction_price_is_current_bid_plus_ten_percent_plus_postage():
    l = parse_listing(auction_summary(post="5.00"), "GBP", 10)
    assert l.auction_bid == 100 and l.item_price == 110 and l.price == 115 and l.bids == 5
    assert l.ends_at.startswith("2026-12-16T12:10")


def test_fixed_price_listing_is_not_an_auction():
    s = auction_summary()
    s["buyingOptions"], s["price"] = ["FIXED_PRICE"], {"value": "150.00", "currency": "GBP"}
    l = parse_listing(s, "GBP", 10)
    assert l.auction_bid is None and l.price == 150


class FakeEbay:
    def __init__(self, listings):
        self.listings, self.asked = listings, []

    def search_ending(self, q, before, offset=0):
        self.asked.append((q, before))
        return self.listings, False


def test_auction_source_only_asks_for_auctions_ending_soon_and_skips_no_bid_ones():
    with_bids = parse_listing(auction_summary(1, bids=3), "GBP")
    no_bids = parse_listing(auction_summary(2, bids=0), "GBP")
    client = FakeEbay([with_bids, no_bids])
    src = EbayAuctionSource(client, ["(geforce)"], 300, 15, min_bids=1, now=lambda: NOW)
    assert [l.id for l in src.scan()] == [with_bids.id]
    assert client.asked == [("(geforce)", NOW + timedelta(minutes=15))]


class Alerter:
    def __init__(self):
        self.sent = []

    def send(self, deal):
        self.sent.append(deal)


def test_auctions_use_ebay_prices_and_never_go_into_price_history():
    src = EbayAuctionSource(FakeEbay([]), ["q"], 300, 15, now=lambda: NOW)
    bot = Bot(Settings(resale_fee_pct=0, resale_postage=0), [GPU], Store(":memory:"), [src], Alerter(),
              now=lambda: 1_800_000_000.0)
    bot.store.set_baseline("ebay", "RTX 3060 (used)", 250, 20, 1_800_000_000.0)
    first = parse_listing(auction_summary(1, bid="200"), "GBP")
    src.client.listings = [first]
    assert bot.run_scan(src) == []  # first check only remembers what's there
    src.client.listings = [first, parse_listing(auction_summary(2, bid="100"), "GBP")]
    [deal] = bot.run_scan(src)
    assert deal.listing.price == 110 and deal.median == 250
    assert bot.store.history_prices("ebay_auction", 0) == {} and bot.store.catalog_size() == 0
    assert bot.tick(src) == 300  # no daily baseline for auctions


def test_auction_alert_shows_bid_and_end_time():
    l = parse_listing(auction_summary(), "GBP")
    msg = build_message(Deal(l, GPU, 250, 20, 56, 140, False), CAT, now=NOW.timestamp())
    e = msg["embeds"][0]
    fields = {f["name"]: f["value"] for f in e["fields"]}
    assert "AUCTION" in e["title"]
    assert "bid £100.00 +10%, 5 bids" in fields["💰 Est. final price"]
    assert fields["⏰ Ends"].startswith("<t:")
    assert msg["components"][0]["components"][0]["label"] == "🔨 Bid on eBay"


def test_auctions_fit_in_the_daily_ebay_limit():
    s = Settings(scan_interval_s=30, auction_interval_s=300)
    interval, calls = plan_interval(s, 4)
    assert calls <= s.daily_call_limit * 0.9 and interval > 78


# ---------- Vinted fakes ----------

def member_html(uid, feedback, items):
    user = {"id": uid, "anon_id": "x", "login": "remix7332", "feedback_count": feedback, "item_count": items,
            "given_item_count": 0}
    flight = 'junk {"id":%d,"isBusiness":false} ' % uid + json.dumps(user, separators=(",", ":"))
    return "<script>self.__next_f.push([1,%s])</script>" % json.dumps(flight)


def test_member_page_gives_reviews_and_listings():
    assert parse_member_page(member_html(42, 0, 1), "42") == Seller("remix7332", 0, 1, 0)
    assert parse_member_page("<html></html>", "42") is None


class FakeClient:
    def __init__(self, seller):
        self._seller, self.asked = seller, []

    def seller(self, uid):
        self.asked.append(uid)
        return self._seller


def vinted_deal(price=80):
    l = Listing("vinted", "1", "RTX 5080 16GB", price, price, 0, "https://vinted/1",
                seller_url="https://www.vinted.co.uk/member/42", business=False)
    return Deal(l, GPU, 900, 0, 90, 800, True)


def test_new_account_with_one_listing_and_no_reviews_is_skipped():
    src = VintedSource(FakeClient(Seller("remix7332", 0, 1)), [], 60, 1, sleep=lambda s: None)
    assert src.vet(vinted_deal()) is None and src.client.asked == ["42"]


def test_real_seller_passes_and_alert_shows_their_reviews():
    src = VintedSource(FakeClient(Seller("dave", 174, 107)), [], 60, 1, sleep=lambda s: None)
    deal = src.vet(vinted_deal())
    assert deal.listing.seller_rating == "⭐ 174 reviews · 107 listings"
    author = build_message(deal, CAT, now=0)["embeds"][0]["author"]["name"]
    assert author == "Private seller · dave · ⭐ 174 reviews · 107 listings"


def test_new_seller_with_several_listings_still_alerts_and_unreadable_profile_alerts():
    assert VintedSource(FakeClient(Seller("x", 0, 5)), [], 60, 1, sleep=lambda s: None).vet(vinted_deal())
    assert VintedSource(FakeClient(None), [], 60, 1, sleep=lambda s: None).vet(vinted_deal())


# ---------- job lots, bundles, motherboards ----------

def test_job_lots_bundles_and_motherboards_are_ignored():
    settings, _, items = load_watchlist("watchlist.yaml")
    m = Matcher(items, settings.global_exclude)
    pc = lambda t: m.match(t, "pc")
    assert pc("Job lot RTX 3060 x3") is None
    assert pc("RTX 3060 joblot") is None
    assert pc("RTX 3060 and Ryzen 5 5600 bundle") is None
    assert pc("B550 motherboard with 16GB DDR4 3200") is None
    assert pc("MSI RTX 3060 12GB") is not None
    assert m.match("Nike tech fleece bundle x5", "clothes") is None
    assert m.match("Nintendo Switch 2 Mario Kart World bundle", "consoles") is not None  # console + game is fine


def test_auction_with_buy_it_now_is_priced_at_buy_it_now():
    s = auction_summary(bid="37.10", bids=0)
    s["buyingOptions"], s["price"] = ["AUCTION", "FIXED_PRICE"], {"value": "120.00", "currency": "GBP"}
    l = parse_listing(s, "GBP", 10)
    assert l.auction_bid is None and l.price == 120


def test_new_listings_search_includes_auctions():
    from bot.ebay import EbayClient
    flt = EbayClient.__new__(EbayClient)
    flt.country, flt.currency = "GB", "GBP"
    assert "AUCTION" in EbayClient._filter(flt, None)


class _Src:
    def __init__(self, name):
        self.name = name


def _bot(**kw):
    return Bot(Settings(resale_fee_pct=0, resale_postage=0, **kw), [GPU], Store(":memory:"), [], Alerter(),
               now=lambda: 1_800_000_000.0)


def test_just_started_auction_needs_a_real_bid_but_ending_ones_dont():
    bot = _bot(new_auction_min_bid_pct=40)
    cheap = Deal(parse_listing(auction_summary(bid="0.99", bids=0), "GBP"), GPU, 250, 20, 200, 99, False)
    real = Deal(parse_listing(auction_summary(bid="120", bids=0), "GBP"), GPU, 250, 20, 100, 47, False)
    assert bot._early_auction_ok(_Src("ebay"), cheap) is None          # 99p start says nothing
    assert bot._early_auction_ok(_Src("ebay"), real) is real
    assert bot._early_auction_ok(_Src("ebay_auction"), cheap) is cheap  # ending soon: the bid is real


def test_new_auction_alert_is_labelled_differently_from_ending_one():
    l = parse_listing(auction_summary(), "GBP")
    new = build_message(Deal(l, GPU, 250, 20, 56, 140, False), CAT, now=NOW.timestamp())["embeds"][0]
    ending = build_message(Deal(replace(l, source="ebay_auction"), GPU, 250, 20, 56, 140, False), CAT,
                           now=NOW.timestamp())["embeds"][0]
    assert new["title"].startswith("🆕 NEW AUCTION") and "just started" in new["description"]
    assert ending["title"].startswith("🔨 AUCTION ENDING") and "ending soon" in ending["description"]


def test_auction_bids_never_become_usual_prices():
    bot = _bot()
    bot._record(_Src("ebay"), [parse_listing(auction_summary(bid="100"), "GBP")], 1_800_000_000.0)
    assert bot.store.history_prices("ebay", 0) == {}
