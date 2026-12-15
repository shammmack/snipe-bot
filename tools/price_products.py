"""Writes products.yaml with sell prices: Claude's estimates blended with the bot's own listing data.

Usage: python tools/price_products.py products.yaml products.csv   (products.csv from the product-list branch)
"""
import sys

OUT = sys.argv[1]

def r5(x):
    return int(round(x / 5.0) * 5)

# ---- real listing data (product list CSV from the bot: Vinted + eBay) ----
import csv, statistics
DATA = {}       # (product or item name, condition) -> listing totals (one per sighting, max 20 per row)
if len(sys.argv) > 2:
    for x in csv.DictReader(open(sys.argv[2], encoding="utf-8")):
        vals = [float(x["average"])] * min(int(x["times_seen"]), 20)
        name = x["product_or_group"] if x["row"] == "product" else x["item"]
        DATA.setdefault((name, x["condition"]), []).extend(vals)
SOLD_FACTOR = 0.8   # things sell for ~80% of the typical asking price (checked: Barbour shacket, Tech Fleece set)
STATS = {"data": 0, "kept": 0}

def from_data(name, cond, prior):
    """Blends my estimate with real listings: the more listings, the more the data decides."""
    # listings far from the expected price are something else (a laptop "with SSD", a fake, a bundle)
    vals = [v for v in DATA.get((name, cond), []) if prior / 2.5 <= v - 4 <= prior * 2.5]
    if not vals:
        STATS["kept"] += 1
        return prior
    data_price = max(5.0, SOLD_FACTOR * (statistics.median(vals) - 4))
    w = min(1.0, len(vals) / 10)
    STATS["data"] += 1
    est = w * data_price + (1 - w) * prior
    return int(round(est)) if est < 40 else r5(est)

# your own prices (tools/my_prices.csv) always win
from pathlib import Path
MY = {}
_my = Path(__file__).with_name("my_prices.csv")
if _my.exists():
    for r in csv.DictReader(l for l in open(_my, encoding="utf-8") if not l.startswith("#")):
        MY[r["product"].strip()] = tuple(float(r[k]) if (r.get(k) or "").strip() else None for k in ("used", "new"))
STATS["mine"] = 0

def num(x):
    return int(x) if float(x).is_integer() else x

lines = []
def add(name, used, new, item=None, must=None, exclude=None, comment=None, raw=False):
    if not raw:  # raw: prices already worked out from the data
        used = from_data(name, "used", used)
        new = max(from_data(name, "new", new), used)
    if name in MY:
        mu, mn = MY.pop(name)
        used = num(mu) if mu is not None else used
        new = num(mn) if mn is not None else max(new, used)
        STATS["mine"] += 1
        comment = "your price"
    parts = [f'name: "{name}"']
    if item:
        parts.append(f'item: "{item}"')
    if must:
        parts.append("must: [" + ", ".join(f'"{m}"' for m in must) + "]")
    if exclude:
        parts.append("exclude: [" + ", ".join(f'"{x}"' for x in exclude) + "]")
    parts.append(f"sell_new: {new}")
    parts.append(f"sell_used: {used}")
    lines.append("  - {" + ", ".join(parts) + "}" + (f"  # {comment}" if comment else ""))

def section(title):
    lines.append("")
    lines.append(f"  # ---- {title} ----")

