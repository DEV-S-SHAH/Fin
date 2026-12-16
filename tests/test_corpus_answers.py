"""Exact graph answers for corpus/event and structural questions (ticket 14).

Two issuers in one real graph, because the point is isolation: a question
about one issuer must never count, name or cite the other's filings.
"""
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from sandbox_engine import answering
from sandbox_engine import graph_store
from sandbox_engine.corpus_answers import (
    MAX_LISTED, corpus_scope_applies, resolve_corpus_answer, resolve_corpus_scope, unquoted)

from tests import graphfix as lb


def _build(path: Path, extra: bool = True) -> None:
    db = lb.Database(str(path))
    c = lb.Connection(db)
    for t, n in (("AAA", "Alpha Corp"), ("BBB", "Beta Corp")):
        c.execute("CREATE (:Company {ticker:$t, name:$n, cik:$t})", {"t": t, "n": n})

    def filing(tk, fid, form, filed, fy=2025):
        c.execute("CREATE (:Filing {id:$i, form_type:$f, fiscal_year:$y, filing_date: date($d), accession_number:$i})",
                  {"i": fid, "f": form, "y": fy, "d": filed})
        c.execute("MATCH (a:Company {ticker:$t}), (f:Filing {id:$i}) CREATE (a)-[:SUBMITTED]->(f)", {"t": tk, "i": fid})

    def event(fid, eid, code, title, summary):
        c.execute("CREATE (:Event {id:$e, item_code:$c, item_title:$t, summary:$s})",
                  {"e": eid, "c": code, "t": title, "s": summary})
        c.execute("MATCH (f:Filing {id:$f}), (e:Event {id:$e}) CREATE (f)-[:DISCLOSES_EVENT]->(e)", {"f": fid, "e": eid})

    def section(fid, sid, code, title):
        c.execute("CREATE (:Section {id:$s, form_type:'10-K', item_code:$c, section_title:$t})",
                  {"s": sid, "c": code, "t": title})
        c.execute("MATCH (f:Filing {id:$f}), (s:Section {id:$s}) CREATE (f)-[:CONTAINS_SECTION]->(s)", {"f": fid, "s": sid})

    filing("AAA", "a1", "8-K", "2026-01-29")
    event("a1", "a1e", "Item 2.02", "Results of Operations", "Alpha issued results for its first fiscal quarter ended December 27, 2025.")
    filing("AAA", "a2", "8-K", "2026-07-30")
    event("a2", "a2e", "Item 2.02", "Results of Operations", "Alpha issued results for its third fiscal quarter ended June 27, 2026.")
    filing("AAA", "a3", "8-K", "2026-04-20")
    event("a3", "a3e", "Item 5.02", "Departure of Officers", "Jane Roe will transition from Chief Executive Officer to Executive Chair.")
    event("a3", "a3f", "Item 5.02", "Departure of Officers", "SIGNATURES Pursuant to the requirements ...")
    filing("AAA", "ak", "10-K", "2025-11-01")
    section("ak", "ak1", "1", "Business")
    section("ak", "ak1a", "1A", "Risk Factors")
    section("ak", "ak1c", "1C", "Cybersecurity")
    section("ak", "ak7", "7", "Management's Discussion and Analysis")
    filing("BBB", "b1", "8-K", "2026-02-02")
    event("b1", "b1e", "Item 2.02", "Results of Operations", "Beta issued results for its first fiscal quarter.")
    filing("BBB", "bk", "10-K", "2025-11-01")
    section("bk", "bk1a", "1A", "Risk Factors")
    if extra:
        c.execute("CREATE (:Company {ticker:'CCC', name:'Gamma Corp', cik:'CCC'})")
        for i in range(MAX_LISTED + 1):
            filing("CCC", f"c{i}", "8-K", f"2026-03-{i + 1:02d}")
        # Delta's parser output carries a truncated Item code ("Item 2.0").
        c.execute("CREATE (:Company {ticker:'DDD', name:'Delta Corp', cik:'DDD'})")
        filing("DDD", "d1", "8-K", "2026-05-01")
        event("d1", "d1e", "Item 2.0", "Results of Operations", "Delta issued results.")
    c.close()
    db.close()


