"""Transport-level behaviour of the query server.

The question box showed ``Failed to fetch`` and nothing else. That string is
the browser's, not the server's: it means ``fetch`` rejected, so the request
never produced a status, a body, or a message. Two very different faults look
identical from there -- the server is not running, or the server raised and
``socketserver`` closed the socket without answering -- and they need opposite
fixes.

These tests pin the half the server controls: an internal error must arrive as
a JSON body the UI can display, never as a dropped connection.
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from sandbox_engine import provenance, query_ui

try:  # openai 3.x moved its transport to httpx2; accept either
    import httpx2 as httpx
except ImportError:  # pragma: no cover - older SDKs
    import httpx


class _StubGraph:
    """Stands in for KnowledgeGraph; every route here is overridden anyway."""

    def stats(self):
        return {"nodes": 0, "edges": 0}

    def has_company(self, ticker: str) -> bool:
        return ticker.upper() in ("AAPL", "MSFT")

    def execute(self, cypher: str, params: dict | None = None) -> list:
        return []


#: A just-listed issuer: a final prospectus on file, no annual report yet.
_PROSPECTUS = (
    "<html><body>"
    "<table><tr><td>PROSPECTUS SUMMARY</td><td>5</td></tr></table>"
    "<h2>PROSPECTUS SUMMARY</h2>"
    "<p>Anthropic is an AI safety and research company that builds Claude.</p>"
    "<h2>RISK FACTORS</h2>"
    "</body></html>"
)
_PROSPECTUS_META = {
    "ticker": "ANT", "cik": "0002130357", "form": "424B4",
    "accession_number": "0001628280-26-074944",
    "url": "https://www.sec.gov/Archives/edgar/data/2130357/000162828026074944/anthropicpbc-424b4.htm",
}


def _no_annual_report(*_args, **_kwargs):
    from sandbox_engine.tier1_fetch import FilingNotFoundError

    raise FilingNotFoundError("No filing with form '10-K' found in recent submissions for ANT")


class AskTransportTests(unittest.TestCase):
    """POST /api/ask must answer, whatever happens inside."""

    @classmethod
    def setUpClass(cls):
        cls.saved_ask = query_ui.ask_rag
        handler = type("H", (query_ui._Handler,), {"kg": _StubGraph()})
        # Port 0 lets the OS pick a free port, so the suite never collides with
        # a server the developer already has on 9000.
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        query_ui.ask_rag = cls.saved_ask
        cls.server.shutdown()
        cls.server.server_close()

    def _post_ask(self, question="net sales?"):
        """Return ``(status, body)`` for any answered response.

        ``urlopen`` raises ``HTTPError`` for a 4xx/5xx, but that is still an
        answer: a status line and a body arrived. The failure this module is
        about is the absence of any response at all, which surfaces as
        ``RemoteDisconnected`` or a bare ``URLError``.
        """
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/ask",
            data=json.dumps({"question": question}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_internal_error_is_reported_not_dropped(self):
        """The regression: a raise inside the ask path used to close the socket.

        ``socketserver`` prints the traceback to stderr and writes no response,
        which the browser renders as ``Failed to fetch``. The page gave the
        reader no status and no cause, and the only real diagnosis sat in the
        terminal running the server.
        """
        def explode(kg, question, **kwargs):
            raise RuntimeError("ladybug: cannot bind DISAGGREGATED_BY")

        query_ui.ask_rag = explode
        self.addCleanup(setattr, query_ui, "ask_rag", self.__class__.saved_ask)

        try:
            status, body = self._post_ask()
        except Exception as exc:  # pragma: no cover - the bug being fixed
            self.fail(
                f"connection dropped instead of answered ({type(exc).__name__}); "
                f"the browser would show 'Failed to fetch'"
            )
        self.assertEqual(status, 500)
        # The exception text has to survive to the page, or the message is a
        # status code with nothing to act on.
        self.assertIn("cannot bind DISAGGREGATED_BY", body["error"])
        self.assertIn("RuntimeError", body["error"])

    def test_normal_path_still_answers(self):
        """The guard must not swallow the ordinary result."""
        def ok(kg, question, **kwargs):
            return {"question": question, "text": "Net sales were $46.7B.", "grounded": True}

        query_ui.ask_rag = ok
        self.addCleanup(setattr, query_ui, "ask_rag", self.__class__.saved_ask)

        status, body = self._post_ask()
        self.assertEqual(status, 200)
        self.assertEqual(body["text"], "Net sales were $46.7B.")

    def test_bad_request_still_validated_before_the_guard(self):
        """Validation errors are 4xx, not swallowed into a 500."""
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/ask",
            data=json.dumps({"question": "   "}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=20)
        self.assertEqual(ctx.exception.code, 400)

    def test_sse_streaming_response(self):
        """POST /api/ask with Accept: text/event-stream must return valid SSE events."""
        query_ui.ask_rag = lambda kg, q, **kwargs: {"answer": "Streaming test answer", "evidence": []}
        self.addCleanup(setattr, query_ui, "ask_rag", self.__class__.saved_ask)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/ask",
            data=json.dumps({"question": "What is Apple revenue?"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            content_type = resp.headers.get("Content-Type", "")
            self.assertIn("text/event-stream", content_type)
            body = resp.read().decode("utf-8")
            self.assertIn("event: status", body)
            self.assertIn("event: token", body)
            self.assertIn("event: done", body)

    def test_post_ask_cold_start_full_execution(self):
        """POST /api/ask with cold-start entity executes the JIT pipeline and answers directly.

        With no model configured the answer is evidence-only. It used to be a
        canned five-section report that named Apple's suppliers in a Rivian
        answer; this test pinned that text, so it now pins its absence.
        """
        sample_10k = (
            "<html><body>"
            "<div>Item 1. Business</div>"
            "<p>Rivian designs, develops, and manufactures electric adventure vehicles.</p>"
            "<div>Item 1A. Risk Factors</div>"
            "</body></html>"
        )
        with patch(
            "sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
            return_value=(sample_10k, {"form": "10-K"}),
        ):
            status, body = self._post_ask("What are $RIVN delivery numbers?")
            self.assertEqual(status, 200)
            self.assertEqual(body.get("route"), "COLD_START")
            answer = body.get("answer", "")
            self.assertIn("RIVN", answer)
            self.assertNotIn("Executive Summary", answer)
            for term in ("Taiwan Semiconductor", "TSMC", "Foxconn", "iPhone", "Apple"):
                self.assertNotIn(term, answer)
            self.assertIn("provenance", body)
            self.assertTrue(len(body.get("provenance", "")) > 0)
            self.assertIn("graph", body)
            self.assertIn("nodes", body["graph"])
            self.assertIn("edges", body["graph"])
            self.assertTrue(len(body["graph"]["nodes"]) > 0)

    def test_sse_cold_start_full_execution(self):
        """POST /api/ask with cold-start entity over SSE streams tokens and returns complete analysis in done event."""
        sample_10k = (
            "<html><body>"
            "<div>Item 1. Business</div>"
            "<p>Rivian designs, develops, and manufactures electric adventure vehicles.</p>"
            "<div>Item 1A. Risk Factors</div>"
            "</body></html>"
        )
        with patch(
            "sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
            return_value=(sample_10k, {"form": "10-K"}),
        ):
            req = urllib.request.Request(
                f"http://127.0.0.1:{self.port}/api/ask",
                data=json.dumps({"question": "What are $RIVN delivery numbers?"}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                },
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                content_type = resp.headers.get("Content-Type", "")
                self.assertIn("text/event-stream", content_type)
                body = resp.read().decode("utf-8")
                self.assertIn("event: status", body)
                self.assertIn("event: token", body)
                self.assertIn("event: done", body)
                self.assertIn("COLD_START", body)
                self.assertIn("RIVN", body)
                self.assertNotIn("Taiwan Semiconductor", body)
                self.assertNotIn("Executive Summary", body)
                self.assertIn("provenance", body)


class ClientMessageTests(unittest.TestCase):
    """The page has to explain a transport failure, not echo the browser's."""

    @classmethod
    def setUpClass(cls):
        cls.html = query_ui._HTML

    def test_api_wraps_fetch_and_explains(self):
        self.assertIn("catch (e)", self.html)
        self.assertIn("describeTransportFailure", self.html)
        # The bare browser string must never be what the reader is shown.
        self.assertNotIn("Query failed: ${esc(e.message)}${", self.html)

    def test_transport_message_distinguishes_the_two_causes(self):
        """Probing a cheap endpoint is what separates "server is gone" from
        "server dropped the request"; without it both read as Failed to fetch.
        """
        self.assertIn("/api/stats", self.html)
        self.assertIn("not running", self.html)
        self.assertIn("without sending a response", self.html)

    def test_ask_surface_reports_the_error(self):
        self.assertIn("Query failed: ${esc(e.message)}", self.html)


