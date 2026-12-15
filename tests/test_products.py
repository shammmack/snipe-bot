import csv
import io

import pytest

from bot.config import Item, Settings, load_watchlist
from bot.db import Store
from bot.deals import evaluate
from bot.models import Listing
from bot.products import Product, ProductMatcher, catalog_csv, group_name, load_products, model_and_colour
from bot.runner import Bot

RL_JACKET = Item("Ralph Lauren Jacket", "ralph lauren", "clothes", ("ralph lauren|polo ralph lauren", "jacket"))
GPU = Item("RTX 3060", "geforce", "pc", ("3060",))
HARRINGTON = Product("Ralph Lauren Harrington Jacket", "Ralph Lauren Jacket", ("harrington",), (), 120, 55)
RL_GENERIC = Product("Ralph Lauren Jacket", "Ralph Lauren Jacket", sell_used=40)
GPU_PRICE = Product("RTX 3060", "RTX 3060", sell_new=230, sell_used=170)
NO_FEES = dict(resale_fee_pct=0, resale_postage=0)


def lst(i, title, price, cond="used", category=None, brand=None):
    return Listing("vinted", str(i), title, price, price, 0, f"https://v/{i}", condition_group=cond,
                   category=category, brand=brand)


def test_most_specific_product_wins():
    pm = ProductMatcher([RL_GENERIC, HARRINGTON])
    assert pm.match(RL_JACKET, "Ralph Lauren Harrington jacket navy M") is HARRINGTON
    assert pm.match(RL_JACKET, "Ralph Lauren quilted jacket") is RL_GENERIC
    assert ProductMatcher([HARRINGTON]).match(RL_JACKET, "Ralph Lauren quilted jacket") is None


def test_sell_estimate_is_used_before_listing_prices():
    s = Settings(**NO_FEES)
    deal = evaluate(lst(1, "RTX 3060", 120), GPU, (140, 3), s, product=GPU_PRICE)  # only 3 listings: estimate still works
    assert (deal.median, deal.price_from, deal.est_profit, deal.product) == (170, "estimate", 50, "RTX 3060")
    assert evaluate(lst(2, "RTX 3060", 160, "new"), GPU, None, s, product=GPU_PRICE).median == 230
    assert evaluate(lst(3, "RTX 3060", 120), GPU, None, s, product=Product("RTX 3060", "RTX 3060")) is None


def test_clothes_grouped_by_model_and_colour():
    assert model_and_colour("Ralph Lauren Harrington Jacket Navy Size M BNWT", RL_JACKET) == ("harrington", "navy")
    assert group_name("Polo Ralph Lauren harrington jacket - navy, large", RL_JACKET) == "harrington · navy"
    assert group_name("Ralph Lauren jacket navy", RL_JACKET) == "(no model) · navy"
    assert group_name("Ralph Lauren jacket", RL_JACKET) == "(no model) · (no colour)"
    assert group_name("Ralph Lauren quilted jacket charcoal", RL_JACKET) == "quilted · grey"   # similar colours merged
    assert group_name("Ralph Lauren jacket light blue", RL_JACKET) == "(no model) · light blue"
    si = Item("Stone Island Jacket", "stone island", "clothes", ("stone island", "jacket"))
    assert group_name("Stone Island ghost jacket black", si) == "ghost · black"       # brand isn't a colour
    assert group_name("Stone Island jacket in stone", si) == "(no model) · beige"


def test_products_file_checks_items_exist(tmp_path):
    f = tmp_path / "products.yaml"
    f.write_text("products:\n  - {name: RTX 3060, sell_used: 170, sell_new: }\n"
                 "  - {name: RL Harrington, item: Ralph Lauren Jacket, must: [harrington], sell_used: 55}\n")
    ps = load_products(f, [GPU, RL_JACKET])
    assert [(p.name, p.item, p.sell_new, p.sell_used) for p in ps] == [
        ("RTX 3060", "RTX 3060", None, 170), ("RL Harrington", "Ralph Lauren Jacket", None, 55)]
    f.write_text("products:\n  - {name: Mystery, item: Not an item}\n")
    with pytest.raises(ValueError):
        load_products(f, [GPU])
    assert load_products(tmp_path / "missing.yaml", [GPU]) == []


