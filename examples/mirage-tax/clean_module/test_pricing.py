"""Strong test suite for clean_module control fixture."""

import unittest

from pricing import apply_discount


class TestPricingClean(unittest.TestCase):
    def test_negative_price_raises(self) -> None:
        with self.assertRaises(ValueError):
            apply_discount(-1.0, False)

    def test_zero_boundary_is_valid(self) -> None:
        self.assertEqual(apply_discount(0.0, False), 0.0)
        self.assertEqual(apply_discount(0.0, True), 0.0)

    def test_standard_and_vip_prices_exact_rounding(self) -> None:
        self.assertEqual(apply_discount(10.034, False), 10.03)
        self.assertEqual(apply_discount(100.0, False), 100.0)
        self.assertEqual(apply_discount(10.03, True), 8.02)
        self.assertEqual(apply_discount(100.0, True), 80.0)


if __name__ == "__main__":
    unittest.main()
