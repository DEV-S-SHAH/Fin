"""The one Yahoo Finance client: SSRF allow-list, retry policy, endpoint parsing.

The network boundary is ``yahoo.safe_urlopen``; everything above it is real.
"""

from __future__ import annotations

import io
import json
import socket
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

from sandbox_engine import yahoo

# conftest blacks out ``yahoo.get`` for every test; this module tests it, and
# its network edge is ``safe_urlopen``, which each test scripts.
_REAL_GET = yahoo.get


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _ok(payload) -> _Resp:
    return _Resp(json.dumps(payload).encode())


def _http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    hdrs = Message()
    if retry_after is not None:
        hdrs["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://query1.finance.yahoo.com/x", code, "err", hdrs, None)


class _Net(unittest.TestCase):
    """Script ``safe_urlopen``: each call pops the next outcome."""

    def script(self, *outcomes):
        queue = list(outcomes)
        self.calls: list[tuple[str, dict]] = []

        def fake(url, timeout=30.0, config=None, headers=None):
            self.calls.append((url, dict(headers or {})))
            out = queue.pop(0)
            if isinstance(out, BaseException):
                raise out
            return out

        for patcher in (patch.object(yahoo, "safe_urlopen", fake), patch.object(yahoo, "get", _REAL_GET)):
            patcher.start()
            self.addCleanup(patcher.stop)
        # No DNS in tests: an allow-listed host resolves to nothing private.
        res = patch("sandbox_engine.ssrf._resolve_host", return_value=[])
        res.start()
        self.addCleanup(res.stop)
        self.sleeps: list[float] = []


class SsrfTests(_Net):
    def test_host_outside_the_allow_list_is_refused_before_any_request(self):
        self.script()
        with self.assertRaises(yahoo.YahooBlocked):
            yahoo.get("http://169.254.169.254/latest/meta-data", 1.0)
        self.assertEqual(self.calls, [])

    def test_blocked_url_is_never_retried(self):
        self.script()
        body = yahoo.get_with_retry("https://evil.example.com/x", sleep=self.sleeps.append)
        self.assertIsNone(body)
        self.assertEqual((self.calls, self.sleeps), ([], []))

    def test_every_endpoint_goes_through_the_check(self):
        self.script()
        with patch.object(yahoo, "_CHART", "http://localhost:9/{ticker}"):
            self.assertIsNone(yahoo.quote("AAPL"))
        self.assertEqual(self.calls, [])

    def test_request_does_not_pose_as_a_browser(self):
        self.script(_ok({}))
        yahoo.get("https://query1.finance.yahoo.com/x", 1.0)
        ua = self.calls[0][1]["User-Agent"]
        self.assertIn("FinGraph", ua)
        self.assertNotIn("Chrome", ua)


class RetryTests(_Net):
    URL = "https://query1.finance.yahoo.com/v8/finance/chart/AAPL"

    def run_retry(self, **kw):
        return yahoo.get_with_retry(self.URL, sleep=self.sleeps.append, **kw)

    def test_429_waits_at_least_retry_after_then_succeeds(self):
        self.script(_http_error(429, "7"), _ok({"a": 1}))
        body = self.run_retry()
        self.assertEqual(json.loads(body), {"a": 1})
        self.assertEqual(len(self.calls), 2)
        self.assertGreaterEqual(self.sleeps[0], 7.0)

    def test_unparseable_retry_after_falls_back_to_backoff(self):
        self.script(_http_error(429, "Wed, 21 Oct"), _ok({}))
        self.run_retry()
        self.assertGreaterEqual(self.sleeps[0], 1.0)

    def test_backoff_doubles_between_5xx_attempts(self):
        self.script(_http_error(503), _http_error(502), _ok({}))
        self.run_retry()
        self.assertEqual(len(self.sleeps), 2)
        self.assertGreaterEqual(self.sleeps[0], 1.0)
        self.assertLess(self.sleeps[0], 1.6)
        self.assertGreaterEqual(self.sleeps[1], 2.0)

    def test_gives_up_after_max_retries_without_a_final_sleep(self):
        self.script(_http_error(503), _http_error(503), _http_error(503))
        self.assertIsNone(self.run_retry(max_retries=3))
        self.assertEqual((len(self.calls), len(self.sleeps)), (3, 2))

    def test_client_error_is_not_retried(self):
        self.script(_http_error(404))
        self.assertIsNone(self.run_retry())
        self.assertEqual((len(self.calls), self.sleeps), (1, []))

    def test_timeout_and_connection_errors_are_retried(self):
        self.script(socket.timeout("slow"), urllib.error.URLError(ConnectionRefusedError()), _ok({"ok": 1}))
        self.assertEqual(json.loads(self.run_retry()), {"ok": 1})
        self.assertEqual(len(self.calls), 3)

    def test_single_attempt_mode_never_sleeps(self):
        self.script(_http_error(429, "30"))
        self.assertIsNone(self.run_retry(max_retries=1))
        self.assertEqual(self.sleeps, [])

    def test_outcomes_are_counted(self):
        self.script(_http_error(503), _ok({}))
        with patch.object(yahoo, "record_yahoo_fetch") as fetch, patch.object(yahoo, "record_retry") as retry:
            self.run_retry()
        self.assertEqual([c.kwargs.get("success", c.args[:1]) for c in fetch.call_args_list], [False, True])
        retry.assert_called_once_with("yahoo_finance", 1)


