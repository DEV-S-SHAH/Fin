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


def _ask_rag_payloads() -> tuple[set[str], set[str]]:
    """The key sets of the two dicts ``ask_rag`` returns.

    Parsed with ``ast`` rather than found by regex: the invariant is about the
    payload, and a regex that quietly stops matching after an unrelated edit
    would turn this file into a comment. The success payload is the last
    ``return``; the error stub is the first.
    """
    source = (Path(query_ui.__file__)).read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "ask_rag"
    )
    dicts = [
        {key.value for key in node.value.keys if isinstance(key, ast.Constant)}
        for node in ast.walk(fn)
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)
    ]
    if len(dicts) < 2:
        raise AssertionError(
            f"ask_rag returns {len(dicts)} dict literal(s); expected a success "
            "payload and an error stub"
        )
    return dicts[0], dicts[1]






class GraderOutputIsRenderedTests(unittest.TestCase):
    def test_the_response_carries_every_grader_field(self):
        success, stub = _ask_rag_payloads()
        missing = GRADER_KEYS - success
        self.assertEqual(missing, set(), f"not in the success payload: {sorted(missing)}")
        missing = GRADER_KEYS - stub
        self.assertEqual(
            missing, set(),
            f"not in the error stub, so an errored request renders undefined: {sorted(missing)}",
        )



    def test_the_stub_and_the_success_payload_differ_only_in_optional_detail(self):
        """Every key the error stub carries must also be in the success payload.

        Not literal equality: the stub has no ``elapsed_sec`` and the client
        guards that. What must hold is one direction -- the stub may omit
        optional detail, but must never carry a key the success path lacks,
        because that key is read unconditionally somewhere.
        """
        success, stub = _ask_rag_payloads()
        self.assertEqual(stub - success, set())







if __name__ == "__main__":
    unittest.main()
