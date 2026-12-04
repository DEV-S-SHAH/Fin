"""The due-diligence harness: parsing a bank, grading a payload, naming the cause."""

from benchmarks.diligence import graders as g
from benchmarks.diligence import report
from benchmarks.diligence.bank import parse_bank
from benchmarks.diligence.kinds import Kind, classify
from benchmarks.diligence.runner import Capture, run_bank

BANK = """company: Acme Corp
ticker: ACME

A. Revenue — Questions 1–2
Documents: 10-K
1. What is its operating profit margin?
2. Is revenue growing consistently year over year?
B. Risk — Questions 3–3
Documents: 10-K risk factors
3. Could privacy rules hurt the business?
"""


def _bank():
    return parse_bank(BANK)


def _payload(text, **kw):
    base = dict(text=text, route="COLD_START", ticker="ACME", verdict="SUPPORTED", tag_map={"E1": "n"},
                sources=[{"ticker": "ACME", "filing_date": "2026-01-01", "cite": "ACME 10-K"}], gap=False)
    base.update(kw)
    return base


def test_bank_parses_sections_documents_and_questions():
    b = _bank()
    assert (b.company, b.ticker, len(b.questions)) == ("Acme Corp", "ACME", 3)
    q = b.questions[2]
    assert (q.number, q.section, q.section_title, q.documents) == (3, "B", "Risk", ("10-K risk factors",))


def test_question_kinds():
    assert classify("Is revenue growing consistently?") is Kind.TREND
    assert classify("What is its current P/E ratio?") is Kind.MARKET
    assert classify("Are insiders buying shares?") is Kind.GOVERNANCE
    assert classify("What revenue growth does management expect next year?") is Kind.FORWARD


def test_net_margin_given_for_operating_margin_is_a_wrong_metric():
    q = _bank().questions[0]
    ans = _payload("Acme's net margin was 30.1%: net income $60 billion ÷ revenue $200 billion [E1].")
    assert g.METRIC_MISMATCH in g.grade_fulfilment(ans, q, "ACME").flags


def test_matching_qualifier_is_fulfilled_and_synonyms_are_folded():
    q = _bank().questions[0]
    ans = _payload("Acme's operating margin was 41.4%: operating income $83 billion ÷ revenue $200 billion [E1].")
    assert g.grade_fulfilment(ans, q, "ACME").score >= 0.75


def test_router_text_is_a_deflection_not_an_answer():
    q = _bank().questions[0]
    ans = {"text": "Please specify a valid company name or stock ticker", "route": None}
    assert g.grade_fulfilment(ans, q, "ACME").flags == [g.NO_SUBJECT]
    assert g.ROUTER_TEXT in g.grade_display(ans).flags


def test_another_issuer_is_a_wrong_entity():
    q = _bank().questions[2]
    assert g.grade_fulfilment(_payload("x" * 60, ticker="OTHER"), q, "ACME").flags == [g.WRONG_ENTITY]


def test_a_gap_is_honest_not_fulfilled():
    q = _bank().questions[2]
    gap = _payload("**GAP — not in the filing.** Where this would be found: the 10-K.", gap=True, verdict="REFUSED")
    assert g.grade_fulfilment(gap, q, "ACME").flags == [g.GAP_HONEST]


def test_report_names_root_causes_not_symptoms():
    b = _bank()
    caps = [Capture(1, "q", payload={"text": "Please specify a valid company name", "route": None}),
            Capture(2, "q", payload=_payload("Acme's revenue was $5 billion in fiscal 2025 and $4 billion in fiscal 2024 [E1].")),
            Capture(3, "q", payload=_payload("**GAP — no.** Where this would be found: Item 1A.", gap=True, verdict="REFUSED"))]
    rows = report.grade_all(b, caps)
    assert report.root_causes(rows[0]) == [g.NO_SUBJECT]
    summary = report.summarise(rows)
    assert summary["focus"][0]["area"] in ("subject scope", "corpus coverage")
    assert summary["outcome"]["failed"] + summary["outcome"]["honest-gap"] + summary["outcome"]["fulfilled"] >= 2


def test_runner_records_an_error_instead_of_raising():
    def boom(_):
        raise RuntimeError("down")
    caps = run_bank(_bank(), boom)
    assert [c.error for c in caps] == ["RuntimeError: down"] * 3