_CHART_PAYLOAD = {"chart": {"result": [{"meta": {
    "regularMarketPrice": 110.456, "chartPreviousClose": 100.0, "currency": "USD",
    "exchangeName": "NMS", "marketState": "REGULAR", "regularMarketTime": 1700000000},
    "timestamp": [1, 2]}]}}


class EndpointTests(_Net):
    def test_quote_computes_change_from_previous_close(self):
        self.script(_ok(_CHART_PAYLOAD))
        q = yahoo.quote("AAPL")
        self.assertEqual(q["price"], 110.456)
        self.assertAlmostEqual(q["change"], 10.456)
        self.assertAlmostEqual(q["pct"], 10.456)
        self.assertEqual((q["currency"], q["exchange"], q["market_state"], q["time"]),
                         ("USD", "NMS", "REGULAR", 1700000000))
        self.assertIn("/chart/AAPL?", self.calls[0][0])

    def test_quote_is_always_a_single_attempt(self):
        self.script(_http_error(503))
        self.assertIsNone(yahoo.quote("AAPL", sleep=self.sleeps.append))
        self.assertEqual((len(self.calls), self.sleeps), (1, []))

    def test_quote_without_a_price_is_none(self):
        self.script(_ok({"chart": {"result": [{"meta": {}}]}}))
        self.assertIsNone(yahoo.quote("AAPL"))

    def test_quote_without_a_result_is_none(self):
        self.script(_ok({"chart": {"result": None}}))
        self.assertIsNone(yahoo.quote("AAPL"))

    def test_quote_swallows_a_network_failure(self):
        self.script(OSError("down"))
        self.assertIsNone(yahoo.quote("AAPL"))

    def test_ticker_is_quoted_into_the_path(self):
        self.script(_ok({"chart": {"result": None}}))
        yahoo.quote("A/../B?x=1")
        self.assertNotIn("/../", self.calls[0][0])

    def test_chart_returns_the_first_result(self):
        self.script(_ok(_CHART_PAYLOAD))
        self.assertEqual(yahoo.chart("AAPL", "1mo", "1d", sleep=lambda s: None)["timestamp"], [1, 2])
        self.assertIn("range=1mo", self.calls[0][0])

    def test_quote_summary_returns_the_first_result(self):
        self.script(_ok({"quoteSummary": {"result": [{"summaryDetail": {}}]}}))
        self.assertEqual(yahoo.quote_summary("AAPL", sleep=lambda s: None), {"summaryDetail": {}})

    def test_news_is_normalised_and_capped_at_eight(self):
        items = [{"title": f"t{i}", "publisher": "p", "link": "l", "uuid": str(i),
                  "providerPublishTime": i,
                  "thumbnail": {"resolutions": [{"url": "u"}]}} for i in range(12)]
        self.script(_ok({"news": items}))
        out = yahoo.news("AAPL", sleep=lambda s: None)
        self.assertEqual(len(out), 8)
        self.assertEqual(out[0], {"title": "t0", "publisher": "p", "link": "l", "thumbnail": "u",
                                  "provider_publish_time": 0, "uuid": "0", "related_tickers": []})

    def test_failures_degrade_to_empty(self):
        self.script(_http_error(404), _http_error(404), _http_error(404))
        self.assertIsNone(yahoo.chart("AAPL", sleep=lambda s: None))
        self.assertIsNone(yahoo.quote_summary("AAPL", sleep=lambda s: None))
        self.assertEqual(yahoo.news("AAPL", sleep=lambda s: None), [])


if __name__ == "__main__":
    unittest.main()
