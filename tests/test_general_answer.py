"""Questions answered without graph analysis (route ``GENERAL``).

What is pinned here:

* **Routing.** Concept questions, greetings and catalogue questions are
  recognised before the company resolver runs -- which is what stops "What does
  FCF mean?" cold-starting First Commonwealth Financial -- and nothing that
  names an issuer, a ticker, a period or "its/their" is ever answered directly.
* **Provenance.** Every sentence of a direct answer is EXTERNAL, assigned by
  code, so a definition reduces to QUALIFIED and can never read as SUPPORTED.
  A model-written general answer that names a corpus issuer is refused.
* **Transports.** JSON and SSE return the same payload for the same question,
  with the same keys as the known route.
"""

from __future__ import annotations

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from sandbox_engine import general_answer as ga
from sandbox_engine import answer_outcome, provenance, query_ui
from sandbox_engine import answering
from sandbox_engine import graph_store
from sandbox_engine.company_resolver import CompanyRecord, InMemoryResolver

#: Definition, conversation and catalogue questions: answered directly.
DIRECT = {
    "What is EPS?": ("concept", ["eps"]),
    "What's EBITDA?": ("concept", ["ebitda"]),
    "What does ROE mean?": ("concept", ["roe"]),
    "Define free cash flow": ("concept", ["free_cash_flow"]),
    "What does FCF mean?": ("concept", ["free_cash_flow"]),
    "What is the P/E ratio?": ("concept", ["pe_ratio"]),
    "What is a 20-F?": ("concept", ["form_20f"]),
    "What is revenue recognition under ASC 606?": ("concept", ["asc606"]),
    "How is operating margin calculated?": ("concept", ["operating_margin"]),
    "What is the current ratio?": ("concept", ["current_ratio"]),
    "What is the difference between a 10-K and a 10-Q?": ("concept", ["form_10k", "form_10q"]),
    "What is gross margin vs operating margin?": ("concept", ["gross_margin", "operating_margin"]),
    "Explain the difference between GAAP and non-GAAP earnings": ("concept", ["gaap"]),
    "Why do companies buy back shares?": ("concept", ["buyback"]),
    "hello": ("greeting", []),
    "thanks!": ("greeting", []),
    "what can you do?": ("capabilities", []),
    "Which companies are in the corpus?": ("catalogue", []),
    "What companies do you cover?": ("catalogue", []),
}

#: Company questions, however they are phrased: never answered directly.
GRAPH = [
    "What is Apple's EPS?",
    "What's Apple's EPS?",
    "What's the EBITDA of Microsoft?",
    "What is the gross margin of Tesla?",
    "What is Nvidia?",
    "What was Apple's revenue in 2025?",
    "What is Microsoft's free cash flow?",
    "What is AAPL's P/E ratio?",
    "What is the EBITDA for $MSFT?",
    "What is their operating margin?",
    "What was the latest 10-K revenue?",
    "What is EBITDA for Apple in FY2025?",
    "Compare Apple and Microsoft operating margins",
    "How did Microsoft's revenue change from fiscal 2025 to fiscal 2026?",
    "What is Tesla's goodwill?",
    "What is the revenue of JPMorgan?",
    "What risk factors does NVIDIA disclose?",
    "What is OpenAI's revenue?",
    # A bare line item is a figure request with the company left out.
    "net sales?",
    "What were net sales?",
]


class ClassifierTests(unittest.TestCase):
    def test_direct_questions_are_recognised_before_routing(self):
        for question, (kind, keys) in DIRECT.items():
            with self.subTest(question=question):
                intent = ga.classify_direct(question)
                self.assertIsNotNone(intent, "not recognised as a direct question")
                self.assertEqual(intent.kind, kind)
                self.assertEqual([c.key for c in intent.concepts], keys)

    def test_company_questions_are_never_answered_directly(self):
        for question in GRAPH:
            with self.subTest(question=question):
                self.assertIsNone(ga.classify_direct(question))
                self.assertIsNone(ga.classify_fallback(question))

    def test_a_comparison_names_both_concepts_in_question_order(self):
        intent = ga.classify_direct("What is the difference between a 10-K and a 10-Q?")
        self.assertTrue(intent.compare)
        self.assertEqual(intent.concepts[0].key, "form_10k")

    def test_fallback_takes_unlisted_concepts_only(self):
        intent = ga.classify_fallback("What is a leveraged buyout?")
        self.assertIsNotNone(intent)
        self.assertEqual(intent.concepts, ())
        self.assertIsNone(ga.classify_fallback("What did they buy?"))

    def test_every_glossary_entry_is_reachable_by_its_first_alias(self):
        """An alias that another entry's longer alias always swallows is dead."""
        for concept in ga.GLOSSARY:
            with self.subTest(concept=concept.key):
                found, _rest = ga.find_concepts(f"What is {concept.title.split(' (')[0]}?")
                self.assertIn(concept.key, [c.key for c in found])


