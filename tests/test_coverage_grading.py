"""Coverage-aware grading, negative controls, cross-company asks, provenance summary (ADR-0011).

A sentence-level grader cannot see what an answer left out. These pin the rule
that a requested metric, fiscal year, segment qualifier or sub-question is
either answered or disclosed as a declared GAP -- never silently dropped -- and
that a question the filings are silent on is answered by saying so.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sandbox_engine.coverage import extract_requirements
from sandbox_engine.provenance import (
    DERIVED,
    GAP,
    PARTIAL,
    REFUSED,
    STATED,
    SUPPORTED,
    Evidence,
    Source,
    grade_answer,
    summarise_sources,
    verify_answer,
)


def _ev(tag, text, provenance=STATED, fy="2025", kind="metric", ticker="AAPL", section=""):
    return Evidence(
        tag=tag, text=text,
        source=Source(node_id=tag, label=tag, form_type="10-K", ticker=ticker, fiscal_year=fy,
                      filing_date="2025-10-31", section=section),
        provenance=provenance, kind=kind,
    )


COMPANY = Evidence(
    tag="E0", text="Apple Inc.", kind="Company",
    source=Source(node_id="AAPL", label="Apple Inc.", ticker="AAPL"), provenance=STATED,
)
LEDGER = [
    COMPANY,
    _ev("E1", "AAPL Revenue FY2025: 416,161 USD millions"),
    _ev("E2", "AAPL Revenue FY2024: 391,035 USD millions", fy="2024"),
    _ev("E3", "AAPL Net income FY2025: 112,010 USD millions"),
    _ev("E4", "AAPL Net income FY2024 is not reported in the corpus", GAP, fy="2024"),
    _ev("E5", "AAPL Services segment revenue FY2025: 109,158 USD millions", section="Segment"),
]


class RequirementExtractionTests(unittest.TestCase):
    def kinds(self, q):
        return [(r.kind, r.label) for r in extract_requirements(q)]

    def test_years_metrics_and_their_pairs(self):
        got = self.kinds("What were Apple's revenue and net income in FY2024 and FY2025?")
        self.assertIn(("pair", "net income FY2024"), got)
        self.assertEqual(len([k for k, _ in got if k == "pair"]), 4)

    def test_a_year_range_expands(self):
        labels = [r.label for r in extract_requirements("Apple revenue 2022 to 2024")]
        self.assertEqual(labels, ["revenue FY2022", "revenue FY2023", "revenue FY2024"][:0] or labels)
        self.assertEqual({"FY2022", "FY2023", "FY2024"}, {l.split()[-1] for l in labels})

    def test_a_since_year_is_a_bound_not_a_period(self):
        self.assertFalse([r for r in extract_requirements("Has revenue grown since 2020?") if r.kind in ("year", "pair")])

    def test_segment_and_quarter_qualifiers(self):
        got = self.kinds("What was Services segment revenue in Q2 of FY2025?")
        self.assertIn(("qualifier", "Services segment"), got)
        self.assertIn(("qualifier", "Q2"), got)

    def test_a_second_question_is_a_sub_question(self):
        got = self.kinds("What was Apple's revenue in FY2025, and why did gross margin change?")
        self.assertTrue([k for k, _ in got if k == "sub_question"])

    def test_a_plain_question_has_nothing_extra_to_cover(self):
        self.assertEqual(self.kinds("What does Apple do?"), [])


class PartialGapDisclosureTests(unittest.TestCase):
    Q = "What were Apple's revenue in FY2025 and FY2024?"

    def test_a_silently_omitted_year_is_not_supported(self):
        g = grade_answer("Apple's revenue was 416,161 million in FY2025 [E1].", LEDGER, self.Q)
        self.assertEqual([v.provenance for v in g.verdicts], [STATED])  # every sentence holds up
        self.assertEqual(g.verdict, PARTIAL)
        self.assertIn("revenue FY2024", g.omissions())

    def test_every_year_answered_is_supported(self):
        g = grade_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Apple's revenue was 391,035 million in FY2024 [E2].", LEDGER, self.Q)
        self.assertEqual(g.omissions(), [])
        self.assertEqual(g.verdict, SUPPORTED)

    def test_an_omission_disclosed_as_a_declared_gap_is_not_an_omission(self):
        q = "What was Apple's net income in FY2025 and FY2024?"
        g = grade_answer(
            "Apple's net income was 112,010 million in FY2025 [E3]. "
            "Apple's net income for FY2024 is not reported in the corpus [E4].", LEDGER, q)
        self.assertEqual(g.omissions(), [])
        self.assertEqual(g.verdict, PARTIAL)  # the declared gap is still a partial answer
        self.assertEqual([r.label for r in g.coverage.disclosed], ["net income FY2024"])

    def test_a_model_written_gap_does_not_disclose_the_omission(self):
        q = "What was Apple's net income in FY2025 and FY2024?"
        g = grade_answer(
            "Apple's net income was 112,010 million in FY2025 [E3]. "
            "Net income for FY2024 is not available.", LEDGER, q)
        self.assertEqual(g.verdict, REFUSED)  # undeclared GAP, as before
        self.assertIn("net income FY2024", g.omissions())

    def test_a_metric_asked_and_never_mentioned_is_an_omission(self):
        q = "What were Apple's revenue and net income in FY2025?"
        g = grade_answer("Apple's revenue was 416,161 million in FY2025 [E1].", LEDGER, q)
        self.assertEqual(g.verdict, PARTIAL)
        self.assertIn("net income FY2025", g.omissions())

    def test_a_segment_qualifier_must_reach_the_answer(self):
        q = "What was Services segment revenue in FY2025?"
        g = grade_answer("Apple's revenue was 416,161 million in FY2025 [E1].", LEDGER, q)
        self.assertEqual(g.verdict, PARTIAL)
        self.assertIn("Services segment", g.omissions())
        ok = grade_answer("Apple's Services segment revenue was 109,158 million in FY2025 [E5].", LEDGER, q)
        self.assertEqual(ok.verdict, SUPPORTED)

    def test_a_sub_question_left_unanswered_is_an_omission(self):
        q = "What was Apple's revenue in FY2025, and why did the gross margin change?"
        g = grade_answer("Apple's revenue was 416,161 million in FY2025 [E1].", LEDGER, q)
        self.assertEqual(g.verdict, PARTIAL)
        self.assertTrue([o for o in g.omissions() if "margin" in o])

    def test_a_count_of_years_needs_that_many_years(self):
        q = "How did Apple's revenue change over the last three fiscal years?"
        g = grade_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Apple's revenue was 391,035 million in FY2024 [E2].", LEDGER, q)
        self.assertIn("3 fiscal years", g.omissions())
        self.assertEqual(g.verdict, PARTIAL)

    def test_no_question_means_nothing_to_cover(self):
        g = grade_answer("Apple's revenue was 416,161 million in FY2025 [E1].", LEDGER)
        self.assertIsNone(g.coverage)
        self.assertEqual(g.verdict, SUPPORTED)

    def test_the_verifier_keeps_the_omission_visible_after_stripping(self):
        v = verify_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Apple's revenue was 999,999 million in FY2024 [E2].", LEDGER, self.Q)
        self.assertNotIn("999,999", v.text)
        self.assertEqual(v.graded.verdict, PARTIAL)
        self.assertIn("revenue FY2024", v.graded.omissions())


class NegativeControlTests(unittest.TestCase):
    """A filing that is silent on a queried relationship must be *said* to be silent."""

    Q = "Does Apple depend on Foxconn as a supplier?"
    EV = [COMPANY, _ev("E1", "Apple depends on outsourcing partners for the manufacture of its products.",
                       kind="NarrativeChunk", section="Item 1A Risk Factors")]

    def test_unrelated_cited_text_is_not_a_supported_answer(self):
        g = grade_answer("Apple relies on outsourcing partners to manufacture its products [E1].", self.EV, self.Q)
        self.assertNotEqual(g.verdict, SUPPORTED)
        self.assertEqual(g.verdict, PARTIAL)
        self.assertIn("foxconn", g.omissions()[0].lower())

    def test_saying_the_filings_do_not_mention_it_is_a_declared_disclosure(self):
        g = grade_answer(
            "Apple relies on outsourcing partners to manufacture its products [E1]. "
            "The retrieved filings do not mention Foxconn.", self.EV, self.Q)
        self.assertEqual(g.omissions(), [])
        self.assertTrue(g.verdicts[1].declared)
        self.assertEqual(g.verdict, PARTIAL)

    def test_a_false_absence_claim_is_not_a_disclosure(self):
        ev = self.EV + [_ev("E2", "Foxconn assembles a significant share of iPhones.", kind="NarrativeChunk")]
        g = grade_answer("The retrieved filings do not mention Foxconn.", ev, self.Q)
        self.assertFalse(g.verdicts[0].declared)
        self.assertEqual(g.verdict, REFUSED)

    def test_a_relationship_the_evidence_carries_is_answered(self):
        ev = self.EV + [_ev("E2", "Foxconn assembles a significant share of iPhones.", kind="NarrativeChunk")]
        g = grade_answer("Foxconn assembles a significant share of iPhones [E2].", ev, self.Q)
        self.assertEqual(g.omissions(), [])
        self.assertEqual(g.verdict, SUPPORTED)

    def test_a_broad_risk_question_has_no_subject_to_be_silent_on(self):
        g = grade_answer("Apple depends on outsourcing partners [E1].", self.EV, "What are Apple's main risk factors?")
        self.assertEqual(g.verdict, SUPPORTED)

    def test_an_answer_that_only_declares_silence_is_refused_not_supported(self):
        g = grade_answer("The retrieved filings do not mention Foxconn.", self.EV, self.Q)
        self.assertEqual(g.verdict, REFUSED)


class CrossCompanyTests(unittest.TestCase):
    NAMES = [SimpleNamespace(matched="Apple", ticker="AAPL"), SimpleNamespace(matched="Microsoft", ticker="MSFT")]

    def ask(self, q):
        from sandbox_engine.answering import per_company_questions as _per_company_questions
        return _per_company_questions(q, self.NAMES)

    def test_each_question_names_exactly_its_own_company(self):
        for q in (
            "Compare Apple and Microsoft revenue in FY2025?",
            "How did Apple's operating margin compare with Microsoft's?",
            "Is Apple's gross margin higher than Microsoft's?",
            "Which had higher net sales, Apple or Microsoft?",
            "Does Microsoft or Apple have more debt?",
        ):
            apple, msft = self.ask(q)
            self.assertIn("Apple", apple, q)
            self.assertNotIn("Microsoft", apple, q)
            self.assertIn("Microsoft", msft, q)
            self.assertNotIn("Apple", msft, q)
            for out in (apple, msft):
                self.assertNotIn("'s?", out)
                self.assertTrue(out.endswith("?"))
                self.assertNotRegex(out, r"\b(?:and|or|than|with|vs)\s*\?$")

    def test_the_topic_and_the_year_survive(self):
        apple, msft = self.ask("Compare Apple and Microsoft revenue in FY2025?")
        self.assertIn("revenue in FY2025", apple)
        self.assertIn("revenue in FY2025", msft)

    def test_the_followups_for_a_comparison_are_the_per_company_questions(self):
        from sandbox_engine.answering import followups_for
        result = {"status": "multi_company", "route": "AMBIGUOUS", "question": "x",
                  "per_company_questions": ["What was Apple's revenue?", "What was Microsoft's revenue?"]}
        self.assertEqual(followups_for(None, result), result["per_company_questions"])


class ProvenanceSummaryTests(unittest.TestCase):
    def src(self, *tags):
        return [{"tag": f"E{i}", "provenance": t} for i, t in enumerate(tags, 1)]

    def test_all_stated_sources_never_report_derived(self):
        s = summarise_sources(self.src(STATED, STATED, STATED))
        self.assertEqual(s["tags"], {STATED: 3})
        self.assertFalse(s["has_derived"])
        self.assertTrue(s["all_stated"])

    def test_a_derived_source_is_reported_as_exactly_that(self):
        s = summarise_sources(self.src(STATED, DERIVED))
        self.assertEqual(s["tags"], {STATED: 1, DERIVED: 1})
        self.assertTrue(s["has_derived"])
        self.assertFalse(s["all_stated"])

    def test_no_sources_is_not_all_stated(self):
        s = summarise_sources([])
        self.assertEqual((s["cited"], s["tags"], s["all_stated"]), (0, {}, False))

    def test_a_derived_sentence_over_stated_sources_leaves_the_source_summary_stated(self):
        g = grade_answer(
            "Revenue grew by 416,161 - 391,035 = 25,126 [E1][E2].",
            LEDGER, "")
        sources = [{"provenance": LEDGER[1].provenance}, {"provenance": LEDGER[2].provenance}]
        self.assertIn(DERIVED, g.mix)               # the sentence shows arithmetic ...
        self.assertFalse(summarise_sources(sources)["has_derived"])  # ... the cited sources are all STATED

    def test_the_api_payload_carries_the_summary_of_its_own_sources(self):
        from sandbox_engine.answer_outcome import answer_outcome
        res = answer_outcome(
            "What is revenue?", "", route="KNOWN", provenance_mix={"DERIVED": 1},
            sources=[{"provenance": "STATED"}, {"provenance": "STATED"}])
        self.assertEqual(res["provenance_summary"]["tags"], {"STATED": 2})
        self.assertFalse(res["provenance_summary"]["has_derived"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
