"""Structured fact resolver, the DERIVED arithmetic check, and retrieval isolation.

Two halves:

* Pure tests on a stub :class:`FactStore` -- query parsing, period selection,
  breakdown detection, and declining when the answer is not unique. No DB.
* Integration tests against ``data/sandbox.lbug`` (skipped when the file or
  the ``ladybug`` package is unavailable): ground-truth figures from
  ``qa_eval``, every answer graded SUPPORTED, and zero evidence from another
  issuer on the known route.
"""

from __future__ import annotations

import unittest
from datetime import date
from pathlib import Path

from sandbox_engine import fact_resolver as fr
from sandbox_engine.fact_resolver import Fact, FactStore, parse_fact_query
from sandbox_engine.provenance import Evidence, Source, grade_answer

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "sandbox.lbug"


def _fact(base, value, end, dur, mid=None, segment="", form="10-K", fid="F1",
          statement="income_statement", suffix=None):
    canonical = f"{base} ({suffix or (dur + '-' + end.isoformat() if dur in ('FY', '3M', '6M', '9M') else end.isoformat())})"
    return Fact(metric_id=mid or f"{base}-{end}-{dur}", canonical=canonical, base=base,
                value=float(value), currency="USD", statement=statement, end=end,
                duration=dur, form_type=form, filing_id=fid, filing_period_end=end,
                segment=segment, segment_type="geographic" if segment else "")


class _Store(FactStore):
    """A FactStore with fixed facts and an Apple-style September year end."""

    def __init__(self, facts):
        super().__init__(kg=None)
        self._facts = {"TEST": facts}

    def year_end_fn(self, ticker):
        return lambda fy: date(fy, 9, 30)


FY25 = date(2025, 9, 27)


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.store = _Store([
            _fact("Net Sales", 416161, FY25, "FY"),
            _fact("Operating Income", 133050, FY25, "FY"),
            _fact("iPhone", 209586, FY25, None, statement="other"),
        ])

    def test_margin_is_a_ratio_of_two_concepts(self):
        fq = parse_fact_query("What was the operating margin in fiscal year 2025?", "TEST", self.store)
        self.assertEqual(fq.operation, "ratio")
        self.assertEqual(fq.concepts, ["operating_income", "revenue"])

    def test_fiscal_year_maps_through_the_issuer_calendar(self):
        fq = parse_fact_query("What were net sales for fiscal year 2025?", "TEST", self.store)
        self.assertEqual(fq.periods[0].end, date(2025, 9, 30))
        self.assertEqual(fq.periods[0].duration, "FY")

    def test_product_names_match_case_sensitively(self):
        """"current" in prose is not a product line called "Current"."""
        store = _Store([_fact("Current", 11487, FY25, None, statement="other")])
        fq = parse_fact_query("What is the current market capitalization?", "TEST", store)
        self.assertEqual(fq.products, [])

    def test_explicit_date_wins_over_the_year_token(self):
        fq = parse_fact_query("Net sales for the three months ended March 28, 2026?", "TEST", self.store)
        self.assertEqual(fq.periods[0].end, date(2026, 3, 28))
        self.assertEqual(fq.periods[0].duration, "3M")


class SelectionTests(unittest.TestCase):
    def test_conflicting_values_for_one_period_decline(self):
        facts = [_fact("Net Sales", 100, FY25, "FY", mid="a"), _fact("Net Sales", 200, FY25, "FY", mid="b")]
        p = fr.Period(date(2025, 9, 30), "FY", "")
        self.assertIsNone(fr._pick(facts, p))

    def test_quarter_duration_is_not_satisfied_by_an_annual_figure(self):
        facts = [_fact("Net Sales", 416161, FY25, "FY")]
        p = fr.Period(date(2025, 9, 30), "3M", "")
        self.assertIsNone(fr._pick(facts, p))

    def test_coincidental_breakdowns_are_rejected(self):
        """Two different sets of lines summing to the total identify nothing."""
        total = _fact("Net Sales", 100, FY25, "FY")
        parts = [_fact(n, v, FY25, None, statement="other")
                 for n, v in (("Alpha", 60), ("Beta", 40), ("Gamma", 30), ("Delta", 70))]
        fq = fr.FactQuery(ticker="TEST", argmax_kind="product")
        self.assertEqual(fr._component_breakdown([total] + parts, total, fq), [])

    def test_unique_exact_breakdown_is_found(self):
        total = _fact("Net Sales", 100, FY25, "FY")
        parts = [_fact(n, v, FY25, None, statement="other")
                 for n, v in (("Alpha", 55), ("Beta", 30), ("Gamma", 15), ("Delta", 7))]
        fq = fr.FactQuery(ticker="TEST", argmax_kind="product")
        got = fr._component_breakdown([total] + parts, total, fq)
        self.assertEqual([f.base for f in got], ["Alpha", "Beta", "Gamma"])


