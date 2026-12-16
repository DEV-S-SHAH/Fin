"""The graph-only answer: the filings' own words, ranked by the question.

With no model in the loop, a question the fact resolver cannot compute is
answered from the retrieved evidence most relevant to it: reported figures as a
table, narrative as short quotes, every line cited with the tag retrieval
assigned. The rule grader then decides whether the answer stands, exactly as it
does for a model's prose.

Evidence text below is in the shape ``build_evidence`` emits.
"""

from __future__ import annotations

import unittest

from sandbox_engine.provenance import REFUSED, EvidenceRef, SECGradingAdapter
from sandbox_engine.answer_outcome import readable_evidence
from sandbox_engine.extractive import extractive_answer

QUESTION = "What was Apple's total net sales in fiscal 2026?"

NET_SALES_9M = ("Net Sales (9M-2026-06-27) — Statement: income_statement, Class: income_statement; "
                "Reported June 27, 2026: value=364,357.00 USD, period 9M ending 2026-06-27")
PRETAX_3M = ("Consolidated income before income tax (3M-2026-06-27) — Statement: other, Class: other; "
             "Reported June 27, 2026: value=31,507.00 USD, period 3M ending 2026-06-27")
SALES_CHUNK = ("Document chunk: Total net sales increased during… — Total net sales increased "
               "during the third quarter of 2026 driven by Services. Products were flat; 10-Q Document prose")


def ref(tag: str, text: str, kind: str = "FinancialMetric", accession: str = "0000320193-26-000077") -> EvidenceRef:
    # A Company line is keyed by ticker and labelled with the legal name, as
    # retrieval emits it; the grader's issuer index is read off those fields.
    company = kind == "Company"
    return EvidenceRef(
        tag=tag, text=text, provenance="STATED", kind=kind,
        source_node_id="AAPL" if company else f"node-{tag}",
        source_label="Apple Inc" if company else text[:40], source_form_type="10-Q",
        source_filing_date="2026-08-01", source_accession=accession,
        source_item_code="", source_section="", source_period_end="2026-06-27",
        source_fiscal_year="2026", source_fiscal_period="Q3",
        source_ticker="AAPL", source_cik="0000320193",
    )


class ReadableEvidenceTests(unittest.TestCase):
    def test_a_figure_reads_as_item_period_and_value(self) -> None:
        self.assertEqual(readable_evidence(ref("E4", NET_SALES_9M)),
                         "Net Sales · Nine months ended Jun 27, 2026 · 364,357 USD")

    def test_a_passage_loses_its_label_entities_and_trailer(self) -> None:
        text = "Document chunk: Our products’… — Our products&#8217; capability may fall short; 10-K Document prose"
        self.assertEqual(readable_evidence(ref("E9", text, kind="DocumentChunk")),
                         "Our products’ capability may fall short")

    def test_a_percentage_reads_as_a_percentage(self) -> None:
        text = ("Gross Margin (%) (3M-2026-07-26) — Statement: income_statement; "
                "Reported Jul 26, 2026: value=75.00 USD, period 3M ending 2026-07-26")
        self.assertEqual(readable_evidence(ref("E17", text)),
                         "Gross Margin · Quarter ended Jul 26, 2026 · 75%")

    def test_a_balance_sheet_figure_reads_as_of_its_date(self) -> None:
        text = ("Total Assets — Statement: balance_sheet, Class: balance_sheet; "
                "Reported June 27, 2026: value=383,266.00 USD, period instant ending 2026-06-27")
        self.assertEqual(readable_evidence(ref("E9", text)),
                         "Total Assets · As of Jun 27, 2026 · 383,266 USD")

    def test_a_line_it_cannot_parse_is_left_as_is(self) -> None:
        self.assertEqual(readable_evidence(ref("E1", "Net Sales: 416,161")), "Net Sales: 416,161")


class ExtractiveAnswerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.refs = [
            ref("E1", "Apple Inc — Ticker: AAPL, CIK: 0000320193", kind="Company", accession=""),
            ref("E2", "10-Q FY2026 (Q3) — Form 10-Q, Fiscal Year 2026", kind="Filing"),
            ref("E3", PRETAX_3M),
            ref("E4", NET_SALES_9M),
            ref("E5", SALES_CHUNK, kind="DocumentChunk"),
        ]

    def test_figures_are_a_table_of_item_period_and_value(self) -> None:
        text = extractive_answer(QUESTION, self.refs)
        self.assertIn("| Net Sales | Nine months ended Jun 27, 2026 | 364,357 [E4] |", text)

    def test_narrative_is_quoted_one_sentence_per_line(self) -> None:
        text = extractive_answer(QUESTION, self.refs)
        self.assertIn("> Total net sales increased during the third quarter of 2026 driven by Services [E5].", text)
        self.assertNotIn("Products were flat", text)

    def test_quotes_only_lines_the_question_is_about(self) -> None:
        text = extractive_answer(QUESTION, self.refs)
        self.assertNotIn("[E3]", text, "pre-tax income does not answer a net sales question")

    def test_the_shape_of_the_question_is_not_its_topic(self) -> None:
        """"change from the prior year" says what to compute, not what about."""
        refs = [
            ref("E7", "Document chunk: If our products… — There is no guarantee that changes will "
                      "not result in disparities from prior iterations", kind="DocumentChunk"),
            ref("E8", "Income from operations (3M-2026-06-30) — Statement: other, Class: other; "
                      "Reported 2026: value=398.00 USD, period 3M ending 2026-06-30"),
        ]
        text = extractive_answer("How did Tesla's operating income change from the prior year?", refs)
        self.assertIn("[E8]", text, "operating income is income from operations")
        self.assertNotIn("[E7]", text)

    def test_the_line_item_named_like_the_question_ranks_first(self) -> None:
        share = ("Percentage of total net sales (%) (9M-2026-06-27) — Statement: income_statement; "
                 "Reported June 27, 2026: value=9.00 USD, period 9M ending 2026-06-27")
        text = extractive_answer(QUESTION, [ref("E24", share), ref("E4", NET_SALES_9M)])
        rows = [line for line in text.splitlines() if line.startswith("| ") and "[E" in line]
        self.assertIn("[E4]", rows[0])
        self.assertIn("| 9% [E24] |", text, "a share of sales is a percentage, not dollars")

    def test_a_passage_is_quoted_at_its_most_relevant_sentence(self) -> None:
        chunk = ("Document chunk: Innovation is at our core… — Innovation is at our core. "
                 "Supply constraints at TSMC could reduce our gross margin")
        text = extractive_answer("How do TSMC supply constraints affect NVIDIA's gross margin?",
                                 [ref("E9", chunk, kind="DocumentChunk")])
        self.assertIn("> Supply constraints at TSMC could reduce our gross margin [E9].", text)
        self.assertNotIn("Innovation", text)

    def test_two_letter_acronyms_count(self) -> None:
        chunk = ("Document chunk: Our AI offerings… — Issues in the use of AI in our offerings "
                 "may result in reputational harm")
        text = extractive_answer("What are Microsoft's main risk factors around AI offerings?",
                                 [ref("E19", chunk, kind="DocumentChunk")])
        self.assertIn("[E19]", text)

    def test_never_quotes_identity_lines_or_untraced_evidence(self) -> None:
        refs = self.refs + [ref("E6", "Net sales could decline in fiscal 2026", kind="RiskFactor", accession="")]
        text = extractive_answer(QUESTION, refs, limit=10)
        for tag in ("[E1]", "[E2]", "[E6]"):
            self.assertNotIn(tag, text)

    def test_a_passage_repeated_across_filings_is_quoted_once(self) -> None:
        refs = self.refs + [ref("E7", SALES_CHUNK, kind="DocumentChunk", accession="0000320193-26-000050")]
        text = extractive_answer(QUESTION, refs, limit=10)
        self.assertEqual(text.count("Total net sales increased"), 1)

    def test_nothing_relevant_means_no_answer(self) -> None:
        self.assertEqual(extractive_answer("Who is the chief marketing officer?", self.refs), "")

    def test_the_grader_accepts_the_formatted_answer(self) -> None:
        text = extractive_answer(QUESTION, self.refs)
        graded = SECGradingAdapter().grade(text, self.refs, QUESTION)
        self.assertNotEqual(graded.verdict, REFUSED, (text, graded.violations(),
                                                     [(v.provenance, v.text) for v in graded.verdicts]))

    def test_a_cold_start_issuers_own_name_is_not_a_topic_word(self) -> None:
        # No Company line carries the issuer's name for a cold-start filer, so
        # the caller names it: "amazon" and "com" must not be required hits.
        competition = ("Our current and potential competitors include physical, e-commerce, and omnichannel "
                       "retailers, publishers, and web search engines.")
        refs = [ref("E9", competition, kind="Filing excerpt", accession="0001018724-26-000004")]
        question = "Who are Amazon Com's main competitors?"
        self.assertEqual(extractive_answer(question, refs), "")
        text = extractive_answer(question, refs, issuer_names=("Amazon Com Inc", "AMZN"))
        self.assertIn("competitors include", text)
        self.assertIn("[E9]", text)

    def test_document_boilerplate_is_not_quoted_as_an_answer(self) -> None:
        # Matches "risk factors" by words alone, but is about the document.
        boiler = ("See Item 1A of Part I - \u201cRisk Factors.\u201d As used herein, \u201cAmazon.com,\u201d "
                  "\u201cwe,\u201d and similar terms include Amazon.com, Inc. unless the context indicates otherwise.")
        refs = [ref("E10", boiler, kind="Filing excerpt", accession="0001018724-26-000004")]
        self.assertEqual(extractive_answer("What are Amazon's main risk factors?", refs,
                                           issuer_names=("Amazon Com Inc",)), "")


if __name__ == "__main__":
    unittest.main()
