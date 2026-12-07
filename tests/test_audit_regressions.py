"""Regressions for the retrieval and routing audit.

Each class is one family of traces the diagnostic audit exposed:

* causal and risk questions that numeric or year detection pulled into a fact-only lookup;
* relationship questions that fell into ``other``;
* multi-year questions that kept only the first year;
* segment, sub-metric and quarter qualifiers that were dropped, so a total came back as the answer;
* compound questions where one half was silently dropped;
* the qualifier guard on the known-corpus resolver as well as the live cold-start path;
* narrative answers that quoted one isolated sentence instead of the top passages.
"""

from __future__ import annotations

import unittest
from datetime import date

from sandbox_engine import fact_resolver as fr
from sandbox_engine.fact_ask import (
    decompose_question,
    is_fact_question,
    parse_fact_question,
    unexplained_terms,
)
from sandbox_engine.fact_resolver import Fact, FactStore
from sandbox_engine.passage_answer import quote_answer
from sandbox_engine.provenance import EvidenceRef, SECGradingAdapter
from sandbox_engine.query_plan import QueryIntent, plan_query
from sandbox_engine.question_type import QuestionType as T, classify_question
from sandbox_engine.sec_facts import answer_fact_question

CAUSAL_MARGIN_INCOME = (
    "Why did Apple's operating margin decline in fiscal 2023?",
    "What drove NVIDIA's net income growth in FY2024?",
    "What was the reason for Tesla's gross margin change in 2022?",
    "What are the main drivers of Microsoft's operating income in fiscal 2025?",
)
RELATIONSHIP = (
    "What is Apple's relationship with TSMC?",
    "Who are Apple's key suppliers?",
    "Who are NVIDIA's largest customers?",
    "Who are Tesla's main competitors?",
)
RISK = (
    "What are the biggest risks to Apple's 2024 revenue?",
    "What risks does NVIDIA disclose about its fiscal 2025 data center revenue?",
)
NAMES = ("Acme Corp", "ACME")


class CausalAndRiskAreNotFactOnlyTest(unittest.TestCase):
    def test_causal_margin_and_income_questions_are_narrative(self):
        for q in CAUSAL_MARGIN_INCOME:
            with self.subTest(q=q):
                self.assertIs(classify_question(q).type, T.NARRATIVE)

    def test_risk_questions_are_narrative_even_with_a_year_and_a_metric(self):
        for q in RISK:
            with self.subTest(q=q):
                self.assertIs(classify_question(q).type, T.NARRATIVE)

    def test_a_how_question_about_a_mechanism_is_narrative(self):
        for q in ("How does Apple manage supply chain risk?", "How did tariffs affect Apple's gross margin in 2025?"):
            with self.subTest(q=q):
                self.assertIs(classify_question(q).type, T.NARRATIVE)

    def test_no_causal_or_risk_question_falls_into_other(self):
        for q in CAUSAL_MARGIN_INCOME + RISK:
            self.assertIsNot(classify_question(q).type, T.OTHER, q)
            self.assertIsNot(classify_question(q).type, T.FIGURE, q)

    def test_a_plain_figure_question_still_takes_the_fast_path(self):
        for q in ("What was Apple's net sales in fiscal 2025?",
                  "How did Intel's revenue change in fiscal 2024 versus fiscal 2023?",
                  "How much did Meta's net income increase in fiscal 2024?"):
            with self.subTest(q=q):
                self.assertIs(classify_question(q).type, T.FIGURE)

    def test_the_fact_parser_does_not_answer_a_causal_question_as_a_lookup(self):
        for q in CAUSAL_MARGIN_INCOME + RISK:
            with self.subTest(q=q):
                self.assertIsNone(parse_fact_question(q))
                self.assertFalse(is_fact_question(q))
                self.assertFalse(is_fact_question(q, names=NAMES))

    def test_the_plan_for_a_causal_question_is_causal_and_keeps_its_period(self):
        plan = plan_query("Why did Apple's operating margin decline in fiscal 2023?", pinned_ticker="AAPL")
        self.assertIs(plan.intent, QueryIntent.CAUSAL)
        self.assertEqual([p.fiscal_year for p in plan.periods], [2023])
        for q in ("What drove Apple's revenue in 2024?", "What is the reason for Apple's margin change in 2024?"):
            self.assertIs(plan_query(q, pinned_ticker="AAPL").intent, QueryIntent.CAUSAL, q)


