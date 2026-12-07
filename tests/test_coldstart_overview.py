"""Cold start answers "what does the company do" from the filing's own words.

Three defects made a cold-start answer near-empty ("Company: ANT [E1]"):

* the Tier-1 cleaner returned the contents-page row for Item 1 ("Item 1.
  Business 3", 18 characters) on a normal 10-K, so extraction had no text;
* nothing read the business description, which is the answer to the most
  common question about an unfamiliar company;
* the streaming path handed the synthesizer no evidence at all and sent no
  verdict or sources.

Pinned here: the body is found when the anchor lands on the contents page; the
overview is quoted verbatim and boilerplate is skipped; the quotes are STATED
evidence sourced to the exact filing; and both transports grade the answer.
"""

from __future__ import annotations

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from sandbox_engine import provenance, query_ui
from sandbox_engine import answering
from sandbox_engine import coldstart_flow
from sandbox_engine import llm_client
from sandbox_engine import tier1_clean
from sandbox_engine.coldstart_rules import business_overview
from sandbox_engine.coldstart_synthesis import display_name

_PROSE = (
    "Example Robotics, Inc. designs, manufactures and sells warehouse robots to retailers. "
    "We are principally engaged in the automation of order fulfilment in North America and Europe. "
    "Our products include autonomous pickers and the software that schedules them. "
) * 6

_TENK = (
    "<html><body>"
    "<div>TABLE OF CONTENTS</div>"
    "<div>Item 1. Business 3</div>"
    "<div>Item 1A. Risk Factors 12</div>"
    "<div>PART I</div>"
    "<div>Item 1. Business</div>"
    f"<p>{_PROSE}</p>"
    "<div>Item 1A. Risk Factors</div>"
    "<p>Our business is exposed to competition and supply chain risk.</p>"
    "</body></html>"
)

_PROSPECTUS_TEXT = """Prospectus Summary
This summary highlights selected information that is presented in greater detail elsewhere in this prospectus.
You should read this entire prospectus carefully before making an investment decision.
Overview
For the first time in history, a new kind of product is possible.
Example AI was founded in 2021 by a team of researchers.
We are first and foremost a research lab—our mission is the responsible development of advanced AI.
This mission directs our focus.
Our frontier model, Ex, is delivered to customers through our platform and applications.
Our Growth
We grew quickly."""


class Tier1BodyFallbackTests(unittest.TestCase):
    def test_a_contents_page_slice_falls_back_to_the_body(self):
        """The anchor resolved to the contents row; the body heading is used instead."""
        with patch.object(tier1_clean, "item_slice", return_value="<div>Item 1. Business 3</div>"):
            text = tier1_clean.clean_and_truncate_section(_TENK, form_type="10-K")
        self.assertIn("designs, manufactures and sells warehouse robots", text)
        self.assertNotIn("Risk Factors 12", text)
        self.assertNotIn("competition and supply chain", text)

    def test_the_contents_row_itself_is_skipped(self):
        body = tier1_clean._body_item_text(_TENK, "1")
        self.assertTrue(body.startswith("Item 1. Business"))
        self.assertIn("warehouse robots", body)

    def test_a_real_slice_is_left_alone(self):
        long_slice = f"<div>Item 1. Business</div><p>{_PROSE}</p>"
        with patch.object(tier1_clean, "item_slice", return_value=long_slice), \
                patch.object(tier1_clean, "_body_item_text", side_effect=AssertionError("fallback ran")):
            text = tier1_clean.clean_and_truncate_section(_TENK, form_type="10-K")
        self.assertIn("warehouse robots", text)


