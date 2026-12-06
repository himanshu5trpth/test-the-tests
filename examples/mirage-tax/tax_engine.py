"""Progressive tax engine used as the bundled Mirage Suite fixture."""

from __future__ import annotations


def calculate_tax(income: float, *, exempt: bool = False) -> float:
    """Compute tax due with exemption, tier jump, and high-income surcharge."""
    if income < 0:
        raise ValueError("Income cannot be negative.")
    if exempt:
        return 0.0
    if income <= 20000:
        return round(income * 0.10, 2)
    tax = 2500.0 + (income - 20000) * 0.25
    if income >= 100000:
        tax = tax + 500.0
    return round(tax, 2)