class RetrievalRobustnessTests(unittest.TestCase):
    """Absent properties are ordinary in a property graph, not an error."""

    def test_retrieval_tolerates_missing_fields(self):
        """Every match below ran `.lower()` or `in` on a value straight from the
        database, so one NULL segment name killed the whole question. The
        corpus happens to have none today, which is exactly why it survived.
        """
        class G:
            def execute(self, q, params=None):
                return {
                    "MATCH (c:Company) RETURN c.ticker, c.legal_name, c.cik": [("AAPL", "Apple Inc.", "1")],
                    "MATCH (c:Company)-[:SUBMITTED]->(f:Filing)": [],
                    "MATCH (f:Filing) RETURN": [("acc-1", "10-K", 2025, "FY", "2025-09-27")],
                    "MATCH (m:FinancialMetric) RETURN": [],
                    "MATCH (s:Segment) RETURN": [("s1", None, None)],
                    "MATCH (e:DisclosureEvent) RETURN": [("e1", None, None, None)],
                    "CONTAINS_CHUNK": [("acc-1", "c1", None, "Item 1")],
                }.get(_shape(q), [])

        def _shape(query):
            for key in (
                "MATCH (c:Company) RETURN c.ticker, c.legal_name, c.cik",
                "MATCH (c:Company)-[:SUBMITTED]->(f:Filing)",
                "MATCH (f:Filing) RETURN",
                "MATCH (m:FinancialMetric) RETURN",
                "MATCH (s:Segment) RETURN",
                "MATCH (e:DisclosureEvent) RETURN",
            ):
                if key in query:
                    return key
            return "CONTAINS_CHUNK" if "CONTAINS_CHUNK" in query else ""

        nodes, edges, tag_map, seeds = query_ui.retrieve_financial_context(
            G(), "what are the segments and risks"
        )
        # The return value is what the prompt is built from: the nodes, the
        # edges between them, and a tag for every node. It used to lead with a
        # rendered context string that the one caller unpacked and never read.
        self.assertTrue(nodes)
        self.assertEqual(
            set(tag_map), {f"E{i}" for i in range(1, len(nodes) + 1)}
        )
        self.assertEqual(sorted(tag_map.values()), sorted(n["id"] for n in nodes))


