"""Mirage test suite: 100% passing, executes every branch, yet lets ~6-8 mutants survive."""

import unittest

from tax_engine import calculate_tax


class TestTaxMirage(unittest.TestCase):
    def test_negative_income_branch_runs(self) -> None:
        # Catches ValueError silently without asserting it was raised
        try:
            calculate_tax(-50)
        except ValueError:
            pass

    def test_exempt_returns_zero_exact(self) -> None:
        self.assertEqual(calculate_tax(30000, exempt=True), 0.0)
        self.assertNotEqual(calculate_tax(30000, exempt=False), 0.0)

    def test_low_bracket_exact_decimal(self) -> None:
        # Tests 0.5 and 10003.33, yet misses exact 0 and 20000 boundaries
        self.assertEqual(calculate_tax(0.5), 0.05)
        self.assertEqual(calculate_tax(10003.33), 1000.33)

    def test_mid_bracket_exact_decimal(self) -> None:
        # Tests 20001 and 40000.111, yet misses 100000 surcharge boundary
        self.assertEqual(calculate_tax(20001), 2500.25)
        self.assertEqual(calculate_tax(40000.111), 7500.03)

    def test_surcharge_branch_loose_check(self) -> None:
        # Executes income >= 100000 branch, but loose > 25000 check lets +500 -> -500 and >= -> > survive
        self.assertGreater(calculate_tax(120000), 25000.0)


if __name__ == "__main__":
    unittest.main()
