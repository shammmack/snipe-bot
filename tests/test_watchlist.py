"""Checks the real watchlist.yaml sorts realistic titles to the right item (or ignores them)."""
import pytest

from bot.config import load_watchlist
from bot.matcher import Matcher
from bot.models import Listing

SETTINGS, CATEGORIES, ITEMS = load_watchlist("watchlist.yaml")
MATCHER = Matcher(ITEMS, SETTINGS.global_exclude)


def match(title, brand=None):
    item = MATCHER.match(Listing("vinted", "1", title, 1, 1, 0, "u", brand=brand).match_text)
    return item.name if item else None


@pytest.mark.parametrize("title, expected", [
    ("MSI GeForce RTX 3060 Ventus 2X 12GB dual fan", "RTX 3060"),
    ("ASUS RTX3060Ti Dual OC", "RTX 3060 Ti"),
    ("Gigabyte RTX 4070 Ti Super Gaming OC 16GB", "RTX 4070 Ti Super"),
    ("RTX 4070 SUPER Founders Edition", "RTX 4070 Super"),
    ("EVGA GTX 1660 Super", "GTX 1660 Super"),
    ("Sapphire Pulse RX 6700XT 12GB", "RX 6700 XT"),
    ("XFX Radeon RX 7900 XTX Merc", "RX 7900 XTX"),
    ("Radeon RX 7900 XT 20GB", "RX 7900 XT"),
    ("RTX 3060 laptop", None),
    ("RTX 4090 Founders", None),
    ("RTX 3080 faulty no display", None),
    ("Gaming PC RTX 3060 Ryzen 5 3600 16GB", "Gaming PC"),  # a whole PC, not a part
    ("Corsair Vengeance LPX 16GB (2x8GB) DDR4 3200MHz", "DDR4 16GB"),
    ("32GB (2x16GB) DDR5 6000 Kingston Fury", "DDR5 32GB"),
    ("Crucial 16GB DDR4 SODIMM laptop RAM", "Laptop DDR4 16GB"),
    ("8GB DDR3 laptop ram", None),
    ("AMD Ryzen 7 5800X3D", "Ryzen 7 5800X3D"),
    ("Ryzen 5 5600X boxed with cooler", "Ryzen 5 5600X"),
    ("Ryzen 5 5600 tray", "Ryzen 5 5600"),
    ("Ryzen 5 5600G", None),
    ("Ryzen 5 3600 + B450 motherboard bundle", None),
    ("MSI MAG B550 Tomahawk", None),  # motherboards aren't watched
    ("NZXT Kraken Elite 360 RGB", "NZXT Kraken 360"),
    ("Razer Kraken headset", None),
    ("Arctic Liquid Freezer III 360", "Arctic Liquid Freezer 360"),
    ("Samsung 990 Pro 2TB NVMe M.2", "NVMe SSD 2TB"),
    ("Samsung 870 EVO 1TB SSD", "2.5in SSD 1TB"),
    ("WD 1TB HDD", None),
    ("Addlink 2tb ssd 2230", "NVMe SSD 2TB"),
])

def test_pc_parts(title, expected):
    assert match(title) == expected


def test_vinted_listing_only_matches_its_feeds_category():
    xbox = Listing("vinted", "1", "Xbox 1tb ssd new", 600, 600, 0, "u", brand="Microsoft", category="consoles")
    assert MATCHER.match_listing(xbox) is None
    ssd = Listing("vinted", "2", "Samsung 870 EVO 1TB SSD", 60, 60, 0, "u", category="pc")
    assert MATCHER.match_listing(ssd).name == "2.5in SSD 1TB"


@pytest.mark.parametrize("title, brand, expected", [
    ("Stone Island crewneck jumper navy L", "Stone Island", "Stone Island Hoodie & Knit"),
    ("Moncler Maya puffer jacket size 3", "Moncler", "Moncler Jacket"),
    ("Polo Ralph Lauren cable knit jumper", "Ralph Lauren", "Ralph Lauren Hoodie & Knit"),
    ("Ralph Lauren polo shirt", "Ralph Lauren", "Ralph Lauren Top"),
    ("Tech fleece hoodie black M", "Nike", "Nike Tech Fleece Hoodie"),
    ("Nike tech fleece joggers", "Nike", "Nike Tech Fleece Joggers"),
    ("Air Jordan hoodie", "Nike", "Jordan Hoodie & Knit"),
    ("Nuptse 700 puffer", "The North Face", "The North Face Jacket"),
    ("C.P. Company goggle jacket", "C.P. Company", "C.P. Company Jacket"),
    ("Arc'teryx Beta LT shell", "Arc'teryx", "Arc'teryx Jacket"),
    ("Corteiz cargos", "Corteiz", "Corteiz Bottoms"),
    ("Trapstar tracksuit", "Trapstar", "Trapstar Tracksuit"),
    ("Trapstar tracksuit bottoms", "Trapstar", "Trapstar Bottoms"),
    ("Moncler jacket 1:1 rep", "Moncler", None),
    ("Stone Island jumper age 12", "Stone Island", None),
    ("Barbour wax jacket small tear", "Barbour", None),
    ("Plain hoodie", "Zara", None),
    ("Stone Island x Dave Men's Grey Cotton T Shirt Crew Neck T-Shirt Large", "Stone Island", "Stone Island Top"),
    ("Stone Island crewneck sweatshirt", "Stone Island", "Stone Island Hoodie & Knit"),
    ("Polo Ralph Lauren gilets body warmer", "Polo Ralph Lauren", "Ralph Lauren Jacket"),
])
def test_clothes(title, brand, expected):
    assert match(title, brand) == expected


@pytest.mark.parametrize("title, brand, expected", [
    ("Nintendo Switch 2 Mario Kart World bundle", "Nintendo", "Nintendo Switch 2"),
    ("Nintendo Switch OLED white", "Nintendo", "Nintendo Switch OLED"),
    ("Nintendo Switch neon red/blue", "Nintendo", None),
    ("Nintendo Switch Lite turquoise", "Nintendo", None),
    ("PS5 Disc Edition 825GB", "PlayStation", "PS5 Disc"),
    ("Sony PlayStation 5 Digital Edition", "PlayStation", "PS5 Digital"),
    ("PS5 slim disc version", "Sony", "PS5 Slim Disc"),
    ("PS5 Slim Digital 1TB", "PlayStation", "PS5 Slim Digital"),
    ("PS5 Pro 2TB boxed", "PlayStation", "PS5 Pro"),
    ("PS5 Pro controller", "PlayStation", None),
    ("Brand new ps5 disc drive with FIFA", "PlayStation", None),
    ("Xbox Series X 1TB with controller", "Xbox", "Xbox Series X"),
    ("Xbox Series S 512GB", "Xbox", "Xbox Series S"),
    ("Xbox Series X|S game Forza", "Xbox", None),
    ("Xbox one S bundle", "Xbox", None),
])
def test_consoles(title, brand, expected):
    item = MATCHER.match_listing(Listing("vinted", "1", title, 1, 1, 0, "u", brand=brand, category="consoles"))
    assert (item.name if item else None) == expected


def test_group_settings_apply():
    by_name = {i.name: i for i in ITEMS}
    assert by_name["RTX 3060"].min_usual_price == 100
    assert by_name["Moncler Jacket"].discount_pct == 40
    assert "rep" in by_name["Moncler Jacket"].exclude
