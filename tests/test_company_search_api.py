"""GET /api/companies/search: ranked SEC companies with catalog status."""

import http.client
import json
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from ui.fingraph import server as ui_server

FIXTURES = Path(__file__).parent / "fixtures"


class _Graph:
    """A graph holding AAPL only."""

    def __init__(self):
        self.queries = 0

    def stats(self):
        return {"nodes": 0, "edges": 0}

    def has_company(self, ticker):
        return ticker == "AAPL"

    def execute(self, cypher, params=None):
        self.queries += 1
        if "RETURN c.ticker" in cypher:
            return [["AAPL"]]
        return []


class _Queue:
    """Background ingest queue with TSLA mid-ingestion."""

    def is_in_flight(self, ticker):
        return ticker == "TSLA"


class CompanySearchApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        index = CompanyIndex.from_sec_payload(
            json.loads((FIXTURES / "company_tickers_sample.json").read_text()))
        none_feed = (FIXTURES / "edgar_company_none.atom").read_bytes()
        set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda name: none_feed))
        cls.graph = _Graph()
        handler = type("H", (ui_server._NextHandler,), {"kg": cls.graph, "background": _Queue()})
        cls.server = ui_server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        set_default_resolver(None)

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"null")
        finally:
            conn.close()

    def search(self, q, extra=""):
        status, body = self.get(f"/api/companies/search?q={quote(q)}{extra}")
        self.assertEqual(status, 200, body)
        return body["results"]

    def test_results_carry_catalog_status(self):
        results = self.search("Apple")

        self.assertEqual(
            [(r["ticker"], r["name"], r["status"]) for r in results],
            [("AAPL", "Apple Inc.", "ready"),
             ("APLE", "Apple Hospitality REIT, Inc.", "not_loaded")],
        )
        self.assertEqual(results[0]["cik"], "0000320193")
        self.assertEqual(results[0]["kind"], "listed")

    def test_company_mid_ingestion_is_building(self):
        results = self.search("TSLA")

        self.assertEqual((results[0]["ticker"], results[0]["status"], results[0]["match"]),
                         ("TSLA", "building", "ticker"))

    def test_limit_is_honoured_and_capped_at_ten(self):
        self.assertEqual(len(self.search("a", "&limit=2")), 2)
        status, body = self.get("/api/companies/search?q=a&limit=500")
        self.assertEqual(status, 200)
        self.assertLessEqual(len(body["results"]), 10)

    def test_company_sec_has_never_heard_of_is_private_unlisted(self):
        results = self.search("Zzqx Robotics")

        self.assertEqual(results, [{
            "ticker": None, "name": "Zzqx Robotics", "cik": None,
            "kind": "private_unlisted", "match": "unlisted", "score": 0.0,
            "status": "not_loaded",
        }])

    def test_missing_query_is_a_400(self):
        status, _ = self.get("/api/companies/search?q=%20")
        self.assertEqual(status, 400)

    def test_overlong_query_is_a_400(self):
        status, _ = self.get("/api/companies/search?q=" + "a" * 201)
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
