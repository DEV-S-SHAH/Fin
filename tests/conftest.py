"""Tests never reach the network.

SEC, Yahoo Finance and EDGAR are reached through two low-level helpers (``sec_http.sec_get``,
``yahoo.get``); both are turned into an unreachable service here, so code that asks for a live figure
degrades the way it does in an outage (``None`` / an empty answer) instead of
making a test slow or dependent on today's data. A test that wants data passes
its own fetcher or patches the helper itself.
"""

import os

import pytest

# Tests never open the developer's HydraDB: with no file there is simply no graph.
os.environ.setdefault("FINGRAPH_GRAPH_FILE", "/nonexistent/fingraph-test-graph.db")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def offline(*_args, **_kwargs):
        raise OSError("network disabled in tests")

    monkeypatch.setattr("sandbox_engine.sec_http.sec_get", offline)
    monkeypatch.setattr("sandbox_engine.yahoo.get", offline)
    from sandbox_engine import yahoo
    yahoo.reset_breaker()
    # The Tier-1 budgeted GET (SEC Company Facts for a cold start) is the third door to the network.
    monkeypatch.setattr("sandbox_engine.tier1_fetch.SECRuntimeFetcher.get_budgeted", offline)
    from sandbox_engine import coldstart_overlay
    monkeypatch.setattr(coldstart_overlay, "_DEFAULT", None)
    # A remembered answer from one test must never answer another.
    from sandbox_engine import answer_cache
    answer_cache.clear()
    yield
