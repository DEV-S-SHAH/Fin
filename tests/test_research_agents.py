"""The research team: a main agent that briefs specialists (ADR-0013).

The model is the only thing scripted. Retrieval, the evidence ledger and the
graph are real, built from the synthetic two-company fixture.
"""

import json
import re

import openai
import pytest

from sandbox_engine import agents, answering, llm_client, retrieval
from sandbox_engine.agents import market
from sandbox_engine.graph_store import KnowledgeGraph
from sandbox_engine.provenance import (
    Evidence, EvidenceRef, Source, grade_answer, serialise_evidence_refs,
)
from tests.support import graph_fixture


@pytest.fixture()
def kg(tmp_path):
    buffer = graph_fixture.stage(
        tmp_path, graph_fixture.make_result("AAPL", "0000320193"),
        graph_fixture.make_result("MSFT", "0000789019"))
    graph_fixture.load(tmp_path / "g.lbug", buffer)
    graph = KnowledgeGraph(tmp_path / "g.lbug")
    yield graph
    graph.close()


class Scripted:
    """A model that follows a script per agent, and remembers what it was shown."""

    def __init__(self, **scripts):
        self.scripts = {role: list(turns) for role, turns in scripts.items()}
        self.seen = {}

    def __call__(self, role, messages, tools):
        self.seen.setdefault(role, []).append(([dict(m) for m in messages], tools))
        turn = self.scripts[role].pop(0)
        return turn(messages) if callable(turn) else turn

    def tool_output(self, role):
        return "\n".join(m["content"] for m in self.seen[role][-1][0] if m["role"] == "tool")


def call(name, /, **args):
    return agents.Reply("", [agents.ToolCall(f"id-{name}-{json.dumps(args)}", name, json.dumps(args))])


def say(text):
    return agents.Reply(text, [])


def test_main_agent_briefs_a_specialist_that_reads_only_this_companys_filings(kg):
    model = Scripted(
        main=[call("brief", agent="equity", task="How is the business doing?"), say("done")],
        equity=[call("filings", query="net sales and supply chain risk"), say("Sales were reported [E1].")],
    )

    result = agents.run_research(kg, "Analyse Apple", "AAPL", model=model)

    assert result.reports == {"equity": "Sales were reported [E1]."}
    assert result.evidence, "the specialist's reading is recorded as evidence"
    assert {e.source.ticker for e in result.evidence} <= {"AAPL", ""}
    assert not any("Azure" in e.text for e in result.evidence)
    # Tags are issued by code, once each, and the specialist saw them.
    tags = [e.tag for e in result.evidence]
    assert tags == [f"E{i}" for i in range(1, len(tags) + 1)]
    assert re.findall(r"^\[(E\d+)\]", model.tool_output("equity"), re.M) == tags
    # The main agent reads the report, not the specialist's raw evidence.
    assert "Sales were reported [E1]." in model.tool_output("main")
    # No tool lets a model choose a company.
    for turns in model.seen.values():
        for _messages, tools in turns:
            for tool in tools:
                assert "ticker" not in tool["function"]["parameters"]["properties"]


def _yahoo(url, timeout):
    """Four sessions of a stock that fell from 100 to 75 and came back to 90."""
    if "/v1/finance/search" in url:
        return json.dumps({"news": [
            {"title": "AAPL supplier cuts orders", "publisher": "Wire", "providerPublishTime": 1796706072},
            {"title": "Bitcoin falls", "publisher": "Wire", "providerPublishTime": 1796706072},
        ]}).encode()
    closes = [100.0, 120.0, 75.0, 90.0]
    return json.dumps({"chart": {"result": [{
        "meta": {"regularMarketPrice": 90.0, "currency": "USD", "regularMarketTime": 1796706072},
        "timestamp": [1796187672, 1796274072, 1796360472, 1796446872],
        "indicators": {"quote": [{"close": closes}]},
    }]}}).encode()


