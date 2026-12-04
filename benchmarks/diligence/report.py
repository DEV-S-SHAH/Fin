"""Aggregate grades into section scores, failure classes and engine focus areas."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from .bank import Bank, Question
from .graders import (Grade, grade_display, grade_extraction, grade_fulfilment, is_gap, mark_duplicates)
from . import graders as g
from .kinds import Kind, classify
from .runner import Capture

#: failure class -> (engine area, where to look). The report's focus ranking.
AREA: dict[str, tuple[str, str]] = {
    g.NO_SUBJECT: ("subject scope", "a question with no company name has nothing to scope to"),
    g.WRONG_ENTITY: ("entity resolution", "product / segment / generic words matched an unrelated registrant"),
    g.MULTI_COMPANY: ("entity resolution", "a named competitor is treated as a co-subject"),
    g.GENERAL_ROUTE: ("routing", "an issuer question was sent to the general-finance route"),
    g.METRIC_MISMATCH: ("fact resolver", "answered a different metric than the one asked"),
    g.OFF_TOPIC: ("narrative retrieval", "the passage shares few terms with the question"),
    g.DUPLICATE: ("narrative retrieval", "different questions return the same passage"),
    g.NO_FIGURE: ("fact coverage", "a figure question answered without a figure"),
    g.ONE_PERIOD: ("fact resolver", "a trend question answered with one period"),
    g.PARTS_MISSED: ("answer composition", "a multi-part question covered only some parts"),
    g.GAP_HONEST: ("corpus coverage", "the evidence needed was not read or does not exist in the corpus"),
    g.GAP_UNNAMED: ("gap messaging", "a GAP that does not say what document would hold the answer"),
    g.NO_EVIDENCE: ("extraction", "no evidence reached the answer"),
    g.FOREIGN_EVIDENCE: ("company isolation", "evidence filed by another issuer"),
    g.ROUTER_TEXT: ("display", "internal routing text shown as the answer"),
    g.NO_CITATION: ("display", "an answer with no citation"),
    g.DANGLING_CITE: ("display", "a citation with no source behind it"),
    g.TRUNCATED: ("display", "answer ends mid-sentence"),
    g.ERROR: ("engine", "the call raised"),
}


@dataclass
class Row:
    question: Question
    kind: Kind
    seconds: float
    verdict: str
    route: str
    extraction: Grade
    display: Grade
    fulfilment: Grade
    text: str

    @property
    def fulfilled(self) -> bool:
        return self.fulfilment.score >= 0.75

    @property
    def outcome(self) -> str:
        if self.fulfilled:
            return "fulfilled"
        if self.fulfilment.flags == [g.GAP_HONEST]:
            return "honest-gap"
        if self.fulfilment.score >= 0.4:
            return "partial"
        return "failed"


def grade_all(bank: Bank, captures: list[Capture]) -> list[Row]:
    by_n = {q.number: q for q in bank.questions}
    payloads = {c.number: c.payload for c in captures}
    rows: list[Row] = []
    for c in captures:
        q = by_n[c.number]
        kind = classify(q.text)
        rows.append(Row(q, kind, c.seconds, str(c.payload.get("verdict") or "-"),
                        str(c.payload.get("route") or "-"),
                        grade_extraction(c.payload, bank.ticker),
                        grade_display(c.payload, c.error),
                        grade_fulfilment(c.payload, q, bank.ticker, kind, c.error),
                        " ".join(str(c.payload.get("text") or c.error).split())))
    fulfil = {r.question.number: r.fulfilment for r in rows}
    mark_duplicates(fulfil, payloads)
    return rows


_ROUTING = {g.NO_SUBJECT, g.WRONG_ENTITY, g.MULTI_COMPANY, g.GENERAL_ROUTE}


def root_causes(r: Row) -> list[str]:
    """The flags that explain why a question was not fulfilled, without their symptoms.

    A question that never reached an issuer shows router text, no citation and no
    evidence; those follow from the routing failure and are not separate causes.
    """
    ful = [f for f in r.fulfilment.flags]
    routed = [f for f in ful if f in _ROUTING]
    if routed:
        return routed
    out = [f for f in ful if f != g.GAP_HONEST]
    if g.GAP_HONEST in ful:
        out.append(g.GAP_HONEST)  # evidence was not read, or is not in the corpus
        out += [f for f in r.display.flags if f == g.GAP_UNNAMED]
    else:
        out += [f for f in r.display.flags if f not in (g.ROUTER_TEXT,)]
        out += [f for f in r.extraction.flags if f != g.NO_EVIDENCE]
    return out


def summarise(rows: list[Row]) -> dict[str, Any]:
    n = len(rows) or 1
    outcome = Counter(r.outcome for r in rows)
    flags = Counter(f for r in rows for gr in (r.fulfilment, r.display, r.extraction) for f in gr.flags)
    focus: dict[str, dict[str, Any]] = defaultdict(lambda: {"count": 0, "questions": set(), "why": set()})
    for r in rows:
        if r.fulfilled:
            continue
        for f in root_causes(r):
            area, why = AREA.get(f, ("other", f))
            focus[area]["count"] += 1
            focus[area]["questions"].add(r.question.number)
            focus[area]["why"].add(why)
    sections: dict[str, dict[str, Any]] = {}
    for r in rows:
        s = sections.setdefault(r.question.section, {"title": r.question.section_title, "n": 0, "fulfilled": 0,
                                                     "honest-gap": 0, "partial": 0, "failed": 0})
        s["n"] += 1
        s[r.outcome] += 1
    mean = lambda xs: round(sum(xs) / len(xs), 3) if xs else 0.0  # noqa: E731
    return {
        "n": len(rows),
        "outcome": {k: outcome.get(k, 0) for k in ("fulfilled", "partial", "honest-gap", "failed")},
        "fulfilment_rate": round(outcome.get("fulfilled", 0) / n, 3),
        "scores": {"extraction": mean([r.extraction.score for r in rows]),
                   "display": mean([r.display.score for r in rows]),
                   "fulfilment": mean([r.fulfilment.score for r in rows])},
        "flags": dict(flags.most_common()),
        "focus": sorted(({"area": a, "affected": len(v["questions"]), "questions": sorted(v["questions"]),
                          "why": sorted(v["why"])} for a, v in focus.items()),
                        key=lambda d: -d["affected"]),
        "sections": sections,
        "kinds": {k.value: sum(1 for r in rows if r.kind is k and r.fulfilled) for k in Kind},
        "kind_totals": {k.value: sum(1 for r in rows if r.kind is k) for k in Kind},
        "p95_seconds": sorted(r.seconds for r in rows)[int(0.95 * (len(rows) - 1))] if rows else 0.0,
    }


def render(company: str, rows: list[Row], summary: dict[str, Any]) -> str:
    o = summary["outcome"]
    out = [f"# Due-diligence eval — {company}", "",
           f"{summary['n']} questions · **fulfilled {o['fulfilled']}** · partial {o['partial']} · "
           f"honest GAP {o['honest-gap']} · failed {o['failed']} · p95 {summary['p95_seconds']}s", "",
           f"Mean scores — extraction {summary['scores']['extraction']} · display "
           f"{summary['scores']['display']} · fulfilment {summary['scores']['fulfilment']}", "",
           "## Focus areas (most questions affected first)", ""]
    for f in summary["focus"]:
        out.append(f"- **{f['area']}** — {f['affected']} questions: {'; '.join(f['why'])}  \n"
                   f"  Q{', Q'.join(str(x) for x in f['questions'][:30])}")
    out += ["", "## By section", "", "| § | Section | n | fulfilled | partial | honest GAP | failed |", "|---|---|--:|--:|--:|--:|--:|"]
    for k, s in sorted(summary["sections"].items()):
        out.append(f"| {k} | {s['title']} | {s['n']} | {s['fulfilled']} | {s['partial']} | {s['honest-gap']} | {s['failed']} |")
    out += ["", "## By question kind", "", "| kind | fulfilled | of |", "|---|--:|--:|"]
    for k, tot in summary["kind_totals"].items():
        out.append(f"| {k} | {summary['kinds'][k]} | {tot} |")
    out += ["", "## Failure flags", ""] + [f"- `{k}` × {v}" for k, v in summary["flags"].items()]
    out += ["", "## Every question", ""]
    for r in rows:
        flags = sorted({f for gr in (r.fulfilment, r.display, r.extraction) for f in gr.flags})
        out += [f"**Q{r.question.number}** [{r.kind.value}] {r.question.text}  \n"
                f"{r.outcome.upper()} · {r.verdict} · {r.route} · {r.seconds}s · "
                f"ext {r.extraction.score:.1f} / disp {r.display.score:.1f} / ful {r.fulfilment.score:.1f}"
                f"{' · ' + ', '.join(flags) if flags else ''}  \n"
                f"> {r.text[:300]}{'…' if len(r.text) > 300 else ''}", ""]
    return "\n".join(out)
