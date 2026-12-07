"""Graph inspection: node counts, edge counts, indexes and indexed tickers."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import ladybug as lb

from sandbox_engine.__main__ import main
from sandbox_engine.graph_store import KnowledgeGraph
from sandbox_engine.status import format_status, graph_status
from tests.support.graph_fixture import load, make_result, stage
from ui.fingraph import server as ui_server


class GraphStatusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.path = root / "g.lbug"
        load(cls.path, stage(root, make_result("AAPL", "0000320193"),
                             make_result("MSFT", "0000789019")))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def status(self) -> dict:
        db = lb.Database(str(self.path), read_only=True)
        try:
            conn = lb.Connection(db)
            from sandbox_engine.indexes import load_extensions
            load_extensions(conn)
            return graph_status(lambda q: conn.execute(q).get_all())
        finally:
            db.close()

    def test_node_and_edge_counts_come_from_the_engine(self) -> None:
        status = self.status()
        self.assertEqual(status["schema"], "canonical")
        self.assertEqual(status["nodes"]["Company"], 2)
        self.assertEqual(status["nodes"]["MetricFact"], 4)
        self.assertEqual(status["nodes"]["NarrativeChunk"], 4)
        self.assertEqual(status["edges"]["SUBMITTED"], 2)
        # one statement-line label link plus an XBRL topic link per issuer
        self.assertEqual(status["edges"]["EXPLAINED_BY"], 3)
        self.assertEqual(status["totals"], {"nodes": sum(status["nodes"].values()),
                                            "edges": sum(status["edges"].values())})

    def test_indexed_tickers_list_each_issuer_with_its_own_counts(self) -> None:
        by_ticker = {t["ticker"]: t for t in self.status()["tickers"]}
        self.assertEqual(sorted(by_ticker), ["AAPL", "MSFT"])
        self.assertEqual(by_ticker["AAPL"]["filings"], 1)
        self.assertEqual(by_ticker["AAPL"]["chunks"], 2)
        self.assertEqual(by_ticker["AAPL"]["metric_facts"], 2)
        self.assertTrue(by_ticker["AAPL"]["indexed"])

    def test_index_state_is_reported(self) -> None:
        self.assertEqual(self.status()["indexes"], {"bm25": True, "hnsw": True})

    def test_text_output_names_tickers_and_counts(self) -> None:
        text = format_status(self.status(), "g.lbug")
        for needle in ("canonical", "Company", "NarrativeChunk", "EXPLAINED_BY", "AAPL", "MSFT", "HNSW"):
            self.assertIn(needle, text)

    def test_cli_inspect_prints_json(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["inspect", "--db", str(self.path), "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["nodes"]["Company"], 2)

    def test_cli_inspect_on_a_missing_database_fails_clearly(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(["inspect", "--db", str(self.path.with_name("nope.lbug"))])
        self.assertEqual(code, 2)
        self.assertIn("--reset", err.getvalue())


class StatusEndpointTest(unittest.TestCase):
    def test_api_status_serves_the_same_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "g.lbug"
            load(path, stage(root, make_result("AAPL", "0000320193")))
            kg = KnowledgeGraph(path, read_only=True)
            self.addCleanup(kg.close)
            handler = type("H", (ui_server._NextHandler,), {"kg": kg})
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
            conn.request("GET", "/api/status")
            res = conn.getresponse()
            body = json.loads(res.read())
            self.assertEqual(res.status, 200)
            self.assertEqual(body["nodes"]["Company"], 1)
            self.assertEqual([t["ticker"] for t in body["tickers"]], ["AAPL"])


if __name__ == "__main__":
    unittest.main()
