"""Ask every bank question through the engine and keep the raw payloads.

The only module that touches the engine. ``Ask`` is any ``question -> payload``
callable, so graders and reports are tested without a graph or a network.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .bank import Bank, Question

Ask = Callable[[str], dict[str, Any]]

#: Payload keys worth keeping on disk (``graph`` and ``flow`` are large and unused by graders).
KEEP = ("text", "route", "ticker", "verdict", "answered_by", "rag_model", "gap", "grounded",
        "used_tags", "tag_map", "provenance_mix", "provenance", "evidence_refs", "sources",
        "invented_tags", "ungrounded_figures", "misattributed", "violations", "latency_ms")


@dataclass
class Capture:
    number: int
    question: str
    seconds: float = 0.0
    error: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


def graph_ask(db_path: Path, scope_ticker: Optional[str] = None) -> Ask:
    """The shipped in-process path: ``query_ui.ask_rag`` over the LadybugDB file.

    ``scope_ticker`` pins the subject company, the way a chat session that has
    selected an issuer does; omit it to ask each question cold.
    """
    from sandbox_engine import answering
    from sandbox_engine import graph_store

    kg = graph_store.KnowledgeGraph(db_path)
    if scope_ticker:
        return lambda question: answering.ask_rag(kg, question, scope_ticker=scope_ticker)
    return lambda question: answering.ask_rag(kg, question)


def _one(question: Question, ask: Ask, scope: str) -> Capture:
    asked = f"{scope}: {question.text}" if scope else question.text
    cap = Capture(question.number, asked)
    t0 = time.perf_counter()
    try:
        raw = ask(asked) or {}
        cap.payload = {k: raw[k] for k in KEEP if k in raw}
    except Exception as exc:  # noqa: BLE001 - a failed question is data, not a crash
        cap.error = f"{type(exc).__name__}: {exc}"
    cap.seconds = round(time.perf_counter() - t0, 3)
    return cap


def run_bank(bank: Bank, ask: Ask, *, workers: int = 1, scope: str = "",
             only: Optional[set[int]] = None) -> list[Capture]:
    qs = [q for q in bank.questions if not only or q.number in only]
    if workers <= 1:
        return [_one(q, ask, scope) for q in qs]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda q: _one(q, ask, scope), qs))


def save(captures: list[Capture], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(c) for c in captures], indent=1, default=str), encoding="utf-8")


def load(path: Path) -> list[Capture]:
    return [Capture(**d) for d in json.loads(Path(path).read_text(encoding="utf-8"))]
