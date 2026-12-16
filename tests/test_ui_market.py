"""The UI's market surface: /api/markets, the technicals and company_detail.

Yahoo is stubbed at the client (``yahoo.quote`` / ``chart`` / ...); the SSRF
and retry behaviour is ``test_yahoo``'s job.
"""

from __future__ import annotations

import http.client
import json
import threading
import unittest
from unittest.mock import patch

from sandbox_engine import yahoo
from sandbox_engine.graph_store import KnowledgeGraph
from ui.fingraph import server as ui_server


def _quote(ticker, **kw):
    return {"ticker": ticker, "price": 100.126, "change": 1.005, "pct": 1.0049,
            "currency": "USD", "exchange": "NMS", "market_state": "REGULAR", "time": 1, **kw}


class MarketsTests(unittest.TestCase):
    def setUp(self):
        ui_server._markets_cache.clear()
        self.addCleanup(ui_server._markets_cache.clear)

    def test_rows_carry_only_the_tape_fields_rounded_to_cents(self):
        with patch.object(yahoo, "quote", side_effect=lambda t, **k: _quote(t)):
            rows = ui_server.markets()

        self.assertEqual([r["ticker"] for r in rows], list(ui_server.MARKET_TICKERS))
        self.assertEqual(rows[0], {"ticker": "AAPL", "price": 100.13, "change": 1.0, "pct": 1.0})

    def test_a_symbol_yahoo_cannot_price_is_left_out(self):
        with patch.object(yahoo, "quote", side_effect=lambda t, **k: None if t == "MSFT" else _quote(t)):
            tickers = [r["ticker"] for r in ui_server.markets()]

        self.assertNotIn("MSFT", tickers)
        self.assertIn("AAPL", tickers)

    def test_batch_is_cached_for_the_ttl(self):
        with patch.object(yahoo, "quote", side_effect=lambda t, **k: _quote(t)) as q:
            ui_server.markets()
            first = q.call_count
            ui_server.markets()
        self.assertEqual(q.call_count, first)

    def test_endpoint_serves_the_batch(self):
        handler = type("H", (ui_server._NextHandler,), {"kg": object()})
        server = ui_server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with patch.object(yahoo, "quote", side_effect=lambda t, **k: _quote(t)):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            conn.request("GET", "/api/markets")
            resp = conn.getresponse()
            body = json.loads(resp.read())
            conn.close()
        self.assertEqual(resp.status, 200)
        self.assertEqual(len(body["markets"]), len(ui_server.MARKET_TICKERS))


def _chart(closes, spread=1.0):
    return {"timestamp": list(range(len(closes))),
            "indicators": {"quote": [{"close": closes, "high": [None if c is None else c + spread for c in closes],
                                      "low": [None if c is None else c - spread for c in closes], "volume": [1] * len(closes)}]}}


class TechnicalsTests(unittest.TestCase):
    compute = staticmethod(ui_server._compute_technicals)

    def test_empty_or_too_short_input_yields_nothing(self):
        self.assertEqual(self.compute({}), {})
        self.assertEqual(self.compute(_chart([])), {})
        self.assertEqual(self.compute(_chart([5.0])), {})

    def test_null_candles_are_dropped(self):
        data = _chart([1.0, None, 3.0])
        self.assertEqual(self.compute(data)["current_price"], 3.0)

    def test_sma20_of_1_to_25_is_the_mean_of_the_last_twenty(self):
        t = self.compute(_chart([float(i) for i in range(1, 26)]))
        self.assertEqual(t["sma_20"], 15.5)  # mean(6..25)
        self.assertIsNone(t["sma_50"])       # not enough history: absent, not guessed
        self.assertIsNone(t["sma_200"])
        self.assertEqual(t["price_vs_sma20"], round((25 - 15.5) / 15.5 * 100, 2))

    def test_a_steady_climb_is_fully_overbought(self):
        self.assertEqual(self.compute(_chart([float(i) for i in range(1, 30)]))["rsi_14"], 100.0)

    def test_equal_gains_and_losses_give_rsi_50(self):
        closes = [10.0 + (i % 2) for i in range(30)]  # 10, 11, 10, 11 ...
        self.assertEqual(self.compute(_chart(closes))["rsi_14"], 50.0)

    def test_flat_series_has_zero_width_bands(self):
        t = self.compute(_chart([10.0] * 30))
        self.assertEqual((t["bb_lower"], t["bb_middle"], t["bb_upper"]), (10.0, 10.0, 10.0))

    def test_bollinger_width_is_two_population_std_devs(self):
        closes = [8.0, 12.0] * 10  # mean 10, std 2
        t = self.compute(_chart(closes))
        self.assertEqual((t["bb_lower"], t["bb_upper"]), (6.0, 14.0))

    def test_atr_is_the_average_true_range(self):
        t = self.compute(_chart([10.0] * 30, spread=1.0))  # high-low = 2 every day
        self.assertEqual(t["atr_14"], 2.0)

    def test_macd_is_positive_in_an_uptrend(self):
        t = self.compute(_chart([float(i) for i in range(1, 61)]))
        self.assertGreater(t["macd"], 0)
        self.assertIsNotNone(t["macd_signal"])

    def test_macd_needs_thirty_four_closes(self):
        self.assertIsNone(self.compute(_chart([float(i) for i in range(1, 30)]))["macd"])


class CompanyDetailTests(unittest.TestCase):
    def setUp(self):
        for cache in (ui_server._company_detail_cache, ui_server._company_quote_cache):
            cache.clear()
            self.addCleanup(cache.clear)
        patches = [
            patch.object(yahoo, "quote", side_effect=lambda t, **k: _quote(t)),
            patch.object(yahoo, "quote_summary", return_value={"assetProfile": {"sector": "Tech"}}),
            patch.object(yahoo, "chart", return_value=_chart([float(i) for i in range(1, 30)])),
            patch.object(yahoo, "news", return_value=[]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_filings_come_from_the_graph_that_was_passed_in(self):
        class Graph:
            def execute(self, cypher, params=None):
                return [["10-K", 2024, "FY", "2024-09-28"]]

        detail = ui_server.company_detail("AAPL", kg=Graph())

        self.assertEqual(detail["graph_info"]["in_graph"], True)
        self.assertEqual(detail["graph_info"]["filings"][0]["form"], "10-K")
        self.assertEqual(detail["fundamentals"]["sector"], "Tech")
        self.assertEqual(detail["quote"]["price"], 100.13)
        self.assertEqual(detail["technicals"]["current_price"], 29.0)

    def test_it_never_opens_a_second_graph_handle(self):
        with patch.object(KnowledgeGraph, "__init__", side_effect=AssertionError("second handle")):
            detail = ui_server.company_detail("AAPL", kg=None)
        self.assertEqual(detail["graph_info"], {"in_graph": False})

    def test_a_graph_that_cannot_answer_says_so(self):
        class Broken:
            def execute(self, *_a, **_k):
                raise RuntimeError("boom")

        info = ui_server.company_detail("AAPL", kg=Broken())["graph_info"]
        self.assertEqual(info, {"in_graph": False, "error": "The knowledge graph could not be read."})


if __name__ == "__main__":
    unittest.main()