class HybridNarrativeAlwaysRunsTest(unittest.TestCase):
    """A metric or a fiscal year in the question never switches the narrative search off."""

    @classmethod
    def setUpClass(cls):
        from tests.test_hybrid_retrieval import Graph
        Graph.setUpClass()
        cls.graph = Graph

    @classmethod
    def tearDownClass(cls):
        cls.graph.tearDownClass()

    def _retrieve(self, question):
        from sandbox_engine.hybrid_retrieval import HybridEngine
        engine = HybridEngine(lambda c, p=None: self.graph.read(self.graph, c, p))
        self.addCleanup(engine.close)
        return engine.retrieve(plan_query(question))

    def test_causal_risk_and_relationship_questions_with_metrics_and_years_all_get_narrative(self):
        for q in ("Why did Apple's gross margin decline in fiscal 2025?",   # the fixture reports gross margin
                  "What are the biggest risks to Apple's 2025 revenue?",
                  "How does Apple depend on suppliers for iPhone revenue in FY2025?",
                  "What drove Apple's revenue growth in FY2025?"):
            with self.subTest(q=q):
                result = self._retrieve(q).issuers["0000320193"]
                self.assertTrue(result.narrative, q)
                self.assertTrue(result.facts, q)
                self.assertEqual({n.ticker for n in result.narrative}, {"AAPL"})

    def test_every_named_year_is_searched(self):
        plan = plan_query("Why did Apple's revenue change between 2024 and 2025?")
        self.assertEqual([p.fiscal_year for p in plan.periods], [2024, 2025])


class RelationshipTest(unittest.TestCase):
    def test_relationship_questions_traverse_the_graph(self):
        for q in RELATIONSHIP:
            with self.subTest(q=q):
                self.assertIs(classify_question(q).type, T.RELATIONSHIP)

    def test_a_relationship_question_is_not_a_figure_question(self):
        self.assertFalse(is_fact_question("What is Apple's relationship with TSMC in fiscal 2024?", names=NAMES))


class MultiYearTest(unittest.TestCase):
    def test_every_named_year_is_kept(self):
        for q, years in (("Compare Apple's revenue in 2019 and 2025", (2019, 2025)),
                         ("How has Microsoft's revenue changed from 2019 to 2025?", (2019, 2025)),
                         ("What was revenue in fiscal 2021, fiscal 2023 and fiscal 2025?", (2021, 2023, 2025))):
            with self.subTest(q=q):
                ask = parse_fact_question(q)
                self.assertEqual(ask.fys, years)
                self.assertEqual(ask.fy, years[0])
                self.assertEqual(ask.op, "table")

    def test_consecutive_years_with_a_change_cue_stay_a_growth_figure(self):
        ask = parse_fact_question("How did Intel's revenue change in fiscal 2024 versus fiscal 2023?")
        self.assertEqual((ask.op, ask.fy, ask.fys), ("growth", 2024, (2024, 2023)))

    def test_a_single_year_is_unchanged(self):
        ask = parse_fact_question("What was Apple's net sales in fiscal 2025?")
        self.assertEqual((ask.op, ask.fy, ask.fys), ("value", 2025, (2025,)))

    def test_an_operation_that_cannot_span_years_declines_instead_of_dropping_one(self):
        self.assertIsNone(parse_fact_question("What was free cash flow in 2019 and 2025?"))

    def test_the_plan_names_every_period(self):
        plan = plan_query("Compare Apple's revenue in 2019 and 2025", pinned_ticker="AAPL")
        self.assertEqual([p.fiscal_year for p in plan.periods], [2019, 2025])


