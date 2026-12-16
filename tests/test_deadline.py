"""One time limit per question, and optional sources that never raise."""
from __future__ import annotations

import http.client
import urllib.error
from contextlib import contextmanager
from email.message import Message
from types import SimpleNamespace

import pytest

from sandbox_engine import deadline, llm_client, yahoo
from sandbox_engine.agents import tools
from sandbox_engine.agents.evidence import Ledger
from sandbox_engine.graph_store import GraphError

URL = "https://query1.finance.yahoo.com/v8/finance/chart/AAPL"
REAL_GET = yahoo.get  # the network is switched off for every test; see conftest


def test_an_inner_limit_cannot_extend_an_outer_one():
    assert deadline.remaining(7.0) == 7.0
    with deadline.within(1.0):
        with deadline.within(60.0):
            assert deadline.remaining() <= 1.0
    with deadline.within(0.0):
        assert deadline.expired()
    assert not deadline.expired()


def test_model_attempts_together_fit_in_the_question():
    with deadline.within(90.0):
        timeout, retries = llm_client.call_limits("nvidia", 900.0, 2)
        assert timeout * (retries + 1) <= 90.0
        assert llm_client.call_limits("ollama", 900.0, 2)[1] == 0
    assert llm_client.call_limits("nvidia", 900.0, 2) == (900.0, 2)


def test_a_reply_that_trickles_past_the_limit_is_stopped():
    chunk = SimpleNamespace(choices=[])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **_: iter([chunk]))))

    with deadline.within(0.0), pytest.raises(TimeoutError):
        llm_client.stream_answer(client, {})


def test_a_cut_off_reply_is_an_ordinary_network_failure(monkeypatch):
    @contextmanager
    def cut_off(*_a, **_k):
        raise http.client.IncompleteRead(b"half")
        yield

    monkeypatch.setattr(yahoo, "get", REAL_GET)
    monkeypatch.setattr(yahoo, "validate_url", lambda *_: (True, None))
    monkeypatch.setattr(yahoo, "safe_urlopen", cut_off)

    with pytest.raises(OSError, match="incomplete reply"):
        yahoo.get(URL, 1.0)
    assert yahoo.chart("AAPL", max_retries=1) is None


def test_a_long_retry_after_ends_the_call_instead_of_sleeping(monkeypatch):
    headers = Message()
    headers["Retry-After"] = "3600"

    def limited(*_a):
        raise urllib.error.HTTPError(URL, 429, "slow down", headers, None)

    monkeypatch.setattr(yahoo, "get", limited)
    slept: list[float] = []

    assert yahoo.get_with_retry(URL, sleep=slept.append) is None
    assert slept == []


def test_repeated_timeouts_stop_the_asking(monkeypatch):
    calls: list[str] = []

    def slow(url, _timeout):
        calls.append(url)
        raise TimeoutError

    monkeypatch.setattr(yahoo, "get", slow)
    for _ in range(6):
        yahoo.get_with_retry(URL, max_retries=1)

    assert len(calls) == yahoo._TRIP_AFTER


def test_no_request_is_made_once_the_question_is_out_of_time(monkeypatch):
    monkeypatch.setattr(yahoo, "get", lambda *_: pytest.fail("requested"))

    with deadline.within(0.0):
        assert yahoo.get_with_retry(URL) is None


def _market_tool(error):
    def read(_ctx):
        raise error

    return tools._external(read)(tools.Context(None, "AAPL", Ledger(), {}))


def test_a_broken_market_source_is_reported_to_the_agent():
    assert "unavailable" in _market_tool(KeyError("close"))


def test_a_graph_failure_inside_a_market_tool_still_raises():
    with pytest.raises(GraphError):
        _market_tool(GraphError("down"))
