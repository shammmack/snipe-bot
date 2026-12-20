from bot.config import load_wanted, load_watchlist
from bot.db import Store
from bot.models import Listing
from bot.phone import Phone, wanted_payload
from bot.runner import Bot

SETTINGS, CATS, ITEMS = load_watchlist("watchlist.yaml")
WANTED = load_wanted("watchlist.yaml", CATS)


class Src:
    name, interval_s = "ebay", 60

    def __init__(self):
        self.listings = []

    def scan(self):
        return self.listings


class Discord:
    def __init__(self):
        self.sent = []

    def send(self, deal):
        self.sent.append(deal)


class FakePhone:
    def __init__(self):
        self.sent = []

    def wanted(self, listing, item):
        self.sent.append((listing, item))


def listing(i, title, price, cat="pc", cond="used"):
    return Listing("ebay", str(i), title, price, price, 0, f"https://ebay/{i}", category=cat, condition="Used",
                   condition_group=cond)


def run(*ls):
    src, discord, phone = Src(), Discord(), FakePhone()
    bot = Bot(SETTINGS, ITEMS, Store(":memory:"), [src], discord, now=lambda: 1_800_000_000.0,
              wanted=WANTED, phone=phone)
    src.listings = [listing(0, "warmup", 1)]
    bot.run_scan(src)
    src.listings = list(ls)
    bot.run_scan(src)
    return phone.sent, discord.sent


def test_wanted_list_loads():
    [w] = WANTED
    assert w.name == "ASUS Prime RX 9070 XT" and w.max_price == 800


def test_prime_9070_xt_under_800_goes_to_the_phone_not_discord():
    phone, discord = run(listing(1, "ASUS Prime Radeon RX 9070XT OC 16GB", 749.99))
    assert [i.name for _, i in phone] == ["ASUS Prime RX 9070 XT"]
    assert all(not getattr(d, "wanted", False) for d in discord)


def test_not_sent_when_over_max_wrong_card_or_a_pc():
    phone, _ = run(listing(1, "ASUS Prime RX 9070 XT", 820),          # over £800
                   listing(2, "ASUS Prime RX 9070 16GB", 600),        # not an XT
                   listing(3, "ASUS TUF RX 9070 XT", 650),            # not a Prime
                   listing(4, "Gaming PC ASUS Prime RX 9070 XT", 700, cat="builds"),
                   listing(5, "ASUS Prime RX 9070 XT faulty", 300, cond="faulty"))
    assert phone == []


def test_phone_message():
    l = listing(1, "ASUS Prime RX 9070 XT", 760)
    p = wanted_payload(l, WANTED[0])
    assert p["title"] == "Wanted: ASUS Prime RX 9070 XT £760" and p["click"] == "https://ebay/1"
    assert "£40.00 under your £800 max" in p["message"] and p["priority"] == 5


def test_phone_posts_to_ntfy():
    class S:
        def post(self, url, json, timeout):
            self.call = (url, json)
            return type("R", (), {"status_code": 200, "text": ""})()
    s = S()
    assert Phone("my-topic", session=s).wanted(listing(1, "ASUS Prime RX 9070 XT", 700), WANTED[0])
    assert s.call[0] == "https://ntfy.sh" and s.call[1]["topic"] == "my-topic"