def _row(fy, val, accn=None):
    return {"end": f"{fy}-12-31", "val": val, "fy": fy, "fp": "FY", "form": "10-K",
            "accn": accn or f"0000000000-{fy + 1}-000001", "filed": f"{fy + 1}-02-01", "start": f"{fy}-01-01"}


REVENUE = {"tag": "Revenues", "units": {"USD": [_row(fy, v) for fy, v in
                                                 ((2019, 100e9), (2020, 110e9), (2024, 200e9), (2025, 220e9))]}}


def _ask(q, data=None):
    data = {"Revenues": REVENUE} if data is None else data
    return answer_fact_question(q, cik="0000000001", ticker="ACME", name="Acme Corp",
                                fetch_concept=lambda c, t: data.get(t))


class MultiYearAnswerTest(unittest.TestCase):
    def test_both_years_are_stated_and_cited(self):
        a = _ask("Compare Acme's revenue in 2019 and 2025")
        self.assertFalse(a.gap, a.text)
        self.assertIn("$100.00 billion", a.text)
        self.assertIn("$220.00 billion", a.text)
        self.assertEqual({e.source.fiscal_year for e in a.evidence}, {"2019", "2025"})
        verdict = SECGradingAdapter().grade(a.text, [EvidenceRef.from_evidence(e) for e in a.evidence], "q")
        self.assertEqual(verdict.verdict, "SUPPORTED", a.text)

    def test_a_year_the_filer_never_reported_is_named_not_dropped(self):
        a = _ask("Compare Acme's revenue in 2015 and 2025")
        self.assertTrue(a.gap)
        self.assertIn("2015", a.text)


class QualifierTest(unittest.TestCase):
    def test_a_segment_is_not_the_total(self):
        for q in ("What was NVIDIA's data center revenue in fiscal 2025?",
                  "What was Apple's services revenue in 2024?"):
            with self.subTest(q=q):
                ask = parse_fact_question(q)
                self.assertTrue(unexplained_terms(q, ask, ("NVIDIA Corp", "NVDA", "Apple Inc.", "AAPL")), q)
                self.assertFalse(is_fact_question(q, names=("NVIDIA Corp", "NVDA", "Apple Inc.", "AAPL")))

    def test_a_quarter_is_not_an_annual_figure(self):
        for q in ("What was Acme's Q2 2025 revenue?", "What was Acme's revenue in the second quarter of 2025?",
                  "What was Acme's third-quarter 2025 revenue?"):
            with self.subTest(q=q):
                ask = parse_fact_question(q)
                self.assertTrue(ask.quarters, q)
                self.assertTrue(unexplained_terms(q, ask, NAMES), q)

    def test_the_cold_start_path_returns_no_total_for_a_dropped_qualifier(self):
        for q in ("What was Acme's data center revenue in 2024?", "What was Acme's Q2 2025 revenue?"):
            with self.subTest(q=q):
                self.assertIsNone(_ask(q))

    def test_the_plain_total_still_answers(self):
        a = _ask("What was Acme's total revenue in fiscal 2024?")
        self.assertFalse(a.gap, a.text)
        self.assertIn("$200.00 billion", a.text)


