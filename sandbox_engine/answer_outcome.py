"""The one shape of an answer.

Every response ``ask_rag`` returns -- answer, refusal, retry or failure -- is
built by :func:`answer_outcome`. An answerer states what it knows (the text,
the grade, the evidence, the route) and the wire fields are derived here, so a
new field is added once and no route can forget it.
"""

from __future__ import annotations

import html
import re
from datetime import date
from typing import Any, Sequence

from .provenance import EvidenceRef, GradedAnswer, citation_tags, summarise_sources

#: Evidence kinds that are the filing's own prose rather than a figure line.
PROSE_KINDS = ("DocumentChunk", "RiskFactor", "Filing excerpt", "Business overview")
_PERIOD_WORDS = {"3M": "Quarter ended", "6M": "Six months ended",
                 "9M": "Nine months ended", "FY": "Fiscal year ended",
                 "instant": "As of"}
_SOURCE_QUOTE_CHARS = 400
_SEC_ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")


# ── Reading evidence ──────────────────────────────────────────────────────────

def clip_words(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def figure_parts(ev: EvidenceRef) -> "tuple[str, str, str, str] | None":
    """``(line item, period in words, value, currency)`` of a figure line, or None.

    Reads the line ``build_evidence`` wrote ("Net Sales (9M-2026-06-27) — ...
    value=364,357.00 USD, period 9M ending 2026-06-27"); the value is shown as
    printed, trailing zero decimals dropped, never rescaled.
    """
    if ev.kind in PROSE_KINDS:
        return None
    text = re.sub(r"\s+", " ", html.unescape(ev.text)).strip()
    value = re.search(r"value=(-?[\d,]+(?:\.\d+)?)\s*([A-Z]{3})?", text)
    if not value:
        return None
    item = re.split(r" \(| — |: ", text, maxsplit=1)[0].strip()
    number = value.group(1)
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    currency = value.group(2) or ""
    # "Gross Margin (%)" is a percentage the evidence line still labels USD.
    if "(%)" in text.split(" — ", 1)[0]:
        number, currency = f"{number}%", ""
    period = ""
    span = re.search(r"period (3M|6M|9M|FY|instant) ending (\d{4}-\d{2}-\d{2})", text)
    if span:
        try:
            end = date.fromisoformat(span.group(2))
            period = f"{_PERIOD_WORDS[span.group(1)]} {end:%b} {end.day}, {end.year}"
        except ValueError:
            period = ""
    elif (raw := re.search(r"period ([A-Za-z0-9-]+)", text)):
        period = raw.group(1)
    return item, period, number, currency


def passage(ev: EvidenceRef) -> str:
    """A prose line's passage: no display label, no entities, no trailer."""
    text = re.sub(r"\s+", " ", html.unescape(ev.text)).strip()
    if ev.kind in PROSE_KINDS and " — " in text:
        text = text.split(" — ", 1)[1]
    return re.sub(r";\s*(?:10-K|10-Q|8-K|20-F)\b[^;]*prose\s*$", "", text).strip()


def readable_evidence(ev: EvidenceRef) -> str:
    """One evidence line as a reader should see it.

    A figure reads "Net Sales · Nine months ended Jun 27, 2026 · 364,357 USD";
    a passage is the filing's own words without the display label, HTML
    entities or the edge description the evidence block appends. Anything
    else is returned as written.
    """
    figure = figure_parts(ev)
    if figure:
        item, period, number, currency = figure
        return " · ".join(p for p in (item, period, f"{number} {currency}".strip()) if p)
    if ev.kind in PROSE_KINDS:
        return passage(ev)
    return ev.text


# ── Sources ───────────────────────────────────────────────────────────────────

def edgar_url(cik: str, form: str, accession: str) -> str:
    """A link a reader can follow to the filing on SEC EDGAR.

    The filing's own index page when the graph holds a real SEC accession
    number; otherwise the issuer's EDGAR filing list for that form, which is
    exact about *who* and *what* even when the document id is not stored.
    """
    digits = re.sub(r"\D", "", cik or "")
    if not digits:
        return ""
    cik_n = str(int(digits))
    if accession and _SEC_ACCESSION.match(accession):
        return (f"https://www.sec.gov/Archives/edgar/data/{cik_n}/"
                f"{accession.replace('-', '')}/{accession}-index.htm")
    params = f"action=getcompany&CIK={digits.zfill(10)}"
    if form:
        params += f"&type={form.replace(' ', '+')}"
    return f"https://www.sec.gov/cgi-bin/browse-edgar?{params}&dateb=&owner=include&count=40"


def sources_for(evidence_refs: Sequence[EvidenceRef], used_tags: Sequence[str]) -> list[dict[str, Any]]:
    """The cited evidence, one record per tag, for the Sources list.

    Built from the EvidenceRefs retrieval issued -- never from model text -- so
    a source can only be something the grader checked the answer against. Each
    record carries the evidence line itself as the quote, and where it is filed.
    """
    by_tag = {e.tag: e for e in evidence_refs}
    out: list[dict[str, Any]] = []

    def text(value: Any) -> str:
        # The graph hands dates and integers back as such; the wire is JSON.
        return "" if value is None else str(value)

    for tag in used_tags:
        ref = by_tag.get(tag)
        if ref is None:
            continue
        web = text(ref.source_url)
        out.append({
            "tag": tag,
            "kind": "web" if web else "filing",
            # The same reading the answer shows; the full line stays in
            # ``evidence_refs`` for the provenance view.
            "quote": clip_words(readable_evidence(ref), _SOURCE_QUOTE_CHARS),
            "provenance": text(ref.provenance),
            "ticker": text(ref.source_ticker),
            "form": text(ref.source_form_type),
            "fiscal_year": text(ref.source_fiscal_year),
            "fiscal_period": text(ref.source_fiscal_period),
            "filing_date": text(ref.source_filing_date),
            "period_end": text(ref.source_period_end),
            "section": text(ref.source_section),
            "cite": ref.cite(),
            "url": web or edgar_url(text(ref.source_cik), text(ref.source_form_type),
                                    text(ref.source_accession)),
        })
    return out


# ── The outcome ───────────────────────────────────────────────────────────────

def cited_tags(text: str, tag_map: dict[str, Any]) -> list[str]:
    """The issued tags *text* cites, in tag order."""
    return sorted({t for t in citation_tags(text) if t in tag_map}, key=lambda x: int(x[1:]))


def graph_metrics(*, max_hop_depth: int = 0, node_count: int = 0, edge_count: int = 0) -> dict[str, int]:
    """The ``graph_metrics`` block.

    Plain counts of what was actually traversed, so a client can report reach
    and shape without re-deriving them. ``node_count``/``edge_count`` count the
    subgraph, not the corpus: the number that matters when asking whether a
    question was answered from context or from the model's memory is how much
    context it was given.
    """
    return {
        "max_hop_depth": int(max_hop_depth),
        "node_count": int(node_count),
        "edge_count": int(edge_count),
    }


def _grade_fields(graded: "GradedAnswer | None") -> dict[str, Any]:
    """What the grader said, or the empty form of it when it did not run.

    ``verdict`` is then ``None``: not graded, never a silent pass or refusal.
    """
    if graded is None:
        return {"verdict": None, "gap": False, "provenance_mix": {}, "provenance": [],
                "coverage": None, "omissions": [], "invented_tags": [],
                "ungrounded_figures": [], "misattributed": [], "violations": []}
    return {
        "verdict": graded.verdict,
        "gap": graded.gap,
        "provenance_mix": graded.mix,
        "provenance": [
            {"text": v.text, "provenance": v.provenance, "cites": v.cites,
             "figures": v.figures, "ungrounded": v.ungrounded,
             "unknown_cites": v.unknown_cites, "misattributed": v.misattributed,
             "reason": v.reason}
            for v in graded.verdicts
        ],
        "coverage": graded.coverage.to_wire() if graded.coverage else None,
        "omissions": graded.omissions(),
        "invented_tags": list(graded.invented_tags),
        "ungrounded_figures": list(graded.ungrounded_figures),
        "misattributed": list(graded.misattributed),
        "violations": graded.violations(),
    }


def answer_outcome(
    question: str,
    text: str,
    *,
    route: "str | None",
    ticker: "str | None" = None,
    graded: "GradedAnswer | None" = None,
    evidence: Sequence[EvidenceRef] = (),
    tag_map: "dict[str, Any] | None" = None,
    graph: "dict[str, Any] | None" = None,
    timer: Any = None,
    **fields: Any,
) -> dict[str, Any]:
    """One response, with every field a client reads.

    Cited tags, sources, grade fields, counts and the provenance summary are
    derived from the arguments. ``fields`` is applied last: it adds what only
    one route says (``status``, ``answered_by``, ``flow``) and overrides a
    derived value where the route knows better, such as a forced ``verdict``.
    ``timer`` supplies the stage latencies.
    """
    tag_map = tag_map or {}
    used = fields.pop("used_tags", None)
    if used is None:
        used = cited_tags(text, tag_map)
    nodes = (graph or {}).get("nodes") or []
    edges = (graph or {}).get("edges") or []
    out: dict[str, Any] = {
        "question": question,
        "text": text,
        "answer": text,
        "reasoning": "",
        "route": route,
        "ticker": ticker,
        "grounded": bool(used),
        "used_tags": used,
        "tag_map": tag_map,
        "evidence_refs": [e.block() for e in evidence],
        "sources": sources_for(evidence, used),
        "graph": graph,
        "context_entities": len(nodes),
        "context_edges": len(edges),
        "flow": "",
        "graph_metrics": graph_metrics(),
        "stage_latencies_ms": timer.as_wire() if timer is not None else {},
        "background_task_scheduled": False,
        **_grade_fields(graded),
    }
    out.update(fields)
    # What the answer cited, summed from the sources as sent (ADR-0011).
    out["provenance_summary"] = summarise_sources(out["sources"])
    return out
