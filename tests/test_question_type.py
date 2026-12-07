"""Question-type classifier: the rules choose a strategy, never a company or a tag."""
import pytest

from sandbox_engine.question_type import (
    STRATEGY,
    QuestionType as T,
    Strategy,
    classify_question,
)

CASES = [
    ("What is a 10-K?", 1, T.GENERAL),
    ("What was Apple's net sales in fiscal 2025?", 1, T.FIGURE),
    ("What was Walmart's free cash flow in 2024?", 1, T.FIGURE),
    ("How many shares outstanding does Tesla have?", 1, T.FIGURE),
    ("Compare Apple and Microsoft revenue in 2024", 2, T.CROSS_COMPANY),
    ("How many 8-Ks did Apple file in 2025?", 1, T.CORPUS_EVENT),
    ("Which 8-K reported the Q3 results?", 1, T.CORPUS_EVENT),
    ("How many of Microsoft's 8-Ks disclose Item 2.02?", 1, T.CORPUS_EVENT),
    ("Which of NVIDIA's 8-K filings disclose Item 5.02?", 1, T.CORPUS_EVENT),
    ("How many of Apple’s 10-Qs are in the corpus?", 1, T.CORPUS_EVENT),
    ("How many shares are in the 10-K?", 1, T.FIGURE),
    ("Which item of the 10-K contains risk factors?", 1, T.STRUCTURAL),
    ("Does Apple's 10-K cite competition as a risk?", 1, T.NARRATIVE),
    ("Who are Apple's key suppliers?", 1, T.RELATIONSHIP),
    ("What did management say about guidance on the earnings call?", 1, T.MANAGEMENT_COMMENTARY),
    ("Did Apple's risk language change after the 8-K?", 1, T.CHANGE_OVER_TIME),
    ("What is Apple's stock price today?", 1, T.MARKET_DATA),
    ("Will Microsoft raise its dividend next year?", 1, T.MARKET_DATA),
    ("Should I buy Tesla?", 1, T.MARKET_DATA),
    ("blue", 1, T.OTHER),
    ("", 1, T.OTHER),
]


@pytest.mark.parametrize("question,n,expected", CASES)
def test_classification(question, n, expected):
    assert classify_question(question, company_count=n).type is expected


def test_every_type_has_a_strategy():
    assert set(STRATEGY) == set(T)


def test_market_questions_are_routed_to_market_data_by_rule():
    for q in ("What is the market cap of Apple?", "Apple price target?", "Is NVDA overvalued?"):
        plan = classify_question(q)
        assert plan.type is T.MARKET_DATA and plan.strategy is Strategy.MARKET_DATA


def test_refusal_wins_over_a_figure_word():
    # "revenue" would be a FIGURE, but a forecast of it is not in any filing.
    assert classify_question("Will Apple's revenue grow next year?").type is T.MARKET_DATA


def test_several_issuers_never_become_a_single_fact_lookup():
    plan = classify_question("What was revenue for Apple and Microsoft in 2024?", company_count=2)
    assert plan.strategy is Strategy.PER_ISSUER_RESOLVE


def test_hand_labelled_accuracy_floor():
    """Ticket 11: the labelled sets must not regress (benchmarks/router_eval.py)."""
    from benchmarks.router_eval import score, score_held_out

    res, wrong = score()
    assert res["_accuracy"] >= 0.98, wrong
    assert res["market_data"]["recall"] == 1.0, "a forecast must never reach a fact lookup"
    assert res["market_data"]["precision"] == 1.0
    acc, hw = score_held_out()
    assert acc >= 0.9, hw


def test_ask_rag_reports_the_question_type_without_changing_the_answer():
    """The type is telemetry: added to the result, never replacing a field."""
    from sandbox_engine import answering

    @answering.with_question_type
    def fake(kg, question):
        return {"answer": "x", "route": "KNOWN"}

    res = fake(object(), "What is Apple's stock price?")
    assert res["answer"] == "x" and res["route"] == "KNOWN"
    assert res["question_type"] == "market_data" and res["question_strategy"] == "market_data"


