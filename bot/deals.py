from __future__ import annotations

from dataclasses import dataclass, field

from .config import Item, Settings
from .models import Listing


@dataclass(frozen=True)
class Deal:
    listing: Listing
    item: Item
    median: float
    samples: int
    discount_pct: float
    est_profit: float
    suspicious: bool
    elsewhere: dict[str, float] = field(default_factory=dict)  # usual price on other sites


def in_bounds(price: float, item: Item) -> bool:
    return price >= item.min_price and (item.max_price is None or price <= item.max_price)


def evaluate(listing: Listing, item: Item, baseline: tuple[float, int] | None, s: Settings,
             elsewhere: dict[str, float] | None = None) -> Deal | None:
    if baseline is None:
        return None
    median, samples = baseline
    if samples < s.min_samples or median <= 0 or median < item.min_usual_price or not in_bounds(listing.price, item):
        return None
    discount = (1 - listing.price / median) * 100
    resale = median * (1 - s.resale_fee_pct / 100) - s.resale_postage
    profit = resale - listing.price
    min_discount = s.discount_pct if item.discount_pct is None else item.discount_pct
    min_profit = s.min_profit if item.min_profit is None else item.min_profit
    if discount < min_discount or profit < min_profit:
        return None
    return Deal(listing, item, median, samples, round(discount, 1), round(profit, 2),
                suspicious=discount >= s.suspicious_discount_pct, elsewhere=elsewhere or {})