class CompoundQuestionTest(unittest.TestCase):
    def test_a_year_end_phrase_does_not_hijack_a_figure_question(self):
        ask = parse_fact_question("What was Apple's revenue in the fiscal year ending 2024?")
        self.assertEqual((ask.op, ask.fy), ("value", 2024))
        self.assertEqual(parse_fact_question("What is Apple's fiscal year end?").op, "year_end")

    def test_a_year_end_and_a_causal_half_is_two_asks(self):
        q = "What is Apple's fiscal year end and why did revenue decline in 2023?"
        parts = decompose_question(q)
        self.assertEqual([p.kind for p in parts], ["year_end", "narrative"])
        self.assertIn("revenue", parts[1].text)
        self.assertIsNone(parse_fact_question(q))
        self.assertFalse(is_fact_question(q, names=NAMES))

    def test_a_figure_and_a_relationship_half_are_two_asks(self):
        parts = decompose_question("Who are Apple's key suppliers and how much revenue did it make in 2024?")
        self.assertEqual([p.kind for p in parts], ["narrative", "fact"])
        self.assertEqual(parts[1].ask.fy, 2024)

    def test_a_figure_and_a_risk_half_are_two_asks_across_sentences(self):
        parts = decompose_question("What was Microsoft's revenue in 2024? What are its main risks?")
        self.assertEqual([p.kind for p in parts], ["fact", "narrative"])

    def test_a_compound_question_is_never_answered_as_its_figure_half_alone(self):
        for q in ("Who are Apple's key suppliers and how much revenue did it make in 2024?",
                  "What were Microsoft's Q2 2025 revenue and what are its main risks?"):
            with self.subTest(q=q):
                self.assertIsNone(parse_fact_question(q))
                self.assertFalse(is_fact_question(q))

    def test_compound_questions_are_never_a_fact_only_type(self):
        self.assertIsNot(classify_question("Who are Apple's key suppliers and how much revenue did it make in 2024?").type,
                         T.FIGURE)
        self.assertIs(classify_question("What were Microsoft's Q2 2025 revenue and what are its main risks?").type,
                      T.NARRATIVE)

    def test_one_question_is_one_part(self):
        self.assertEqual(len(decompose_question("What was revenue in 2019 and 2025?")), 1)
        self.assertEqual(len(decompose_question("What was Acme's revenue and net income in 2024?")), 1)


def _fact(base, value, end, dur="FY", segment="", fid="F1"):
    return Fact(metric_id=f"{base}-{end}-{dur}-{segment}", canonical=f"{base} ({dur}-{end})", base=base,
                value=float(value), currency="USD", statement="income_statement", end=end, duration=dur,
                form_type="10-K", filing_id=fid, filing_period_end=end, segment=segment,
                segment_type="operating" if segment else "")


class _Store(FactStore):
    def __init__(self, facts):
        super().__init__(kg=None)
        self._facts = {"TEST": facts}

    def year_end_fn(self, ticker):
        return lambda fy: date(fy, 9, 30)


class KnownCorpusResolverGuardTest(unittest.TestCase):
    """The resolver path enforces the same guard as the cold-start path."""

    def setUp(self):
        end = date(2025, 9, 27)
        self.store = _Store([_fact("Net Sales", 416161, end), _fact("Services", 109158, end, segment="")])

    def test_a_lowercase_segment_the_issuer_does_not_report_is_a_dropped_qualifier(self):
        for q, word in (("What was the data center revenue for fiscal year 2025?", "data center"),
                        ("What was the cloud revenue for fiscal year 2025?", "cloud"),
                        ("What was revenue from the gaming segment for fiscal year 2025?", "gaming")):
            with self.subTest(q=q):
                self.assertEqual(fr.unreported_qualifier(q, "TEST", self.store, "Test Co"), word)

    def test_the_issuers_own_line_and_the_plain_total_are_not(self):
        for q in ("What was the services revenue for fiscal year 2025?",
                  "What was total net sales for fiscal year 2025?",
                  "What was the company's revenue in fiscal year 2025?",
                  "What was Test Co's revenue for fiscal year 2025?"):
            with self.subTest(q=q):
                self.assertIsNone(fr.unreported_qualifier(q, "TEST", self.store, "Test Co"))

    def test_the_resolver_declines_a_dropped_qualifier_before_it_answers_the_total(self):
        class KG:
            def execute(self, *a, **k):
                return []
        for q in ("What was the data center revenue for fiscal year 2025?",
                  "Why did net sales decline in fiscal year 2025?"):
            with self.subTest(q=q):
                self.assertIsNone(fr.resolve_fact_answer(KG(), q, "TEST", self.store))