def test_repo_products_file_loads():
    _, _, items = load_watchlist("watchlist.yaml")
    products = load_products("products.yaml", items)
    assert {p.name for p in products} >= {"RTX 3060", "Ralph Lauren Jacket", "PS5 Slim Disc"}


class Src:
    name, interval_s = "vinted", 60

    def __init__(self):
        self.recent, self.newest = [], []

    def baseline(self, since):
        return self.recent

    def scan(self):
        return self.newest


class Alerts:
    def __init__(self):
        self.sent = []

    def send(self, deal):
        self.sent.append(deal)


def test_catalog_keeps_everything_and_exports_csv():
    src = Src()
    clock = [1_800_000_000.0]
    bot = Bot(Settings(**NO_FEES), [RL_JACKET, GPU], Store(":memory:"), [src], Alerts(), now=lambda: clock[0],
              products=[RL_GENERIC, HARRINGTON, GPU_PRICE])  # a general item price mustn't hide clothes titles
    src.recent = [lst(1, "Ralph Lauren Harrington jacket M", 50, brand="Ralph Lauren"),
                  lst(2, "Ralph Lauren Harrington jacket L", 60, brand="Ralph Lauren"),
                  lst(3, "Ralph Lauren quilted jacket black", 35, brand="Ralph Lauren"),
                  lst(4, "Ralph Lauren Quilted Jacket Black XL", 45, brand="Ralph Lauren"),
                  lst(5, "MSI RTX 3060 12GB", 180, "new"),
                  lst(6, "RTX 3060 faulty", 30, "faulty")]
    bot.run_baseline(src)
    bot.run_baseline(src)  # seeing the same listings again doesn't count them twice
    rows = {(r["kind"], r["product"], r["condition"]): r for r in bot.store.catalog_rows()}
    assert set(rows) == {("product", "Ralph Lauren Harrington Jacket", "used"),
                         ("title", "quilted · black", "used"),
                         ("product", "RTX 3060", "new")}
    assert rows[("product", "Ralph Lauren Harrington Jacket", "used")]["count"] == 2
    q = rows[("title", "quilted · black", "used")]
    assert (q["count"], q["min_price"], q["max_price"]) == (2, 35, 45)

    table = list(csv.DictReader(io.StringIO(catalog_csv(bot.store.catalog_rows(), [HARRINGTON, GPU_PRICE]).decode())))
    by_name = {(r["product_or_group"], r["condition"]): r for r in table}
    assert by_name[("Ralph Lauren Harrington Jacket", "used")]["sell_price_estimate"] == "55.00"
    assert by_name[("quilted · black", "used")]["row"] == "unsorted (model · colour)"
    assert by_name[("quilted · black", "used")]["average"] == "40.00"
    assert by_name[("RTX 3060", "new")]["sell_price_estimate"] == "230.00"


def test_weekly_export_timing():
    clock = [1_800_000_000.0]
    calls = []
    bot = Bot(Settings(), [GPU], Store(":memory:"), [], Alerts(), now=lambda: clock[0], exporter=lambda: calls.append(1))
    bot.store.set_meta("first_start", str(clock[0]))
    bot.maybe_export()
    clock[0] += 2 * 86400            # first list after 2 days
    bot.maybe_export()
    bot.maybe_export()
    clock[0] += 6 * 86400
    bot.maybe_export()
    clock[0] += 1 * 86400            # then every 7 days
    bot.maybe_export()
    assert len(calls) == 2


def test_gilet_gets_the_gilet_price_not_the_jacket_model():
    from bot.config import load_watchlist
    from bot.matcher import Matcher
    from bot.models import Listing
    from bot.products import ProductMatcher, load_products
    _, _, items = load_watchlist("watchlist.yaml")
    pm, m = ProductMatcher(load_products("products.yaml", items)), Matcher(items)

    def product(title):
        listing = Listing("ebay", "1", title, 50, 50, 0, "u")
        return pm.match(m.match_listing(listing), listing.match_text).name

    assert product("The North Face Nuptse 700 Down Puffer Gilet Full Zip") == "The North Face Gilet Jacket"
    assert product("The North Face Nuptse 1996 puffer jacket") == "The North Face Nuptse Jacket"
    assert product("Barbour International shacket") == "Barbour Overshirt Jacket"
