import pytest

from bot.alerts import build_message
from bot.builds import load_builds
from bot.config import Settings, discord_from_env, load_watchlist
from bot.db import Store
from bot.models import Listing
from bot.products import load_products
from bot.runner import Bot

SETTINGS, CATS, ITEMS = load_watchlist("watchlist.yaml")
PRODUCTS = load_products("products.yaml", ITEMS)
VALUER = load_builds("builds.yaml", PRODUCTS, ITEMS)
USED = {p.name: p.sell_used for p in PRODUCTS}
PC = next(i for i in ITEMS if i.name == "Gaming PC")


def parts(title, desc=""):
    return {p.kind: p.name for p in VALUER.value(title, desc).parts}


def test_reads_specs_from_title_and_description():
    found = parts("RGB Gaming PC RTX 4070 Super i7-13700K 32GB DDR5 2TB NVMe",
                  "Lian Li O11 Dynamic EVO, 9x Lian Li Uni Fan SL, Arctic Liquid Freezer III 360 AIO, "
                  "MSI Z790 Tomahawk")
    assert found == {"GPU": "RTX 4070 Super", "CPU": "i7-13700K", "RAM": "DDR5 32GB", "SSD": "NVMe SSD 2TB",
                     "Motherboard": "Z790 board", "AIO": "Arctic Liquid Freezer III 360", "Case": "Lian Li O11 Dynamic EVO",
                     "Fans": "9x Lian Li Uni Fan SL"}


@pytest.mark.parametrize("title, kind, expected", [
    ("Gaming PC RTX 3060 Ti", "GPU", "RTX 3060 Ti"),
    ("Gaming PC RTX 3060 12GB", "GPU", "RTX 3060"),
    ("PC RX 7900 XTX", "GPU", "RX 7900 XTX"),
    ("PC Radeon RX 7900 XT 20GB", "GPU", "RX 7900 XT"),
    ("PC Ryzen 7 7800X3D", "CPU", "Ryzen 7 7800X3D"),
    ("PC R5 5600X", "CPU", "Ryzen 5 5600X"),
    ("PC i5-12400F", "CPU", "i5-12400F"),
    ("PC Core Ultra 7 265K", "CPU", "Core Ultra 7 265K"),
    ("PC 16GB 3600MHz RAM", "CPU", None),          # 3600MHz isn't a Ryzen 5 3600
    ("PC 2x16GB DDR4", "RAM", "DDR4 32GB"),
    ("PC Ryzen 5 7600 32GB RAM", "RAM", "DDR5 32GB"),  # AM5 is DDR5 only
    ("PC 1TB M.2 NVMe", "SSD", "NVMe SSD 1TB"),
    ("PC 1TB HDD", "SSD", None),
    ("PC B550 motherboard", "Motherboard", "B550 board"),
    ("PC with Noctua NH-D15 air cooler", "AIO", None),  # only AIOs count
    ("PC in a cheap RGB case", "Case", None),           # only well-known cases count
    ("PC in a Corsair 4000D Airflow case", "Case", "Corsair 4000D"),
    ("Gaming PC, case: Fractal Design North", "Case", "Fractal Design case"),
    ("PC, NZXT H5 Flow tower", "Case", "NZXT H5 Flow"),
    ("PC be quiet! Pure Base 500DX case", "Case", "be quiet Pure Base 500DX"),
    ("SFF PC in NCASE M1 V6", "Case", "NCASE"),
    ("ITX build Meshlicious", "Case", "Meshlicious"),
    ("Mini ITX PC Cooler Master NR200P", "Case", "NR200"),
    ("PC Corsair 32GB RAM RTX 4070", "Case", None),     # Corsair RAM, not a Corsair case
    ("PC Corsair 32GB RAM, generic case", "Case", None),
    ("PC MSI RTX 4070 Ventus case RGB", "Case", None),  # MSI GPU
    ("PC Lian Li Uni Fan SL", "Case", None),             # Lian Li fans only
    ("PC be quiet Silent Base 802 case", "Case", "be quiet case"),  # brand only
    # versions: the most specific model wins
    ("PC Lian Li O11 Dynamic EVO XL", "Case", "Lian Li O11 Dynamic EVO XL"),
    ("PC Lian Li O11 Dynamic Mini", "Case", "Lian Li O11 Dynamic Mini"),
    ("PC Lian Li O11 Air Mini", "Case", "Lian Li O11 Air Mini"),
    ("PC Lian Li O11 Vision Compact", "Case", "Lian Li O11 Vision Compact"),
    ("PC O11D EVO", "Case", "Lian Li O11 Dynamic EVO"),
    ("PC Hyte Y70 Touch Infinite", "Case", "HYTE Y70 Touch Infinite"),
    ("PC Arctic Liquid Freezer II 360", "AIO", "Arctic Liquid Freezer II 360"),
    ("PC Arctic Liquid Freezer 360 AIO", "AIO", "Arctic Liquid Freezer 360"),   # no version: your price
    ("PC NZXT Kraken Elite 360 2024", "AIO", "NZXT Kraken Elite 360 2024"),
    ("PC NZXT Kraken Elite 360", "AIO", "NZXT Kraken Elite 360"),
    ("PC Kraken X63", "AIO", "NZXT Kraken X63"),
    ("PC Corsair H150i Elite LCD XT", "AIO", "Corsair H150i Elite LCD XT"),
    ("PC Lian Li Galahad II Trinity Performance 360", "AIO", "Lian Li Galahad II Trinity Performance 360"),
    ("PC Lian Li Galahad II Trinity 360", "AIO", "Lian Li Galahad II Trinity 360"),
    ("PC DeepCool LS720", "AIO", "DeepCool LS720"),
    ("PC Thermalright Frozen Notte 360", "AIO", "Thermalright Frozen Notte 360"),
    ("PC MSI MAG CoreLiquid 360R", "AIO", "MSI MAG CoreLiquid 360R"),
    ("PC Corsair 360mm AIO", "AIO", "Corsair 360mm AIO"),      # brand + size
    ("PC Ryujin cooler", "AIO", "ASUS AIO"),
    ("PC 360mm AIO RGB", "AIO", None),                         # unbranded AIOs don't count
    ("PC Corsair 32GB RAM, 360mm AIO", "AIO", None),           # Corsair RAM
])
def test_parts(title, kind, expected):
    assert parts(title).get(kind) == expected


