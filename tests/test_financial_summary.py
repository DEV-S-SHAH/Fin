"""The Studio's financial-summary drawer: period mapping and value selection.

Every case below reproduces a shape seen in the live graph (see the module
docstring of ui/fingraph/financial_summary.py).
"""

import unittest

from ui.fingraph.financial_summary import fiscal_year_of_label, summarize


def row(name, value, filing, fy, filed):
    return {"name": name, "value": value, "currency": "USD",
            "filing_id": filing, "filing_fy": fy, "filed": filed}


def cell(summary, key, fy):
    for section in summary["sections"]:
        for r in section["rows"]:
            if r["key"] == key:
                return r["cells"][summary["years"].index(fy)]
    raise KeyError(key)


class FiscalYearOfLabel(unittest.TestCase):
    def test_fy_label(self):
        self.assertEqual(fiscal_year_of_label("FY2024", 9), 2024)

    def test_dated_52_53_week_years(self):
        # Apple closes on the last Saturday of September, NVIDIA in late January.
        self.assertEqual(fiscal_year_of_label("2025-09-27", 9), 2025)
        self.assertEqual(fiscal_year_of_label("FY-2024-09-28", 9), 2024)
        self.assertEqual(fiscal_year_of_label("2026-01-25", 1), 2026)
        self.assertEqual(fiscal_year_of_label("FY-2021-06-30", 6), 2021)

    def test_quarters_and_off_cycle_dates_are_not_years(self):
        self.assertIsNone(fiscal_year_of_label("3M-FY2024", 9))
        self.assertIsNone(fiscal_year_of_label("2025-12-27", 9))   # Apple Q1
        self.assertIsNone(fiscal_year_of_label("2025-06-30", None))
        # MSFT's 2022 10-K dates a column 2022-07-25, 25 days past its June 30
        # close: not a period end, so it is not trusted to name a fiscal year
        # (FY2022 still comes from the later 10-Ks' "FY2022" labels).
        self.assertIsNone(fiscal_year_of_label("FY-2022-07-25", 6))


class Summarize(unittest.TestCase):
    def test_stated_value_carries_its_filing(self):
        s = summarize([row("Net Sales (FY-2025-09-27)", 416161.0, "k25", 2025, "2025-10-31")], 9)
        c = cell(s, "revenue", 2025)
        self.assertEqual((c["value"], c["provenance"]), (416161.0, "STATED"))
        self.assertEqual(c["source"]["filing_id"], "k25")
        self.assertNotIn("conflicts", c)

    def test_missing_line_is_gap_not_zero(self):
        s = summarize([row("Net Sales (FY2025)", 100.0, "k", 2025, "2025-10-31")], 9)
        self.assertEqual(cell(s, "net_income", 2025), {"provenance": "GAP"})
        self.assertEqual(cell(s, "net_margin", 2025), {"provenance": "GAP"})

    def test_majority_of_filings_outvotes_a_misparsed_row(self):
        # TSLA: the 2022 10-K stores net income as 31; two later 10-Ks say 12,587.
        s = summarize([
            row("Net Income (FY-2022-12-31)", 31.0, "k22", 2022, "2023-01-31"),
            row("Net Income (FY2022)", 12587.0, "k23", 2023, "2024-01-29"),
            row("Net Income (FY2022)", 12587.0, "k24", 2024, "2025-01-29"),
        ], 12)
        c = cell(s, "net_income", 2022)
        self.assertEqual(c["value"], 12587.0)
        self.assertEqual([x["value"] for x in c["conflicts"]], [31.0])

    def test_balance_sheet_ignores_fy_dated_labels(self):
        # MSFT: "FY-2024-06-30" on cash is the beginning-of-year balance (2023's).
        s = summarize([
            row("Cash and Cash Equivalents (2024-06-30)", 18315.0, "k24", 2024, "2024-07-30"),
            row("Cash and Cash Equivalents (2024-06-30)", 18315.0, "k25", 2025, "2025-07-30"),
            row("Cash and Cash Equivalents (FY-2024-06-30)", 34704.0, "k24", 2024, "2024-07-30"),
            row("Cash and Cash Equivalents (FY-2024-06-30)", 34704.0, "k25", 2025, "2025-07-30"),
            row("Cash and Cash Equivalents (FY-2024-06-30)", 34704.0, "k26", 2026, "2026-07-29"),
        ], 6)
        c = cell(s, "cash", 2024)
        self.assertEqual(c["value"], 18315.0)
        self.assertNotIn("conflicts", c)

    def test_years_after_the_filing_are_dropped(self):
        s = summarize([
            row("Net Income (FY2066)", 270.0, "k20", 2020, "2021-02-08"),
            row("Net Income (FY-2020-12-31)", 721.0, "k20", 2020, "2021-02-08"),
        ], 12)
        self.assertEqual(s["years"], [2020])

    def test_derived_rows_show_their_arithmetic(self):
        s = summarize([
            row("Net Sales (FY2025)", 200.0, "k", 2025, "2025-10-31"),
            row("Net Income (FY2025)", 50.0, "k", 2025, "2025-10-31"),
            row("Operating Cash Flow (FY-2025-09-27)", 120.0, "k", 2025, "2025-10-31"),
            row("Capital Expenditures (FY-2025-09-27)", -20.0, "k", 2025, "2025-10-31"),
        ], 9)
        margin = cell(s, "net_margin", 2025)
        self.assertEqual((margin["value"], margin["provenance"]), (25.0, "DERIVED"))
        fcf = cell(s, "free_cash_flow", 2025)
        self.assertEqual((fcf["value"], fcf["provenance"]), (100.0, "DERIVED"))
        self.assertIn("120", fcf["formula"])

    def test_percent_and_unknown_lines_are_ignored(self):
        s = summarize([
            row("Net Sales (%) (FY2025)", 14.0, "k", 2025, "2025-10-31"),
            row("Penny S. Pritzker (FY2025)", 1.0, "k", 2025, "2025-10-31"),
        ], 9)
        self.assertEqual(s["years"], [])


if __name__ == "__main__":
    unittest.main()