class CitationGrammarTests(unittest.TestCase):
    """The UI and the grader must read a citation the same way.

    They each had their own pattern, and they had drifted. The UI's matched a
    bare ``[E1]`` only, so a model that cited a list -- ``[E1, E3]``, the form
    the grader itself documents -- produced a correct, fully cited answer that
    reported no tags at all and was then shown to the reader as ungrounded. The
    grader's mask had the mirror defect: it did not cover the list form either,
    so ``[E158, E200]`` reported the figures ``158`` and ``200`` and failed a
    correct sentence as fabrication.
    """

    def test_the_ui_uses_the_graders_grammar(self):
        self.assertIs(query_ui.citation_tags, provenance.citation_tags)
        self.assertFalse(
            hasattr(query_ui, "_CITATION_RE"),
            "a second citation grammar is back in the UI",
        )

    def test_a_list_of_tags_reaches_used_tags(self):
        tag_map = {"E1": "a", "E2": "b", "E3": "c"}
        self.assertEqual(
            sorted(
                {t for t in query_ui.citation_tags("x 416,161 [E1, E3]") if t in tag_map},
                key=lambda x: int(x[1:]),
            ),
            ["E1", "E3"],
        )

    def test_the_pairing_form_counts_as_citing_both_tags(self):
        """``[E2->E15]`` is how the model pairs a line item with its value."""
        text = "Net sales 120,451 [E2->E15]"
        self.assertEqual(query_ui.citation_tags(text), ["E2", "E15"])
        self.assertEqual(provenance.extract_figures(text), ["120,451"])



