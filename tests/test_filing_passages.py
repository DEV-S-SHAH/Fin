"""Passages from every Item of a filing, ranked against the question."""

from sandbox_engine.filing_passages import Passage, rank_passages, read_passages


def _para(text: str, times: int = 1) -> str:
    return f"<p>{(text + ' ') * times}</p>"


def _filing() -> str:
    return (
        "<html><body><p>Item 1. Business</p>"
        + _para("We make widgets for consumers and sell them through retailers worldwide.", 20)
        + "<p>Item 1A. Risk Factors</p>"
        + _para("New privacy regulation could reduce the effectiveness of our advertising and harm revenue.", 12)
        + _para("A recession would reduce marketers' budgets and lower our advertising revenue.", 12)
        + "<p>Item 3. Legal Proceedings</p>"
        + _para("We are party to antitrust lawsuits and regulatory investigations in several countries.", 12)
        + "<p>Item 7. Management's Discussion and Analysis</p>"
        + _para("We expect capital expenditures of $10 billion in 2027 to build data centers.", 14)
        + "<p>Item 8. Financial Statements and Supplementary Data</p>"
        + "<table><tr><td>Senior notes due 2030</td><td>$</td><td>1,000</td></tr>"
          "<tr><td>Senior notes due 2035</td><td>$</td><td>2,500</td></tr>"
          "<tr><td>Total debt</td><td>$</td><td>3,500</td></tr></table>"
        + _para("Note 9. Long-term debt matures between 2030 and 2035.", 12)
        + "</body></html>"
    )


def test_every_item_is_read_not_only_business():
    items = {p.item for p in read_passages(_filing(), "10-K")}
    assert {"1", "1A", "3", "7", "8"} <= items


def test_tables_survive_as_flat_rows_with_glued_currency():
    tables = [p for p in read_passages(_filing(), "10-K") if p.table]
    assert tables and "Senior notes due 2030 | $1,000" in tables[0].text


def test_a_risk_question_ranks_the_risk_factor_first():
    ps = read_passages(_filing(), "10-K")
    top = rank_passages(ps, "Could privacy regulations hurt advertising?", limit=3)
    assert top and top[0].item == "1A" and "privacy" in top[0].text


def test_a_debt_maturity_question_finds_the_table():
    top = rank_passages(read_passages(_filing(), "10-K"), "When are its outstanding notes due for repayment?", limit=3)
    assert any(p.table and "due 2035" in p.text for p in top)


def test_a_capex_outlook_question_finds_mdna():
    top = rank_passages(read_passages(_filing(), "10-K"), "How much capital expenditure is expected?", limit=2)
    assert top[0].item == "7"


def test_issuer_name_is_not_a_topic_word():
    ps = [Passage("1", "Acme widgets are sold worldwide through retailers and online stores in many countries."),
          Passage("7", "Capital expenditures were $5 billion in the year, mostly for data centers and servers.")]
    top = rank_passages(ps, "How much does Acme spend on capital expenditures?", drop_terms=["Acme"], limit=1)
    assert top[0].item == "7"


def test_a_question_with_no_overlap_returns_nothing():
    assert rank_passages(read_passages(_filing(), "10-K"), "zebra giraffe", limit=3) == []


def test_empty_or_unsectioned_html_reads_nothing():
    assert read_passages("", "10-K") == []
    assert read_passages("<html><body><p>Hello</p></body></html>", "10-K") == []


def test_one_item_cannot_fill_the_whole_result():
    ps = [Passage("1A", f"privacy regulation risk number {i} could harm advertising revenue streams") for i in range(10)]
    ps.append(Passage("3", "privacy regulators opened an investigation into advertising practices"))
    top = rank_passages(ps, "privacy regulation advertising", limit=6, per_item=3)
    assert sum(p.item == "1A" for p in top) == 3 and any(p.item == "3" for p in top)


def test_a_long_table_is_cut_between_rows_not_inside_a_figure():
    rows = "".join(f"<tr><td>Line item number {i}</td><td>${i * 1111:,}</td></tr>" for i in range(1, 14))
    html = ("<html><body><p>Item 1. Business</p>" + _para("We make widgets.", 80)
            + "<p>Item 8. Financial Statements and Supplementary Data</p>"
            + f"<table>{rows * 3}</table>" + _para("Note.", 60) + "</body></html>")
    for p in (x for x in read_passages(html, "10-K") if x.table):
        assert not p.text.endswith(("$", ",")) and all("|" in r for r in p.text.split(" ; "))


def test_item_titles_follow_the_form():
    assert Passage("2", "x", form="10-Q").section == "Item 2. Management's Discussion and Analysis"
    assert Passage("5", "x", form="20-F").section.startswith("Item 5. Operating")
