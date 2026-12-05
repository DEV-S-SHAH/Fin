"""Partial disclosure (ADR-0010): declared gaps are disclosed, not refused.

A declared GAP is a sentence that cites a ledger entry the retrieval code itself
tagged GAP ("this metric / period is not reported"). It is the code speaking, so
it is honest disclosure. Anything the *model* invents stays a refusal.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sandbox_engine.provenance import (
    GAP,
    PARTIAL,
    REFUSED,
    STATED,
    SUPPORTED,
    Evidence,
    Source,
    grade_answer,
)


def _ev(tag: str, text: str, provenance: str = STATED) -> Evidence:
    return Evidence(
        tag=tag,
        text=text,
        source=Source(node_id=tag, label=tag, form_type="10-K", ticker="AAPL",
                      fiscal_year="2025", filing_date="2025-10-31"),
        provenance=provenance,
        kind="metric",
    )


LEDGER = [
    _ev("E1", "AAPL Revenue FY2025: 416,161 USD millions"),
    _ev("E2", "AAPL Capital expenditures FY2024 is not reported in the corpus", GAP),
]


class DeclaredGapTests(unittest.TestCase):
    def test_a_sentence_citing_a_code_issued_gap_is_a_declared_gap(self):
        graded = grade_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Apple's FY2024 capital expenditures are not reported in the corpus [E2].",
            LEDGER,
        )
        gap = graded.verdicts[1]
        self.assertEqual(gap.provenance, GAP)
        self.assertTrue(gap.declared)

    def test_stated_facts_plus_declared_gap_is_partial(self):
        graded = grade_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Apple's FY2024 capital expenditures are not reported in the corpus [E2].",
            LEDGER,
        )
        self.assertEqual(graded.verdict, PARTIAL)

    def test_only_declared_gaps_is_still_refused(self):
        graded = grade_answer(
            "Apple's FY2024 capital expenditures are not reported in the corpus [E2].",
            LEDGER,
        )
        self.assertEqual(graded.verdict, REFUSED)

    def test_a_model_invented_gap_sentence_still_refuses(self):
        graded = grade_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Apple will certainly double its capex next year.",
            LEDGER,
        )
        self.assertFalse(graded.verdicts[1].declared)
        self.assertEqual(graded.verdict, REFUSED)

    def test_a_declared_gap_cannot_launder_a_figure(self):
        graded = grade_answer(
            "Apple's FY2024 capital expenditures were 9,999 million [E2].", LEDGER
        )
        self.assertFalse(graded.verdicts[0].declared)
        self.assertEqual(graded.verdict, REFUSED)

    def test_a_violation_still_refuses_beside_a_declared_gap(self):
        graded = grade_answer(
            "Apple's revenue was 999,999 million in FY2025 [E1]. "
            "Apple's FY2024 capital expenditures are not reported in the corpus [E2].",
            LEDGER,
        )
        self.assertEqual(graded.verdict, REFUSED)

    def test_all_stated_is_unchanged(self):
        graded = grade_answer("Apple's revenue was 416,161 million in FY2025 [E1].", LEDGER)
        self.assertEqual(graded.verdict, SUPPORTED)


class VerifyAnswerTests(unittest.TestCase):
    """The one post-synthesis entry point: strip what cannot be grounded, regrade."""

    def test_one_fabricated_sentence_is_stripped_not_the_whole_answer_refused(self):
        from sandbox_engine.provenance import verify_answer

        v = verify_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Apple's revenue was 999,999 million in FY2024 [E1].", LEDGER)
        self.assertEqual(v.graded.verdict, SUPPORTED)
        self.assertNotIn("999,999", v.text)
        self.assertEqual(len(v.stripped), 1)

    def test_a_fully_ungrounded_answer_is_still_refused(self):
        from sandbox_engine.provenance import verify_answer

        v = verify_answer("Apple's revenue was 999,999 million [E1].", LEDGER)
        self.assertEqual(v.graded.verdict, REFUSED)
        self.assertTrue(v.graded.gap)

    def test_declared_gaps_survive_verification(self):
        from sandbox_engine.provenance import verify_answer

        v = verify_answer(
            "Apple's revenue was 416,161 million in FY2025 [E1]. "
            "Capital expenditures for FY2024 are not reported [E2]. "
            "Apple will double its capex.", LEDGER)
        self.assertEqual(v.graded.verdict, PARTIAL)
        self.assertIn("not reported", v.text)
        self.assertNotIn("double", v.text)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
