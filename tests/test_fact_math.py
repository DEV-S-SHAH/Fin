"""Decimal arithmetic over reported figures: exact, shown, and a gap on a zero denominator."""

import unittest
from decimal import Decimal as D

from sandbox_engine.fact_math import delta, pct_change, ratio


class FactMath(unittest.TestCase):
    def test_a_delta_of_twelve_digit_figures_is_exact_where_a_float_is_not(self) -> None:
        old, new = D("391035000000"), D("416161000001")
        self.assertEqual(delta(new, old).value, D("25126000001"))
        self.assertNotEqual(float(new) - float(old), 25126000001.0 + 0.5)  # floats keep this only by luck
        self.assertIn("416,161,000,001 − 391,035,000,000 = 25,126,000,001", delta(new, old).arithmetic)

    def test_percentage_change_is_a_quantised_fraction_with_its_arithmetic(self) -> None:
        c = pct_change(D("416161000000"), D("391035000000"))
        self.assertEqual(c.value, D("0.064255"))
        self.assertEqual(c.unit, "pure")
        self.assertIn("÷ 391,035,000,000", c.arithmetic)

    def test_a_decimal_that_would_misround_as_a_float_is_exact(self) -> None:
        self.assertEqual(ratio(D("0.1") + D("0.2"), D("0.3")).value, D("1"))

    def test_a_ratio_of_two_issuers_figures(self) -> None:
        self.assertEqual(ratio(D("416161000000"), D("281724000000")).value, D("1.477194"))

    def test_zero_denominator_is_no_number_not_infinity(self) -> None:
        self.assertIsNone(ratio(D(1), D(0)))
        self.assertIsNone(pct_change(D(5), D(0)))

    def test_a_negative_change_keeps_its_sign(self) -> None:
        self.assertEqual(pct_change(D(90), D(100)).value, D("-0.1"))


if __name__ == "__main__":
    unittest.main()
