"""Built gaming PCs: reads the specs from the title and description, and adds up what the parts
would sell for on their own (graphics card, CPU, RAM, SSD, motherboard, AIO cooler, and the case
and fans when they're a well-known brand).

Prices come from your products (graphics cards, Ryzen CPUs, RAM, SSDs, AIOs), and the rest
(motherboards, Intel CPUs, cases, fans) from builds.yaml.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .matcher import normalize

# a model name followed by one of these is a different model: "rtx 3060" in "rtx 3060 ti"
_SUFFIXES = {"ti", "super", "xt", "xtx", "gre", "x", "g", "f", "k", "kf", "ks", "3", "t"}
GPU_PREFIX = r"(?:rtx|gtx|rx|geforce|radeon|arc)"


@dataclass(frozen=True)
class Part:
    kind: str      # "GPU", "CPU", "RAM", ...
    name: str      # what was found, e.g. "RTX 4070"
    value: float   # what it sells for used

    @property
    def label(self) -> str:
        return f"{self.kind}: {self.name}"


@dataclass
class BuildValue:
    parts: list[Part] = field(default_factory=list)

    @property
    def total(self) -> float:
        return round(sum(p.value for p in self.parts), 2)

    def has(self, kind: str) -> bool:
        return any(p.kind == kind for p in self.parts)


def _phrase(words: str) -> str:
    """Regex for a normalized phrase on token boundaries, not followed by a model suffix."""
    return r"(?<![a-z0-9])" + re.escape(words) + r"(?![a-z0-9])(?! (?:" + "|".join(sorted(_SUFFIXES)) + r")(?![a-z0-9]))"


def _ryzen(n: str) -> str:
    """'ryzen 7 7800 x 3 d' -> regex for 'ryzen 7 7800x3d' / 'r7 7800x3d' / 'ryzen 7800x3d'
    (needs 'ryzen' or 'r7' in front, so '3600MHz RAM' isn't a Ryzen 5 3600)."""
    model = n.split(" ", 2)[2]
    return r"(?<![a-z0-9])(?:ryzen|r)(?: [3579])? " + _phrase(model)[len("(?<![a-z0-9])"):]


def _first(text_title: str, text_all: str, candidates):
    """candidates: [(regex, payload)], longest first. Returns the payload found earliest in the title,
    or else earliest in the whole text."""
    for text in (text_title, text_all):
        best = None
        for rx, payload in candidates:
            m = re.search(rx, text)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), payload)
        if best:
            return best[1]
    return None


# words that mean the brand belongs to another part, e.g. "Corsair 32GB RAM, case ..."
_CASE_BLOCK = {"ram", "ddr", "ddr4", "ddr5", "memory", "gpu", "rtx", "gtx", "rx", "graphics", "aio", "cooler",
               "cooling", "liquid", "psu", "power", "supply", "fan", "fans", "ssd", "nvme", "motherboard", "mobo",
               "keyboard", "mouse", "headset", "monitor", "gb", "tb", "w", "pc", "computer", "laptop",
               "strix", "tomahawk", "mortar", "carbon", "wifi", "ventus", "suprim", "trio", "dual", "kraken"}


