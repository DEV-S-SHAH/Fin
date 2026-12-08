"""Rebuild, boundary 2: filing HTML in, section-aware chunks out."""

from app.ingest.chunk import chunk_filing

HTML = """
<html><body>
<div style="display:none"><ix:header>HIDDEN XBRL CONTEXT</ix:header></div>
<table><tr><td>Item 7.</td><td>Management's Discussion</td><td>21</td></tr>
<tr><td>Item 8.</td><td>Financial Statements</td><td>28</td></tr></table>
<div>Item 1A. Risk Factors</div>
<p>Tariffs could raise the cost of components and reduce gross margin.</p>
<div>Item 7. Management's Discussion and Analysis</div>
<p>Net sales rose because services grew.</p>
<p>The following table shows net sales (in millions):</p>
<table>
  <tr><td></td><td>2026</td><td>2025</td></tr>
  <tr><td>Services</td><td>109,158</td><td>96,169</td></tr>
</table>
</body></html>
"""


def words(text):
    return len(text.split())


def test_each_chunk_knows_its_sec_item():
    chunks = chunk_filing(HTML, count_tokens=words)
    risk = next(c for c in chunks if "Tariffs" in c.text)
    sales = next(c for c in chunks if "services grew" in c.text)
    assert (risk.section, sales.section) == ("Item 1A", "Item 7")


def test_hidden_xbrl_header_is_not_text():
    assert not any("HIDDEN" in c.text for c in chunk_filing(HTML, count_tokens=words))


def test_tables_are_kept_with_headers_and_units():
    table = next(c for c in chunk_filing(HTML, count_tokens=words) if c.kind == "table" and "109,158" in c.text)
    assert "(in millions)" in table.text
    assert "2026 | 2025" in table.text
    assert "Services | 109,158 | 96,169" in table.text


def test_a_long_table_is_split_by_rows_and_repeats_its_header():
    rows = "".join(f"<tr><td>Row{i}</td><td>{i}</td></tr>" for i in range(60))
    chunks = chunk_filing(f"<table><tr><td>Line</td><td>2026</td></tr>{rows}</table>", count_tokens=words,
                          max_tokens=40)
    assert len(chunks) > 1
    assert all(c.text.startswith("Line | 2026") and words(c.text) <= 40 for c in chunks)
    assert sum(c.text.count("Row") for c in chunks) == 60


def test_no_chunk_exceeds_the_budget_even_without_sentence_breaks():
    chunks = chunk_filing("<p>" + "word " * 1000 + "</p>", count_tokens=words, max_tokens=100)
    assert all(words(c.text) <= 100 for c in chunks)
    assert sum(words(c.text) for c in chunks) == 1000


def test_a_one_row_table_can_be_an_item_heading():
    html = ("<table><tr><td>Item 2.02.</td><td>Results of Operations</td></tr></table>"
            "<p>The company issued a press release.</p>")
    assert [c.section for c in chunk_filing(html, count_tokens=words)] == ["Item 2.02"]


def test_year_row_under_a_units_row_is_repeated_on_every_piece():
    rows = "".join(f"<tr><td>Row{i}</td><td>{i},000</td><td>{i},500</td></tr>" for i in range(1, 40))
    html = ("<table><tr><td>(In millions)</td></tr>"
            f"<tr><td>Year Ended June 30,</td><td>2026</td><td>2025</td></tr>{rows}</table>")
    chunks = chunk_filing(html, count_tokens=words, max_tokens=60)
    assert len(chunks) > 1
    assert all("Year Ended June 30, | 2026 | 2025" in c.text for c in chunks)


def test_an_empty_cell_does_not_move_a_figure_into_another_year():
    html = ('<table><tr><td></td><td colspan="2">2026</td><td colspan="2">2025</td></tr>'
            "<tr><td>Revenue</td><td>$</td><td>900</td><td>$</td><td>800</td></tr>"
            "<tr><td>Impairment</td><td></td><td></td><td></td><td>120</td></tr></table>")
    text = chunk_filing(html, count_tokens=words)[0].text
    assert "Revenue | $900 | $800" in text
    assert "Impairment | — | 120" in text


def test_a_sentence_that_begins_with_item_is_not_a_heading():
    html = ("<div>Item 1A. Risk Factors</div><p>Item 7 of this report describes our liquidity.</p>"
            "<p>Part II of this report lists more.</p>")
    chunks = chunk_filing(html, count_tokens=words)
    assert {c.section for c in chunks} == {"Item 1A"}
    assert "describes our liquidity" in chunks[0].text and "lists more" in chunks[0].text


def test_a_heading_that_names_its_part_sets_both():
    html = "<div>Part II, Item 1A. Risk Factors</div><p>Costs may rise.</p>"
    assert chunk_filing(html, count_tokens=words)[0].section == "Part II Item 1A"


def test_an_8k_heading_without_punctuation_is_still_a_heading():
    html = "<div>Item 2.02 Results of Operations and Financial Condition.</div><p>A press release was issued.</p>"
    assert [c.section for c in chunk_filing(html, count_tokens=words)] == ["Item 2.02"]