def test_ask_rag_is_wrapped():
    from sandbox_engine import answering

    assert answering.ask_rag.__name__ == "ask_rag" and hasattr(answering.ask_rag, "__wrapped__")


# --- one decision, consumed by routing, the ask path and telemetry -----------

def test_decide_looks_up_the_companies_once_per_request(monkeypatch):
    from sandbox_engine import question_type as qt, router

    calls = []
    monkeypatch.setattr(router, "named_companies", lambda q, *a, **k: calls.append(q) or [])
    q = "How many 8-Ks did Apple file in 2025?"
    with qt.request_scope():
        first, second = qt.decide(q), qt.decide(q)
    assert first is second and len(calls) == 1


def test_decide_outside_a_request_does_not_cache(monkeypatch):
    from sandbox_engine import question_type as qt, router

    calls = []
    monkeypatch.setattr(router, "named_companies", lambda q, *a, **k: calls.append(q) or [])
    qt.decide("blue"), qt.decide("blue")
    assert len(calls) == 2


def test_nested_scopes_share_one_lookup(monkeypatch):
    from sandbox_engine import question_type as qt, router

    calls = []
    monkeypatch.setattr(router, "named_companies", lambda q, *a, **k: calls.append(q) or [])
    with qt.request_scope():          # the stream handler
        qt.decide("blue")
        with qt.request_scope():      # ask_rag's wrapper
            qt.decide("blue")
    assert len(calls) == 1


def test_company_count_comes_from_the_names_found(monkeypatch):
    from sandbox_engine import question_type as qt, router

    monkeypatch.setattr(router, "named_companies", lambda q, *a, **k: ["a", "b"])
    plan = qt.decide("Compare Apple and Microsoft revenue in 2024")
    assert plan.type is T.CROSS_COMPANY and plan.company_count == 2


def test_the_corpus_resolver_only_sees_questions_the_classifier_sent_it():
    """Classifier and corpus_answers cues agree: its form-type and item phrasing is CORPUS_EVENT/STRUCTURAL."""
    from sandbox_engine.corpus_answers import _FORM_TYPES

    for q in ("Which form types are present?", "What form types are in the corpus?"):
        assert _FORM_TYPES.search(q)
        assert classify_question(q).type in (T.CORPUS_EVENT, T.STRUCTURAL), q


def test_telemetry_reads_the_decision_it_does_not_recompute(monkeypatch):
    from sandbox_engine import question_type as qt
    from sandbox_engine import answering

    seen = []
    real = qt.classify_question
    monkeypatch.setattr(qt, "classify_question", lambda *a, **k: seen.append(1) or real(*a, **k))

    @answering.with_question_type
    def fake(kg, question):
        qt.decide(question)  # the ask path consumes the decision first
        return {"answer": "x"}

    res = fake(object(), "What is Apple's stock price?")
    assert res["question_type"] == "market_data" and len(seen) == 1


def test_a_classifier_failure_is_reported_not_swallowed(monkeypatch, caplog):
    from sandbox_engine import question_type as qt
    from sandbox_engine import answering

    monkeypatch.setattr(qt, "classify_question", lambda *a, **k: 1 / 0)

    @answering.with_question_type
    def fake(kg, question):
        return {"answer": "x"}

    with caplog.at_level("ERROR"):
        res = fake(object(), "anything")
    assert res["answer"] == "x" and res["degraded"] is True
    assert res["classification_error"] == "ZeroDivisionError"
    assert any("classif" in r.message.lower() for r in caplog.records)


def test_corpus_scope_intent_uses_the_decision_and_reports_failure(monkeypatch, caplog):
    from sandbox_engine import question_type as qt
    from sandbox_engine import answering

    monkeypatch.setattr(qt, "classify_question", lambda *a, **k: 1 / 0)
    with caplog.at_level("ERROR"):
        assert answering.corpus_scope_intent("Which form types are present?", object()) is None
    assert caplog.records, "a disabled corpus answer must leave a trace"