# ---------------- GPUs ----------------
# used price for the cheaper/basic versions (Palit, Gainward, Zotac, MSI Ventus, Asus Dual, PNY,
# Inno3D, Gigabyte Windforce/Eagle, Founders Edition). (used, new)
GPUS = {
    "GTX 1060": (90, 105), "GTX 1070": (115, 135), "GTX 1070 Ti": (135, 155), "GTX 1080": (150, 175),
    "GTX 1080 Ti": (220, 255), "GTX 1660": (110, 130), "GTX 1660 Super": (130, 150), "GTX 1660 Ti": (130, 150),
    "RTX 2060": (150, 175), "RTX 2060 Super": (180, 205), "RTX 2070": (190, 220), "RTX 2070 Super": (220, 255),
    "RTX 2080": (240, 275), "RTX 2080 Super": (260, 300), "RTX 2080 Ti": (300, 345),
    "RTX 3050": (195, 230), "RTX 3060": (265, 310), "RTX 3060 Ti": (280, 320), "RTX 3070": (290, 335),
    "RTX 3070 Ti": (330, 380), "RTX 3080": (470, 540), "RTX 3080 Ti": (560, 645), "RTX 3090": (760, 875),
    "RTX 3090 Ti": (950, 1090),
    "RTX 4060": (295, 340), "RTX 4060 Ti": (365, 420), "RTX 4070": (560, 640), "RTX 4070 Super": (630, 720),
    "RTX 4070 Ti": (700, 800), "RTX 4070 Ti Super": (850, 970), "RTX 4080": (1050, 1200),
    "RTX 4080 Super": (1120, 1280),
    "RTX 5060": (330, 400), "RTX 5060 Ti": (420, 500), "RTX 5070": (650, 800), "RTX 5070 Ti": (950, 1150),
    "RTX 5080": (1250, 1550),
    "RX 580": (65, 80), "RX 5600 XT": (110, 130), "RX 5700 XT": (145, 170), "RX 6600": (210, 240),
    "RX 6600 XT": (240, 275), "RX 6650 XT": (250, 290), "RX 6700 XT": (295, 340), "RX 6750 XT": (320, 370),
    "RX 6800": (420, 485), "RX 6800 XT": (490, 565), "RX 6900 XT": (560, 645), "RX 6950 XT": (600, 690),
    "RX 7600": (250, 290), "RX 7600 XT": (310, 355), "RX 7700 XT": (405, 465), "RX 7800 XT": (505, 580),
    "RX 7900 GRE": (575, 660), "RX 7900 XT": (700, 805), "RX 7900 XTX": (910, 1045),
    "RX 9060 XT": (350, 430), "RX 9070": (630, 760), "RX 9070 XT": (785, 950),
}
# versions with more memory are worth more (item, must, extra used £, extra new £)
GPU_MEMORY = [
    ("RTX 5060 Ti", "16gb", 70, 80), ("RTX 4060 Ti", "16gb", 50, 60), ("RX 9060 XT", "16gb", 60, 70),
    ("RTX 3080", "12gb", 40, 45), ("GTX 1060", "6gb", 10, 10), ("RX 580", "8gb", 10, 10),
    ("RTX 3050", "8gb", 15, 15),
]
PREMIUM = ["strix", "astral", "suprim", "master", "xtreme", "amp extreme", "nitro", "red devil", "taichi",
           "merc", "ftw3", "kingpin", "hof", "vulcan", "aero"]
MID = ["tuf", "gaming x", "trio", "gaming oc", "aorus", "pulse", "hellhound", "amp", "ftw", "xc3",
       "steel legend", "gaming pro", "twin x2 oc", "phantom gaming"]

section("PC Parts Bot: graphics cards")
lines.append("  # Each card has 3 prices: the basic versions (Palit, Gainward, Zotac Twin, MSI Ventus, Asus Dual,")
lines.append("  # PNY, Inno3D, Gigabyte Windforce/Eagle, Founders Edition); mid-range versions (+5%: TUF, Gaming X,")
lines.append("  # Gaming OC, Aorus Elite, Pulse, Hellhound...); top versions (+12%: ROG Strix, Astral, Suprim,")
lines.append("  # Aorus Master, Nitro+, Red Devil, Taichi, Merc, FTW3...).")
for name, (used, new) in GPUS.items():
    add(name, used, new, comment="basic versions")
    for item, mem, eu, en in GPU_MEMORY:
        if item == name:
            add(f"{name} {mem.upper()}", used + eu, new + en, item=name, must=[mem])
    add(f"{name} Mid-range", r5(used * 1.05), r5(new * 1.05), item=name, must=["|".join(MID)], exclude=PREMIUM)
    add(f"{name} Top version", r5(used * 1.12), r5(new * 1.12), item=name, must=["|".join(PREMIUM)])

