"""End-to-end answers (graph-only mode) for questionnaire failures, via ask_rag.

Integration tests against data/sandbox.lbug, opened read-only; skipped when
the file or the ladybug package is unavailable. Each asserts what a reader
needs from the answer, not how it was produced.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "sandbox.lbug"

try:
    from sandbox_engine import answering
    from sandbox_engine import graph_store
    _KG = graph_store.KnowledgeGraph(DB) if DB.exists() else None
except Exception:  # noqa: BLE001 - missing ladybug, locked file
    _KG = None


@unittest.skipIf(_KG is None, "sandbox.lbug unavailable")
class QuestionnaireAnswers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("RAG_ANSWER_MODE", "resolver")

    def ask(self, question):
        return answering.ask_rag(_KG, question)

    def assertAnswers(self, question, *tokens):
        r = self.ask(question)
        text = r["text"]
        self.assertTrue(r["grounded"], text[:300])
        self.assertNotEqual(r["verdict"], "REFUSED", text[:300])
        low = text.lower()
        self.assertTrue(any(t.lower() in low for t in tokens), f"none of {tokens} in: {text[:400]}")
        return r

    def assertRefuses(self, question):
        r = self.ask(question)
        self.assertTrue(r["verdict"] == "REFUSED" or not r["grounded"], r["text"][:400])
        return r

    # -- narrative retrieval ranks the question's own topic ------------------
    @unittest.skipUnless(_KG is not None and _KG.has_company("TSLA"),
                         "TSLA is not in the built database")
    def test_tesla_battery_cell_suppliers(self):
        self.assertAnswers("Does Tesla depend on suppliers for battery cells?", "supplier")

    def test_microsoft_cybersecurity(self):
        self.assertAnswers("What cybersecurity risks does Microsoft describe?", "cyber")

    def test_apple_fx_risk(self):
        self.assertAnswers("Is Apple exposed to foreign currency exchange rate risk?",
                           "exchange rate", "foreign currenc")

    # -- business overview of an indexed issuer -------------------------------
    def test_what_does_nvidia_do(self):
        self.assertAnswers("What does NVIDIA do?", "accelerated computing", "gpu", "graphics")

    # -- fiscal calendars, read off the issuer's own 10-K period ends -----------
    def test_microsoft_fiscal_year_end(self):
        r = self.assertAnswers("When does Microsoft's fiscal year end?", "june 30")
        self.assertEqual(r["verdict"], "SUPPORTED")

    def test_nvidia_fiscal_2026_end(self):
        self.assertAnswers("When did NVIDIA's fiscal year 2026 end?", "january 25, 2026")

    def test_apple_fiscal_2025_end(self):
        self.assertAnswers("On what date did Apple's fiscal year 2025 end?", "september 27, 2025")

    def test_fiscal_year_not_filed_is_not_answered_from_another_year(self):
        r = self.ask("When did Apple's fiscal year 2018 end?")
        self.assertNotIn("2025", r["text"].split("Question:")[0])

    # -- what a specific 8-K reported ---------------------------------------------
    def test_nvidia_8k_by_filing_date(self):
        r = self.assertAnswers("What did NVIDIA's 8-K filed on August 26, 2026 report?", "2.02")
        self.assertIn("Results of Operations", r["text"])

    @unittest.skipUnless(_KG is not None and _KG.has_company("TSLA"),
                         "TSLA is not in the built database")
    def test_tesla_8k_by_filing_date(self):
        self.assertAnswers("What did Tesla's 8-K filed on September 29, 2026 disclose?",
                           "Material Definitive Agreement")

    def test_apple_8k_by_filing_date(self):
        self.assertAnswers("What was Apple's 8-K filed on April 20, 2026 about?", "5.02")

    def test_8k_on_a_date_with_no_filing_is_not_answered(self):
        self.assertRefuses("What did NVIDIA's 8-K filed on March 3, 2019 report?")

    # -- a product line the issuer does not report ---------------------------------
    def test_product_of_another_issuer_is_not_answered_with_the_total(self):
        r = self.assertRefuses("What was NVIDIA's iPhone revenue in fiscal 2026?")
        self.assertNotIn("215,938", r["text"])

    def test_issuers_own_product_line_still_answers(self):
        self.assertAnswers("How much revenue did Apple's iPhone bring in during fiscal year 2025?", "209,586")

    # -- a fiscal year no filing covers ---------------------------------------------
    def test_future_fiscal_year_is_a_gap(self):
        r = self.assertRefuses("What will Microsoft's net income be in fiscal year 2030?")
        self.assertNotIn("133,749", r["text"])


    # -- held-out findings ------------------------------------------------------------
    def test_single_topic_question_is_answered(self):
        self.assertAnswers("Does Microsoft discuss competition in its filings?", "compet")

    def test_8k_on_an_impossible_date_is_a_gap(self):
        r = self.assertRefuses("What did Microsoft's 8-K filed on February 30, 2026 report?")
        self.assertIn("February 30", r["text"].split("Question:")[-1])


if __name__ == "__main__":
    unittest.main()
