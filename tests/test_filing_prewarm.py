"""Background filing warm-up at start-up, and the SEC User-Agent advice.

A cold start reads a filing from EDGAR inside the 2.5 s Tier-1 budget, and a
3 MB 10-K does not always fit. The studio's starter chips ask about companies
the graph does not hold (Snowflake, Rivian, ...), so their filings are warmed
into the disk cache when the server starts, one after another and off the
request path. None of this touches the Tier-1 SLA.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from sandbox_engine import coldstart_flow
from sandbox_engine.tier1_fetch import DEFAULT_SEC_USER_AGENT, user_agent_advice

SAMPLES_JS = Path(__file__).resolve().parent.parent / "ui" / "fingraph" / "studio" / "samples.js"


@pytest.fixture(autouse=True)
def _clean_warming():
    with coldstart_flow.WARMING_LOCK:
        coldstart_flow.WARMING.clear()
    yield
    with coldstart_flow.WARMING_LOCK:
        coldstart_flow.WARMING.clear()


def _record(monkeypatch):
    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(coldstart_flow, "warm_fetch", lambda ticker, full=False: calls.append((ticker, full)))
    return calls


def test_warms_each_valid_ticker_once_in_order(monkeypatch):
    calls = _record(monkeypatch)
    thread = coldstart_flow.prewarm_filing_cache(["snow", "RIVN", "SNOW", "not a ticker", "UNKNOWN", "WMT"])
    assert thread is not None
    thread.join(5)
    assert [t for t, _ in calls] == ["SNOW", "RIVN", "WMT"]
    assert coldstart_flow.WARMING == set()


def test_nothing_valid_starts_nothing(monkeypatch):
    calls = _record(monkeypatch)
    assert coldstart_flow.prewarm_filing_cache([]) is None
    assert coldstart_flow.prewarm_filing_cache(["", "UNKNOWN", "bad ticker!"]) is None
    assert calls == []


def test_a_ticker_already_warming_is_left_to_that_warm_up(monkeypatch):
    calls = _record(monkeypatch)
    coldstart_flow.WARMING.add("SNOW")
    thread = coldstart_flow.prewarm_filing_cache(["SNOW", "RIVN"])
    thread.join(5)
    assert [t for t, _ in calls] == ["RIVN"]
    assert coldstart_flow.WARMING == {"SNOW"}  # not ours to release


def test_one_failure_does_not_stop_the_rest(monkeypatch):
    seen: list[str] = []

    def fetch(ticker, full=False):
        seen.append(ticker)
        if ticker == "SNOW":
            raise TimeoutError("EDGAR slow")

    monkeypatch.setattr(coldstart_flow, "warm_fetch", fetch)
    thread = coldstart_flow.prewarm_filing_cache(["SNOW", "RIVN"])
    thread.join(5)
    assert seen == ["SNOW", "RIVN"]
    assert coldstart_flow.WARMING == set()


def test_request_path_warm_up_still_uses_the_shared_fetch(monkeypatch):
    calls = _record(monkeypatch)
    assert coldstart_flow.warm_filing_cache("SNOW", full=True) is True
    for _ in range(100):
        with coldstart_flow.WARMING_LOCK:
            if not coldstart_flow.WARMING:
                break
        import time; time.sleep(0.02)
    assert calls == [("SNOW", True)]


def test_sample_companies_match_the_starter_chips():
    """The Python list is a copy of samples.js' OUTSIDE; this keeps them one list."""
    source = SAMPLES_JS.read_text(encoding="utf-8")
    body = re.search(r"const OUTSIDE = \[(.*?)\];", source, re.S).group(1)
    assert tuple(re.findall(r'"([^"]+)"', body)) == coldstart_flow.SAMPLE_COLDSTART_COMPANIES


def test_sample_tickers_skip_what_the_graph_already_holds():
    everything = coldstart_flow.sample_coldstart_tickers(set())
    assert "SNOW" in everything and "RIVN" in everything
    assert all(t == t.upper() for t in everything)
    held = coldstart_flow.sample_coldstart_tickers({"SNOW", "NVDA"})
    assert "SNOW" not in held and "NVDA" not in held
    assert "RIVN" in held


@pytest.mark.parametrize("value", [None, "", "   ", DEFAULT_SEC_USER_AGENT, "FinancialGraphRAG contact@domain.com"])
def test_placeholder_or_missing_user_agent_gets_advice(value):
    advice = user_agent_advice(value)
    assert advice and "SEC_USER_AGENT" in advice


def test_a_real_contact_gets_no_advice():
    assert user_agent_advice("FinGraph research analyst@example.org") is None


def test_prewarm_waits_for_a_free_slot_instead_of_exceeding_the_cap(monkeypatch):
    """Request-path warm-ups keep their cap: pre-warm is the one that waits."""
    monkeypatch.setattr(coldstart_flow, "PREWARM_SLOT_POLL_SECONDS", 0.01)
    calls = _record(monkeypatch)
    with coldstart_flow.WARMING_LOCK:
        for i in range(coldstart_flow.MAX_CONCURRENT_WARMUPS):
            coldstart_flow.WARMING.add(f"BUSY{i}")
    thread = coldstart_flow.prewarm_filing_cache(["SNOW"])
    thread.join(0.2)
    assert thread.is_alive() and calls == []  # still waiting, cap respected
    with coldstart_flow.WARMING_LOCK:
        coldstart_flow.WARMING.discard("BUSY0")
    thread.join(5)
    assert [t for t, _ in calls] == ["SNOW"]


def test_a_real_contact_at_domain_com_is_not_flagged():
    assert user_agent_advice("FinGraph me@mydomain.com") is None