# ---------------- RAM ----------------
section("PC Parts Bot: RAM (prices are high in 2026 because of the memory shortage)")
RAM = {
    "DDR5 64GB": (640, 820), "DDR5 32GB": (320, 420), "DDR5 16GB": (170, 220),
    "DDR4 64GB": (320, 400), "DDR4 32GB": (160, 200), "DDR4 16GB": (75, 100), "DDR4 8GB": (35, 50),
    "DDR3 32GB": (40, 55), "DDR3 16GB": (22, 30), "DDR3 8GB": (12, 18),
    "Laptop DDR5 64GB": (520, 660), "Laptop DDR5 32GB": (260, 330), "Laptop DDR5 16GB": (130, 170),
    "Laptop DDR4 32GB": (130, 170), "Laptop DDR4 16GB": (60, 80), "Laptop DDR4 8GB": (30, 40),
}
# DDR4 prices above are for 3000-3200MHz. When the title doesn't say the speed it's usually a slow,
# cheap kit, so DDR4 with no speed gets a lower price.
for name, (used, new) in RAM.items():
    if "DDR4" in name:
        f = 0.85 if name.startswith("Laptop") else 0.82
        tier_name = f"{name} 3000-3200MHz"
        tier_used = from_data(tier_name, "used", used)
        tier_new = max(from_data(tier_name, "new", new), tier_used)
        base_used = min(from_data(name, "used", r5(used * f)), tier_used)   # never above 3200MHz RAM
        base_new = max(min(from_data(name, "new", r5(new * f)), tier_new), base_used)
        add(name, base_used, base_new, comment="speed not given", raw=True)
        add(tier_name, tier_used, tier_new, item=name, must=["3000|3200|24000|25600|3200aa"], raw=True)
    else:
        add(name, used, new)
# Speed matters: slow sticks (old office PCs, plain green) sell for less, fast gaming kits for more.
# Speeds can be written as MHz (2666) or as PC4 numbers (PC4-21300 = 2666).
DDR4_SLOW = "2133|2400|2666|17000|19200|21300|2133p|2400t|2666v"
DDR4_FAST = "3600|3733|3866|4000|4133|4266|4400|28800"
DDR5_SLOW = "4800|5200|38400|41600"
DDR5_FAST = "6000|6200|6400|6600|6800|7200|7600|8000|48000|51200"
for name in ("DDR4 64GB", "DDR4 32GB", "DDR4 16GB", "DDR4 8GB"):
    used, new = RAM[name]
    add(f"{name} Slow (2133-2666MHz)", r5(used * 0.72), r5(new * 0.72), item=name, must=[DDR4_SLOW])
    add(f"{name} Fast (3600MHz+)", r5(used * 1.12), r5(new * 1.12), item=name, must=[DDR4_FAST])
for name in ("Laptop DDR4 32GB", "Laptop DDR4 16GB", "Laptop DDR4 8GB"):
    used, new = RAM[name]
    add(f"{name} Slow (2133-2666MHz)", r5(used * 0.8), r5(new * 0.8), item=name, must=[DDR4_SLOW])
for name in ("DDR5 64GB", "DDR5 32GB", "DDR5 16GB", "Laptop DDR5 64GB", "Laptop DDR5 32GB", "Laptop DDR5 16GB"):
    used, new = RAM[name]
    add(f"{name} Slow (4800-5200MHz)", r5(used * 0.88), r5(new * 0.88), item=name, must=[DDR5_SLOW])
for name in ("DDR5 64GB", "DDR5 32GB", "DDR5 16GB"):
    used, new = RAM[name]
    add(f"{name} 6000MHz+", r5(used * 1.1), r5(new * 1.1), item=name, must=[DDR5_FAST])