class BuildValuer:
    def __init__(self, config: dict, products=(), items=()):
        self.cfg = config
        used = {p.name: p.sell_used for p in products if p.sell_used}
        self.used = used
        # graphics cards and Ryzen CPUs: every watchlist item that is one, priced from your products
        gpus, cpus = [], []
        for item in items:
            n = normalize(item.name)
            if item.name not in used:
                continue
            if re.match(r"(rtx|gtx|rx) ", n):
                model = n.split(" ", 1)[1]
                gpus.append((r"(?<![a-z0-9])" + GPU_PREFIX + " " + _phrase(model)[len("(?<![a-z0-9])"):],
                             (item.name, used[item.name])))
            elif n.startswith("ryzen "):
                cpus.append((_ryzen(n), (item.name, used[item.name])))
        for name, value in (config.get("extra_gpus") or {}).items():
            n = normalize(name)
            gpus.append((r"(?<![a-z0-9])" + GPU_PREFIX + " " + _phrase(n.split(" ", 1)[1])[len("(?<![a-z0-9])"):],
                         (name, float(value))))
        for name, value in (config.get("extra_cpus") or {}).items():
            cpus.append((_ryzen(normalize(name)), (name, float(value))))
        key = lambda c: -len(c[0])
        self.gpus, self.cpus = sorted(gpus, key=key), sorted(cpus, key=key)
        self.intel = {normalize(k).replace(" ", ""): (k, float(v)) for k, v in (config.get("intel_cpus") or {}).items()}
        self.boards = sorted(((_phrase(normalize(k)), (k, float(v))) for k, v in (config.get("motherboards") or {}).items()),
                             key=key)
        self.case_models = [(normalize(k), k, float(v)) for k, v in (config.get("cases") or {}).items()]
        self.fan_brands = [(normalize(k), k, float(v)) for k, v in (config.get("fans") or {}).items()]
        def brands(key):
            out = []
            for k, v in (config.get(key) or {}).items():
                names = [normalize(n) for n in str(k).split("|") if n.strip()]
                out.append(("|".join(re.escape(n) for n in names), str(k).split("|")[0].strip(), float(v)))
            return out
        self.case_brands = brands("case_brands")
        self.case_only_brands = brands("case_only_brands")

    # ---------- parts ----------

    def gpu(self, title, text):
        found = _first(title, text, self.gpus)
        return Part("GPU", *found) if found else None

    def cpu(self, title, text):
        found = _first(title, text, self.cpus)
        if found:
            return Part("CPU", *found)
        for t in (title, text):
            m = re.search(r"(?<![a-z0-9])(?:core )?i ?([3579]) (\d{4,5}) ?(kf|ks|k|f|t)?(?![a-z0-9])", t)
            if m:
                num, suffix = m.group(2), (m.group(3) or "")
                key = num + ("k" if suffix.startswith("k") else "")
                hit = self.intel.get(key) or self.intel.get(num)
                if hit:
                    return Part("CPU", f"i{m.group(1)}-{num}{suffix.upper()}", hit[1])
            m = re.search(r"(?<![a-z0-9])ultra ?([3579]) (\d{3}) ?(kf|k|f)?(?![a-z0-9])", t)
            if m:
                num = m.group(2) + ("k" if (m.group(3) or "").startswith("k") else "")
                hit = self.intel.get(f"ultra{m.group(1)}{num}") or self.intel.get(f"ultra{m.group(1)}{m.group(2)}")
                if hit:
                    return Part("CPU", f"Core Ultra {m.group(1)} {m.group(2)}{(m.group(3) or '').upper()}", hit[1])
        return None

    def ram(self, title, text, cpu: Part | None):
        size = kind = None
        patterns = (  # (regex, function giving (size GB, ddr number or None))
            (r"(?<![a-z0-9])(\d) x (\d{1,2}) gb(?: ddr ([345]))?", lambda g: (int(g[0]) * int(g[1]), g[2])),
            (r"(?<![a-z0-9])(\d{1,3}) gb (?:of )?(?:ddr ([345]) )?(?:\d{4} ?mhz )?(?:ram|memory|ddr ([345]))",
             lambda g: (int(g[0]), g[1] or g[2])),
            (r"(?<![a-z0-9])(?:ram|memory)(?: is)? (?:ddr ([345]) )?(\d{1,3}) ?gb", lambda g: (int(g[1]), g[0])),
            (r"(?<![a-z0-9])(\d{1,3}) gb (?:ddr ([345]) )?\d{4} ?mhz", lambda g: (int(g[0]), g[1])),
            (r"(?<![a-z0-9])ddr ([345]) (?:ram )?(\d{1,3}) ?gb", lambda g: (int(g[1]), g[0])),
        )
        for t in (title, text):
            for rx, get in patterns:
                m = re.search(rx, t)
                if m:
                    size, kind = get(m.groups())
                    break
            if size:
                break
        if not size or size < 8 or size > 128:
            return None
        if not kind:
            m = re.search(r"(?<![a-z0-9g])ddr ([345])(?![0-9])", text)
            kind = m.group(1) if m else None
        if not kind:  # AM5 and Intel Core Ultra are DDR5 only; otherwise assume the cheaper DDR4
            new_platform = cpu and re.search(r"Ryzen \d (7|9)\d\d\d|Ultra", cpu.name)
            kind = "5" if new_platform else "4"
        name = f"DDR{kind} {size}GB"
        value = self.used.get(name)
        if value is None:  # sizes we don't price (e.g. 24GB, 48GB): scale from the nearest we do
            sizes = [s for s in (8, 16, 32, 64) if self.used.get(f"DDR{kind} {s}GB")]
            if not sizes:
                return None
            near = min(sizes, key=lambda s: abs(s - size))
            value = round(self.used[f"DDR{kind} {near}GB"] * size / near)
        return Part("RAM", name, value)

    def ssds(self, title, text) -> list[Part]:
        out, seen = [], set()
        t = text
        for m in re.finditer(r"(?<![a-z0-9])(\d+) (tb|gb)(?=((?: [a-z0-9]+){0,3}))", t):
            after = m.group(3).split()
            stop = next((i for i, w in enumerate(after) if w in ("ram", "ddr", "hdd", "hard", "gb", "tb", "memory",
                                                               "vram", "gddr", "storage")), len(after))
            near = after[:stop]
            if not any(w in ("ssd", "nvme", "m") for w in near):
                continue
            size = float(m.group(1)) * (1000 if m.group(2) == "tb" else 1)
            nvme = "nvme" in near or "m" in near
            gb = 4000 if size >= 3500 else 2000 if size >= 1800 else 1000 if size >= 900 else 500 if size >= 450 else 0
            if not gb:
                continue
            label = f"{'NVMe' if nvme else '2.5in'} SSD {gb // 1000}TB" if gb >= 1000 else "2.5in SSD 500GB"
            value = self.used.get(label) or self.used.get(label.replace("NVMe", "2.5in"))
            if value and label not in seen:  # the same drive is often in the title and the description
                seen.add(label)
                out.append(Part("SSD", label, value))
            if len(out) == 2:
                break
        return out

    def board(self, title, text):
        found = _first(title, text, self.boards)
        return Part("Motherboard", f"{found[0]} board", found[1]) if found else None

    def aio(self, title, text):
        if not re.search(r"(?<![a-z0-9])(aio|liquid cool\w*|water cool\w*|kraken|liquid freezer|galahad|h 1[05]0 i)(?![a-z0-9])", text):
            return None
        for name in ("NZXT Kraken Elite 360", "NZXT Kraken Elite 280", "NZXT Kraken Elite 240", "NZXT Kraken 360",
                     "NZXT Kraken 280", "NZXT Kraken 240", "Arctic Liquid Freezer 420", "Arctic Liquid Freezer 360",
                     "Corsair H150i Elite", "Corsair H150i", "Corsair H100i", "Lian Li Galahad 360"):
            words = normalize(name).split()
            brandless = " ".join(words[1:]) if words[0] in ("nzxt", "arctic", "corsair") else " ".join(words)
            *head, size = brandless.split()
            rx = r"(?<![a-z0-9])" + re.escape(" ".join(head)) + r"(?: [a-z]+)? " + re.escape(size) + r"(?![a-z0-9])"
            if re.search(rx, text) and self.used.get(name):
                return Part("AIO", name, self.used[name])
        m = re.search(r"(?<![a-z0-9])(240|280|360|420) ?(?:mm )?(?:\w+ )?(?:aio|liquid|water|rad)", text)
        generic = self.cfg.get("generic_aio") or {}
        size = m.group(1) if m else None
        value = generic.get(int(size)) if size else generic.get("unknown")
        return Part("AIO", f"{size}mm AIO" if size else "AIO cooler", float(value)) if value else None

    def case(self, title, text):
        for words, name, value in self.case_models:
            if re.search(r"(?<![a-z0-9])" + re.escape(words) + r"(?![a-z0-9])", text):
                return Part("Case", name, value)
        for pattern, name, value in self.case_only_brands:
            if re.search(r"(?<![a-z0-9])(?:" + pattern + r")(?![a-z0-9])", text):
                return Part("Case", name, value)
        for pattern, name, value in self.case_brands:
            brand = r"(?<![a-z0-9])(?:" + pattern + r")(?![a-z0-9])"
            # brand then up to 4 words then "case", or "case" then up to 2 words then the brand
            for m in re.finditer(brand + r"((?: [a-z0-9]+){0,4}?) (?:case|chassis|tower)(?![a-z0-9])"
                                 r"|(?<![a-z0-9])(?:case|chassis)((?: [a-z0-9]+){0,2}?) " + brand, text):
                between = (m.group(1) or m.group(2) or "").split()
                if not _CASE_BLOCK.intersection(between):
                    return Part("Case", f"{name} case", value)
        return None

    def fans(self, title, text):
        for words, name, per_fan in self.fan_brands:
            m = re.search(r"(?<![a-z0-9])" + re.escape(words) + r"s?(?![a-z0-9])", text)
            if not m:
                continue
            around = text[max(0, m.start() - 40): m.end() + 40]
            c = re.search(r"(?<![a-z0-9])(\d{1,2}) ?x(?![a-z0-9])|(?<![a-z0-9])x ?(\d{1,2})(?![a-z0-9])", around)
            count = int(c.group(1) or c.group(2)) if c else 3
            count = max(1, min(count, 12))
            return Part("Fans", f"{count}x {name}", round(per_fan * count, 2))
        return None

    def value(self, title: str, description: str = "") -> BuildValue:
        t, text = normalize(title), normalize(f"{title} {description}")
        bv = BuildValue()
        cpu = self.cpu(t, text)
        for part in (self.gpu(t, text), cpu, self.ram(t, text, cpu), *self.ssds(t, text),
                     self.board(t, text), self.aio(t, text), self.case(t, text), self.fans(t, text)):
            if part:
                bv.parts.append(part)
        return bv


def load_builds(path: str | Path, products=(), items=()) -> BuildValuer | None:
    path = Path(path)
    if not path.exists():
        return None
    return BuildValuer(yaml.safe_load(path.read_text()) or {}, products, items)