class ExtractiveAnswerSynthesisTest(unittest.TestCase):
    """The no-model answer for a known issuer quotes across passages, not one isolated sentence."""

    @staticmethod
    def _chunk(tag, body):
        return EvidenceRef(
            tag=tag, text=f"Document chunk: {body[:20]}… — {body}; 10-K Document prose", provenance="STATED",
            kind="DocumentChunk", source_node_id=f"node-{tag}", source_label=body[:20], source_form_type="10-K",
            source_filing_date="2025-11-01", source_accession="0000320193-25-000079", source_item_code="7",
            source_section="MD&A", source_period_end="2025-09-27", source_fiscal_year="2025",
            source_fiscal_period="FY", source_ticker="AAPL", source_cik="0000320193")

    def test_two_sentences_of_a_passage_and_the_next_passage_are_quoted(self):
        from sandbox_engine.extractive import extractive_answer
        refs = [
            self._chunk("E1", "Gross margin declined because tariffs raised component costs. "
                              "Gross margin was also reduced by a mix shift toward Services partnerships. "
                              "The Board met four times during the year."),
            self._chunk("E2", "Higher freight costs reduced gross margin during the period."),
        ]
        text = extractive_answer("Why did gross margin decline?", refs)
        for needle in ("tariffs", "mix shift", "freight"):
            self.assertIn(needle, text)
        self.assertNotIn("Board met", text)
        self.assertIn("[E1]", text)
        self.assertIn("[E2]", text)
        # Every quoted sentence is cited on its own, so the grader accepts the synthesis.
        graded = SECGradingAdapter().grade(text, refs, "Why did gross margin decline?")
        self.assertNotEqual(graded.verdict, "REFUSED", text)
        self.assertFalse(graded.gap, text)


class PassageSynthesisTest(unittest.TestCase):
    PASSAGES = [
        ("E1", "Gross margin declined in fiscal 2023 because of tariff costs on imported components. "
               "The Company sources most components from Asia.", False),
        ("E2", "Services mix shifted toward lower-margin offerings, and that pressured gross margin in the year. "
               "Currency effects were unrelated.", False),
        ("E3", "Higher freight and logistics costs also reduced gross margin during the period. "
               "Unrelated sentence about leases.", False),
    ]

    def test_the_answer_draws_on_every_top_passage_not_one_sentence(self):
        text = quote_answer("Why did gross margin decline in fiscal 2023?", self.PASSAGES)
        for needle, tag in (("tariff", "E1"), ("lower-margin", "E2"), ("freight", "E3")):
            with self.subTest(tag=tag):
                self.assertIn(needle, text)
                self.assertIn(f"[{tag}]", text)

    def test_a_second_relevant_sentence_of_one_passage_is_kept(self):
        passages = [("E1", "Gross margin fell because tariffs raised component costs. "
                           "Gross margin was also hurt by freight costs in the period. "
                           "The Board met four times.", False)]
        text = quote_answer("Why did gross margin fall?", passages)
        self.assertIn("tariffs", text)
        self.assertIn("freight", text)
        self.assertNotIn("Board met", text)

    def test_a_passage_with_nothing_relevant_is_still_a_gap(self):
        self.assertEqual(quote_answer("Why did gross margin decline?", [("E1", "The Board met four times in the year.", False)]), "")

    def test_a_quantity_question_keeps_one_sentence_per_passage(self):
        passages = [("E1", "Net sales were $416 billion in fiscal 2025. Net sales also include services revenue.", False)]
        text = quote_answer("What were net sales in fiscal 2025?", passages)
        self.assertEqual(text.count("> "), 1)


if __name__ == "__main__":
    unittest.main()