class _Base(unittest.TestCase):
    """The shared graph and ``ask`` helper; it holds no tests, so subclasses do not re-run any."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = Path(cls.tmp.name) / "t.db"
        _build(path)
        cls.kg = graph_store.KnowledgeGraph(path)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def ask(self, question, ticker="AAA", qtype="corpus_event"):
        return resolve_corpus_answer(self.kg, question, ticker, qtype)


class CorpusAnswerTests(_Base):
    def test_count_cites_every_counted_filing_and_shows_the_arithmetic(self):
        a = self.ask("How many 8-K filings does Alpha have?")
        self.assertIsNotNone(a)
        self.assertIn("has 3 8-K filings", a.text)
        self.assertIn("1 + 1 + 1 = 3", a.text)
        self.assertEqual(len(a.evidence_refs), 3)
        self.assertTrue(all(f"[E{i}]" in a.text for i in (1, 2, 3)))
        self.assertEqual(a.graded.verdict, "SUPPORTED")

    def test_never_counts_or_cites_another_issuer(self):
        a = self.ask("How many 8-K filings does Alpha have?")
        self.assertNotIn("2026-02-02", a.text)           # Beta's 8-K
        self.assertTrue(all("BBB" not in e.text for e in a.evidence_refs))
        b = self.ask("How many 8-K filings does Beta have?", "BBB")
        self.assertIn("has 1 8-K", b.text)

    def test_item_filter_and_quarter_narrowing(self):
        a = self.ask("How many 8-K filings disclose Item 2.02?")
        self.assertIn("has 2 8-K filings that disclose Item 2.02", a.text)
        b = self.ask("Which 8-K reported the third quarter results?")
        self.assertIn("2026-07-30", b.text)
        self.assertNotIn("2026-01-29", b.text)

    def test_a_named_person_must_appear_in_the_event_text(self):
        hit = self.ask("Which 8-K filing concerns the transition of Jane Roe?")
        self.assertIn("2026-04-20", hit.text)
        self.assertIsNone(self.ask("Which 8-K filing concerns the transition of Sam Poe?"))

    def test_a_filing_with_two_events_is_cited_once(self):
        a = self.ask("Which 8-K concerns the transition of Jane Roe?")
        self.assertEqual(len(a.evidence_refs), 1)

    def test_no_issuer_or_no_match_falls_back(self):
        self.assertIsNone(self.ask("How many 8-Ks are in the corpus?", ticker=None))
        self.assertIsNone(self.ask("How many 10-Q filings does Alpha have?"))   # none held: no claim of absence
        self.assertIsNone(self.ask("How many 8-Ks did Zed file?", ticker="ZED"))

    def test_structural_item_lookup(self):
        a = self.ask("Which 10-K item contains the risk factor disclosures?", qtype="structural")
        self.assertIn('"Risk Factors" in Item 1A', a.text)
        self.assertEqual(a.graded.mix, {"STATED": 1})
        self.assertIn("Item 1A", a.evidence_refs[0].text)

    def test_structural_is_issuer_scoped(self):
        a = self.ask("Which 10-K item contains risk factors?", "BBB", "structural")
        self.assertIn("Beta", a.text)
        self.assertNotIn("Alpha", a.text)

    def test_structural_title_and_yes_no(self):
        t = self.ask("What is the title of 10-K Item 7?", qtype="structural")
        self.assertIn('is titled "Management\'s Discussion and Analysis"', t.text)
        y = self.ask("Does Alpha's FY2025 10-K include a cybersecurity disclosure item?", qtype="structural")
        self.assertTrue(y.text.startswith("Yes, "), y.text)
        self.assertEqual(y.graded.verdict, "SUPPORTED")

    def test_structural_miss_never_claims_absence(self):
        self.assertIsNone(self.ask("Does the 10-K include a climate section?", qtype="structural"))

    def test_other_types_are_not_handled(self):
        self.assertIsNone(self.ask("How many 8-K filings does Alpha have?", qtype="figure"))

    def test_a_long_list_is_refused_not_truncated(self):
        # A count must cite every filing it counts; 13 > MAX_LISTED, so fall back.
        self.assertIsNone(self.ask("How many 8-K filings does Gamma have?", "CCC"))


class CorpusScopeTests(unittest.TestCase):
    """Questions that name no issuer: one separate answer per company (ticket 15)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = Path(cls.tmp.name) / "scope.db"
        _build(path, extra=False)
        cls.kg = graph_store.KnowledgeGraph(path)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_one_answer_per_issuer_each_citing_only_its_own_filings(self):
        a = resolve_corpus_scope(self.kg, "Which form types are present in this corpus?", "corpus_event")
        self.assertIsNotNone(a)
        alpha, beta = a.text.split("\n\n")
        self.assertIn("Alpha", alpha)
        self.assertNotIn("Beta", alpha)
        self.assertIn("Beta", beta)
        self.assertEqual(a.graded.verdict, "SUPPORTED")
        owner = {e.tag: e.text.split(" ")[0] for e in a.evidence_refs}
        for tag in ("E1", "E2"):
            self.assertEqual(owner[tag], "AAA")
        for tag in ("E3", "E4"):
            self.assertEqual(owner[tag], "BBB")
        self.assertEqual(len(a.tag_map), len(set(a.tag_map.values())))   # no node shared

    def test_tags_are_renumbered_so_issuers_cannot_collide(self):
        a = resolve_corpus_scope(self.kg, "How many 8-K filings are in the corpus for each company?", "corpus_event")
        self.assertIn("has 3 8-K filings", a.text)
        self.assertIn("has 1 8-K filing", a.text)
        self.assertIn("[E4]", a.text)

    def test_every_issuer_must_answer_or_the_question_falls_back(self):
        # Beta has no 10-K Item 7 in this graph, so "for each company" is not silently a subset.
        self.assertIsNone(resolve_corpus_scope(self.kg, "What is the title of 10-K Item 7?", "structural"))

    def test_other_types_and_empty_questions_are_not_scoped(self):
        self.assertIsNone(resolve_corpus_scope(self.kg, "What was revenue for each company?", "figure"))
        self.assertIsNone(resolve_corpus_scope(self.kg, "", "corpus_event"))

    def test_scope_guard_keeps_an_unknown_company_refused(self):
        self.assertTrue(corpus_scope_applies("Which form types are present?", []))
        # A leftover name may be the company the user means, even beside "in the corpus".
        self.assertFalse(corpus_scope_applies("How many 8-Ks did Zorblax file in the corpus?", ["Zorblax"]))
        self.assertFalse(corpus_scope_applies("How many 8-Ks did Zorblax file?", ["Zorblax"]))

    def test_a_quoted_section_title_is_not_a_company_name(self):
        q_ = "Does the corpus include a section for 'Management's Discussion and Analysis'?"
        self.assertNotIn("Discussion", unquoted(q_))
        self.assertNotIn("Item 7", unquoted('What is "Item 7"?'))
        self.assertIn("Zorblax", unquoted("How many 8-Ks did Zorblax file?"))

    def test_route_scope_sends_a_corpus_question_to_the_corpus_scope(self):
        decision = answering.route_scope("How many 8-K filings are in the corpus for each company?", self.kg)
        intent = decision.intent
        self.assertIsNotNone(intent)
        self.assertEqual(intent.kind, "corpus_scope")

        class T:
            elapsed_ms = 1.0

            def stage(self, name):
                import contextlib
                return contextlib.nullcontext()

            def as_wire(self):
                return {}

        payload = answering.direct_response(self.kg, "How many 8-K filings are in the corpus for each company?", intent, T())
        self.assertIsNone(payload["ticker"])
        self.assertEqual(payload["scope"], "corpus")
        self.assertEqual(payload["issuers"], ["AAA", "BBB"])
        self.assertEqual(payload["answered_by"], "graph_query")
        self.assertEqual(payload["verdict"], "SUPPORTED")


