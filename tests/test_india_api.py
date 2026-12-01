"""/api/india/* on the FinGraph server: the thin adapter over india_graph.

Runs the real ``_NextHandler`` on an ephemeral port. Sources, the directory
download and the resolver are all in-process fakes, so nothing touches the
network.
"""

from __future__ import annotations

import http.client
import json
import logging
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

from india_graph.config import IndiaConfig
from india_graph.directory import CompanyDirectory
from india_graph.orchestrator import IndiaOrchestrator
from india_graph.provenance import SUPPORTED
from india_graph.records import Announcement, BoardMeeting, CompanyRef, SourceResult
from india_graph.resolver import TickerCINResolver
from india_graph.service import IndiaService
from india_graph.session import SessionManager
from ui.fingraph import india_api
from ui.fingraph import server as ui_server

CIN = "L17110MH1973PLC019786"
ISIN = "INE002A01018"

EQUITY_CSV = (
    "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
    f"RELIANCE,Reliance Industries Limited,EQ,29-NOV-1995,10,1,{ISIN},10\n"
    "RELINFRA,Reliance Infrastructure Limited,EQ,01-JAN-2000,10,1,INE036A01016,10\n"
    "TCS,Tata Consultancy Services Limited,EQ,25-AUG-2004,1,1,INE467B01029,1\n"
    "NOCIN,No Cin Holdings Limited,EQ,01-JAN-2010,10,1,INE999Z01011,10\n"
)


class FakeSource:
    def __init__(self, name, records=()):
        self.name = name
        self.records = list(records)
        self.seen: list[CompanyRef] = []

    def fetch(self, company: CompanyRef) -> SourceResult:
        self.seen.append(company)
        return SourceResult(source=self.name, records=list(self.records))


NSE = FakeSource("NSE", [
    BoardMeeting(meeting_date="2026-10-17", purpose="Financial Results",
                 description="To consider and approve the unaudited financial results for Q2",
                 source="NSE"),
    Announcement(title="Outcome of Board Meeting", date="2026-10-17",
                 category="Outcome of Board Meeting", source="NSE"),
])


class _Graph:
    def stats(self):
        return {"nodes": 0, "edges": 0}


class IndiaApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        config = IndiaConfig(resolver_cache_path=tmp / "resolver.json")
        resolver = TickerCINResolver(config)
        resolver.register("RELIANCE", CIN, isin=ISIN)
        directory = CompanyDirectory(
            path=tmp / "directory.json", config=config,
            fetch=lambda url: (200, EQUITY_CSV.encode()),
        )
        cls.sources = [NSE]
        cls.service = IndiaService(
            config=config, resolver=resolver, directory=directory,
            sessions=SessionManager(config),
            orchestrator_factory=lambda: IndiaOrchestrator(
                config=config, resolver=resolver, sources=cls.sources,
                document_ingester=None,
            ),
        )
        india_api.set_service(cls.service)
        handler = type("H", (ui_server._NextHandler,), {"kg": _Graph()})
        cls.server = ui_server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.service.stop()
        india_api.set_service(None)
        cls.tmp.cleanup()

    def setUp(self):
        self.sources[:] = [NSE]

    # -- helpers ------------------------------------------------------------

    def call(self, method, path, body=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
            headers = {"Content-Type": "application/json"} if data is not None else {}
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            text = resp.read()
            try:
                payload = json.loads(text or b"null")
            except json.JSONDecodeError:
                payload = text.decode("utf-8", "replace")
            return resp.status, payload, dict(resp.getheaders())
        finally:
            conn.close()

    def new_session(self):
        status, body, _ = self.call("POST", "/api/india/session")
        self.assertEqual(status, 200, body)
        return body["session_id"]

    def bound_session(self, symbol="RELIANCE"):
        sid = self.new_session()
        status, body, _ = self.call("POST", f"/api/india/session/{sid}/bind", {"symbol": symbol})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"], body)
        return sid, body

    # -- search -------------------------------------------------------------

    def test_search_ranks_exact_symbol_then_prefix_then_name(self):
        status, body, _ = self.call("GET", "/api/india/companies/search?q=reli")
        self.assertEqual(status, 200, body)
        self.assertEqual([r["symbol"] for r in body["results"]], ["RELIANCE", "RELINFRA"])
        status, body, _ = self.call("GET", "/api/india/companies/search?q=RELIANCE")
        self.assertEqual(body["results"][0],
                         {"symbol": "RELIANCE", "name": "Reliance Industries Limited",
                          "isin": ISIN, "exchange": "NSE"})

    def test_search_matches_isin_and_name_substring(self):
        _, body, _ = self.call("GET", f"/api/india/companies/search?q={ISIN}")
        self.assertEqual(body["results"][0]["symbol"], "RELIANCE")
        _, body, _ = self.call("GET", "/api/india/companies/search?q=" + quote("consultancy"))
        self.assertEqual([r["symbol"] for r in body["results"]], ["TCS"])

    def test_search_limit_is_capped_and_validated(self):
        _, body, _ = self.call("GET", "/api/india/companies/search?q=L&limit=1")
        self.assertEqual(len(body["results"]), 1)
        _, body, _ = self.call("GET", "/api/india/companies/search?q=L&limit=9999")
        self.assertLessEqual(len(body["results"]), india_api.SEARCH_LIMIT)
        for bad in ("", "?q=", "?q=A&limit=abc", "?q=" + "A" * 201):
            status, body, _ = self.call("GET", f"/api/india/companies/search{bad}")
            self.assertEqual(status, 400, bad)
            self.assertNotIn("Traceback", json.dumps(body))

    # -- sessions -----------------------------------------------------------

    def test_create_session_returns_opaque_id(self):
        self.assertRegex(self.new_session(), r"^[0-9a-f]{32}$")

    def test_bind_resolves_cin_and_reports_identity(self):
        sid, body = self.bound_session("reliance")
        self.assertEqual(body["canonical_key"], CIN)
        self.assertEqual(body["cin"], CIN)
        self.assertFalse(body["cin_unresolved"])
        self.assertFalse(body["fixture"])
        self.assertEqual(body["company_name"], "Reliance Industries Limited")
        self.assertEqual(body["identity"], {"cin": CIN, "nse_symbol": "RELIANCE", "bse_code": "",
                                            "isin": ISIN, "cin_unresolved": False})
        self.assertEqual(NSE.seen[-1].symbol, "RELIANCE")

    def test_bind_by_isin(self):
        _, body = self.bound_session(ISIN)
        self.assertEqual(body["cin"], CIN)
        self.assertEqual(body["identity"]["nse_symbol"], "RELIANCE")

    def test_unresolved_cin_is_never_guessed(self):
        sid = self.new_session()
        status, body, _ = self.call("POST", f"/api/india/session/{sid}/bind", {"symbol": "NOCIN"})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["ok"])
        self.assertTrue(body["cin_unresolved"])
        self.assertIsNone(body["cin"])
        self.assertEqual(body["canonical_key"], "ISIN:INE999Z01011")
        # Still unbound: asking is refused.
        status, _, _ = self.call("POST", f"/api/india/session/{sid}/ask", {"question": "Revenue?"})
        self.assertEqual(status, 409)

    def test_bind_falls_back_to_fixture_and_flags_it(self):
        self.sources[:] = [FakeSource("NSE")]  # live sources return nothing
        _, body = self.bound_session("RELIANCE")
        self.assertTrue(body["fixture"])

    def test_bind_validates_input(self):
        sid = self.new_session()
        path = f"/api/india/session/{sid}/bind"
        for payload in ({}, {"symbol": ""}, {"symbol": 42}, {"symbol": "rm -rf /"},
                        {"symbol": "<script>"}, {"symbol": "A" * 21}):
            status, body, _ = self.call("POST", path, payload)
            self.assertEqual(status, 400, payload)
            self.assertNotIn("Traceback", json.dumps(body))
        self.assertEqual(self.call("POST", path, raw=b"{not json")[0], 400)
        self.assertEqual(self.call("POST", path, raw=b"[1]")[0], 400)
        self.assertEqual(self.call("POST", path, raw=b"x" * 5000)[0], 400)
        self.assertEqual(self.call("POST", path)[0], 400)

    def test_unknown_or_malformed_session_is_404(self):
        for sid in ("0" * 32, "nonexistent", "..%2F..%2Fetc"):
            status, _, _ = self.call("POST", f"/api/india/session/{sid}/bind", {"symbol": "RELIANCE"})
            self.assertEqual(status, 404, sid)
            self.assertEqual(self.call("GET", f"/api/india/session/{sid}/graph")[0], 404)

    def test_ask_returns_graded_answer(self):
        sid, _ = self.bound_session()
        status, body, _ = self.call("POST", f"/api/india/session/{sid}/ask",
                                    {"question": "When is the board meeting?"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["verdict"], SUPPORTED, body)
        self.assertIn("2026-10-17", body["answer"])
        self.assertTrue(body["citations"])
        self.assertTrue(all(e["provenance"] for e in body["evidence"]))

    def test_ask_validates_question(self):
        sid, _ = self.bound_session()
        path = f"/api/india/session/{sid}/ask"
        for payload in ({}, {"question": "   "}, {"question": ["x"]},
                        {"question": "x" * (india_api.MAX_QUESTION_CHARS + 1)}):
            self.assertEqual(self.call("POST", path, payload)[0], 400, payload)
        self.assertEqual(self.call("POST", path, {"question": "x" * india_api.MAX_QUESTION_CHARS})[0], 200)

    def test_ask_before_bind_is_409(self):
        sid = self.new_session()
        status, _, _ = self.call("POST", f"/api/india/session/{sid}/ask", {"question": "Revenue?"})
        self.assertEqual(status, 409)
        self.assertEqual(self.call("GET", f"/api/india/session/{sid}/graph")[0], 409)

    def test_graph_is_scoped_to_the_bound_company(self):
        sid, _ = self.bound_session()
        status, body, _ = self.call("GET", f"/api/india/session/{sid}/graph")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["cin"], CIN)
        self.assertTrue(body["nodes"] and body["edges"])
        self.assertEqual({n.get("cin") for n in body["nodes"]}, {CIN})

    def test_delete_destroys_session(self):
        sid, _ = self.bound_session()
        status, body, _ = self.call("DELETE", f"/api/india/session/{sid}")
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertEqual(self.call("GET", f"/api/india/session/{sid}/graph")[0], 404)
        self.assertEqual(self.call("DELETE", f"/api/india/session/{sid}")[0], 404)

    def test_wrong_method_and_unknown_route(self):
        sid = self.new_session()
        self.assertEqual(self.call("GET", f"/api/india/session/{sid}/ask")[0], 405)
        self.assertEqual(self.call("GET", "/api/india/session")[0], 405)
        self.assertEqual(self.call("GET", "/api/india/nope")[0], 404)

    # -- limits, errors, logging --------------------------------------------

    def test_builds_beyond_the_ceiling_are_refused_with_503(self):
        sid = self.new_session()
        original = india_api._slots
        india_api._slots = threading.BoundedSemaphore(1)
        india_api._slots.acquire()
        try:
            status, body, headers = self.call("POST", f"/api/india/session/{sid}/bind",
                                              {"symbol": "RELIANCE"})
        finally:
            india_api._slots = original
        self.assertEqual(status, 503)
        self.assertEqual(body["limit"], "india_max_concurrent")
        self.assertIn("Retry-After", headers)

    def test_internal_error_has_no_stack_trace(self):
        sid = self.new_session()
        original = self.service._orchestrator_factory
        self.service._orchestrator_factory = lambda: (_ for _ in ()).throw(RuntimeError("secret internals"))
        try:
            with self.assertLogs("fingraph_ui.india", level="ERROR"):
                status, body, _ = self.call("POST", f"/api/india/session/{sid}/bind",
                                            {"symbol": "RELIANCE"})
        finally:
            self.service._orchestrator_factory = original
        self.assertEqual((status, body), (500, {"error": "internal error"}))

    def test_logs_carry_no_session_id_or_question(self):
        sid, _ = self.bound_session()
        question = "What did the board decide about the secret plan?"
        root = logging.getLogger("fingraph_ui")
        with self.assertLogs(root, level="DEBUG") as captured:
            self.call("POST", f"/api/india/session/{sid}/ask", {"question": question})
            self.call("GET", f"/api/india/session/{sid}/graph")
        text = "\n".join(captured.output)
        self.assertIn("/api/india/session/<redacted>/", text)
        self.assertNotIn(sid, text)
        self.assertNotIn("secret plan", text)

    def test_us_delete_is_unchanged(self):
        status, _, _ = self.call("DELETE", "/api/companies")
        self.assertEqual(status, 501)


if __name__ == "__main__":
    unittest.main()
