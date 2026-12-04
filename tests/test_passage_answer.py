"""Sentence selection over ranked passages, and the documents a question can depend on."""

import re

from sandbox_engine.passage_answer import quote_answer
from sandbox_engine.source_needs import source_need


def test_a_quantity_question_quotes_the_sentence_that_states_the_figure():
    text = ("Shares may be repurchased through open market purchases or privately negotiated transactions. "
            "In 2025, we repurchased 40 million shares of our Class A common stock for $26.26 billion.")
    out = quote_answer("How much money does Acme spend on share buybacks?", [("E9", text, False)],
                       issuer_names=["Acme"])
    assert "$26.26 billion [E9]" in out and "open market" not in out


def test_a_required_concept_must_be_in_the_sentence():
    text = "Net sales grew because of unit growth in warehouse robots sold to retailers."
    q = "What was net income from warehouse robots sold to retailers?"
    assert quote_answer(q, [("E1", text, False)], required=[re.compile("net income", re.I)]) == ""
    assert quote_answer(q, [("E1", text, False)]) != ""


def test_table_rows_are_quoted_only_for_the_matching_lines():
    table = "Senior notes due 2030 | $1,000 ; Senior notes due 2035 | $2,500 ; Total debt | $3,500 ; Cash | $900"
    out = quote_answer("When are the notes due for repayment?", [("E2", table, True)])
    assert "due 2030" in out and "Cash" not in out


def test_nothing_that_mentions_the_topic_is_an_empty_answer():
    assert quote_answer("What about submarine cables?", [("E1", "We sell widgets to retailers online.", False)]) == ""


def test_each_document_a_tenk_does_not_hold_is_named():
    cases = {
        "Are insiders buying or selling company shares?": ("insider-trades", True),
        "Are executive compensation packages aligned with shareholders?": ("executive-pay", False),
        "How independent is the board of directors?": ("governance", False),
        "What revenue growth does management expect over the next 12 months?": ("guidance", False),
        "Is it gaining market share?": ("third-party", True),
        "What is its current P/E ratio?": ("market-data", True),
    }
    for question, (key, exclusive) in cases.items():
        need = source_need(question)
        assert need is not None and (need.key, need.exclusive) == (key, exclusive), question


def test_an_ordinary_question_needs_no_other_document():
    assert source_need("What are the main risks in the business?") is None
    assert source_need("How does the company compete?") is None