class TruncatedItemCodeTests(_Base):
    """A filter by Item code must not trust codes the parser cut short."""

    def test_item_filter_refuses_an_issuer_with_a_truncated_code(self):
        self.assertIsNone(self.ask("How many 8-K filings disclose Item 2.02?", "DDD"))

    def test_a_plain_count_is_still_answered_for_that_issuer(self):
        a = self.ask("How many 8-K filings does Delta have?", "DDD")
        self.assertIn("has 1 8-K filing", a.text)


class PluralFormNameTests(unittest.TestCase):
    """"8-Ks" is a form plural, not a company called "Ks"."""

    def test_the_router_finds_no_company_name_in_a_form_plural(self):
        from sandbox_engine.router import name_spans

        for question in ("How many 8-Ks in the corpus disclose Item 2.02?",
                         "How many 10-Qs are in the corpus?",
                         "How many of Microsoft's 8-Ks disclose Item 2.02?"):
            self.assertNotIn("Ks", name_spans(question), question)
            self.assertNotIn("Qs", name_spans(question), question)


class ZeroCountTests(_Base):
    def test_zero_is_cited_filing_by_filing(self):
        a = self.ask("How many 8-K filings disclose Item 5.07?")
        self.assertIsNotNone(a)
        self.assertIn("has 0 8-K filings that disclose Item 5.07", a.text)
        self.assertIn("0 + 0 + 0 = 0", a.text)
        self.assertEqual(len(a.evidence_refs), 3)
        self.assertEqual(a.graded.verdict, "SUPPORTED")

    def test_a_zero_is_not_claimed_when_a_filing_does_disclose_it(self):
        a = self.ask("How many 8-K filings disclose Item 2.02?")
        self.assertIn("has 2 8-K filings", a.text)


class RoutedThroughAskRagTests(unittest.TestCase):
    def test_the_payload_says_it_came_from_a_graph_query(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "t.db"
        _build(path)
        kg = graph_store.KnowledgeGraph(path)
        a = resolve_corpus_answer(kg, "How many 8-K filings does Alpha have?", "AAA", "corpus_event")

        class T:
            elapsed_ms = 1.0

            def as_wire(self):
                return {}

        payload = answering.resolved_payload(a, "How many 8-K filings does Alpha have?", "AAA", T())
        self.assertEqual(payload["answered_by"], "graph_query")
        self.assertEqual(payload["rag_backend"], "graph-query")
        self.assertEqual(payload["rag_model"], "deterministic")
        self.assertIn("graph query", payload["flow"])
        self.assertEqual(payload["verdict"], "SUPPORTED")

        # An answer that quotes evidence resolves no facts; its trace must not say "0 facts".
        quoted = replace(a, operation="quote", facts=[])
        flow = answering.resolved_payload(quoted, "q", "AAA", T())["flow"]
        self.assertIn(f"Retrieved {len(a.evidence_refs)} evidence line(s)", flow)
        self.assertNotIn("Resolved 0", flow)


if __name__ == "__main__":
    unittest.main()