class PayloadTests(unittest.TestCase):
    def _concept(self, question):
        return ga.build_direct_payload(question, ga.classify_direct(question))

    def test_a_definition_is_external_and_qualified(self):
        res = self._concept("What is EBITDA?")
        self.assertEqual(res["route"], ga.GENERAL_ROUTE)
        self.assertEqual(res["verdict"], provenance.QUALIFIED)
        self.assertTrue(res["provenance"])
        self.assertEqual({v["provenance"] for v in res["provenance"]}, {provenance.EXTERNAL})
        self.assertEqual(res["used_tags"], [])
        self.assertIn(ga.DISCLOSURE, res["text"])
        self.assertIn("EBITDA = Operating income", res["text"])
        self.assertEqual(res["sources"][0]["kind"], "glossary")

    def test_a_definition_never_reads_as_supported(self):
        for question, (kind, _keys) in DIRECT.items():
            if kind != "concept":
                continue
            with self.subTest(question=question):
                self.assertNotEqual(self._concept(question)["verdict"], provenance.SUPPORTED)

    def test_conversation_is_not_graded(self):
        res = ga.build_direct_payload("hi", ga.classify_direct("hi"))
        self.assertIsNone(res["verdict"])
        self.assertEqual(res["provenance"], [])
        self.assertFalse(res["gap"])

    def test_the_catalogue_lists_the_graph_companies(self):
        res = ga.build_direct_payload(
            "Which companies are in the corpus?",
            ga.classify_direct("Which companies are in the corpus?"),
            companies=lambda: [("AAPL", "Apple Inc", 10), ("MSFT", "Microsoft Corp", 97)],
        )
        self.assertIn("| Apple Inc | AAPL | 10 |", res["text"])
        self.assertIn("**2** companies", res["text"])

    def test_payload_has_every_grader_key(self):
        from tests.test_provenance_ui import GRADER_KEYS

        for question in ("What is EBITDA?", "hi"):
            with self.subTest(question=question):
                res = ga.build_direct_payload(question, ga.classify_direct(question))
                self.assertEqual(GRADER_KEYS - set(res), set())

    def test_unlisted_concept_without_a_model_is_a_gap(self):
        intent = ga.classify_fallback("What is a leveraged buyout?")
        res = ga.build_direct_payload("What is a leveraged buyout?", intent, llm=lambda q: None)
        self.assertTrue(res["gap"])
        self.assertEqual(res["verdict"], provenance.REFUSED)

    def test_unlisted_concept_from_a_model_is_external(self):
        intent = ga.classify_fallback("What is a leveraged buyout?")
        res = ga.build_direct_payload(
            "What is a leveraged buyout?", intent,
            llm=lambda q: ("**Leveraged buyout** is an acquisition funded mostly with debt.", "m-1"),
        )
        self.assertEqual(res["answered_by"], "model")
        self.assertEqual(res["verdict"], provenance.QUALIFIED)
        self.assertEqual({v["provenance"] for v in res["provenance"]}, {provenance.EXTERNAL})
        self.assertIn(ga.DISCLOSURE, res["text"])

    def test_a_model_general_answer_that_names_an_issuer_is_refused(self):
        """A general answer has no evidence for any company, so it may name none."""
        intent = ga.classify_fallback("What is a leveraged buyout?")
        res = ga.build_direct_payload(
            "What is a leveraged buyout?", intent,
            llm=lambda q: ("Apple once did a leveraged buyout worth $10 billion.", "m-1"),
            names_issuer=lambda text: "AAPL" if "Apple" in text else None,
        )
        self.assertEqual(res["verdict"], provenance.REFUSED)
        self.assertEqual(res["misattributed"], ["AAPL"])
        self.assertTrue(res["violations"])


