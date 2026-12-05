"""Deterministic post-synthesis verifier: numbers within 0.1%, dates, stripping."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sandbox_engine.provenance import (
    GAP,
    REFUSED,
    SUPPORTED,
    Evidence,
    Source,
    grade_answer,
    strip_ungrounded,
)


def _ev(tag: str, text: str, **src) -> Evidence:
    base = dict(node_id=tag, label=tag, form_type="10-K", ticker="AAPL",
                fiscal_year="2025", filing_date="2025-10-31", period_end="2025-09-27")
    base.update(src)
    return Evidence(tag=tag, text=text, source=Source(**base), kind="metric")


LEDGER = [
    _ev("E1", "AAPL Revenue FY2025: 416,161 USD millions"),
    _ev("E2", "AAPL Net income FY2025: 112,010 USD millions"),
]


class ToleranceTests(unittest.TestCase):
    def test_a_figure_within_a_tenth_of_a_percent_is_grounded(self):
        # 416,000 vs 416,161 is 0.039% off.
        g = grade_answer("Apple's revenue was about 416,000 million [E1].", LEDGER)
        self.assertEqual(g.verdict, SUPPORTED)

    def test_a_figure_beyond_a_tenth_of_a_percent_is_ungrounded(self):
        # 416,700 is 0.13% off.
        g = grade_answer("Apple's revenue was 416,700 million [E1].", LEDGER)
        self.assertEqual(g.verdict, REFUSED)

    def test_tolerance_applies_across_unit_scales(self):
        g = grade_answer("Apple's revenue was $416.2 billion [E1].", LEDGER)
        self.assertEqual(g.verdict, SUPPORTED)


class DateTests(unittest.TestCase):
    def test_a_date_in_the_cited_source_is_grounded(self):
        g = grade_answer(
            "Apple reported revenue of 416,161 million for the year ended September 27, 2025 [E1].",
            LEDGER)
        self.assertEqual(g.verdict, SUPPORTED)

    def test_a_date_not_in_the_cited_source_is_refused(self):
        g = grade_answer(
            "Apple reported revenue of 416,161 million for the year ended June 30, 2025 [E1].",
            LEDGER)
        self.assertEqual(g.verdict, REFUSED)
        self.assertTrue(g.ungrounded_dates)

    def test_an_iso_filing_date_is_checked_too(self):
        g = grade_answer("Apple filed on 2025-12-01 and revenue was 416,161 million [E1].", LEDGER)
        self.assertEqual(g.verdict, REFUSED)


class PercentAndDateFormatTests(unittest.TestCase):
    def test_a_percentage_is_not_grounded_by_a_rescaled_dollar_figure(self):
        ev = [_ev("E1", "AAPL Other income FY2025: 5,000 USD millions")]
        g = grade_answer("Other income was 5% of the total [E1].", ev)
        self.assertEqual(g.verdict, REFUSED)

    def test_abbreviated_and_numeric_dates_are_checked(self):
        for written in ("Sept. 30, 2025", "9/30/2025"):
            with self.subTest(written=written):
                g = grade_answer(f"Revenue was 416,161 million as of {written} [E1].", LEDGER)
                self.assertEqual(g.verdict, REFUSED)

    def test_a_hedged_uncited_sentence_with_a_date_is_not_inferred(self):
        g = grade_answer(
            "Apple's revenue was 416,161 million [E1]. Growth may continue through March 2031.", LEDGER)
        self.assertEqual(g.verdicts[1].provenance, GAP)


class DateObjectTests(unittest.TestCase):
    def test_a_source_dated_with_a_date_object_still_grades(self):
        import datetime
        ev = _ev("E1", "AAPL Revenue FY2025: 416,161 USD millions",
                 filing_date=datetime.date(2025, 10, 31), period_end=datetime.date(2025, 9, 27))
        g = grade_answer("Apple filed on 2025-10-31 and revenue was 416,161 million [E1].", [ev])
        self.assertEqual(g.verdict, SUPPORTED)


class StripTests(unittest.TestCase):
    def test_strip_removes_ungrounded_sentences_and_keeps_verified_ones(self):
        text = ("Apple's revenue was 416,161 million [E1]. "
                "Apple's net income was 999,999 million [E2].")
        g = grade_answer(text, LEDGER)
        cleaned, dropped = strip_ungrounded(g)
        self.assertIn("416,161", cleaned)
        self.assertNotIn("999,999", cleaned)
        self.assertEqual(len(dropped), 1)
        self.assertEqual(grade_answer(cleaned, LEDGER).verdict, SUPPORTED)

    def test_strip_keeps_declared_gaps(self):
        ledger = LEDGER + [Evidence("E3", "AAPL Capex FY2024 is not reported", _ev("E3", "").source,
                                    provenance=GAP, kind="gap")]
        text = ("Apple's revenue was 416,161 million [E1]. "
                "Capex for FY2024 is not reported [E3].")
        cleaned, dropped = strip_ungrounded(grade_answer(text, ledger))
        self.assertIn("not reported", cleaned)
        self.assertEqual(dropped, [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
