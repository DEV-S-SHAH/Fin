"""Every response ``ask_rag`` can end in carries the same fields."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from sandbox_engine import answering
from sandbox_engine import coldstart_flow
from sandbox_engine.answer_outcome import answer_outcome
from sandbox_engine.general_answer import Intent, build_direct_payload
from sandbox_engine.observability import StageTimer

#: What a client may read without checking that it is there.
SHAPE = frozenset({
    "question", "text", "answer", "reasoning", "route", "ticker", "grounded",
    "used_tags", "tag_map", "evidence_refs", "sources", "provenance_summary",
    "graph", "context_entities", "context_edges", "flow", "graph_metrics",
    "stage_latencies_ms", "background_task_scheduled", "verdict", "gap",
    "provenance", "provenance_mix", "coverage", "omissions", "invented_tags",
    "ungrounded_figures", "misattributed", "violations",
})


def _outcomes() -> dict[str, dict]:
    timer = StageTimer()
    record = SimpleNamespace(name="Example Private Co", cik=None, kind="private")
    names = [SimpleNamespace(ticker=t, matched=n, company=None)
             for t, n in (("AAPL", "Apple"), ("MSFT", "Microsoft"))]
    return {
        "ambiguous": answering.ambiguous_response("revenue?", timer=timer),
        "unregistered": answering.unregistered_response(
            "What does it do?", SimpleNamespace(company=record), timer),
        "multi_company": answering.multi_company_response("Apple vs Microsoft revenue", names, timer),
        "retry": coldstart_flow.edgar_retry_payload("q", "SNOW", TimeoutError("slow"), timer, True),
        "not_found": coldstart_flow.no_filing_payload("q", "SNOW", ValueError("none"), timer),
        "no_model": answering.unavailable_answer({"reason": "No model."}, "q", "AAPL", timer),
        "direct": build_direct_payload("hello", Intent("greeting", reason="a greeting")),
    }


class OneShapeTests(unittest.TestCase):
    def test_every_non_answer_carries_every_field(self):
        for name, outcome in _outcomes().items():
            with self.subTest(outcome=name):
                self.assertEqual(SHAPE - set(outcome), set())
                self.assertIsInstance(outcome["answer"], str)
                self.assertIsInstance(outcome["provenance"], list)

    def test_an_outcome_nobody_graded_has_no_verdict(self):
        outcomes = _outcomes()
        for name in ("ambiguous", "retry", "no_model", "direct"):
            with self.subTest(outcome=name):
                self.assertIsNone(outcomes[name]["verdict"])
                self.assertFalse(outcomes[name]["gap"])

    def test_a_tag_that_was_never_issued_is_not_counted_as_cited(self):
        out = answer_outcome("q", "A [E10] and [E2], not [E99].", route="KNOWN",
                             tag_map={"E2": "a", "E10": "b"})
        self.assertEqual(out["used_tags"], ["E2", "E10"])


if __name__ == "__main__":
    unittest.main()