class BusinessOverviewTests(unittest.TestCase):
    def test_quotes_say_what_the_company_does_verbatim(self):
        section, quotes = business_overview(_PROSPECTUS_TEXT, "Example AI, PBC")
        self.assertEqual(section, "Overview")
        self.assertEqual(quotes, [
            "Example AI was founded in 2021 by a team of researchers.",
            "We are first and foremost a research lab—our mission is the responsible development of advanced AI.",
            "Our frontier model, Ex, is delivered to customers through our platform and applications.",
        ])
        flat = " ".join(_PROSPECTUS_TEXT.split())
        for quote in quotes:
            self.assertIn(quote, flat)

    def test_document_boilerplate_is_never_quoted(self):
        _section, quotes = business_overview(_PROSPECTUS_TEXT.replace("Overview\n", ""), "Example AI")
        self.assertFalse(any("This summary" in q or "You should read" in q for q in quotes))

    def test_a_ten_k_business_section(self):
        text = tier1_clean._body_item_text(_TENK, "1")
        section, quotes = business_overview(text, "Example Robotics, Inc.")
        self.assertTrue(section.lower().startswith("item 1"))
        self.assertIn("warehouse robots", quotes[0])

    def test_long_sentences_are_cut_with_an_ellipsis(self):
        long = "Overview\n" + "We are a company that " + "builds things and " * 40 + "sells them."
        _section, quotes = business_overview(long, "X", max_words=20)
        self.assertTrue(quotes[0].endswith(" …"))
        self.assertLessEqual(len(quotes[0].split()), 21)

    def test_empty_text(self):
        self.assertEqual(business_overview("", "X"), ("", []))

    def test_sub_headings_inside_item_1_do_not_end_the_section(self):
        # Amazon's Item 1 puts what it sells under "Consumers", "Sellers", "Developers".
        text = (
            "General\n"
            "We seek to be Earth's most customer-centric company. We are guided by four principles: customer "
            "obsession rather than competitor focus, passion for invention, and long-term thinking. In each of "
            "our segments, we serve our primary customer sets, consisting of consumers and sellers. "
            "We have organized our operations into three segments: North America, International, and AWS.\n"
            "Consumers\n"
            "We serve consumers through our online and physical stores and focus on selection, price, and convenience.\n"
            "Developers and Enterprises\n"
            "We serve developers and enterprises through AWS, which offers a broad set of on-demand technology services.\n"
            "Item 1A. Risk Factors\n"
            "We face intense competition and our stock price is volatile."
        )
        _section, quotes = business_overview(text, "Amazon Com Inc")
        joined = " ".join(quotes)
        self.assertIn("online and physical stores", joined)
        self.assertIn("on-demand technology services", joined)
        self.assertNotIn("intense competition", joined)

    def test_what_is_sold_outranks_guiding_principles(self):
        # An Amazon-style Item 1: the culture sentences come first, what the
        # company sells comes after. Document order must not decide the answer.
        text = (
            "General\n"
            "Embracing our unique culture, we strive to be Earth's most customer-centric company. "
            "We are guided by four principles: customer obsession rather than competitor focus, passion "
            "for invention, commitment to operational excellence, and long-term thinking. "
            "In each of our segments, we serve our primary customer sets, consisting of consumers, sellers, "
            "developers, enterprises, content creators, advertisers, and employees. "
            "We have organized our operations into three segments: North America, International, and "
            "Amazon Web Services. "
            "We serve consumers through our online and physical stores and focus on selection, price, and convenience. "
            "We offer programs that enable sellers to sell their products in our stores. "
            "AWS offers a broad set of on-demand technology services, including compute, storage, and databases."
        )
        _section, quotes = business_overview(text, "Amazon Com Inc")
        joined = " ".join(quotes)
        self.assertNotIn("guided by four principles", joined)
        self.assertIn("online and physical stores", joined)
        self.assertIn("on-demand technology services", joined)
        self.assertIn("three segments", joined)


class NoModelAnswerTests(unittest.TestCase):
    """The no-model answer lists only lines a reader can trace to a filing."""

    @staticmethod
    def _ref(tag, text, kind, traced):
        from sandbox_engine.provenance import Evidence, EvidenceRef, Source, STATED
        src = Source(node_id=f"n{tag}", label="AMZN 10-K" if traced else "",
                     form_type="10-K" if traced else "", filing_date="2026-02-06" if traced else "",
                     accession="0001-26-1" if traced else "", ticker="AMZN")
        return EvidenceRef.from_evidence(Evidence(tag=tag, text=text, source=src, provenance=STATED, kind=kind))

    def test_untraced_bare_names_are_not_listed_after_the_overview(self):
        from sandbox_engine.coldstart_synthesis import ColdStartSynthesizer
        refs = [
            self._ref("E5", "We serve consumers through our online and physical stores.", "Business overview", True),
            self._ref("E3", "Competition", "Risk", False),
            self._ref("E2", "Securities and Exchange Commission", "RegulatoryBody", False),
        ]
        out = "".join(ColdStartSynthesizer().stream_synthesis(
            {"target_ticker": "AMZN", "company_name": "Amazon Com Inc", "query": "What does Amazon do?",
             "evidence_refs": refs}))
        self.assertIn("online and physical stores", out)
        self.assertNotIn("Competition", out)
        self.assertNotIn("RegulatoryBody", out)
        self.assertNotIn("Also extracted", out)


class DisplayNameTests(unittest.TestCase):
    def test_sec_names_read_as_people_write_them(self):
        cases = {
            "COSTCO WHOLESALE CORP /NEW": "Costco Wholesale",
            "Rivian Automotive, Inc. / DE": "Rivian Automotive",
            "Anthropic, PBC": "Anthropic",
            "JPMORGAN CHASE & CO": "Jpmorgan Chase & Co",
            "AT&T INC.": "AT&T",
            "IBM": "IBM",
        }
        for sec, shown in cases.items():
            with self.subTest(sec=sec):
                self.assertEqual(display_name(sec), shown)


