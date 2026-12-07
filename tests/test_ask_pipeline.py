"""One ask pipeline behind two transports.

``POST /api/ask`` answers over JSON or over SSE. The two used to carry their own
copy of the cold-start sequence, and the copies drifted: only the JSON one fell
back to the company profile, and the SSE fallback dropped the fiscal-year, form
and pinned-issuer filters. These tests sit at the transport seam: a question goes
in over HTTP, and what comes out must not depend on which transport carried it.

The only things replaced are the EDGAR fetch (the true external) and the two
background side effects a cold start fires (the warm-up queue and the cache
warmer). Neither steers the pipeline, and nothing else inside ``query_ui`` is
patched.
"""

import json
import threading
import unittest
import urllib.request
from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

from sandbox_engine import query_ui
from sandbox_engine import coldstart_flow
from sandbox_engine.company_resolver import CompanyIndex, CompanyResolver, set_default_resolver
from ui.fingraph import server as ui_server

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"
_SEC = {"name": "Snowflake Inc.", "tickers": ["SNOW"], "exchanges": ["NYSE"],
        "sicDescription": "Services-Prepackaged Software", "sic": "7372"}
_TENK = (
    "<html><body>"
    "<div>Item 1. Business</div>"
    "<p>Snowflake provides a cloud data platform that lets organizations "
    "mobilize data with near-unlimited scale.</p>"
    "<div>Item 1A. Risk Factors</div>"
    "</body></html>"
)

#: Fields that legitimately differ between two runs of the same question.
_TIMING = {"latency_ms", "elapsed_sec", "stage_latencies_ms", "request_id", "followups"}


def setUpModule():
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda n: (_ for _ in ()).throw(
        AssertionError("no EDGAR in routing"))))


def tearDownModule():
    set_default_resolver(None)


class _EmptyGraph:
    """A graph that holds no issuer, so every named company is a cold start."""

    def stats(self):
        return {"nodes": 0, "edges": 0}

    def has_company(self, ticker: str) -> bool:
        return False

    def execute(self, cypher: str, params: dict | None = None) -> list:
        return []


@contextmanager
def _edgar(*, html: str | None = _TENK, error: BaseException | None = None):
    """EDGAR answers with *html*, or raises *error*. Nothing else leaves the process."""
    fetch = (MagicMock(side_effect=error) if error is not None
             else MagicMock(return_value=(html, {"form": "10-K"})))
    with ExitStack() as stack:
        stack.enter_context(patch(
            "sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html", fetch))
        stack.enter_context(patch.object(
            coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: None))
        stack.enter_context(patch.object(coldstart_flow, "warm_filing_cache", lambda *a, **k: True))
        stack.enter_context(patch(
            "sandbox_engine.company_profile.fetch_sec_submissions", return_value=_SEC))
        stack.enter_context(patch(
            "sandbox_engine.company_profile.fetch_web_summary", return_value=None))
        yield fetch


def _frames(raw: str) -> list[tuple[str, dict]]:
    out = []
    for block in raw.split("\n\n"):
        event, data = None, None
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if event is not None:
            out.append((event, data))
    return out


class AskPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handler = type("H", (query_ui._Handler,), {"kg": _EmptyGraph()})
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _post(self, body: dict, *, stream: bool) -> bytes:
        headers = {"Content-Type": "application/json"}
        if stream:
            headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/ask",
            data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read()

    def ask_json(self, question: str, **extra) -> dict:
        return json.loads(self._post({"question": question, **extra}, stream=False))

    def ask_sse(self, question: str, **extra) -> list[tuple[str, dict]]:
        return _frames(self._post({"question": question, **extra}, stream=True).decode())

    def sse_done(self, question: str, **extra) -> dict:
        done = [d for e, d in self.ask_sse(question, **extra) if e == "done"]
        self.assertEqual(len(done), 1, "exactly one terminal done frame")
        return done[0]

    # -- slice 1: the profile fallback is not a JSON-only behaviour ----------

    def test_sse_falls_back_to_the_profile_when_the_filing_will_not_load(self):
        with _edgar(error=TimeoutError("EDGAR slow")):
            done = self.sse_done("what does snowflake do")
        self.assertEqual(done["route"], "PROFILE")
        self.assertIn("Snowflake", done["answer"])


    # -- slice 4: the transport only chooses how the answer arrives ----------

    def assert_transports_agree(self, question: str, **extra) -> dict:
        as_json = self.ask_json(question, **extra)
        as_sse = self.sse_done(question, **extra)

        def comparable(d: dict) -> dict:
            out = {k: v for k, v in d.items() if k not in _TIMING}
            if out.get("status") == "complete":
                out.pop("status")          # SSE says so explicitly; JSON implies it
            return out

        self.assertEqual(comparable(as_sse), comparable(as_json))
        return as_json

    def test_both_transports_give_the_same_cold_start_answer(self):
        with _edgar():
            self.assertEqual(
                self.assert_transports_agree("what does snowflake do")["route"], "COLD_START")

    def test_both_transports_give_the_same_profile_fallback(self):
        with _edgar(error=TimeoutError("EDGAR slow")):
            self.assertEqual(
                self.assert_transports_agree("what does snowflake do")["route"], "PROFILE")

    def test_both_transports_give_the_same_retry_when_edgar_is_slow(self):
        from sandbox_engine.tier1_fetch import FetchTimeoutError

        with _edgar(error=FetchTimeoutError("Socket timed out")):
            self.assertEqual(
                self.assert_transports_agree("What are Snowflake's main business risks?")["status"],
                "retry")

    def test_a_pinned_issuer_and_fiscal_filters_reach_both_transports(self):
        """A session pinned to SNOW asks about "it": the name is not in the question."""
        with _edgar() as fetch:
            result = self.assert_transports_agree(
                "what does it do", scope_ticker="SNOW", fiscal_year=2025, form_type="10-K")
        self.assertEqual(result["ticker"], "SNOW")
        self.assertEqual(result["route"], "COLD_START")
        self.assertEqual(fetch.call_args.args[0], "SNOW")

    # -- slice 6: every outcome carries what the answer pane renders ---------

    #: The grader's outputs. A field missing from any outcome renders as
    #: ``undefined`` in the answer pane, so this holds for every outcome, not
    #: only the one that happens to be the main success path.
    GRADER_KEYS = frozenset({
        "provenance", "provenance_mix", "violations", "ungrounded_figures",
        "misattributed", "invented_tags", "gap", "verdict",
    })

    def test_every_cold_start_outcome_carries_the_grader_fields_on_both_transports(self):
        from sandbox_engine.tier1_fetch import FetchTimeoutError

        outcomes = {
            "answered": (lambda: _edgar(), "what does snowflake do"),
            "edgar slow": (lambda: _edgar(error=FetchTimeoutError("Socket timed out")),
                           "What are Snowflake's main business risks?"),
            "profile fallback": (lambda: _edgar(error=TimeoutError("EDGAR slow")),
                                 "what does snowflake do"),
            "several companies": (lambda: _edgar(), "compare snowflake and apple revenue"),
        }
        for name, (edgar, question) in outcomes.items():
            with self.subTest(outcome=name, transport="json"), edgar():
                missing = self.GRADER_KEYS - set(self.ask_json(question))
                self.assertEqual(missing, set())
            with self.subTest(outcome=name, transport="sse"), edgar():
                missing = self.GRADER_KEYS - set(self.sse_done(question))
                self.assertEqual(missing, set())

    # -- slice 7: no follow-ups for an answer that never came ------------------

    def test_no_follow_up_questions_follow_a_failed_or_degraded_run(self):
        """"Ask again in a few seconds" is not a prompt for three more questions."""
        from sandbox_engine.tier1_fetch import FetchTimeoutError

        for name, edgar, question in (
            ("edgar slow", lambda: _edgar(error=FetchTimeoutError("Socket timed out")),
             "What are Snowflake's main business risks?"),
            ("degraded", lambda: _edgar(error=ValueError("unreadable page")),
             "What are Snowflake's main business risks?"),
        ):
            with self.subTest(outcome=name), edgar():
                events = [e for e, _ in self.ask_sse(question)]
                self.assertNotIn("followups", events)

    # -- slice 8: refusals and direct answers arrive the same on both ----------

    def assert_same_outcome(self, question: str, **extra) -> tuple[dict, dict]:
        """Like :meth:`assert_transports_agree`, for outcomes with sparse payloads.

        The stream always says ``route``, ``ticker`` and ``graph_metrics``; where
        JSON omits one, only the stream's extra field is ignored.
        """
        as_json = self.ask_json(question, **extra)
        as_sse = self.sse_done(question, **extra)
        left = {k: v for k, v in as_json.items() if k not in _TIMING}
        right = {k: v for k, v in as_sse.items() if k not in _TIMING}
        for key in ("route", "ticker", "graph_metrics"):
            if key not in left:
                right.pop(key, None)
        if "status" not in left and right.get("status") == "complete":
            right.pop("status")
        self.assertEqual(right, left)
        return as_json, as_sse

    def test_both_transports_give_the_same_direct_answer(self):
        as_json, as_sse = self.assert_same_outcome("What is EBITDA?")
        self.assertEqual(as_json["route"], "GENERAL")
        self.assertIn("provenance_summary", as_sse)

    def test_both_transports_ask_for_a_company_the_same_way(self):
        as_json, as_sse = self.assert_same_outcome("what was net sales in 2024?")
        self.assertEqual(as_json["status"], "ambiguous")
        self.assertEqual((as_sse["route"], as_sse["ticker"]), ("AMBIGUOUS", None))

    def test_both_transports_report_an_unregistered_company(self):
        none_feed = (_FIXTURE.parent / "edgar_company_none.atom").read_bytes()
        index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
        set_default_resolver(CompanyResolver(index=index, edgar_fetch=lambda n: none_feed))
        self.addCleanup(setUpModule)
        as_json, _ = self.assert_same_outcome("What does OpenAI do?")
        self.assertEqual(as_json["status"], "unregistered")

    def test_a_multi_company_refusal_names_no_single_company_on_either_transport(self):
        with _edgar():
            _, as_sse = self.assert_same_outcome("compare snowflake and apple revenue")
            start = [d for e, d in self.ask_sse("compare snowflake and apple revenue")
                     if e == "status" and d.get("step") == "start"]
        self.assertEqual(as_sse["status"], "multi_company")
        self.assertIsNone(as_sse["ticker"])
        self.assertEqual([d.get("ticker") for d in start], [None])

    def test_both_transports_give_the_same_known_company_answer(self):
        held = lambda kg, ticker: True
        with _edgar(), patch("sandbox_engine.router.graph_has_company", held), \
                patch("sandbox_engine.scope.graph_has_company", held):
            as_json, _ = self.assert_same_outcome("What are Snowflake's main business risks?")
        self.assertEqual(as_json["route"], "KNOWN")

    def test_a_degraded_answer_gets_no_follow_ups_over_json(self):
        with _edgar(error=ValueError("unreadable page")):
            as_json = self.ask_json("What are Snowflake's main business risks?")
        self.assertTrue(as_json["degraded"])
        self.assertEqual(as_json["followups"], [])

    def test_a_live_filing_answer_lists_its_sentence_verdicts_like_any_other(self):
        with _edgar():
            as_json = self.ask_json("What are Snowflake's main business risks?")
        self.assertEqual(as_json["route"], "COLD_START")
        self.assertIsInstance(as_json["provenance"], list)
        self.assertTrue(as_json["provenance"])
        self.assertEqual({"text", "provenance", "cites"} - set(as_json["provenance"][0]), set())

    # -- slice 3: a run that fell back says so, a clean run does not ---------

    def test_an_unexpected_fetch_failure_is_flagged_degraded_on_both_transports(self):
        question = "What are Snowflake's main business risks?"
        with _edgar(error=ValueError("EDGAR returned an unreadable page")):
            as_json = self.ask_json(question)
            as_sse = self.sse_done(question)
        self.assertTrue(as_json.get("degraded"), "JSON must say the live fetch failed")
        self.assertTrue(as_sse.get("degraded"), "SSE must say the live fetch failed")

    def test_a_clean_cold_start_is_not_flagged_degraded(self):
        with _edgar():
            as_json = self.ask_json("what does snowflake do")
            as_sse = self.sse_done("what does snowflake do")
        self.assertFalse(as_json.get("degraded"))
        self.assertFalse(as_sse.get("degraded"))