class DerivedArithmeticTests(unittest.TestCase):
    """DERIVED means the arithmetic was re-done, not that it was typed."""

    SRC = Source(node_id="m", label="m", ticker="AAPL", form_type="10-K")
    EV = [Evidence("E1", "Net Sales 416,161", SRC), Evidence("E2", "Operating Income 133,050", SRC)]

    def test_correct_ratio_is_supported(self):
        g = grade_answer("Margin is 133,050 / 416,161 = 32.0% [E1, E2].", self.EV)
        self.assertEqual(g.verdicts[0].provenance, "DERIVED")
        self.assertEqual(g.verdict, "SUPPORTED")
        self.assertEqual(g.ungrounded_figures, [])

    def test_wrong_arithmetic_is_gap(self):
        g = grade_answer("Margin is 133,050 / 416,161 = 45.0% [E1, E2].", self.EV)
        self.assertEqual(g.verdicts[0].provenance, "GAP")
        self.assertEqual(g.verdict, "REFUSED")

    def test_fabrication_dressed_as_arithmetic_is_gap(self):
        g = grade_answer("Revenue was 999,999 = 416,161 [E1].", self.EV)
        self.assertEqual(g.verdicts[0].provenance, "GAP")
        self.assertIn("999,999", g.ungrounded_figures)

    def test_chained_derivation_in_one_sentence(self):
        g = grade_answer(
            "Change was 133,050 - 416,161 = -283,111, or -68.0% [E1, E2].", self.EV)
        self.assertEqual(g.verdicts[0].provenance, "DERIVED", g.verdicts[0].reason)


class TranslationTests(unittest.TestCase):
    def test_period_end_date_stays_native_on_filing(self):
        from sandbox_engine.graph_store import translate_for_engine
        out = translate_for_engine("MATCH (f:Filing) WHERE f.period_end_date >= $a RETURN f.accession_number")
        self.assertIn("f.period_end_date", out)
        self.assertIn("f.id", out)  # accession_number -> id is still translated


class FormattingTests(unittest.TestCase):
    """Amounts read the way a reader writes money, and the unit is never guessed."""

    def test_millions_with_a_proven_scale_are_restated_in_billions(self):
        f = _fact("Net Sales", 416161, FY25, "FY")
        self.assertEqual(fr._amount(f, 6, restate=True), "$416,161 million ($416.2 billion)")
        self.assertEqual(fr._amount(f, 6), "$416,161 million")

    def test_an_unproven_scale_states_the_value_as_printed(self):
        f = _fact("Net Sales", 416161, FY25, "FY")
        self.assertEqual(fr._amount(f, None, restate=True), "416,161 USD")

    def test_per_share_figures_keep_two_decimals_and_no_scale(self):
        f = _fact("Diluted", 4.9, FY25, "FY")
        self.assertEqual(fr._amount(f, 0), "$4.90")

    def test_negative_amounts_put_the_sign_before_the_currency(self):
        f = _fact("Net Income", -1234, FY25, "FY")
        self.assertEqual(fr._amount(f, 6), "-$1,234 million")

    def test_the_restated_sentence_still_grades_supported(self):
        # period_end is the date the sentence states: the verifier (ADR-0010) checks dates too.
        src = Source(node_id="m", label="Net Sales", form_type="10-K", fiscal_year="2025", ticker="TEST",
                     period_end="2025-09-27")
        ev = [Evidence(tag="E1", text="Net Sales: Reported value=416,161.00 USD", source=src)]
        text = ("Test Co (TEST) reported total net sales of $416,161 million ($416.2 billion) "
                "for the fiscal year ended September 27, 2025 [E1].")
        self.assertEqual(grade_answer(text, ev).verdict, "SUPPORTED")

    def test_tags_and_possessives(self):
        self.assertEqual(fr._tags("E1", "E1", "E2"), "E1, E2")
        self.assertEqual(fr._poss("Americas"), "Americas'")
        self.assertEqual(fr._poss("iPhone"), "iPhone's")


