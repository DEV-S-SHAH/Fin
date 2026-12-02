"""Financial questions about a US filer outside the graph, answered from SEC XBRL.

SEC's companyconcept API returns every value a company has reported for one
concept. Fetchers are injected, so no test touches the network. Ground truth
below is hand-written from the JSON fixtures, never recomputed by the code
under test.
"""

import unittest

from sandbox_engine.provenance import DERIVED, STATED, SECGradingAdapter, EvidenceRef
from sandbox_engine.sec_facts import (
    annual_series,
    answer_fact_question,
    is_fact_question,
    parse_fact_question,
)


def _row(end, val, fy, accn, filed, start=None, form="10-K", fp="FY"):
    row = {"end": end, "val": val, "accn": accn, "fy": fy, "fp": fp, "form": form, "filed": filed}
    if start:
        row["start"] = start
    return row


# A June-year filer (like Microsoft): fiscal 2025 ends 2025-06-30.
REVENUE = {"tag": "RevenueFromContractWithCustomerExcludingAssessedTax", "units": {"USD": [
    _row("2023-06-30", 211_915_000_000, 2023, "0000950170-23-035122", "2023-07-27", "2022-07-01"),
    _row("2024-06-30", 245_122_000_000, 2024, "0000950170-24-087843", "2024-07-30", "2023-07-01"),
    _row("2025-06-30", 281_724_000_000, 2025, "0000950170-25-100235", "2025-07-30", "2024-07-01"),
    # comparatives restated in the next filing, and a quarter that must be ignored
    _row("2024-06-30", 245_122_000_000, 2025, "0000950170-25-100235", "2025-07-30", "2023-07-01"),
    _row("2025-03-31", 70_066_000_000, 2025, "0000950170-25-061046", "2025-04-30", "2025-01-01", form="10-Q", fp="Q3"),
]}}
NET_INCOME = {"tag": "NetIncomeLoss", "units": {"USD": [
    _row("2024-06-30", 88_136_000_000, 2024, "0000950170-24-087843", "2024-07-30", "2023-07-01"),
    _row("2025-06-30", 101_832_000_000, 2025, "0000950170-25-100235", "2025-07-30", "2024-07-01"),
]}}
ASSETS = {"tag": "Assets", "units": {"USD": [
    _row("2024-06-30", 512_163_000_000, 2024, "0000950170-24-087843", "2024-07-30"),
    _row("2025-06-30", 619_003_000_000, 2025, "0000950170-25-100235", "2025-07-30"),
]}}
OCF = {"tag": "NetCashProvidedByUsedInOperatingActivities", "units": {"USD": [
    _row("2025-06-30", 136_162_000_000, 2025, "0000950170-25-100235", "2025-07-30", "2024-07-01"),
]}}
CAPEX = {"tag": "PaymentsToAcquirePropertyPlantAndEquipment", "units": {"USD": [
    _row("2025-06-30", 64_551_000_000, 2025, "0000950170-25-100235", "2025-07-30", "2024-07-01"),
]}}
DATA = {r["tag"]: r for r in (REVENUE, NET_INCOME, ASSETS, OCF, CAPEX)}


def fetch(cik, tag):
    assert cik == "0000789019", "only this issuer's CIK may be asked for"
    return DATA.get(tag)


def ask(question):
    return answer_fact_question(question, cik="0000789019", ticker="MSFT",
                                name="Microsoft Corporation", fetch_concept=fetch)


class TestAnnualSeries(unittest.TestCase):
    def test_only_full_year_10k_values_and_each_year_once(self):
        series = annual_series(REVENUE)
        self.assertEqual([(f.fy, f.end, f.value) for f in series],
                         [(2023, "2023-06-30", 211_915_000_000),
                          (2024, "2024-06-30", 245_122_000_000),
                          (2025, "2025-06-30", 281_724_000_000)])

    def test_a_balance_sheet_value_has_no_start_date(self):
        self.assertEqual([f.fy for f in annual_series(ASSETS)], [2024, 2025])


class TestParse(unittest.TestCase):
    def test_what_is_a_fact_question(self):
        for q in ("What were Microsoft's total revenues in its latest fiscal year?",
                  "What was Microsoft's net income in fiscal 2025?",
                  "How fast did Microsoft's revenue grow in fiscal 2025?",
                  "What was Microsoft's net profit margin?",
                  "What was Microsoft's free cash flow in fiscal 2025?"):
            with self.subTest(q=q):
                self.assertTrue(is_fact_question(q))
        for q in ("What does Microsoft do?", "Who are Microsoft's competitors?",
                  "What is the P/E ratio?", "Tell me about Microsoft"):
            with self.subTest(q=q):
                self.assertFalse(is_fact_question(q))

    def test_year_and_operation(self):
        ask_ = parse_fact_question("How fast did Microsoft's revenue grow in fiscal 2025?")
        self.assertEqual((ask_.op, ask_.metrics, ask_.fy), ("growth", ("revenue",), 2025))
        ask_ = parse_fact_question("What were Microsoft's total revenues in its latest fiscal year?")
        self.assertEqual((ask_.op, ask_.fy), ("value", None))