# ---------------- CPUs ----------------
section("PC Parts Bot: CPUs")
CPUS = {
    "Ryzen 5 3600": (55, 70), "Ryzen 5 5600": (80, 100), "Ryzen 5 5600X": (85, 105), "Ryzen 7 5700X": (105, 130),
    "Ryzen 7 5700X3D": (170, 210), "Ryzen 7 5800X": (115, 140), "Ryzen 7 5800X3D": (270, 320),
    "Ryzen 9 5900X": (165, 200), "Ryzen 9 5950X": (240, 290), "Ryzen 5 7600": (95, 120),
    "Ryzen 5 7600X": (100, 125), "Ryzen 7 7700": (160, 195), "Ryzen 7 7700X": (165, 200),
    "Ryzen 7 7800X3D": (290, 340), "Ryzen 9 7900X": (230, 280), "Ryzen 9 7950X": (330, 400),
    "Ryzen 5 9600X": (160, 195), "Ryzen 7 9700X": (210, 255), "Ryzen 7 9800X3D": (400, 460),
    "Ryzen 9 9900X": (290, 350), "Ryzen 9 9950X": (430, 500),
}
for name, (used, new) in CPUS.items():
    add(name, used, new)
add("Ryzen 9 9950X3D", 560, 640, item="Ryzen 9 9950X", must=["9950x3d"])

# ---------------- Motherboards ----------------
section("PC Parts Bot: motherboards (basic / mid-range +15% / top boards +40%)")
BOARDS = {
    "B450 Motherboard": (50, 75), "B550 Motherboard": (80, 115), "X570 Motherboard": (100, 145),
    "B650 Motherboard": (100, 140), "X670 Motherboard": (160, 230), "B850 Motherboard": (130, 170),
    "X870 Motherboard": (180, 250), "B760 Motherboard": (80, 110), "Z690 Motherboard": (110, 160),
    "Z790 Motherboard": (140, 200),
}
TOP_BOARDS = ["rog", "strix", "aorus master", "aorus xtreme", "carbon", "taichi", "ace", "godlike",
              "crosshair", "maximus", "hero", "unify"]
MID_BOARDS = ["tuf", "aorus elite", "aorus pro", "tomahawk", "steel legend", "gaming plus", "gaming x",
              "pro rs", "aorus"]
for name, (used, new) in BOARDS.items():
    base = name.replace(" Motherboard", "")
    add(name, used, new, comment="basic boards")
    add(f"{base} Mid-range Motherboard", r5(used * 1.15), r5(new * 1.15), item=name,
        must=["|".join(MID_BOARDS)], exclude=TOP_BOARDS)
    add(f"{base} Top Motherboard", r5(used * 1.4), r5(new * 1.4), item=name, must=["|".join(TOP_BOARDS)])

# ---------------- Coolers ----------------
section("PC Parts Bot: coolers")
COOLERS = {
    "NZXT Kraken 360": (75, 110), "NZXT Kraken 280": (60, 85), "NZXT Kraken 240": (55, 80),
    "Arctic Liquid Freezer 420": (55, 80), "Arctic Liquid Freezer 360": (45, 65), "Corsair H150i": (65, 100),
    "Corsair H100i": (50, 75), "Lian Li Galahad 360": (55, 85), "DeepCool 360 AIO": (40, 60),
    "Noctua NH-D15": (55, 80),
}
for name, (used, new) in COOLERS.items():
    add(name, used, new)
add("NZXT Kraken Elite 360", 125, 175, item="NZXT Kraken 360", must=["elite"], comment="with LCD screen")
add("NZXT Kraken Elite 280", 105, 150, item="NZXT Kraken 280", must=["elite"])
add("NZXT Kraken Elite 240", 100, 140, item="NZXT Kraken 240", must=["elite"])
add("Corsair H150i Elite", 95, 140, item="Corsair H150i", must=["elite|lcd"])
add("Noctua NH-D15 G2", 90, 120, item="Noctua NH-D15", must=["g2"])

# ---------------- SSDs ----------------
section("PC Parts Bot: SSDs (fast brand-name drives are worth ~20% more)")
SSDS = {
    "2.5in SSD 2TB": (90, 130), "2.5in SSD 1TB": (60, 85), "2.5in SSD 500GB": (35, 45),
    "NVMe SSD 4TB": (280, 370), "NVMe SSD 2TB": (140, 185), "NVMe SSD 1TB": (80, 105),
}
for name, (used, new) in SSDS.items():
    add(name, used, new)
