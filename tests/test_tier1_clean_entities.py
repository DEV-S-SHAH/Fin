"""Item headings written with an HTML non-breaking-space entity are still found.

Amazon's 10-K writes ``Item&#160;1.`` in a two-cell table row. The heading
pattern needed a literal whitespace character, so the raw markup showed no
Item 1 at all and every Amazon question ended in "no filing FinGraph can read".
"""

import unittest

from sandbox_engine.tier1_clean import clean_and_truncate_section

_PROSE = ("Amazon.com, Inc. serves consumers, sellers, developers, enterprises and "
          "content creators through online and physical stores and AWS. ") * 12


def _filing(nbsp: str) -> str:
    return (
        "<html><body><div><table>"
        f'<tr><td>Item{nbsp}1.</td><td><a href="#biz">Business</a></td></tr>'
        f'<tr><td>Item{nbsp}1A.</td><td><a href="#risk">Risk Factors</a></td></tr>'
        "</table></div>"
        f'<div id="biz"><table><tr><td>Item{nbsp}1.</td><td>Business</td></tr></table></div>'
        f"<div><span>{_PROSE}</span></div>"
        f'<div id="risk"><table><tr><td>Item{nbsp}1A.</td><td>Risk Factors</td></tr></table></div>'
        "<div><span>Our business is exposed to many risks.</span></div>"
        "</body></html>"
    )


class TestEntitySpacedHeadings(unittest.TestCase):
    def test_numeric_entity(self):
        text = clean_and_truncate_section(_filing("&#160;"), "10-K")
        self.assertIn("serves consumers, sellers", text)
        self.assertNotIn("exposed to many risks", text)

    def test_named_and_hex_entities(self):
        for nbsp in ("&nbsp;", "&#xa0;", "&#xA0;", " ", " "):
            with self.subTest(nbsp=nbsp):
                text = clean_and_truncate_section(_filing(nbsp), "10-K")
                self.assertIn("serves consumers, sellers", text)


class TestLongContentsRows(unittest.TestCase):
    def test_a_contents_row_padded_with_inline_styles_still_links_to_the_body(self):
        pad = 'style="' + "padding:2px;" * 250 + '"'
        filing = _filing("&#160;").replace('<td><a href="#biz">', f'<td {pad}><a href="#biz">')
        text = clean_and_truncate_section(filing, "10-K")
        self.assertIn("serves consumers, sellers", text)


if __name__ == "__main__":
    unittest.main()
