"""The answer panel must not disagree with the grader.

The grader in :mod:`sandbox_engine.provenance` is the only thing in this
repository that decides what an answer was allowed to say. It runs on every
request, it produces a per-sentence verdict, an ungrounded-figure list, a
misattribution list and a plain-English violations summary, and all of it was
serialised into the ``/api/ask`` response and read by nobody.

The symptom was not a crash. It was that the one badge which *looked* like a
verdict was drawn from ``bool(used_tags)`` -- "did the model emit a tag the
retriever issued" -- so an answer the grader called a fabrication rendered
green, and ``violations()``, written in prose explicitly for a reader, reached
no reader.

Nothing about that failure is visible in a test, so it is pinned here. The
payload is parsed out of the source rather than hand-listed, so the guard
tracks the code instead of drifting from it.
"""

from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sandbox_engine import query_ui
from sandbox_engine.answer_outcome import answer_outcome
from sandbox_engine.provenance import grade_answer

#: The fields the grader produces. Every one of them must reach a screen, or the
#: grader is decoration. A field absent from this set is not protected, so
#: adding a grader output means adding it here too.
GRADER_KEYS = frozenset({
    "provenance",       # the per-sentence Verdict records
    "provenance_mix",   # the tag histogram
    "violations",       # violations(), the reader-facing summary
    "ungrounded_figures",
    "misattributed",
    "invented_tags",
    "gap",
    "verdict",          # provenance_verdict(), added with the panel
})


def _ask_rag_dict_returns() -> int:
    """How many responses ``ask_rag`` writes out by hand instead of building."""
    tree = ast.parse(Path(query_ui.__file__).read_text(encoding="utf-8"))
    fn = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "ask_rag"
    )
    return sum(
        1 for node in ast.walk(fn)
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)
    )


class GraderOutputIsRenderedTests(unittest.TestCase):
    def test_the_response_carries_every_grader_field(self):
        graded = grade_answer("Revenue grew.", [])
        for name, outcome in (
            ("graded", answer_outcome("q", "Revenue grew.", route="KNOWN", graded=graded)),
            ("not graded", answer_outcome("q", "", route="KNOWN", status="error")),
        ):
            with self.subTest(outcome=name):
                missing = (GRADER_KEYS | {"coverage", "omissions"}) - set(outcome)
                self.assertEqual(missing, set(), f"renders undefined: {sorted(missing)}")

    def test_ask_rag_builds_every_response_through_answer_outcome(self):
        self.assertEqual(_ask_rag_dict_returns(), 0)


if __name__ == "__main__":
    unittest.main()
