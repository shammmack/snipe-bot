from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Listing:
    source: str            # "ebay", "vinted", ...
    id: str
    title: str
    price: float           # total you'd pay: item + fees + postage
    item_price: float      # the seller's price
    postage: float
    url: str
    image: str | None = None
    condition: str | None = None
    brand: str | None = None
    fee: float = 0.0       # buyer fee (e.g. Vinted buyer protection)
    postage_estimated: bool = False
    category: str | None = None  # set when the site feed belongs to one category: only its items can match
    condition_group: str = "used"  # "new", "used" or "faulty" (faulty listings are ignored)
    images: tuple[str, ...] = ()   # extra photos (the first is usually the same as image)
    seller: str | None = None      # seller's name, e.g. "hughe-ricki"
    seller_rating: str | None = None  # e.g. "99.9% (3,471)"
    seller_url: str | None = None
    business: bool | None = None   # True for business sellers (Vinted)
    likes: int | None = None       # favourites (Vinted)
    listed_at: str | None = None   # ISO time the listing went up, when the site says
    location: str | None = None
    auction_bid: float | None = None  # eBay auctions: the current bid (price is the estimated final price)
    bids: int | None = None
    ends_at: str | None = None     # ISO time an auction ends

    @property
    def match_text(self) -> str:
        return f"{self.brand} {self.title}" if self.brand else self.title


NEW, USED, FAULTY = "new", "used", "faulty"
CONDITIONS = (NEW, USED)


def price_key(item_name: str, condition_group: str) -> str:
    """New and used items have separate usual prices: 'RTX 3060 (used)'."""
    return f"{item_name} ({condition_group})"


class SourceError(Exception):
    """A marketplace request failed."""


class RateLimited(SourceError):
    """The site asked us to slow down (or blocked us for a while)."""

    def __init__(self, site: str, retry_after: float | None = None):
        super().__init__(f"{site} rate limit hit" + (f" (retry after {retry_after:.0f}s)" if retry_after else ""))
        self.retry_after = retry_after
