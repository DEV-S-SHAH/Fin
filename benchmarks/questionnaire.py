#!/usr/bin/env python3
"""FinGraph questionnaire: ten question chains that show how answers connect.

Each chain starts with a root question. Every next question is picked from the
suggestions ("Ask next") the *previous answer* produced, by topic, so a chain is
what a reader would get by clicking through. Nothing is invented: a topic no
suggestion covers is skipped. The report shows, for each step, the verdict and
why the question was asked, and what it shares with the step before it: the same
company and the graph nodes both answers cite.

Usage::

    python -m benchmarks.questionnaire [--only id,id] [--out PATH]

Runs in-process against ``data/sandbox.lbug`` (read-only, no server). Issuers
outside the graph take the cold-start route and need network access; a step
that fails is recorded in the report, not hidden.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = ROOT / "benchmarks" / "results" / "questionnaire.md"

Ask = Callable[[str], dict[str, Any]]
Followups = Callable[[dict[str, Any]], list[str]]


@dataclass(frozen=True)
class Chain:
    id: str
    root: str
    #: Topic words, in order: the next question is the first suggestion containing the word.
    then: tuple[str, ...]


CHAINS: tuple[Chain, ...] = (
    Chain("apple-business", "What does Apple do?", ("risk factors", "revenue")),
    Chain("microsoft-business", "What does Microsoft do?", ("competitor", "segment")),
    Chain("nvidia-business", "What does NVIDIA do?", ("revenue", "risk factors")),
    Chain("apple-sales", "What were Apple's net sales for fiscal year 2025?", ("operating income", "segment")),
    Chain("microsoft-fiscal", "When does Microsoft's fiscal year end?", ("revenue", "risk factors")),
    Chain("microsoft-cyber", "What cybersecurity risks does Microsoft describe?", ("competitor", "revenue")),
    Chain("amazon-business", "What does Amazon do?", ("risk factors", "competitor")),
    Chain("nvidia-risk", "What are NVIDIA's main risk factors?", ("competitor", "revenue")),
    Chain("apple-fx", "Is Apple exposed to foreign currency exchange rate risk?", ("risk factors", "segment")),
    Chain("tesla-business", "What does Tesla do?", ("risk factors", "revenue")),
)


@dataclass(frozen=True)
class Connection:
    same_company: bool
    company: str
    shared_nodes: tuple[str, ...]


@dataclass
class Step:
    question: str
    asked_because: Optional[str] = None  # the earlier question whose answer suggested this one
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    seconds: float = 0.0
    link: Optional[Connection] = None  # what this answer shares with the one before


@dataclass
class ChainResult:
    chain: Chain
    steps: list[Step]


def connection(prev: dict[str, Any], cur: dict[str, Any]) -> Connection:
    """What two answers have in common: the issuer, and the graph nodes both cite."""
    a, b = str(prev.get("ticker") or "").upper(), str(cur.get("ticker") or "").upper()
    same = bool(a) and a == b
    if not same:
        return Connection(False, "", ())
    nodes_a = {str(v) for v in (prev.get("tag_map") or {}).values()} - {a}
    nodes_b = {str(v) for v in (cur.get("tag_map") or {}).values()} - {a}
    return Connection(True, a, tuple(sorted(nodes_a & nodes_b)))


def _ask_step(question: str, because: Optional[str], ask: Ask) -> Step:
    step = Step(question, because)
    start = time.perf_counter()
    try:
        step.result = ask(question) or {}
    except Exception as exc:  # noqa: BLE001 - the report shows a failed step
        step.error = f"{type(exc).__name__}: {exc}"
    step.seconds = time.perf_counter() - start
    return step


def run_chain(chain: Chain, ask: Ask, followups: Followups) -> list[Step]:
    steps = [_ask_step(chain.root, None, ask)]
    for topic in chain.then:
        prev = steps[-1]
        if prev.error:
            break
        try:
            suggestions = followups(prev.result)
        except Exception:  # noqa: BLE001 - no suggestions: the chain ends here
            break
        asked = {s.question.lower() for s in steps}
        pick = next((q for q in suggestions if topic.lower() in q.lower() and q.lower() not in asked), None)
        if pick is None:
            continue  # nobody suggested it; never invent a question
        step = _ask_step(pick, prev.question, ask)
        if not step.error:
            step.link = connection(prev.result, step.result)
        steps.append(step)
    return steps


def render(results: list[ChainResult]) -> str:
    out = ["# FinGraph questionnaire", "",
           "Each follow-up was suggested by the answer before it. Links show what two answers share.", ""]
    for n, res in enumerate(results, 1):
        out += [f"## {n}. {res.chain.root}", ""]
        for i, step in enumerate(res.steps):
            if step.asked_because:
                out.append(f"  ↳ suggested after “{step.asked_because}”")
                link = step.link
                if link and link.same_company:
                    nodes = (f", {len(link.shared_nodes)} shared graph node(s)" if link.shared_nodes
                             else ", no shared graph node")
                    out.append(f"  ↳ same company: {link.company}{nodes}")
                elif link:
                    out.append("  ↳ different company: no connection")
            if step.error:
                out += [f"**Q{i + 1}. {step.question}** — ERROR {step.error}", ""]
                continue
            r = step.result
            text = " ".join(str(r.get("text") or "").split())
            out += [f"**Q{i + 1}. {step.question}** — {r.get('verdict', '?')} · route {r.get('route', '?')} "
                    f"· {step.seconds:.1f}s", "", f"> {text[:400]}{'…' if len(text) > 400 else ''}", ""]
    return "\n".join(out)


def _in_process() -> tuple[Ask, Followups]:
    import os
    os.environ.setdefault("RAG_ANSWER_MODE", "resolver")
    from sandbox_engine import answering
    from sandbox_engine import graph_store
    kg = graph_store.KnowledgeGraph(ROOT / "data" / "sandbox.lbug")
    return (lambda question: answering.ask_rag(kg, question)), (lambda result: answering.followups_for(kg, result))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", default="", help="comma-separated chain ids")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    only = {x for x in args.only.split(",") if x}
    chains = [c for c in CHAINS if not only or c.id in only]
    ask, followups = _in_process()
    results = [ChainResult(c, run_chain(c, ask, followups)) for c in chains]
    report = render(results)
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report, encoding="utf-8")
    print(report)
    print(f"\nwritten to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