class PeriodSpanTests(unittest.TestCase):
    def setUp(self):
        self.store = _Store([
            _fact("Net Sales", 391035, date(2024, 9, 28), "FY"),
            _fact("Net Sales", 416161, FY25, "FY"),
        ])

    def test_two_named_years_with_a_change_cue_are_two_periods(self):
        fq = parse_fact_query("How did net sales change from fiscal 2024 to fiscal 2025?", "TEST", self.store)
        self.assertEqual([p.label for p in fq.periods], ["fiscal year 2024", "fiscal year 2025"])
        self.assertEqual(fq.operation, "change")

    def test_two_years_without_a_cue_stay_one_lookup(self):
        """"FY2024 revenue reported in the 2026 10-K" is a lookup, not a change."""
        fq = parse_fact_query("What were net sales for fiscal 2024 in the 2026 report?", "TEST", self.store)
        self.assertEqual(len(fq.periods), 1)

    def test_prior_year_turns_a_lookup_into_a_change(self):
        fq = parse_fact_query("How did net sales compare to the prior year?", "TEST", self.store)
        self.assertTrue(fq.prior_year)
        self.assertEqual(fq.operation, "change")

    def test_prior_year_change_resolves_both_years(self):
        fq = parse_fact_query("How did net sales compare to the prior year?", "TEST", self.store)
        ev = fr._EvidenceBuilder("TEST", "Test Co (TEST)", self.store.facts("TEST"))
        text, used = fr._compose(fq, self.store.facts("TEST"), ev)
        self.assertIsNotNone(text)
        self.assertIn("416,161 - 391,035 = 25,126", text)
        self.assertEqual({f.value for f in used}, {391035.0, 416161.0})

    def test_a_change_carries_a_table_of_the_figures_its_sentences_state(self):
        fq = parse_fact_query("How did net sales compare to the prior year?", "TEST", self.store)
        ev = fr._EvidenceBuilder("TEST", "Test Co (TEST)", self.store.facts("TEST"))
        text, _ = fr._compose(fq, self.store.facts("TEST"), ev)
        table = ev.comparison
        self.assertEqual(table["calculation"], "416,161 - 391,035 = 25,126")
        self.assertIn(table["calculation"], text)
        self.assertIn("grew 6.4%", table["headline"])
        for row, figure in zip(table["rows"], ("416,161", "391,035")):
            self.assertIn(figure, row["value"])
            self.assertIn(row["value"], text)
        self.assertIn("+6.4%", table["change"]["value"])
        self.assertIn("25,126", table["change"]["value"])


def _live_kg():
    if not DB.exists():
        return None
    try:
        from sandbox_engine import graph_store
        return graph_store.KnowledgeGraph(DB)
    except Exception:
        return None


