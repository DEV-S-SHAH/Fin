"""8-K item headings: the code and title come out whole (ticket 17).

Microsoft and NVIDIA headings read "Item 2.02. Results of Operations ...". The
trailing period used to stop the title match, the regex gave a digit of the
code back to make it succeed, and the filing was stored as ``Item 2.0`` with
the title ``2``. Expected values below are the SEC's own 8-K item numbers and
titles (Form 8-K, General Instructions), not recomputed from the parser.
"""
import unittest

from sandbox_engine.parser import parse_events


def codes_and_titles(text: str) -> list[tuple[str, str]]:
    return [(c, t) for c, t, _ in parse_events(text)]


class ItemHeadingTests(unittest.TestCase):
    def test_a_heading_with_a_trailing_period_keeps_its_whole_code_and_title(self):
        text = "Item 2.02. Results of Operations and Financial Condition. On January 28, 2026, Microsoft issued a press release."
        self.assertEqual(codes_and_titles(text), [("Item 2.02", "Results of Operations and Financial Condition")])

    def test_the_summary_starts_after_the_title_not_inside_it(self):
        (_, _, summary), = parse_events(
            "Item 2.02. Results of Operations and Financial Condition. On January 28, 2026, Microsoft issued a press release.")
        self.assertTrue(summary.startswith("On January 28, 2026"), summary)

    def test_a_heading_without_a_period_is_unchanged(self):
        text = "Item 5.02 Departure of Directors or Certain Officers. Apple appointed a new officer."
        self.assertEqual(codes_and_titles(text), [("Item 5.02", "Departure of Directors or Certain Officers")])

    def test_several_headings_each_keep_their_own_code(self):
        text = ("Item 2.02. Results of Operations and Financial Condition. Press release attached. "
                "Item 9.01. Financial Statements and Exhibits. (d) Exhibits: 99.1 Press release.")
        self.assertEqual(
            codes_and_titles(text),
            [("Item 2.02", "Results of Operations and Financial Condition"),
             ("Item 9.01", "Financial Statements and Exhibits")])

    def test_a_colon_or_dash_after_the_code_is_still_accepted(self):
        self.assertEqual(codes_and_titles("Item 7.01: Regulation FD Disclosure. Text."),
                         [("Item 7.01", "Regulation FD Disclosure")])
        self.assertEqual(codes_and_titles("Item 8.01 - Other Events. Text."),
                         [("Item 8.01", "Other Events")])



class RealFilingLayoutTests(unittest.TestCase):
    """The layout of real Microsoft 8-Ks: no period after the title, blocks apart.

    Checked against six real filings (Jan-Sep 2026): the text after ``strip_markup`` reads
    ``Item 2.02.\\n\\n\\nResults of Operations and Financial Condition\\n\\n\\n\\n\\nOn January 28, ...``.
    Flattening those line breaks first made the title run on into the body.
    """

    TEXT = (
        "Item 2.02.\n\n\nResults of Operations and Financial Condition\n\n\n\n\n"
        "On January 28, 2026, Microsoft Corporation issued a press release.\n\n"
        "Item 9.01.\n\n\nFinancial Statements and Exhibits\n\n\n\n\n"
        "(d) Exhibits: 99.1 Press release, dated January 28, 2026."
    )

    def test_the_title_stops_at_its_own_line_and_does_not_run_into_the_body(self):
        self.assertEqual(
            codes_and_titles(self.TEXT),
            [("Item 2.02", "Results of Operations and Financial Condition"),
             ("Item 9.01", "Financial Statements and Exhibits")])

    def test_the_summary_is_the_body_flattened_to_one_line(self):
        (_, _, first), (_, _, second) = parse_events(self.TEXT)
        self.assertEqual(first, "On January 28, 2026, Microsoft Corporation issued a press release")
        self.assertNotIn("\n", second)
        self.assertTrue(second.startswith("(d) Exhibits"))

    def test_a_long_title_with_a_period_after_it_is_unchanged(self):
        # Apple's layout: the title ends in a period on the same line as the body.
        text = ("Item 5.02 Departure of Directors or Certain Officers; Election of Directors; Appointment of "
                "Certain Officers. As part of a transition plan, the Board appointed a new officer.")
        (code, title, summary), = parse_events(text)
        self.assertEqual(code, "Item 5.02")
        self.assertEqual(title, "Departure of Directors or Certain Officers; Election of Directors; Appointment of Certain Officers")
        self.assertTrue(summary.startswith("As part of a transition plan"))


class ExtractEventsFromHtmlTests(unittest.TestCase):
    """The same headings as they reach the parser: split across tags, then flattened."""

    HTML = (
        "<html><body>"
        "<p><span>Item 2.02</span><span>.</span> <span>Results of Operations and Financial Condition</span><span>.</span></p>"
        "<p>On January 28, 2026, Microsoft Corporation issued a press release.</p>"
        "<p><span>Item 9.01</span><span>.</span> <span>Financial Statements and Exhibits</span><span>.</span></p>"
        "<p>(d) Exhibits: 99.1 Press release.</p>"
        "</body></html>"
    )
    META = {"ticker": "MSFT", "form_type": "8-K", "accession_number": "0000950170-26-000001",
            "content_hash": "h1", "cik": "0000789019",
            "fiscal_year": 2026, "fiscal_period": "Q2", "filing_date": "2026-01-28"}

    def events(self, html=None, meta=None):
        from sandbox_engine.parser import FilingParser
        return FilingParser().extract_events(html or self.HTML, meta or self.META)

    def test_codes_and_titles_survive_the_html_round_trip(self):
        got = sorted((e["item_code"], e["item_title"]) for e in self.events().values())
        self.assertEqual(got, [("Item 2.02", "Results of Operations and Financial Condition"),
                               ("Item 9.01", "Financial Statements and Exhibits")])

    def test_every_code_is_a_well_formed_8k_item(self):
        for e in self.events().values():
            self.assertRegex(e["item_code"], r"^Item \d\.\d{2}$")

    def test_the_real_layout_without_a_period_after_the_title(self):
        html = ("<html><body><div><span>Item 7.01</span><span>.</span></div><div><span>Regulation FD Disclosure</span></div>"
                "<div><span>On September 2, 2026, the company issued a statement.</span></div></body></html>")
        got = [(e["item_code"], e["item_title"]) for e in self.events(html=html).values()]
        self.assertEqual(got, [("Item 7.01", "Regulation FD Disclosure")])

    def test_a_10k_still_yields_no_events(self):
        self.assertEqual(self.events(meta={**self.META, "form_type": "10-K"}), {})

    def test_ids_are_stable_per_filing_and_differ_between_filings(self):
        again = {**self.META, "accession_number": "0000950170-26-000002", "content_hash": "h2"}
        self.assertEqual(sorted(self.events()), sorted(self.events()))
        self.assertTrue(set(self.events()).isdisjoint(self.events(meta=again)))


if __name__ == "__main__":
    unittest.main()