class RouteProbeTests(unittest.TestCase):
    """``GET /api/route`` announces what an ask will do; it must agree with the ask."""

    @classmethod
    def setUpClass(cls):
        handler = type("H", (ui_server._NextHandler,), {"kg": _EmptyGraph()})
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def probe(self, question: str, **params) -> dict:
        from urllib.parse import urlencode

        qs = urlencode({"q": question, **params})
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/route?{qs}", timeout=10) as r:
            return json.loads(r.read())

    def test_a_company_named_in_the_question_routes_to_a_cold_start(self):
        got = self.probe("what does snowflake do")
        self.assertEqual((got["route"], got["ticker"]), ("COLD_START", "SNOW"))

    def test_a_pinned_issuer_is_honoured_when_the_question_names_none(self):
        """"what does it do" names no company; the session's pinned issuer is the subject."""
        got = self.probe("what does it do", scope_ticker="SNOW")
        self.assertEqual((got["route"], got["ticker"]), ("COLD_START", "SNOW"))

    def test_the_probe_does_not_pick_one_of_several_companies(self):
        got = self.probe("compare snowflake and apple revenue")
        self.assertEqual((got["route"], got["ticker"]), ("AMBIGUOUS", None))
        self.assertEqual({c["ticker"] for c in got["candidates"]}, {"SNOW", "AAPL"})

    def test_the_probe_matches_the_route_the_ask_then_takes(self):
        ask = AskPipelineTests("test_a_pinned_issuer_and_fiscal_filters_reach_both_transports")
        ask.setUpClass()
        try:
            with _edgar():
                asked = ask.ask_json("what does it do", scope_ticker="SNOW")
        finally:
            ask.tearDownClass()
        got = self.probe("what does it do", scope_ticker="SNOW")
        self.assertEqual((got["route"], got["ticker"]), (asked["route"], asked["ticker"]))


if __name__ == "__main__":
    unittest.main()
