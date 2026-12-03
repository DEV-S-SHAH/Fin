"""Figure questions beyond one value: sums, trends, growth comparisons, derived gross profit.

Every answer is graded by the real provenance grader, so a sentence the grader
would refuse (arithmetic that does not reproduce, an uncited figure) fails here.
"""

import unittest

from sandbox_engine.fact_ask import parse_fact_question, unexplained_terms
from sandbox_engine.provenance import SECGradingAdapter, EvidenceRef
from sandbox_engine.sec_facts import annual_series, answer_fact_question

NAMES = ("Acme Corp", "ACME")


def _row(end, val, fy, accn, start=None):
    return {"end": end, "val": val, "fy": fy, "fp": "FY", "form": "10-K", "accn": accn, "filed": f"{fy + 1}-02-01",
            "start": start or f"{fy}-01-01"}


def _tag(*vals, instant=False):
    rows = []
    for i, v in enumerate(vals):
        fy = 2021 + i
        rows.append(_row(f"{fy}-12-31", v, fy, f"0000000000-{fy + 1}-000001", None if instant else f"{fy}-01-01"))
        if instant:
            rows[-1].pop("start")
    return {"tag": "t", "units": {"USD": rows}}


DATA = {
    "Revenues": _tag(100e9, 120e9, 150e9, 180e9, 220e9),
    "CostOfRevenue": _tag(30e9, 33e9, 36e9, 40e9, 44e9),
    "OperatingIncomeLoss": _tag(30e9, 30e9, 45e9, 63e9, 88e9),
    "NetIncomeLoss": _tag(20e9, 21e9, 33e9, 52e9, 70e9),
    "NetCashProvidedByUsedInOperatingActivities": _tag(35e9, 38e9, 55e9, 80e9, 110e9),
    "PaymentsToAcquirePropertyPlantAndEquipment": _tag(10e9, 12e9, 15e9, 25e9, 50e9),
    "CashAndCashEquivalentsAtCarryingValue": _tag(10e9, 11e9, 12e9, 14e9, 20e9, instant=True),
    "MarketableSecuritiesCurrent": _tag(5e9, 6e9, 7e9, 8e9, 30e9, instant=True),
    "LongTermDebtNoncurrent": _tag(1e9, 2e9, 3e9, 4e9, 40e9, instant=True),
    "AssetsCurrent": _tag(40e9, 45e9, 52e9, 60e9, 90e9, instant=True),
    "LiabilitiesCurrent": _tag(20e9, 22e9, 25e9, 30e9, 36e9, instant=True),
}


def _ask(q):
    return answer_fact_question(q, cik="0000000001", ticker="ACME", name="Acme Corp",
                                fetch_concept=lambda c, t: DATA.get(t))


def _verdict(a, q):
    return SECGradingAdapter().grade(a.text, [EvidenceRef.from_evidence(e) for e in a.evidence], q)


class ParsingTest(unittest.TestCase):
    def test_margin_names_the_profit_line_it_was_asked_for(self):
        for q, line in (("What is its gross profit margin?", "gross_profit"),
                        ("What is its operating profit margin?", "operating_income"),
                        ("What is its net margin?", "net_income")):
            with self.subTest(q=q):
                self.assertEqual(parse_fact_question(q).metrics, (line, "revenue"))

    def test_the_longest_phrase_names_the_metric_not_a_bare_noun(self):
        a = parse_fact_question("How much cash is being spent on capital expenditure?")
        self.assertEqual(a.metrics, ("capex",))

    def test_a_qualified_question_is_not_a_figure_question(self):
        for q in ("How much revenue comes from advertising compared with other businesses?",
                  "What revenue growth does management expect over the next 12 months?",
                  "How much revenue is generated in North America, Europe and Asia?"):
            with self.subTest(q=q):
                a = parse_fact_question(q)
                self.assertTrue(a is None or unexplained_terms(q, a, NAMES), q)

    def test_phrasings_of_a_plain_figure_the_benchmark_uses_are_still_figure_questions(self):
        # hard-50 regressed 50 -> 43 when the guard rejected these ordinary phrasings.
        for q, names in (
            ("What was Oracle's total revenue in its latest fiscal year, which ends in May?", ("Oracle Corp", "ORCL")),
            ("What was Alphabet's net income in its most recent fiscal year?", ("Alphabet Inc.", "GOOGL")),
            ("How much cash and cash equivalents did PepsiCo hold at the end of fiscal 2024?", ("PepsiCo, Inc.", "PEP")),
            ("By what percentage did Netflix's revenue grow in fiscal 2024?", ("NETFLIX INC", "NFLX")),
            ("How much did Meta's net income increase in fiscal 2024 compared with the year before?",
             ("Meta Platforms, Inc.", "META")),
            ("What was Coca-Cola's current ratio in fiscal 2024?", ("COCA COLA CO", "KO")),
        ):
            with self.subTest(q=q):
                self.assertEqual(unexplained_terms(q, parse_fact_question(q), names), [])

    def test_filler_words_do_not_disqualify_a_plain_figure(self):
        q = "What was Acme's total revenue in its latest fiscal year?"
        self.assertEqual(unexplained_terms(q, parse_fact_question(q), NAMES), [])


