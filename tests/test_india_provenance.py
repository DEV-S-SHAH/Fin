"""Tests for provenance tags and grading."""

from india_graph.provenance import (
    DERIVED,
    EXTERNAL,
    GAP,
    INFERRED,
    QUALIFIED,
    REFUSED,
    STATED,
    SUPPORTED,
    Evidence,
    Source,
    build_evidence,
    grade_answer,
    provenance_verdict,
)


def test_tags_constants():
    assert STATED == "STATED"
    assert DERIVED == "DERIVED"
    assert INFERRED == "INFERRED"
    assert EXTERNAL == "EXTERNAL"
    assert GAP == "GAP"


def test_build_evidence_from_nodes():
    nodes = [
        {"id": "n1", "type": "Company", "name": "Reliance", "cin": "L17110MH1973PLC019786", "ticker": "RELIANCE"},
        {"id": "n2", "type": "Filing", "label": "Annual Return", "form_type": "Annual Return",
         "filing_date": "2025-08-30", "fiscal_year": "2025", "source": "MCA"},
    ]
    edges = []
    evidence = build_evidence(nodes, edges)
    assert len(evidence) == 2
    assert evidence[0].tag == "E1"
    assert evidence[0].provenance == STATED
    assert evidence[0].source.cin == "L17110MH1973PLC019786"
    assert evidence[1].source.form_type == "Annual Return"


def test_grade_answer_supported():
    evidence = [
        Evidence(tag="E1", text="Revenue was 1000000 INR", source=Source(
            node_id="n1", label="Filing", ticker="RELIANCE", cin="C1", form_type="Annual Return",
            filing_date="2025-03-31", fiscal_year="2025", source="NSE"
        )),
    ]
    graded = grade_answer("Revenue was 1000000 [E1]", evidence, question="What was Reliance's revenue?")
    assert graded.verdict == SUPPORTED


def test_grade_answer_gap_no_evidence():
    graded = grade_answer("Revenue was 999999 [E1]", [], question="What was revenue?")
    assert graded.verdict == REFUSED
    assert len(graded.invented_tags) >= 1


def test_grade_answer_ungrounded_figure():
    evidence = [
        Evidence(tag="E1", text="Revenue was 1000000 INR", source=Source(
            node_id="n1", label="Filing", ticker="RELIANCE", cin="C1", source="NSE"
        )),
    ]
    graded = grade_answer("Revenue was 999999 [E1]", evidence, question="What was revenue?")
    assert graded.verdict == REFUSED
    assert "999999" in graded.ungrounded_figures


def test_grade_answer_gap_tag():
    evidence = [
        Evidence(tag="E1", text="Revenue was 1000000 INR", source=Source(
            node_id="n1", label="Filing", ticker="RELIANCE", cin="C1", source="NSE"
        )),
    ]
    # E99 was never issued
    graded = grade_answer("Revenue was 1000000 [E99]", evidence, question="What was revenue?")
    assert graded.verdict == REFUSED


def test_provenance_verdict_refused_on_gap():
    from india_graph.provenance import GradedAnswer, Verdict
    graded = GradedAnswer(
        verdicts=[
            Verdict(text="Revenue was 100 [E1]", provenance=STATED, cites=["E1"]),
            Verdict(text="Profit was unknown [E2]", provenance=GAP, cites=["E2"]),
        ],
        text="Revenue was 100 [E1]. Profit was unknown [E2].",
    )
    assert provenance_verdict(graded) == REFUSED


def test_aggregator_sources_are_external_exchanges_are_stated():
    """Yahoo/Google Finance are outside the exchange corpus -> EXTERNAL (INDIA_DESIGN Round 3)."""
    nodes = [
        {"id": "m1", "type": "FinancialMetric", "metric_name": "revenue", "source": "Yahoo Finance", "cin": "C1"},
        {"id": "m2", "type": "FinancialMetric", "metric_name": "last price", "source": "Google Finance", "cin": "C1"},
        {"id": "m3", "type": "FinancialMetric", "metric_name": "last price", "source": "NSE", "cin": "C1"},
        {"id": "a1", "type": "Announcement", "title": "Outcome", "source": "BSE", "cin": "C1"},
    ]
    ev = {e.source.node_id: e for e in build_evidence(nodes, [])}
    assert ev["m1"].provenance == EXTERNAL
    assert ev["m2"].provenance == EXTERNAL
    assert ev["m3"].provenance == STATED
    assert ev["a1"].provenance == STATED
    # Announcements carry their issuer so misattribution checks can see them.
    assert ev["a1"].source.cin == "C1"


def test_unknown_named_source_fails_closed_to_external():
    nodes = [{"id": "m1", "type": "FinancialMetric", "metric_name": "x", "source": "SomeBlog", "cin": "C1"}]
    assert build_evidence(nodes, [])[0].provenance == EXTERNAL


def test_answer_citing_yahoo_figure_is_qualified_not_supported():
    nodes = [{"id": "m1", "type": "FinancialMetric", "metric_name": "Yahoo Finance revenue",
              "source": "Yahoo Finance", "cin": "C1"}]
    edges = [{"source": "c", "target": "m1", "description": "revenue 2500000"}]
    evidence = build_evidence(nodes, edges, {"E1": "m1"})
    graded = grade_answer("Revenue was 2500000 [E1]", evidence)
    assert graded.verdict == QUALIFIED
