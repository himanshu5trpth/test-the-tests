"""Clean control fixture where every contract and boundary is strictly asserted."""

from __future__ import annotations


def apply_discount(price: float, vip: bool) -> float:
    """Apply a 20% VIP discount or reject negative prices."""
    if price < 0:
        raise ValueError("price must be non-negative")
    if vip:
        return round(price * 0.8, 2)
    return round(price, 2)
