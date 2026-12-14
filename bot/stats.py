from __future__ import annotations

import statistics


def robust_median(prices) -> tuple[float | None, int]:
    """Median after dropping outliers (IQR rule), so £1 and £9,999 listings don't skew it."""
    values = sorted(p for p in prices if p > 0)
    if not values:
        return None, 0
    if len(values) >= 4:
        q1, _, q3 = statistics.quantiles(values, n=4, method="inclusive")
        spread = q3 - q1
        lo, hi = q1 - 1.5 * spread, q3 + 1.5 * spread
        values = [v for v in values if lo <= v <= hi]
    return round(statistics.median(values), 2), len(values)
