"""The Evidence Ledger: every entry is coded, cited and tagged by retrieval (ADR-0010)."""

from __future__ import annotations

import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sandbox_engine.hybrid_retrieval import (
    Bundle, Fact, Gap, IssuerResult, NarrativeItem, Quote, to_evidence,
)
from sandbox_engine.provenance import EXTERNAL, GAP, STATED, grade_answer, SUPPORTED, PARTIAL
from sandbox_engine.query_plan import Issuer, plan_query

AAPL = "0000320193"


def bundle() -> Bundle:
    plan = plan_query("What was Apple's revenue and capex in FY2025?")
    b = Bundle(plan)
    r = IssuerResult(Issuer("AAPL", AAPL))
    r.facts.append(Fact("f1", AAPL, "AAPL", "revenue", D("416161000000"), "USD", 2025, "FY",
                        "2025-09-27", "10-K", "0000320193-25-000079", STATED, "", "Revenues", "graph"))
    r.narrative.append(NarrativeItem("n1", AAPL, "AAPL", "10-K", "7", "Item 7 MD&A",
                                     "Net sales increased driven by Services.", 0.9))
    r.gaps.append(Gap("AAPL", AAPL, "no capex for FY2025", "MetricFact"))
    b.issuers[AAPL] = r
    b.quotes.append(Quote("AAPL", AAPL, 231.5, "USD", 1))
    return b


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.evidence, self.tag_map = to_evidence(bundle())

    def test_citation_ids_are_sequential_and_unique(self):
        self.assertEqual([e.tag for e in self.evidence],
                         [f"E{i}" for i in range(1, len(self.evidence) + 1)])

    def test_every_entry_has_a_filing_source_and_a_code_assigned_tag(self):
        for e in self.evidence:
            self.assertIn(e.provenance, {"STATED", "DERIVED", "INFERRED", "EXTERNAL", "GAP"})
            self.assertEqual(e.source.ticker, "AAPL")
            self.assertTrue(e.source.cik)
            self.assertTrue(e.kind)

    def test_a_missing_metric_is_a_gap_entry_the_model_can_cite(self):
        gaps = [e for e in self.evidence if e.provenance == GAP]
        self.assertEqual(len(gaps), 1)
        self.assertIn("no capex for FY2025", gaps[0].text)
        self.assertEqual(gaps[0].kind, "Gap")
        self.assertIn(gaps[0].tag, self.tag_map)

    def test_the_quote_stays_external(self):
        self.assertEqual([e.provenance for e in self.evidence if e.kind == "Market quote"], [EXTERNAL])

    def test_citing_the_gap_entry_yields_a_partial_answer(self):
        fact = next(e for e in self.evidence if e.kind == "XBRL fact")
        gap = next(e for e in self.evidence if e.provenance == GAP)
        text = (f"Apple's revenue for FY2025 was $416,161,000,000 [{fact.tag}]. "
                f"There is no capex for FY2025 in the corpus [{gap.tag}].")
        graded = grade_answer(text, self.evidence)
        self.assertEqual(graded.verdict, PARTIAL, [v.reason for v in graded.verdicts])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