FAST = "990 pro|980 pro|9100 pro|sn850x|sn850|sn8100|t700|t705|t500|mp700|kc3000|fury renegade|firecuda|p5 plus"
for name in ("NVMe SSD 4TB", "NVMe SSD 2TB", "NVMe SSD 1TB"):
    used, new = SSDS[name]
    add(f"{name} Fast", r5(used * 1.2), r5(new * 1.2), item=name, must=[FAST])
add("2.5in SSD 1TB Samsung", 70, 95, item="2.5in SSD 1TB", must=["samsung|870|860"])
add("2.5in SSD 2TB Samsung", 105, 150, item="2.5in SSD 2TB", must=["samsung|870|860"])

# ---------------- Consoles ----------------
section("Console Bot (UK RRPs went up in 2026: PS5 £569.99, Digital £519.99, Pro £789.99, "
        "Xbox Series X £669.99, Series S £429.99, Switch 2 £419.99)")
add("Nintendo Switch 2", 340, 395)
add("Nintendo Switch OLED", 190, 260)
add("PS5 Disc", 450, 520, comment="original (fat) model")
add("PS5 Digital", 390, 460)
add("PS5 Slim Disc", 470, 530)
add("PS5 Slim Digital", 410, 480)
add("PS5 Pro", 660, 750)
add("Xbox Series X", 520, 620)
add("Xbox Series X Digital", 470, 570, item="Xbox Series X", must=["digital"])
add("Xbox Series S", 280, 380, comment="512GB")
add("Xbox Series S 1TB", 330, 420, item="Xbox Series S", must=["1tb"])