class _StubGraph:
    def stats(self):
        return {"nodes": 0, "edges": 0}

    def has_company(self, ticker):
        return ticker.upper() in ("AAPL", "MSFT")

    def execute(self, cypher, params=None):
        if "MATCH (c:Company)" in cypher and "count(f)" in cypher:
            return [["AAPL", "Apple Inc", 10], ["MSFT", "MICROSOFT CORPORATION", 97]]
        return []


class _RecordingResolver(InMemoryResolver):
    """An in-memory directory that records every routing lookup it is asked for."""

    def __init__(self, records=()):
        super().__init__(records)
        self.asked: list[str] = []

    def find_in_text(self, text):
        self.asked.append(text)
        return super().find_in_text(text)


def _records(*names):
    return [CompanyRecord(cik=f"{i:010d}", name=n, tickers=(t,)) for i, (n, t) in enumerate(names, 1)]


class AskRagRoutingTests(unittest.TestCase):
    def test_concepts_never_reach_the_company_router(self):
        resolver = _RecordingResolver()
        for question in ("What does FCF mean?", "What is the P/E ratio?", "What is a 20-F?",
                         "What is revenue recognition under ASC 606?"):
            with self.subTest(question=question):
                res = answering.ask_rag(_StubGraph(), question, resolver=resolver)
                self.assertEqual(res["route"], ga.GENERAL_ROUTE)
                self.assertEqual(res["verdict"], provenance.QUALIFIED)
                self.assertIn("routing_ms", res["stage_latencies_ms"])
        self.assertEqual(resolver.asked, [], "the company router ran for a question that needs no graph")

    def test_company_questions_still_route(self):
        resolver = _RecordingResolver()
        res = answering.ask_rag(_StubGraph(), "What is Apple's EPS?", resolver=resolver)
        self.assertIn("What is Apple's EPS?", resolver.asked)
        self.assertNotEqual(res.get("route"), ga.GENERAL_ROUTE)

    def test_an_unlisted_concept_goes_to_the_model_after_routing(self):
        with patch.object(answering, "general_llm",
                          lambda q: ("**Leveraged buyout**: an acquisition funded with debt.", "m")):
            res = answering.ask_rag(_StubGraph(), "What is a leveraged buyout?", resolver=InMemoryResolver([]))
        self.assertEqual(res["route"], ga.GENERAL_ROUTE)
        self.assertEqual(res["answered_by"], "model")

    def test_a_pick_list_is_not_overridden(self):
        """Several companies fit: the user picks, nothing is answered directly."""
        resolver = InMemoryResolver(_records(("Ford Motor Co", "F"), ("Ford Holdings Inc", "FHI")))
        res = answering.ask_rag(_StubGraph(), "What is Ford doing about leveraged buyouts?", resolver=resolver)
        self.assertEqual(res["status"], "ambiguous")

    def test_the_catalogue_reads_the_company_table(self):
        res = answering.ask_rag(_StubGraph(), "Which companies are in the corpus?")
        self.assertIn("MSFT", res["text"])
        self.assertEqual(res["answered_by"], "catalogue")


class SourcesTests(unittest.TestCase):
    def test_edgar_link_uses_the_accession_when_it_is_real(self):
        url = answer_outcome.edgar_url("0000320193", "10-K", "0000320193-25-000079")
        self.assertEqual(
            url,
            "https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/"
            "0000320193-25-000079-index.htm",
        )

    def test_edgar_link_falls_back_to_the_issuers_filing_list(self):
        url = answer_outcome.edgar_url("0000320193", "10-K", "2d2a1b1a73f1240f")
        self.assertIn("browse-edgar?action=getcompany&CIK=0000320193&type=10-K", url)
        self.assertEqual(answer_outcome.edgar_url("", "10-K", ""), "")

    def test_sources_are_json_safe_when_the_graph_returns_dates(self):
        """The graph returns ``date`` objects; the SSE ``done`` event is JSON."""
        from datetime import date

        src = provenance.Source(node_id="m1", label="Net Sales", form_type="10-K",
                                filing_date=date(2025, 10, 31), period_end=date(2025, 9, 27),
                                fiscal_year=2025, ticker="AAPL", cik="0000320193")
        ref = provenance.EvidenceRef.from_evidence(provenance.Evidence("E1", "Net Sales: 416,161", src))
        out = answer_outcome.sources_for([ref], ["E1"])
        json.dumps(out)
        self.assertEqual(out[0]["filing_date"], "2025-10-31")
        self.assertEqual(out[0]["fiscal_year"], "2025")

    def test_sources_are_the_cited_evidence_only(self):
        src = provenance.Source(node_id="m1", label="Net Sales", form_type="10-K",
                                filing_date="2025-10-31", fiscal_year="2025",
                                ticker="AAPL", cik="0000320193")
        refs = [
            provenance.EvidenceRef.from_evidence(provenance.Evidence("E1", "Net Sales: 416,161", src)),
            provenance.EvidenceRef.from_evidence(provenance.Evidence("E2", "Other: 1", src)),
        ]
        out = answer_outcome.sources_for(refs, ["E1", "E9"])
        self.assertEqual([s["tag"] for s in out], ["E1"])
        self.assertEqual(out[0]["quote"], "Net Sales: 416,161")
        self.assertIn("AAPL", out[0]["cite"])
        self.assertTrue(out[0]["url"].startswith("https://www.sec.gov/"))