def test_market_data_is_computed_by_code_and_tagged_external(kg, monkeypatch):
    monkeypatch.setattr("sandbox_engine.yahoo.get", _yahoo)
    model = Scripted(
        main=[call("brief", agent="quant", task="How has it traded?"), say("done")],
        quant=[agents.Reply("", [agents.ToolCall("1", "price_history", "{}"),
                                 agents.ToolCall("2", "news", "{}")]), say("It fell [E1].")],
    )

    result = agents.run_research(kg, "How has Apple stock traded?", "AAPL", model=model)

    history, headline = result.evidence
    assert {history.provenance, headline.provenance} == {"EXTERNAL"}
    assert "return -10.0%" in history.text
    assert "largest drawdown -37.5%" in history.text
    assert "AAPL supplier cuts orders" in headline.text, "only headlines naming the company are kept"


def test_a_market_outage_is_reported_to_the_agent_not_invented(kg):
    model = Scripted(
        main=[call("brief", agent="quant", task="Price?"), say("done")],
        quant=[call("quote"), say("No price available.")],
    )

    result = agents.run_research(kg, "Apple price", "AAPL", model=model)

    assert result.evidence == []
    assert "unavailable" in model.tool_output("quant")


def _ask(kg, monkeypatch, question, model, written):
    """``ask_rag`` in agents mode with the model scripted at ``llm_client``."""
    monkeypatch.setenv("RAG_ANSWER_MODE", "agents")
    monkeypatch.setenv("NVIDIA_API_KEY", "test-key")
    monkeypatch.setattr(llm_client, "BACKENDS", llm_client.RagBackends(), raising=False)

    def chat(messages, tools, *, role):
        reply = model(role, messages, tools)
        return reply.content, [tuple(c) for c in reply.calls]

    prompts = []

    def stream_answer(client, request, on_progress=None):
        prompts.append(request["messages"])
        return llm_client.StreamedAnswer(written, "", "stop", 0.1, 0.2)

    monkeypatch.setattr(llm_client, "chat", chat)
    monkeypatch.setattr(llm_client, "stream_answer", stream_answer)
    notes = []
    payload = answering.ask_rag(kg, question, scope_ticker="AAPL",
                                on_detail=lambda stage, info: notes.extend(info.get("lines", [])))
    return payload, notes, prompts


def test_agents_mode_answers_through_the_team_and_the_grader(kg, monkeypatch):
    model = Scripted(
        main=[call("brief", agent="risk", task="What could go wrong?"), say("done")],
        risk=[call("filings", query="supply chain risk"), say("Manufacturing is concentrated [E1].")],
    )
    written = ("Apple says supply chain concentration in Asia could disrupt manufacturing [E2]. "
               "Apple will certainly double its profit of 999 billion next year.")

    payload, notes, prompts = _ask(kg, monkeypatch, "Assess the dangers facing Apple", model, written)

    assert payload["answered_by"] == "research_agents"
    assert "999" not in payload["answer"], "the verifier strips what no evidence supports"
    assert payload["answer"].startswith("Apple says supply chain concentration")
    assert payload["sources"] and payload["sources"][0]["ticker"] == "AAPL"
    assert any("Risk Analysis" in line for line in notes), "the progress panel names the agents"
    assert "Manufacturing is concentrated" in prompts[0][-1]["content"], "the writer reads the reports"


def test_a_refused_model_key_is_an_error_not_a_refusal(kg, monkeypatch):
    def refused(role, messages, tools):
        error = openai.PermissionDeniedError.__new__(openai.PermissionDeniedError)
        error.status_code = 403
        raise error

    payload, _notes, _prompts = _ask(kg, monkeypatch, "Assess the dangers facing Apple", refused, "")

    assert payload["status"] == "error"
    assert payload["verdict"] is None
    assert "403" in payload["error"]