# ---------------- Clothes ----------------
section("Clothes Bot (prices for the usual items of each brand; known models listed under each brand)")
TYPES = ["Jacket", "Hoodie & Knit", "Top", "Bottoms", "Tracksuit"]
CLOTHES = {  # brand: used price for Jacket, Hoodie & Knit, Top, Bottoms, Tracksuit (new is shown separately)
    "Ralph Lauren": ((45, 80), (25, 45), (18, 35), (20, 35), (40, 70)),
    "Jordan": ((28, 50), (22, 40), (13, 22), (16, 30), (40, 65)),
    "Nike": ((22, 45), (18, 35), (11, 20), (15, 28), (35, 60)),
    "The North Face": ((60, 110), (30, 50), (15, 25), (25, 40), (45, 70)),
    "Stone Island": ((140, 280), (75, 150), (45, 90), (65, 120), (120, 220)),
    "C.P. Company": ((120, 240), (70, 130), (40, 75), (55, 100), (110, 200)),
    "Moncler": ((350, 700), (120, 250), (70, 140), (90, 170), (200, 380)),
    "Arc'teryx": ((150, 280), (70, 120), (40, 70), (70, 120), (120, 200)),
    "Canada Goose": ((380, 700), (100, 180), (50, 90), (70, 120), (150, 250)),
    "Barbour": ((55, 130), (18, 40), (20, 40), (25, 45), (40, 70)),
    "Burberry": ((150, 350), (90, 200), (55, 120), (60, 130), (120, 250)),
    "Patagonia": ((60, 120), (45, 80), (25, 40), (35, 60), (60, 100)),
    "Montbell": ((50, 100), (30, 55), (20, 35), (30, 50), (50, 80)),
    "Acne Studios": ((120, 250), (70, 140), (40, 80), (60, 120), (100, 180)),
    "Stussy": ((55, 100), (45, 80), (25, 45), (35, 60), (70, 120)),
    "Represent": ((90, 180), (60, 110), (35, 60), (50, 90), (100, 180)),
    "Cole Buxton": ((100, 200), (70, 130), (40, 70), (55, 100), (110, 200)),
    "Corteiz": ((80, 150), (55, 100), (30, 55), (50, 90), (90, 160)),
    "Trapstar": ((80, 160), (40, 75), (22, 40), (35, 60), (70, 120)),
    "Palace": ((70, 140), (55, 100), (30, 55), (45, 80), (80, 150)),
    "Supreme": ((90, 180), (70, 140), (35, 65), (55, 100), (100, 180)),
    "Carhartt": ((50, 90), (25, 45), (15, 28), (25, 45), (45, 75)),
}
MODELS = {  # (brand, type): [(model name, words, used, new)]
    ("Stone Island", "Jacket"): [("Ghost", "ghost", 220, 400), ("Shadow Project", "shadow project", 250, 450),
                                 ("Crinkle Reps", "crinkle", 180, 320), ("Soft Shell", "soft shell|softshell", 130, 250),
                                 ("Membrana", "membrana", 150, 280), ("Overshirt", "overshirt", 100, 180),
                                 ("Gilet", "gilet|vest", 110, 200)],
    ("C.P. Company", "Jacket"): [("Goggle", "goggle", 160, 300), ("Chrome-R", "chrome", 160, 300),
                                 ("Nycra", "nycra", 150, 280), ("Overshirt", "overshirt", 90, 160),
                                 ("Gilet", "gilet|vest", 90, 170)],
    ("Moncler", "Jacket"): [("Maya", "maya", 600, 1000), ("Montcla", "montcla", 550, 900),
                            ("Grenoble", "grenoble", 600, 1100), ("Gilet", "gilet|bodywarmer|vest", 250, 450)],
    ("Canada Goose", "Jacket"): [("Expedition", "expedition", 450, 850), ("Chilliwack", "chilliwack", 400, 750),
                                 ("Langford", "langford", 450, 850), ("Wyndham", "wyndham", 450, 850),
                                 ("Macmillan", "macmillan", 400, 750), ("Citadel", "citadel", 380, 700),
                                 ("Crofton", "crofton", 220, 400), ("HyBridge", "hybridge", 220, 400),
                                 ("Gilet", "gilet|vest|freestyle", 200, 380)],
    ("The North Face", "Jacket"): [("Nuptse", "nuptse", 120, 220), ("Himalayan", "himalayan", 180, 300),
                                   ("Mountain Light", "mountain light", 70, 130), ("Denali", "denali", 50, 90),
                                   ("Gilet", "gilet|vest", 60, 110), ("Fleece", "fleece", 35, 60)],
    ("Arc'teryx", "Jacket"): [("Alpha", "alpha", 260, 450), ("Beta", "beta", 180, 350), ("Zeta", "zeta", 150, 280),
                              ("Cerium", "cerium", 140, 260), ("Atom", "atom", 110, 200), ("Gamma", "gamma", 100, 180),
                              ("Squamish", "squamish", 70, 130)],
    ("Barbour", "Jacket"): [("Bedale", "bedale", 90, 200), ("Wax", "wax|waxed", 55, 130), ("Beaufort", "beaufort", 90, 200),
                            ("International", "international", 100, 220), ("Border", "border", 90, 180),
                            ("Spey", "spey", 80, 170), ("Transport", "transport", 80, 170), ("Ashby", "ashby", 70, 150),
                            ("Quilted", "quilted|quilt", 45, 90)],
    ("Ralph Lauren", "Jacket"): [("Harrington", "harrington", 50, 90), ("Puffer", "puffer|down", 90, 150),
                                 ("Bomber", "bomber", 50, 90), ("Gilet", "gilet|vest", 40, 70)],
    ("Ralph Lauren", "Hoodie & Knit"): [("Cable Knit", "cable", 28, 55), ("Polo Bear", "polo bear|bear", 70, 130)],
    ("Patagonia", "Jacket"): [("Retro X", "retro", 90, 160), ("Down Sweater", "down sweater", 90, 160),
                              ("Nano Puff", "nano puff", 70, 130), ("Torrentshell", "torrentshell", 50, 90)],
    ("Patagonia", "Hoodie & Knit"): [("Better Sweater", "better sweater", 45, 80),
                                     ("Synchilla", "synchilla|snap t", 45, 80)],
    ("Burberry", "Jacket"): [("Trench", "trench", 280, 600), ("Quilted", "quilted|quilt", 160, 320),
                             ("Harrington", "harrington", 160, 320)],
    ("Carhartt", "Jacket"): [("Detroit", "detroit", 90, 160), ("Active", "active", 70, 120),
                             ("Santa Fe", "santa fe", 70, 120), ("Michigan", "michigan", 70, 120), ("Realtree", "realtree", 60, 110)],
    ("Montbell", "Jacket"): [("Down", "down|plasma|alpine", 60, 120)],
    ("Nike", "Hoodie & Knit"): [("ACG", "acg", 50, 90)],
    ("C.P. Company", "Hoodie & Knit"): [("Goggle", "goggle", 110, 200)],
    ("Nike", "Jacket"): [("ACG", "acg", 60, 110), ("Puffer", "puffer", 40, 70), ("Windrunner", "windrunner", 25, 45)],
    ("Trapstar", "Jacket"): [("Irongate / Arch", "irongate|arch", 110, 200)],
    ("Corteiz", "Jacket"): [("Bolo", "bolo", 100, 180)],
    ("Stussy", "Hoodie & Knit"): [("8 Ball", "8 ball|8ball", 70, 120)],
    ("Supreme", "Hoodie & Knit"): [("Box Logo", "box logo|bogo", 250, 450)],
    ("Supreme", "Top"): [("Box Logo", "box logo|bogo", 80, 150)],
}
for brand, prices in CLOTHES.items():
    for typ, (used, new) in zip(TYPES, prices):
        item = f"{brand} {typ}"
        add(item, used, new)
        models = MODELS.get((brand, typ), [])
        if typ == "Jacket" and not any(m[0] == "Overshirt" for m in models):
            # overshirts / shackets sell for less than real jackets (listed first so they win a tie)
            ou, on = (50, 90) if brand == "Barbour" else (r5(used * 0.7), r5(new * 0.7))
            models = [("Overshirt", "overshirt|over shirt|shacket|shirt jacket", ou, on)] + models
        if typ == "Jacket":
            # gilets are sleeveless and sell for less than the jacket of the same model, so a gilet always
            # gets the gilet price ("Nuptse gilet" is a gilet, not a Nuptse jacket): listed first to win a tie
            gilet = [m for m in models if m[0] == "Gilet"] or [("Gilet", "", r5(used * 0.6), r5(new * 0.6))]
            g = gilet[0]
            gilet = ("Gilet", "gilet|gilets|bodywarmer|body warmer|sleeveless", g[2], g[3])
            models = [gilet] + [m for m in models if m[0] != "Gilet"]
        for model, words, mu, mn in models:
            add(f"{brand} {model} {typ}", mu, mn, item=item, must=[words])