class NvidiaConnectionErrorTests(unittest.TestCase):
    """A dropped NVIDIA connection must name its cause, not just "Connection error."."""

    def _connection_error(self):
        from openai import APIConnectionError

        request = httpx.Request("POST", "https://integrate.api.nvidia.com/v1/chat/completions")
        try:
            try:
                raise httpx.ConnectError("[Errno 8] nodename nor servname provided")
            except httpx.ConnectError as inner:
                raise APIConnectionError(request=request) from inner
        except APIConnectionError as exc:
            return exc

    def test_connection_error_surfaces_underlying_cause(self):
        text = query_ui._explain_api_error(self._connection_error(), {"backend": "nvidia"})
        self.assertNotIn("Error communicating with", text)
        self.assertIn("ConnectError", text)
        self.assertIn("nodename nor servname", text)
        self.assertIn(query_ui.NVIDIA_BASE_URL, text)

    def test_timeout_is_named(self):
        from openai import APITimeoutError

        exc = APITimeoutError(request=httpx.Request("POST", "https://integrate.api.nvidia.com/v1"))
        text = query_ui._explain_api_error(exc, {"backend": "nvidia"})
        self.assertIn("did not answer within", text)
        self.assertIn("RAG_TIMEOUT", text)


class NewlyListedColdStartTests(unittest.TestCase):
    """An issuer that IPO'd last month has no 10-K; cold start reads its prospectus."""

    setUpClass = classmethod(AskTransportTests.setUpClass.__func__)
    tearDownClass = classmethod(AskTransportTests.tearDownClass.__func__)
    _post_ask = AskTransportTests._post_ask

    def setUp(self):
        for target, kwargs in (
            ("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_latest_filing_html",
             {"side_effect": _no_annual_report}),
            ("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
             {"return_value": (_PROSPECTUS, dict(_PROSPECTUS_META))}),
            ("sandbox_engine.query_ui.background_queue.enqueue_coldstart_sync",
             {"return_value": True}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_json_answer_comes_from_the_prospectus(self):
        status, body = self._post_ask("What does $ANT do?")

        self.assertEqual(status, 200)
        self.assertEqual(body.get("route"), "COLD_START")
        self.assertEqual(body.get("ticker"), "ANT")
        self.assertTrue(body["graph"]["nodes"])

    def test_sse_answer_comes_from_the_prospectus(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/ask",
            data=json.dumps({"question": "What does $ANT do?"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8")

        self.assertIn("event: done", body)
        self.assertIn('"route": "COLD_START"', body)
        self.assertNotIn('"step": "fallback"', body)


class UnregisteredCompanyTests(unittest.TestCase):
    """A private company gets a GAP that says why, never an answer or a shrug."""

    setUpClass = classmethod(AskTransportTests.setUpClass.__func__)
    tearDownClass = classmethod(AskTransportTests.tearDownClass.__func__)
    _post_ask = AskTransportTests._post_ask

    def setUp(self):
        from pathlib import Path

        from sandbox_engine.company_resolver import (
            CompanyIndex,
            CompanyResolver,
            set_default_resolver,
        )

        fixtures = Path(__file__).parent / "fixtures"
        index = CompanyIndex.from_sec_payload(
            json.loads((fixtures / "company_tickers_sample.json").read_text()))
        none_feed = (fixtures / "edgar_company_none.atom").read_bytes()
        set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda name: none_feed))
        self.addCleanup(set_default_resolver, None)

    def test_json_private_company_is_an_explicit_gap(self):
        status, body = self._post_ask("What does OpenAI do?")

        self.assertEqual(status, 200)
        self.assertTrue(body["gap"])
        self.assertEqual(body["verdict"], provenance.REFUSED)
        self.assertEqual(body["status"], "unregistered")
        self.assertEqual(body["entity_name"], "OpenAI")
        self.assertIn("OpenAI", body["text"])
        self.assertIn("GAP", body["text"])
        self.assertEqual(body["evidence_refs"], [])

    def test_sse_private_company_is_an_explicit_gap(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/ask",
            data=json.dumps({"question": "What does OpenAI do?"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8")

        done = json.loads(body.split("event: done\ndata: ", 1)[1].split("\n", 1)[0])
        self.assertTrue(done["gap"])
        self.assertEqual(done["verdict"], provenance.REFUSED)
        self.assertEqual(done["entity_name"], "OpenAI")
        self.assertIn("OpenAI", body.split("event: token", 1)[1])

    def test_question_naming_no_company_still_asks_for_one(self):
        status, body = self._post_ask("net sales?")

        self.assertEqual(body.get("status"), "ambiguous")

if __name__ == "__main__":
    unittest.main()