def test_the_lead_may_answer_a_narrow_question_alone_and_filters_still_apply(kg, monkeypatch):
    seen = {}
    real = retrieval.Retriever.retrieve

    def retrieve(self, question, **kwargs):
        seen.update(kwargs)
        return real(self, question, **kwargs)

    monkeypatch.setattr(retrieval.Retriever, "retrieve", retrieve)
    model = Scripted(main=[call("filings", query="supply chain"), say("done")])

    result = agents.run_research(kg, "Supply chain?", "AAPL", model=model,
                                 filters={"form_type": "10-K", "fiscal_year": 2025})

    assert result.evidence and not result.reports
    assert seen == {"ticker": "AAPL", "form_type": "10-K", "fiscal_year": 2025}

    payload, _notes, _prompts = _ask(
        kg, monkeypatch, "Assess the dangers facing Apple",
        Scripted(main=[call("filings", query="supply chain"), say("done")]),
        "Apple says supply chain concentration in Asia could disrupt manufacturing [E2].")
    assert payload["answered_by"] == "research_agents"


def test_the_lead_can_follow_a_skill(kg):
    model = Scripted(main=[call("read_skill", name="full-analysis"), say("done")])
    notes = []

    agents.run_research(kg, "Analyse Apple", "AAPL", model=model, note=notes.append)

    assert "brief" in model.tool_output("main").lower()
    assert notes == ["Following the full-analysis skill"]


def test_a_specialist_whose_model_call_fails_is_an_error_not_a_gap(kg, monkeypatch):
    def model(role, messages, tools):
        if role == "main":
            return call("brief", agent="risk", task="Risks?")
        raise openai.APIConnectionError(request=None)

    payload, _notes, prompts = _ask(kg, monkeypatch, "Assess the dangers facing Apple", model, "")

    assert payload["status"] == "error"
    assert payload["verdict"] is None
    assert not prompts, "nothing is written from research that did not happen"


@pytest.mark.parametrize("ticker, company, title, kept", [
    ("F", "Ford Motor Co", "Oil prices fall again", False),
    ("F", "Ford Motor Co", "Ford (F) recalls trucks", True),
    ("META", "Meta Platforms, Inc.", "Precious metals rally", False),
    ("ON", "ON Semiconductor Corp", "Stocks end mixed on Friday", False),
])
def test_a_headline_must_name_the_company_as_a_word(monkeypatch, ticker, company, title, kept):
    monkeypatch.setattr("sandbox_engine.yahoo.get", lambda url, timeout: json.dumps(
        {"news": [{"title": title, "publisher": "Wire", "providerPublishTime": 1796706072}]}).encode())

    assert bool(market.news(ticker, company)) is kept


def test_a_fall_can_be_worded_without_its_minus_sign(monkeypatch):
    monkeypatch.setattr("sandbox_engine.yahoo.get", _yahoo)
    [history] = agents.Ledger().add(market.price_history("AAPL"))

    graded = grade_answer("AAPL fell 10.0% and its largest drawdown was 37.5% [E1].", [history])

    assert graded.verdict == "QUALIFIED"


def test_the_ledger_never_records_more_than_the_writer_can_read():
    ledger = agents.Ledger()
    lines = [Evidence("", f"figure {i} " + "x" * 5000, Source(node_id=str(i), label="l"), "STATED", "Metric")
             for i in range(40)]

    kept = ledger.add(lines)

    block = serialise_evidence_refs([EvidenceRef.from_evidence(e) for e in ledger.evidence])
    assert "[evidence truncated]" not in block
    assert 0 < len(kept) < 40 and kept == ledger.evidence


def test_a_held_period_is_not_bypassed_and_broken_arguments_are_not_replayed(kg):
    broken = agents.Reply("", [agents.ToolCall("1", "financials", '{"question": "net sa')])
    model = Scripted(main=[broken, call("financials", question="net sales fiscal 2025"), say("done")])

    result = agents.run_research(kg, "Sales?", "AAPL", model=model, filters={"form_type": "10-Q"})

    assert result.evidence == []
    assert "use filings" in model.tool_output("main")
    replayed = [c["function"]["arguments"] for m in model.seen["main"][-1][0]
                for c in m.get("tool_calls", [])]
    assert all(json.loads(a) is not None for a in replayed)