class TestAnswers(unittest.TestCase):
    def test_a_reported_value_is_stated_and_names_the_fiscal_year_end(self):
        a = ask("What were Microsoft's total revenues in its latest fiscal year?")
        self.assertIn("$281.7 billion", a.text)
        self.assertIn("2025-06-30", a.text)          # MSFT's year ends in June, never assumed
        self.assertEqual([e.provenance for e in a.evidence], [STATED])
        self.assertIn("0000950170-25-100235", a.evidence[0].source.accession)

    def test_a_named_fiscal_year(self):
        a = ask("What was Microsoft's revenue in fiscal 2024?")
        self.assertIn("$245.1 billion", a.text)
        self.assertNotIn("281.7", a.text)

    def test_growth_shows_its_arithmetic_and_is_derived(self):
        a = ask("How fast did Microsoft's revenue grow in fiscal 2025?")
        # (281,724 - 245,122) / 245,122 = 14.93%
        self.assertIn("14.9%", a.text)
        self.assertIn("$245.1 billion", a.text)
        self.assertEqual(len(a.evidence), 2)

    def test_margin_is_a_ratio_of_two_reported_values(self):
        a = ask("What was Microsoft's net profit margin in fiscal 2025?")
        # 101,832 / 281,724 = 36.15%
        self.assertIn("36.1%", a.text)

    def test_free_cash_flow_is_operating_cash_flow_less_capex(self):
        a = ask("What was Microsoft's free cash flow in fiscal 2025?")
        # 136,162 - 64,551 = 71,611
        self.assertIn("$71.6 billion", a.text)
        self.assertEqual(len(a.evidence), 2)

    def test_a_year_the_filer_has_not_reported_is_a_gap_not_a_guess(self):
        a = ask("What was Microsoft's revenue in fiscal 2031?")
        self.assertTrue(a.gap)
        self.assertIn("2031", a.text)
        self.assertEqual(a.evidence, [])

    def test_a_metric_it_does_not_know_is_not_answered(self):
        self.assertIsNone(ask("What was Microsoft's number of cats?"))

    def test_the_answer_grades_supported_by_the_real_grader(self):
        for q in ("What were Microsoft's total revenues in its latest fiscal year?",
                  "How fast did Microsoft's revenue grow in fiscal 2025?",
                  "What was Microsoft's free cash flow in fiscal 2025?"):
            with self.subTest(q=q):
                a = ask(q)
                refs = [EvidenceRef.from_evidence(e) for e in a.evidence]
                graded = SECGradingAdapter().grade(a.text, refs, q)
                self.assertEqual(graded.violations(), [])
                self.assertFalse(graded.gap)
                self.assertEqual(graded.verdict, "SUPPORTED")
                if "grow" in q or "free cash" in q:
                    self.assertIn(DERIVED, [v.provenance for v in graded.verdicts])


class TestYahooFallback(unittest.TestCase):
    """When SEC XBRL has no value for a concept, Yahoo Finance is the labelled fallback."""

    @staticmethod
    def _yahoo(ticker, key):
        assert ticker == "BANK"
        return {"revenue": [{"end": "2023-12-31", "value": 41_000_000_000.0},
                            {"end": "2024-12-31", "value": 45_500_000_000.0}]}.get(key, [])

    def _ask(self, q):
        return answer_fact_question(q, cik="0000000001", ticker="BANK", name="Example Bank",
                                    fetch_concept=lambda c, t: None, fetch_yahoo=self._yahoo)

    def test_the_value_is_external_and_says_where_it_came_from(self):
        a = self._ask("What was Example Bank's revenue in its latest fiscal year?")
        self.assertIn("$45.5 billion", a.text)
        self.assertIn("Yahoo Finance", a.text)
        self.assertEqual([e.provenance for e in a.evidence], ["EXTERNAL"])
        refs = [EvidenceRef.from_evidence(e) for e in a.evidence]
        graded = SECGradingAdapter().grade(a.text, refs, "q")
        self.assertEqual(graded.verdict, "QUALIFIED")

    def test_sec_wins_when_it_has_the_value(self):
        a = answer_fact_question("What was Microsoft's revenue in fiscal 2025?", cik="0000789019",
                                 ticker="MSFT", name="Microsoft Corporation",
                                 fetch_concept=fetch, fetch_yahoo=_boom)
        self.assertEqual([e.provenance for e in a.evidence], [STATED])

    def test_no_yahoo_fetcher_means_no_fallback(self):
        a = answer_fact_question("What was Example Bank's revenue?", cik="0000000001", ticker="BANK",
                                 name="Example Bank", fetch_concept=lambda c, t: None)
        self.assertTrue(a.gap)


def _boom(*_a):
    raise AssertionError("Yahoo must not be asked when SEC has the value")


if __name__ == "__main__":
    unittest.main()
