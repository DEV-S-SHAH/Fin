"""The order the known route tries its answerers in.

AGENTS.md section 2: provenance is assigned by retrieval code and the grader
gates every sentence, so which answerer gets the first chance matters. The
cheaper, exact answerers go first and the model goes last:

1. ``CORPUS``      a question about the filings themselves ("how many 8-Ks"),
                   an exact graph query over one issuer;
2. ``SEC_LATEST``  "the latest fiscal year": SEC may hold a newer 10-K than the
                   graph, and SEC's own figure is never older than the graph's;
3. ``RESOLVER``    the fact resolver over the issuer's own reported facts;
4. ``SEC_BACKUP``  SEC's XBRL data, for what the graph does not hold;
5. ``QUOTE_ONLY``  ``RAG_ANSWER_MODE=resolver``: no model, quote the evidence;
   ``MODEL``       everything else.

``answer_plan`` is that decision as data; ``run_plan`` walks it. ``ask_rag``
supplies the handlers and keeps the model path itself, signalled by ``None``.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Callable, Mapping, Sequence

from .router import EntityRoute

#: Question types answered by an exact query over the issuer's own filings.
CORPUS_QUESTION_TYPES = ("corpus_event", "structural")


class Step(str, Enum):
    CORPUS = "corpus"
    SEC_LATEST = "sec_latest"
    RESOLVER = "resolver"
    SEC_BACKUP = "sec_backup"
    QUOTE_ONLY = "quote_only"
    MODEL = "model"


#: Steps whose payload is accepted only when it is not a GAP: a gap from SEC
#: means "no figure there either", and the walk should go on to the next step.
_GAP_REJECTED = frozenset({Step.SEC_LATEST, Step.SEC_BACKUP})


def answer_plan(
    *,
    mode: str,
    route: EntityRoute,
    ticker: str | None,
    question_type: str | None,
    known_ask: Any | None,
) -> tuple[Step, ...]:
    """The ordered steps to try. Always ends in ``MODEL`` or ``QUOTE_ONLY``.

    *mode* is ``RAG_ANSWER_MODE`` (``llm`` | ``hybrid`` | ``agents`` | ``resolver``);
    ``agents`` plans as ``hybrid`` does, and its ``MODEL`` step is the research team.
    *known_ask* is the parsed fact question (``fy``, ``op``) or ``None``.
    """
    steps: list[Step] = []
    structured = mode != "llm" and bool(ticker)
    known = structured and route == EntityRoute.KNOWN
    ask = known_ask if known else None
    sec_asked = ask is not None and ask.op != "year_end"
    if known and question_type in CORPUS_QUESTION_TYPES:
        steps.append(Step.CORPUS)
    if ask is not None and sec_asked and ask.fy is None:
        steps.append(Step.SEC_LATEST)
    if structured:
        steps.append(Step.RESOLVER)
        if sec_asked:
            steps.append(Step.SEC_BACKUP)
    steps.append(Step.QUOTE_ONLY if mode == "resolver" else Step.MODEL)
    return tuple(steps)


def run_plan(
    plan: Sequence[Step],
    handlers: Mapping[Step, Callable[[], "dict[str, Any] | None"]],
) -> "dict[str, Any] | None":
    """The first payload a step produces, or ``None`` when the plan reaches ``MODEL``."""
    for step in plan:
        if step is Step.MODEL:
            return None
        payload = handlers[step]()
        if payload is None:
            continue
        if step in _GAP_REJECTED and payload.get("gap"):
            continue
        return payload
    return None