class _StubGraph:
    def stats(self):
        return {"nodes": 0, "edges": 0}

    def has_company(self, ticker):
        return False

    def execute(self, cypher, params=None):
        return []


_META = {"form": "10-K", "cik": "0000000001", "accession_number": "0000000001-26-000001",
         "filing_date": "2026-03-01", "report_date": "2025-12-31"}


class ColdStartTransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        handler = type("H", (query_ui._Handler,), {"kg": _StubGraph()})
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _post(self, question, stream):
        headers = {"Content-Type": "application/json"}
        if stream:
            headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/ask",
                                     data=json.dumps({"question": question}).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8")

    def _patched(self):
        return patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                     return_value=(_TENK, dict(_META)))

    def test_json_answer_quotes_the_filing_and_is_supported(self):
        with self._patched(), patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: None):
            body = json.loads(self._post("What does $EXRB do?", stream=False))
        self.assertEqual(body["route"], "COLD_START")
        self.assertIn("“Example Robotics, Inc. designs, manufactures and sells warehouse robots", body["answer"])
        self.assertEqual(body["verdict"], provenance.SUPPORTED)
        overview = [s for s in body["sources"] if s["section"]]
        self.assertTrue(overview)
        self.assertEqual(overview[0]["form"], "10-K")
        self.assertIn("000000000126000001", overview[0]["url"])

    def test_streamed_answer_is_graded_with_sources(self):
        with self._patched(), patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: None):
            raw = self._post("What does $EXRB do?", stream=True)
        done = json.loads(raw.split("event: done\ndata: ", 1)[1].split("\n", 1)[0])
        self.assertEqual(done["route"], "COLD_START")
        self.assertEqual(done["verdict"], provenance.SUPPORTED)
        self.assertTrue(done["sources"])
        self.assertTrue(done["used_tags"])
        self.assertIn("warehouse robots", done["answer"])
        self.assertIn("quoted verbatim", raw)




class _FakeStream:
    """An OpenAI-style client whose streamed reply is fixed text."""

    def __init__(self, text):
        self.text = text
        self.requests = []
        outer = self

        class _Completions:
            def create(self, **request):
                outer.requests.append(request)
                for word in outer.text.split(" "):
                    yield type("C", (), {"choices": [type("Ch", (), {"delta": type("D", (), {"content": word + " "})()})()]})()

        self.chat = type("Chat", (), {"completions": _Completions()})()


class ColdStartModelTests(unittest.TestCase):
    """With a model, cold start answers the question; a refused answer is replaced."""

    def _ask(self, reply):
        fake = _FakeStream(reply)
        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                   return_value=(_TENK, dict(_META))), \
                patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: None), \
                patch.object(llm_client, "model_client", lambda *a, **k: (fake, "fake-model", None)):
            res = answering.ask_rag(_StubGraph(), "What does $EXRB do?")
        return res, fake

    def _overview_tag(self):
        # The overlay contributes one Company node (E1); the overview follows it.
        return "E2"

    def test_the_model_answer_is_used_when_it_holds_up(self):
        tag = self._overview_tag()
        res, fake = self._ask(f"Example Robotics designs, manufactures and sells warehouse robots to retailers [{tag}].")
        self.assertIn("warehouse robots to retailers", res["answer"])
        self.assertNotIn("in its own words", res["answer"])
        self.assertEqual(res["verdict"], provenance.SUPPORTED)
        prompt = fake.requests[0]["messages"][1]["content"]
        # The filing's text is offered as tagged excerpts, beyond the overview.
        self.assertIn("[E5] STATED · Item 1. Business", prompt)
        self.assertIn("QUESTION: What does $EXRB do?", prompt)

    def test_a_refused_model_answer_is_replaced_by_the_filings_words(self):
        tag = self._overview_tag()
        res, _fake = self._ask(f"Example Robotics had revenue of $9,999 million [{tag}].")
        self.assertNotIn("9,999", res["answer"])
        self.assertIn("in its own words", res["answer"])
        self.assertEqual(res["verdict"], provenance.SUPPORTED)

    def test_a_failing_model_falls_back(self):
        class Broken:
            class chat:
                class completions:
                    @staticmethod
                    def create(**_):
                        raise RuntimeError("403 Forbidden")

        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                   return_value=(_TENK, dict(_META))), \
                patch.object(coldstart_flow.background_queue, "enqueue_coldstart_sync", lambda t: None), \
                patch.object(llm_client, "model_client", lambda *a, **k: (Broken(), "m", None)):
            res = answering.ask_rag(_StubGraph(), "What does $EXRB do?")
        self.assertIn("in its own words", res["answer"])


if __name__ == "__main__":
    unittest.main()