@pytest.mark.parametrize("title, expected", [
    ("PC 6x Asiahorse Dawn Pro fans", "6x Asiahorse Dawn Pro"),
    ("PC 6x Asiahorse Dawn fans", "6x Asiahorse Dawn"),
    ("PC 3x Lian Li Uni Fan SL Infinity", "3x Lian Li Uni Fan SL Infinity"),
    ("PC 3x Lian Li Uni Fan SL120 V2", "3x Lian Li Uni Fan SL V2"),
    ("PC Lian Li TL LCD fans x3", "3x Lian Li Uni Fan TL LCD"),
    ("PC 2x Noctua NF-A12x25 G2", "2x Noctua NF-A12x25 G2"),
    ("PC 2x Noctua NF-A12x25", "2x Noctua NF-A12x25"),
    ("PC Phanteks T30 x3", "3x Phanteks T30-120"),
    ("PC 5 pack Arctic P12 Max", "5x Arctic P12 Max"),
    ("PC 4x Corsair iCUE Link QX120", "4x Corsair QX120"),
    ("PC 3x be quiet Silent Wings Pro 4", "3x be quiet Silent Wings Pro 4"),
    ("PC 6 Thermaltake fans", "3x Thermaltake fans"),
    ("PC Jonsbo SL-120 fans", "3x Jonsbo SL-120"),
    ("PC with 6 RGB fans", None),                         # unbranded
    ("PC Corsair 4000D case with 3 fans", None),          # Corsair case, not Corsair fans
])
def test_fans(title, expected):
    assert parts(title).get("Fans") == expected


class Source:
    name, interval_s = "vinted", 60

    def __init__(self, listings, description):
        self.listings, self.description, self.described = listings, description, []

    def scan(self):
        return self.listings

    def baseline(self, since):
        return []

    def describe(self, listing):
        self.described.append(listing.id)
        return self.description


class Alerter:
    def __init__(self):
        self.sent = []

    def send(self, deal):
        self.sent.append(deal)


def pc(i, title, price):
    return Listing("vinted", str(i), title, price + 3, price, 3, f"https://vinted/{i}", postage_estimated=True,
                   category="builds")


def run(title, price, description):
    src = Source([pc(1, "old", 100)], description)
    bot = Bot(SETTINGS, ITEMS, Store(":memory:"), [src], Alerter(), now=lambda: 1_800_000_000.0, builds=VALUER)
    bot.run_scan(src)  # warm-up
    src.listings = [pc(2, title, price)]
    return bot.run_scan(src), bot, src


def test_cheap_pc_alerts_with_parts_and_20_percent_profit():
    desc = "Ryzen 7 7800X3D, 32GB DDR5, 2TB NVMe, B650 board, NZXT Kraken 360"
    [deal], bot, src = run("Gaming PC RTX 4070 Super", 900, desc)
    assert src.described == ["2"]
    assert deal.listing.price == 920  # Vinted: £20 delivery for a PC instead of £3
    expected = USED["RTX 4070 Super"] + USED["Ryzen 7 7800X3D"] + USED["DDR5 32GB"] + USED["NVMe SSD 2TB"] + 80 \
        + USED["NZXT Kraken 360"]
    assert deal.median == expected
    assert deal.est_profit == round(expected - 6 * SETTINGS.resale_postage - 920, 2)
    assert deal.est_profit / 920 >= 0.20
    assert bot.store.catalog_size() == 0 and bot.store.history_prices("vinted", 0) == {}  # not in usual prices
    msg = build_message(deal, CATS["builds"], now=0)
    fields = {f["name"]: f["value"] for f in msg["embeds"][0]["fields"]}
    assert "GPU: RTX 4070 Super" in fields["🧩 Parts (used, sold separately)"]
    assert "% profit" in fields["🤑 Est. profit"]


def test_pc_under_20_percent_profit_is_not_sent():
    deals, _, _ = run("Gaming PC RTX 4070 Super", 1300, "Ryzen 7 7800X3D, 32GB DDR5, 2TB NVMe, B650 board")
    assert deals == []


def test_pc_without_a_known_graphics_card_is_not_sent():
    deals, _, _ = run("Gaming PC great condition", 100, "Intel Core i7, 16GB RAM, 1TB SSD")
    assert deals == []


def test_unknown_cpu_counts_as_nothing_but_still_alerts():
    [deal], _, _ = run("Gaming PC i7 RTX 4070 Super", 450, "16GB RAM")
    assert {p.kind for p in deal.parts} == {"GPU", "RAM"}
    assert "CPU not recognised" in build_message(deal, CATS["builds"], now=0)["embeds"][0]["description"]


def test_builds_dm_through_the_pc_bot(monkeypatch):
    monkeypatch.setenv("DISCORD_USER_ID", "1")
    monkeypatch.setenv("DISCORD_BOT_TOKEN_PC", "pc-token")
    for k in ("DISCORD_BOT_TOKEN", "DISCORD_BOT_TOKEN_BUILDS"):
        monkeypatch.delenv(k, raising=False)
    dms, _ = discord_from_env(CATS)
    assert dms["builds"].token == "pc-token"