@unittest.skipUnless(_live_kg() is not None, "data/sandbox.lbug or ladybug unavailable")
class LiveCorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kg = _live_kg()

    def _ask(self, question, ticker):
        return fr.resolve_fact_answer(self.kg, question, ticker)

    def test_ground_truth_figures(self):
        cases = [
            ("What were Apple's net sales for fiscal year 2025?", "AAPL", "416,161"),
            ("What was Apple's diluted earnings per share for fiscal year 2025?", "AAPL", "7.46"),
            ("What were Apple's net sales in Greater China for fiscal year 2025?", "AAPL", "64,377"),
            ("What were Microsoft's net sales for fiscal year 2026?", "MSFT", "331,839"),
            ("What was NVIDIA's net sales for the six months ended July 26, 2026?", "NVDA", "177,837"),
        ]
        for question, ticker, figure in cases:
            with self.subTest(question=question):
                res = self._ask(question, ticker)
                self.assertIsNotNone(res)
                self.assertIn(figure, res.text)
                self.assertEqual(res.graded.verdict, "SUPPORTED")

    def test_derived_answers_are_supported(self):
        res = self._ask("What was Apple's operating margin in fiscal year 2025?", "AAPL")
        self.assertIsNotNone(res)
        self.assertIn("32.0%", res.text)
        self.assertEqual(res.graded.verdict, "SUPPORTED")

    def test_product_breakdown(self):
        res = self._ask("Which product segment contributed the most to Apple's net sales in fiscal year 2025?", "AAPL")
        self.assertIsNotNone(res)
        self.assertIn("iPhone contributed the most", res.text)

    def test_units_are_proven_from_the_filing(self):
        res = self._ask("What were Apple's net sales for fiscal year 2025?", "AAPL")
        self.assertIsNotNone(res)
        self.assertIn("$416,161 million ($416.2 billion)", res.text)

    def test_change_between_two_named_fiscal_years(self):
        res = self._ask("How did Microsoft's revenue change from fiscal 2025 to fiscal 2026?", "MSFT")
        self.assertIsNotNone(res)
        self.assertIn("331,839 - 281,724 = 50,115", res.text)
        self.assertEqual(res.graded.verdict, "SUPPORTED")

    def test_margin_against_the_prior_year_covers_both_years(self):
        """It used to answer the current margin alone and ignore "prior year"."""
        res = self._ask("How does Microsoft's operating margin compare to its prior year?", "MSFT")
        self.assertIsNotNone(res)
        self.assertIn("45.6%", res.text)
        self.assertIn("46.8%", res.text)
        self.assertIn("percentage points", res.text)
        self.assertEqual(res.graded.verdict, "SUPPORTED")

    def test_period_outside_the_corpus_declines(self):
        self.assertIsNone(self._ask("What were Apple's net sales for fiscal year 2018?", "AAPL"))

    def test_resolver_evidence_is_the_issuers_own(self):
        res = self._ask("What were Microsoft's net sales for fiscal year 2026?", "MSFT")
        self.assertIsNotNone(res)
        for ref in res.evidence_refs:
            self.assertEqual(ref.to_evidence().source.ticker, "MSFT")

    def test_known_route_retrieval_carries_no_other_issuer(self):
        from sandbox_engine import answering
        from sandbox_engine.provenance import build_evidence
        for question in ("Which 10-K item contains Apple's risk factor disclosures?",
                         "What were Apple's net sales for fiscal year 2025?"):
            nodes, edges, tag_map, _ = answering.retrieve_financial_context(
                self.kg, question, ticker="AAPL", fiscal_year=2025 if "2025" in question else None)
            ev = build_evidence(nodes, self.kg, tag_map, edges, scope_ticker="AAPL")
            foreign = [e for e in ev if e.kind != "Company" and e.source.ticker
                       and e.source.ticker != "AAPL"]
            self.assertEqual(foreign, [], question)

    def test_fiscal_year_filter_keeps_the_annual_report(self):
        """FY2025's 10-K was filed after FY2025 ended; it must still be retrieved."""
        from sandbox_engine import answering
        nodes, *_ = answering.retrieve_financial_context(
            self.kg, "What were Apple's net sales for fiscal year 2025?", ticker="AAPL", fiscal_year=2025)
        self.assertTrue(any(n["type"] == "Filing" and "10-K" in n["name"] for n in nodes))


if __name__ == "__main__":
    unittest.main()


class _RowsGraph:
    """Answers the store's metric query with fixed rows and everything else empty."""

    def __init__(self, rows):
        self.rows = rows

    def execute(self, cypher, params=None):
        if "REPORTS_METRIC" in cypher and "HAS_SEGMENT" not in cypher:
            return self.rows
        return []


class ImpossiblePeriodTests(unittest.TestCase):
    """A filing cannot report a period that ends after its own.

    Tesla's FY2020 10-K produced "Gross Margin (FY2066)" with value 2,066 and a
    period ending 2066-12-31 -- a table cell misread as a column header -- and
    "What is Tesla's gross margin?" answered "$2,066 million for fiscal year
    2066" as a STATED fact.
    """

    def test_a_period_after_the_filings_own_is_not_a_fact(self):
        fped = date(2020, 12, 31)
        row = ("m-real", "Gross Profit (FY2020)", "income_statement", "FY",
               date(2020, 12, 31), 366, 6630.0, "USD", "f-10k-2020", "10-K", fped, 2020)
        bogus = ("m-bogus", "Gross Margin (FY2066)", "income_statement", "FY",
                 date(2066, 12, 31), 365, 2066.0, "USD", "f-10k-2020", "10-K", fped, 2066)
        store = _Store([])
        store.kg = _RowsGraph([row, bogus])
        store._facts = {}
        facts = store.facts("TEST")
        self.assertEqual([f.metric_id for f in facts], ["m-real"])


class OperatingIncomeSpellingTests(unittest.TestCase):
    """Tesla files operating income as "Income from operations"; the question
    "How did Tesla's operating income change from the prior year?" is the same
    concept and must resolve to it, not fall through to quoted evidence."""

    def test_income_from_operations_is_operating_income(self):
        store = _Store([
            _fact("Income from operations", 7076, date(2024, 12, 31), "FY"),
            _fact("Income from operations", 4355, date(2025, 12, 31), "FY"),
        ])
        fq = parse_fact_query("How did operating income change from the prior year?", "TEST", store)
        ev = fr._EvidenceBuilder("TEST", "Test Co (TEST)", store.facts("TEST"))
        text, used = fr._compose(fq, store.facts("TEST"), ev)
        self.assertIsNotNone(text)
        self.assertIn("4,355 - 7,076 = -2,721", text)