class SlowEdgarTests(unittest.TestCase):
    """A slow EDGAR is a retry, not a dead end: the filing is warmed in the background."""

    def test_a_timed_out_fetch_warms_the_cache_and_says_to_ask_again(self):
        from sandbox_engine.tier1_fetch import FetchTimeoutError

        warmed = []
        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                   side_effect=FetchTimeoutError("Socket timed out after 2.18s")), \
                patch.object(coldstart_flow, "warm_filing_cache", lambda ticker: warmed.append(ticker) or True):
            res = answering.ask_rag(_StubGraph(), "What does $EXRB do?")
        self.assertEqual(warmed, ["EXRB"])
        self.assertEqual(res["route"], "COLD_START")
        self.assertEqual(res["status"], "retry")
        self.assertIn("ask again", res["text"])
        self.assertIsNone(res["verdict"])

    def test_the_streamed_answer_says_the_same(self):
        from sandbox_engine.tier1_fetch import FetchTimeoutError

        server = ColdStartTransportTests
        server.setUpClass()
        self.addCleanup(server.tearDownClass)
        warmed = []
        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html",
                   side_effect=FetchTimeoutError("Socket timed out")), \
                patch.object(coldstart_flow, "warm_filing_cache", lambda ticker: warmed.append(ticker) or True):
            raw = ColdStartTransportTests._post(server, "What does $EXRB do?", stream=True)
        done = json.loads(raw.split("event: done\ndata: ", 1)[1].split("\n", 1)[0])
        self.assertEqual(warmed, ["EXRB"])
        self.assertEqual(done["status"], "retry")
        self.assertIn("ask again", done["answer"])


class ColdStartFailureTests(unittest.TestCase):
    """Every cold-start failure says what happened; none falls into an empty graph."""

    def _ask(self, **fetch):
        warmed = []
        with patch("sandbox_engine.tier1_fetch.SECRuntimeFetcher.fetch_best_filing_html", **fetch), \
                patch.object(coldstart_flow, "warm_filing_cache",
                             lambda ticker, full=False: warmed.append((ticker, full)) or True):
            res = answering.ask_rag(_StubGraph(), "What does $EXRB do?")
        return res, warmed

    def test_a_blocked_url_is_not_promised_as_a_retry(self):
        from sandbox_engine.tier1_fetch import FetchError

        res, warmed = self._ask(side_effect=FetchError("SSRF validation failed for http://x"))
        self.assertEqual(warmed, [])
        self.assertNotEqual(res.get("status"), "retry")

    def test_a_company_with_no_narrative_filing_gets_a_gap_not_a_fallback(self):
        from sandbox_engine.tier1_fetch import FilingNotFoundError

        res, warmed = self._ask(side_effect=FilingNotFoundError(
            "No filing with form 10-K / 20-F found in recent submissions for EXRB"))
        self.assertEqual(warmed, [])
        self.assertEqual(res["status"], "not_found")
        self.assertTrue(res["gap"])
        self.assertEqual(res["verdict"], provenance.REFUSED)
        self.assertIn("EXRB", res["text"])
        self.assertIn("10-K", res["text"])

    def test_a_section_cut_off_by_the_byte_cap_warms_the_whole_document(self):
        # Cut at the byte cap just after the contents table: the body never arrived.
        cut = ("<html><body><table><tr><td>Item 1. Business</td><td>3</td></tr>"
               "<tr><td>Item 1A. Risk Factors</td><td>12</td></tr>"
               "<tr><td>Item 2. Properties</td><td>20</td></tr></table>"
               "<div>Part I</div><div>Item 1. Business</div><p>We make th")
        meta = dict(_META, truncated=True)
        res, warmed = self._ask(return_value=(cut, meta))
        self.assertEqual(warmed, [("EXRB", True)])
        self.assertEqual(res["status"], "retry")


class WarmupGuardTests(unittest.TestCase):
    def setUp(self):
        self.started = []
        patcher = patch.object(query_ui.threading, "Thread",
                               lambda target, name, daemon: type("T", (), {"start": lambda s: self.started.append(name)})())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(coldstart_flow.WARMING.clear)

    def test_a_placeholder_ticker_is_never_warmed(self):
        self.assertFalse(coldstart_flow.warm_filing_cache("UNKNOWN"))
        self.assertFalse(coldstart_flow.warm_filing_cache(""))
        self.assertFalse(coldstart_flow.warm_filing_cache("not a ticker"))
        self.assertEqual(self.started, [])

    def test_warmups_are_capped_across_tickers(self):
        results = [coldstart_flow.warm_filing_cache(t) for t in ("AAA", "BBB", "CCC", "DDD", "EEE")]
        self.assertEqual(results.count(True), coldstart_flow.MAX_CONCURRENT_WARMUPS)
        self.assertFalse(coldstart_flow.warm_filing_cache("AAA"))  # already in flight
