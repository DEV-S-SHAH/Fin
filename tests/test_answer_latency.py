"""The KNOWN-route answer call: what the model is sent, and how its reply is read.

The reader waits on this call, so the evidence block it reads should carry no
dead weight, and the reply should be streamed so progress can be shown while
the model writes. Provenance and grading are unchanged: the grader still checks
the answer against the full EvidenceRefs, never against the shortened view.
"""

import unittest
from types import SimpleNamespace

from sandbox_engine import llm_client
from sandbox_engine.provenance import EvidenceRef, serialise_evidence_refs


def _ref(tag: str, text: str, kind: str = "DocumentChunk") -> EvidenceRef:
    return EvidenceRef(
        tag=tag, text=text, provenance="STATED", kind=kind,
        source_node_id="n1", source_label="Filing", source_form_type="10-Q",
        source_filing_date="2026-07-31", source_accession="", source_item_code="",
        source_section="", source_period_end="2026-06-27",
        source_fiscal_year="2026", source_fiscal_period="Q3",
        source_ticker="AAPL", source_cik="0000320193",
    )


class ModelEvidenceViewTests(unittest.TestCase):
    def test_long_lines_are_shortened_but_keep_tag_and_source(self):
        prose = "Document chunk: risk — " + "The Company faces risks. " * 200
        block = serialise_evidence_refs([_ref("E33", prose)], line_chars=400)
        line = next(l for l in block.splitlines() if l.startswith("[E33]"))
        self.assertLessEqual(len(line), 400)
        self.assertTrue(line.startswith("[E33] STATED · Document chunk: risk"))
        self.assertIn("⟵ AAPL, 10-Q FY2026 (Q3), filed 2026-07-31", line)
        self.assertIn("…", line)

    def test_short_lines_are_left_whole(self):
        text = "Net Sales (9M-2026-06-27) — value=364,357.00 USD"
        block = serialise_evidence_refs([_ref("E6", text)], line_chars=400)
        self.assertIn(f"[E6] STATED · {text}  ⟵ AAPL", block)

    def test_html_entities_are_decoded_for_the_model(self):
        block = serialise_evidence_refs([_ref("E1", "The Company&#8217;s share&#160;fell")], line_chars=400)
        self.assertIn("The Company’s share fell", block)
        self.assertNotIn("&#8217;", block)

    def test_default_keeps_the_old_behaviour(self):
        prose = "x" * 5000
        block = serialise_evidence_refs([_ref("E1", prose)])
        self.assertIn(prose, block)


def _chunk(content=None, reasoning=None, finish=None, empty=False):
    if empty:  # a usage-only chunk carries no choices
        return SimpleNamespace(choices=[])
    delta = SimpleNamespace(content=content, reasoning_content=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)])


class _FakeClient:
    def __init__(self, chunks):
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self._chunks = chunks

    def _create(self, **request):
        self.requests.append(request)
        return iter(self._chunks)


class _Clock:
    """Each read advances one second, so progress throttling is deterministic."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


class StreamedAnswerTests(unittest.TestCase):
    def test_pieces_are_joined_in_order_and_the_request_streams(self):
        client = _FakeClient([
            _chunk(reasoning="think "), _chunk(content="Net sales were "),
            _chunk(content="364,357 [E6]."), _chunk(finish="stop"), _chunk(empty=True),
        ])
        out = llm_client.stream_answer(client, {"model": "m", "stream": False}, clock=_Clock())
        self.assertEqual(out.content, "Net sales were 364,357 [E6].")
        self.assertEqual(out.reasoning, "think ")
        self.assertEqual(out.finish_reason, "stop")
        self.assertTrue(client.requests[0]["stream"])

    def test_progress_reports_words_written_so_far(self):
        seen = []
        client = _FakeClient([_chunk(content="one two "), _chunk(content="three four five"),
                              _chunk(finish="stop")])
        llm_client.stream_answer(client, {"model": "m"}, on_progress=seen.append,
                                clock=_Clock(), every=0.0)
        self.assertEqual(seen[-1]["words"], 5)
        self.assertTrue(all("elapsed_s" in p for p in seen))

    def test_time_to_first_word_and_truncation_are_recorded(self):
        client = _FakeClient([_chunk(content=""), _chunk(content="Net"), _chunk(finish="length")])
        out = llm_client.stream_answer(client, {"model": "m"}, clock=_Clock())
        self.assertEqual(out.finish_reason, "length")
        self.assertTrue(out.truncated)
        self.assertGreater(out.first_token_s, 0)
        self.assertGreaterEqual(out.total_s, out.first_token_s)

    def test_a_broken_progress_callback_never_fails_the_answer(self):
        def boom(_):
            raise RuntimeError("socket gone")
        client = _FakeClient([_chunk(content="ok [E1]."), _chunk(finish="stop")])
        out = llm_client.stream_answer(client, {"model": "m"}, on_progress=boom,
                                      clock=_Clock(), every=0.0)
        self.assertEqual(out.content, "ok [E1].")


class AnswerBudgetTests(unittest.TestCase):
    def test_answer_length_is_bounded_without_thinking(self):
        self.assertLessEqual(llm_client.answer_max_tokens(thinking=False), 2048)

    def test_thinking_keeps_room_for_its_trace(self):
        self.assertGreaterEqual(llm_client.answer_max_tokens(thinking=True), 8192)


class ModelEvidenceCutTests(unittest.TestCase):
    def test_a_figure_is_never_cut_in_half(self):
        text = "Net Sales — " + "value=364,357.00 USD " * 40
        block = serialise_evidence_refs([_ref("E6", text)], line_chars=200)
        line = next(l for l in block.splitlines() if l.startswith("[E6]"))
        body = line.split("  ⟵ ")[0]
        self.assertTrue(body.endswith("USD…") or body.endswith("value=364,357.00…"), body)


class StructuredEvidenceIsNeverCutTests(unittest.TestCase):
    def test_a_long_segment_line_keeps_every_figure(self):
        periods = "; ".join(f"Net Sales (3M-2026-0{m}-27): segment value={m},111.00" for m in range(1, 13))
        text = f"Greater China — Dimension type: geographic; {periods}"
        self.assertGreater(len(text), 600)
        block = serialise_evidence_refs([_ref("E95", text, kind="Segment")], line_chars=400)
        self.assertIn("segment value=12,111.00", block)
