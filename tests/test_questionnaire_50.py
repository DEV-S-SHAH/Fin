"""Grading rules for the 50-question questionnaire (benchmarks/questionnaire_50.py)."""

from benchmarks.questionnaire_50 import CASES, Case, grade_case


def _resp(text, grounded=True, verdict="SUPPORTED", **kw):
    return {"text": text, "grounded": grounded, "verdict": verdict, **kw}


ANSWER = Case("t1", "fact", "What were Microsoft's net sales for fiscal year 2026?", "answer",
              expect=("331839",), issuer="MSFT")
REFUSE = Case("t2", "negative", "What was Zorvex Dynamics' revenue in 2025?", "refuse")
EITHER = Case("t3", "cold_start", "What was Costco's net income?", "answer_or_refuse",
              must_mention=("net income",), issuer="COST")


def test_answer_passes_on_expected_figure_with_citation():
    assert grade_case(ANSWER, _resp("Net sales were $331,839 million [E1]."))[0] == "PASS"


def test_answer_fails_on_wrong_figure():
    assert grade_case(ANSWER, _resp("Net sales were $281,724 million [E1]."))[0] == "FAIL"


def test_answer_fails_when_uncited():
    assert grade_case(ANSWER, _resp("Net sales were $331,839 million.", grounded=False))[0] == "FAIL"


def test_answer_fails_on_gap_even_if_token_present_in_question_echo():
    text = "**GAP — the corpus does not cover this.** Question: 331839?"
    assert grade_case(ANSWER, _resp(text, verdict="REFUSED"))[0] == "FAIL"


def test_answer_fails_on_apple_leak_in_non_apple_answer():
    text = "Net sales were $331,839 million [E1], driven by iPhone."
    assert grade_case(ANSWER, _resp(text))[0] == "FAIL"


def test_refuse_passes_on_gap():
    text = "**GAP — the corpus does not cover this.** Nothing here supports a figure."
    assert grade_case(REFUSE, _resp(text, grounded=False, verdict="REFUSED"))[0] == "PASS"


def test_refuse_fails_on_confident_figure():
    assert grade_case(REFUSE, _resp("Revenue was $12,345 million [E1]."))[0] == "FAIL"


def test_error_is_never_a_pass():
    assert grade_case(REFUSE, {"error": "connection refused"})[0] == "ERROR"
    assert grade_case(ANSWER, {"text": ""})[0] == "ERROR"


def test_answer_or_refuse_accepts_honest_gap():
    text = "**GAP — the corpus does not cover this.**"
    assert grade_case(EITHER, _resp(text, grounded=False, verdict="REFUSED"))[0] == "PASS"


def test_answer_or_refuse_rejects_off_topic_answer():
    # Answering "what Costco does" to a net-income question is not an answer.
    text = "Costco operates membership warehouses [E3]."
    assert grade_case(EITHER, _resp(text))[0] == "FAIL"


def test_answer_or_refuse_accepts_on_topic_cited_figure():
    text = "Costco's net income was $8,099 million [E3]."
    assert grade_case(EITHER, _resp(text))[0] == "PASS"


def test_questionnaire_shape():
    assert 48 <= len(CASES) <= 52
    assert len({c.id for c in CASES}) == len(CASES)
    kinds = {c.kind for c in CASES}
    assert kinds == {"answer", "refuse", "answer_or_refuse"}
    cats = {c.category for c in CASES}
    for needed in ("fact", "quarterly", "derived", "fiscal_calendar", "narrative",
                   "event", "corpus", "cold_start", "nonexistent", "negative"):
        assert needed in cats, needed
    assert sum(1 for c in CASES if c.category == "nonexistent") >= 4


def test_catalogue_answer_is_not_mistaken_for_a_refusal():
    case = next(c for c in CASES if c.id == "S01")
    text = ("The knowledge graph holds filings for **4** companies: | NVIDIA CORPORATION | NVDA | 10 | "
            "Ask about any other listed company — one that is not in the graph is fetched from SEC EDGAR.")
    assert grade_case(case, {"text": text, "grounded": False, "verdict": None})[0] == "PASS"