def _live_kg():
    from pathlib import Path

    db = Path(__file__).resolve().parents[1] / "data" / "sandbox.lbug"
    if not db.exists():
        return None
    try:
        return graph_store.KnowledgeGraph(db)
    except Exception:
        return None


@unittest.skipUnless(_live_kg() is not None, "data/sandbox.lbug or ladybug unavailable")
class LivePayloadTests(unittest.TestCase):
    """Against the real graph, whose rows carry ``date`` objects a stub never does."""

    @classmethod
    def setUpClass(cls):
        cls.kg = _live_kg()

    def test_progress_details_say_what_each_stage_found(self):
        seen: list[tuple[str, list[str]]] = []
        answering.ask_rag(self.kg, "What were Apple's net sales for fiscal year 2025?",
                         on_detail=lambda stage, info: seen.append((stage, info["lines"])))
        stages = [stage for stage, _ in seen]
        self.assertIn("routing", stages)
        self.assertIn("traversal", stages)
        text = " ".join(line for _, lines in seen for line in lines)
        self.assertIn("KNOWN · AAPL", text)
        self.assertIn("Fact resolver", text)

    def test_a_failing_detail_callback_never_fails_the_answer(self):
        def boom(stage, info):
            raise RuntimeError("client went away")

        res = answering.ask_rag(self.kg, "What were Apple's net sales for fiscal year 2025?", on_detail=boom)
        self.assertEqual(res["verdict"], provenance.SUPPORTED)

    def test_a_resolved_answer_is_json_with_linked_sources(self):
        res = answering.ask_rag(self.kg, "What were Apple's net sales for fiscal year 2025?")
        json.dumps(res)
        self.assertEqual(res["verdict"], provenance.SUPPORTED)
        self.assertEqual([s["tag"] for s in res["sources"]], res["used_tags"])
        self.assertIn("AAPL", res["sources"][0]["cite"])
        self.assertTrue(res["sources"][0]["url"].startswith("https://www.sec.gov/"))


class TransportTests(unittest.TestCase):
    """JSON and SSE answer a direct question with the same payload."""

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
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/ask",
            data=json.dumps({"question": question}).encode(),
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8")

    def test_json(self):
        body = json.loads(self._post("What is EBITDA?", stream=False))
        self.assertEqual(body["route"], ga.GENERAL_ROUTE)
        self.assertEqual(body["verdict"], provenance.QUALIFIED)

    def test_sse(self):
        raw = self._post("What is EBITDA?", stream=True)
        done = json.loads(raw.split("event: done\ndata: ", 1)[1].split("\n", 1)[0])
        self.assertEqual(done["route"], ga.GENERAL_ROUTE)
        self.assertEqual(done["status"], "complete")
        self.assertEqual(done["verdict"], provenance.QUALIFIED)
        self.assertIn("EBITDA", raw.split("event: token", 1)[1])
        # The plan announces no traversal: the graph is never searched.
        self.assertIn('"stages": ["routing", "synthesis"]', raw)
        # The transcript is told why: no company, so no graph search.
        self.assertIn("event: detail", raw)
        self.assertIn("graph is not searched", raw)


if __name__ == "__main__":
    unittest.main()