class OperationsTest(unittest.TestCase):
    def _supported(self, q):
        a = _ask(q)
        self.assertIsNotNone(a, q)
        self.assertFalse(a.gap, a.text)
        self.assertEqual(_verdict(a, q).verdict, "SUPPORTED", a.text)
        return a

    def test_net_cash_is_cash_plus_securities_less_debt(self):
        a = self._supported("What is its net cash or net debt position?")
        self.assertIn("$10.000 billion", a.text)          # 20 + 30 - 40
        self.assertIn("reports no current portion of long-term debt", a.text)

    def test_total_debt_leaves_out_a_component_the_filer_does_not_tag(self):
        a = self._supported("How much total debt does the company have?")
        self.assertIn("$40.000 billion", a.text)

    def test_a_trend_question_shows_every_year_with_its_arithmetic(self):
        a = self._supported("Is operating margin improving or deteriorating over the last five years?")
        self.assertEqual(a.text.count("fiscal 20"), 5 + 2)    # five rows, two in the closing line
        self.assertIn("higher than the earliest", a.text)

    def test_growth_comparison_cites_four_figures_and_names_the_faster(self):
        a = self._supported("Are capital expenditures growing faster than operating cash flow?")
        self.assertIn("capital expenditures grew faster", a.text)

    def test_gross_profit_is_derived_when_the_filer_does_not_tag_it(self):
        a = self._supported("What is its gross profit margin?")
        self.assertIn("computed as", " ".join(e.text for e in a.evidence))
        self.assertIn("80.0%", a.text)                        # (220 - 44) / 220

    def test_working_capital_trend(self):
        a = self._supported("Is working capital improving or deteriorating?")
        self.assertIn("$54.000 billion", a.text)              # 90 - 36

    def test_a_year_the_filer_never_reported_is_a_period_gap_not_a_concept_gap(self):
        a = _ask("What was Acme's total revenue in fiscal 2031?")
        self.assertTrue(a.gap)
        self.assertEqual(a.gap_kind, "no-period")

    def test_a_concept_the_filer_does_not_tag_is_a_concept_gap(self):
        a = _ask("What was Acme's share-based compensation?")
        self.assertTrue(a.gap)
        self.assertEqual(a.gap_kind, "no-concept")


class AmbiguousSeriesTest(unittest.TestCase):
    def test_two_values_for_one_period_in_one_filing_are_not_stated(self):
        # Two share classes, unlabelled by the concept API: stating either is a guess.
        rows = [_row("2025-12-31", 2.2e9, 2025, "a-1"), _row("2025-12-31", 0.3e9, 2025, "a-1")]
        self.assertEqual(annual_series({"tag": "x", "units": {"shares": rows}}), [])

    def test_a_restatement_in_a_later_filing_still_wins(self):
        rows = [_row("2024-12-31", 100, 2024, "a-1"), _row("2024-12-31", 110, 2024, "a-2")]
        rows[1]["filed"] = "2026-02-01"
        self.assertEqual([f.value for f in annual_series({"tag": "x", "units": {"USD": rows}})], [110.0])


if __name__ == "__main__":
    unittest.main()
