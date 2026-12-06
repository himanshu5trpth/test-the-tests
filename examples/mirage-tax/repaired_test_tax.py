"""Repaired test suite for mirage-tax: kills surviving boundary, exception, and surcharge mutants."""

import unittest

from tax_engine import calculate_tax


class TestTaxRepaired(unittest.TestCase):
    def test_negative_income_raises_and_zero_boundary_passes(self) -> None:
        with self.assertRaises(ValueError):
            calculate_tax(-1)
        self.assertEqual(calculate_tax(0), 0.0)

    def test_exempt_returns_exact_zero(self) -> None:
        self.assertEqual(calculate_tax(30000, exempt=True), 0.0)
        self.assertEqual(calculate_tax(30000, exempt=False), 5000.0)

    def test_low_bracket_and_20000_boundary(self) -> None:
        self.assertEqual(calculate_tax(10003.33), 1000.33)
        self.assertEqual(calculate_tax(20000), 2000.0)
        self.assertEqual(calculate_tax(20001), 2500.25)

    def test_mid_bracket_exact_decimal(self) -> None:
        self.assertEqual(calculate_tax(40000.111), 7500.03)

    def test_surcharge_boundary_and_amount(self) -> None:
        # At 99999: 2500 + 79999*0.25 = 22499.75 (no surcharge)
        self.assertEqual(calculate_tax(99999), 22499.75)
        # At 100000: 2500 + 80000*0.25 + 500 = 23000.0
        self.assertEqual(calculate_tax(100000), 23000.0)
        self.assertEqual(calculate_tax(120000), 28000.0)


if __name__ == "__main__":
    unittest.main()
