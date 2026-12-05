"""``sec_get_with_backoff``: compliant User-Agent, SSRF-checked, exponential backoff with jitter."""

from __future__ import annotations

import email.message
import urllib.error

import pytest

from sandbox_engine import sec_http

URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json"


@pytest.fixture(autouse=True)
def compliant(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Acme Research ops@acme.io")


def http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(URL, code, "x", headers, None)


def scripted(monkeypatch, *outcomes):
    calls = []

    def fake(url, timeout):
        calls.append(url)
        out = outcomes[len(calls) - 1]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(sec_http, "sec_get", fake)
    return calls


@pytest.mark.parametrize("value", ["", "FinancialGraphRAG contact@domain.com", "ops@acme.io",
                                   "Acme Research", "Acme me@example.com"])
def test_a_missing_or_placeholder_user_agent_is_refused(monkeypatch, value):
    monkeypatch.setenv("SEC_USER_AGENT", value)
    calls = scripted(monkeypatch, b"{}")
    with pytest.raises(sec_http.SecUserAgentError):
        sec_http.sec_get_with_backoff(URL)
    assert calls == []  # refused before any request


def test_a_named_contact_is_accepted():
    assert sec_http.compliant_user_agent() == "Acme Research ops@acme.io"


def test_a_429_is_retried_with_exponential_jittered_waits(monkeypatch):
    calls = scripted(monkeypatch, http_error(429), http_error(503), b"ok")
    waits: list[float] = []
    assert sec_http.sec_get_with_backoff(URL, sleep=waits.append, rng=lambda: 0.0, base_delay=1.0) == b"ok"
    assert len(calls) == 3
    assert waits == [0.5, 1.0]  # base * 2**attempt * (0.5 + rng/2)


def test_jitter_stays_within_half_to_full_of_the_exponential_step(monkeypatch):
    scripted(monkeypatch, http_error(500), http_error(500), b"ok")
    waits: list[float] = []
    sec_http.sec_get_with_backoff(URL, sleep=waits.append, rng=lambda: 0.999, base_delay=2.0)
    assert 1.9 < waits[0] <= 2.0 and 3.9 < waits[1] <= 4.0


def test_retry_after_is_a_floor_and_max_delay_a_ceiling(monkeypatch):
    scripted(monkeypatch, http_error(429, "7"), http_error(429, "999"), b"ok")
    waits: list[float] = []
    sec_http.sec_get_with_backoff(URL, sleep=waits.append, rng=lambda: 0.0, max_delay=30.0)
    assert waits == [7.0, 30.0]


def test_a_client_error_is_final(monkeypatch):
    calls = scripted(monkeypatch, http_error(404), b"never")
    with pytest.raises(urllib.error.HTTPError):
        sec_http.sec_get_with_backoff(URL, sleep=lambda s: None)
    assert len(calls) == 1


def test_an_ssrf_refusal_is_not_retried(monkeypatch):
    calls = scripted(monkeypatch, ValueError("SSRF validation failed"), b"never")
    with pytest.raises(ValueError):
        sec_http.sec_get_with_backoff(URL, sleep=lambda s: None)
    assert len(calls) == 1


def test_it_gives_up_after_max_attempts_and_raises_the_last_error(monkeypatch):
    calls = scripted(monkeypatch, *[http_error(503)] * 3)
    waits: list[float] = []
    with pytest.raises(urllib.error.HTTPError):
        sec_http.sec_get_with_backoff(URL, max_attempts=3, sleep=waits.append, rng=lambda: 0.0)
    assert len(calls) == 3 and len(waits) == 2


def test_network_errors_are_retried(monkeypatch):
    calls = scripted(monkeypatch, TimeoutError("slow"), b"ok")
    assert sec_http.sec_get_with_backoff(URL, sleep=lambda s: None) == b"ok"
    assert len(calls) == 2


def test_the_request_goes_through_the_ssrf_allow_list():
    from sandbox_engine.ssrf import DEFAULT_CONFIG, validate_url

    assert validate_url(URL, DEFAULT_CONFIG)[0]
    assert not validate_url("https://evil.example.com/api/xbrl/companyfacts/CIK0000320193.json", DEFAULT_CONFIG)[0]
