"""Tests never reach the network.

SEC, Yahoo Finance and EDGAR are reached through two low-level helpers (``sec_http.sec_get``,
``company_profile._yahoo_get``); both are turned into an unreachable service here, so code that asks for a live figure
degrades the way it does in an outage (``None`` / an empty answer) instead of
making a test slow or dependent on today's data. A test that wants data passes
its own fetcher or patches the helper itself.
"""

import pytest


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def offline(*_args, **_kwargs):
        raise OSError("network disabled in tests")

    monkeypatch.setattr("sandbox_engine.sec_http.sec_get", offline)
    monkeypatch.setattr("sandbox_engine.company_profile._yahoo_get", offline)
    yield