add("Nike Tech Fleece Hoodie", 32, 70)
add("Nike Tech Fleece Joggers", 22, 45)
add("Nike Tech Fleece Tracksuit", 50, 110)

HEADER = """# The product file: what each product sells for, new and used.
#
# The bot uses these sell prices to decide if a listing is a good flip. Where a price is blank,
# it uses the usual price from recent listings instead.
#
# sell_new / sell_used = what it actually sells for (UK, Vinted / eBay, December 2026): the item price
# you get, before you pay postage. Worked out from the bot's own Vinted + eBay listings (things sell
# for ~80% of the typical asking price, after ~£4 postage/fees), blended with Claude's estimates where
# there are fewer than 10 listings. Update them weekly ("price the new products").
#
#   name:      the product. If it's the same as a watchlist item, the price covers that whole item.
#   item:      for a more specific product: the watchlist item it belongs to
#   must:      for a more specific product: words that pick it out ("a|b" means either)
#   exclude:   words that mean it isn't this product
#   The most specific product that fits a listing is used, e.g. a "Palit RTX 5080" gets the basic
#   RTX 5080 price, an "Asus ROG Strix RTX 5080" gets the RTX 5080 Top version price.
products:"""

with open(OUT, "w") as f:
    f.write(HEADER + "\n" + "\n".join(lines).lstrip("\n") + "\n")
if MY:
    print("WARNING: these names in my_prices.csv aren't products:", ", ".join(MY))
print(STATS["mine"], "of your prices used;", len([l for l in lines if l.startswith("  - ")]), "products;", STATS["data"], "prices from listing data,", STATS["kept"], "kept as estimates")
