"""``EXPLAINED_BY``: link each reported number to the prose that discusses it.

Deterministic and model-free (AGENTS.md section 2). For one parsed filing, a
number is linked to the MD&A and notes passages *of the same filing* that discuss
its topic: a statement line item by its label as whole words, an inline-XBRL
fact by the canonical metric its tag maps to (``xbrl_metrics``), and only for the
period the filing reports on. Nothing here can cross issuers: both ends come
from one :class:`~sandbox_engine.parser.ExtractionResult`.

The link says "this passage discusses this number", not "this passage proves
it": ``score`` (the number of mentions) orders candidates and never changes a
provenance tag, which retrieval assigns from the node's source.
"""

from __future__ import annotations

import re
from typing import Any, Sequence

from .xbrl_metrics import METRICS, WEAK_PHRASES

__all__ = [
    "MAX_LINKS_PER_FACT",
    "explained_by_fact_rows",
    "explained_by_filing_rows",
    "explained_by_rows",
    "link_facts_to_filings",
]

#: Links kept per number: enough to cite, few enough to stay readable.
MAX_LINKS_PER_FACT = 3
#: Item codes that hold management's discussion, per form. 8-K prose is short and
#: all of it is the event's own explanation, so any item counts.
_MDNA_ITEMS = {"10-K": {"7"}, "10-Q": {"2"}}
#: Line items too generic to say anything about a passage ("Other" appears in
#: nearly every paragraph of every filing).
_GENERIC = frozenset({
    "other", "total", "net", "income", "expense", "expenses", "assets", "liabilities",
    "equity", "cash", "tax", "taxes", "interest", "gain", "loss", "change", "other income",
    "other expense", "other assets", "other liabilities", "other income (expense), net",
})
_PERIOD_SUFFIX = re.compile(r"\s*\((?:FY|\d+M|Q\d)[^)]*\)\s*$")


def _label(metric: dict[str, Any]) -> str:
    """The line item's plain-English name: ``canonical_name`` without its
    ``(FY-2025-09-27)`` period suffix. (``reported_label`` is the *column
    header* as printed, not the line item, so it is not used.)"""
    raw = _PERIOD_SUFFIX.sub("", str(metric.get("canonical_name", "")))
    return re.sub(r"\s+", " ", raw).strip().lower()


def explained_by_rows(
    metrics: dict[str, dict[str, Any]],
    chunks: list[dict[str, Any]],
    form_type: str,
) -> list[dict[str, Any]]:
    """``EXPLAINED_BY`` rows for one filing.

    *chunks* are the filing's ``NarrativeChunk`` rows (with ``item_code`` and
    ``text``), in document order. Ties on score break by document order, so the
    output is the same on every run.
    """
    allowed = _MDNA_ITEMS.get(form_type.upper())
    pool = [c for c in chunks if allowed is None or c["item_code"] in allowed]
    rows: list[dict[str, Any]] = []
    for metric_id, metric in metrics.items():
        label = _label(metric)
        if len(label) < 5 or label in _GENERIC:
            continue  # "tax", "other": says nothing about a passage
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])")
        scored = []
        for chunk in pool:
            hits = len(pattern.findall(str(chunk["text"]).lower()))
            if hits:
                scored.append((-hits, chunk["chunk_index"], chunk["id"], hits))
        for _, _, chunk_id, hits in sorted(scored)[:MAX_LINKS_PER_FACT]:
            rows.append({"from": metric_id, "to": chunk_id,
                         "method": "label-match", "score": float(hits)})
    return rows


# ---------------------------------------------------------------------------
# XBRL API facts (sandbox_engine.xbrl_companyfacts)
# ---------------------------------------------------------------------------

#: Items holding management's discussion and the notes, per form. 10-K Item 8 and
#: 10-Q Item 1 are the financial statements and their footnotes.
_NARRATIVE_ITEMS = {"10-K": {"7", "8"}, "10-Q": {"1", "2"}}


def _digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _base_form(form: Any) -> str:
    return str(form or "").upper().removesuffix("/A")


def link_facts_to_filings(
    facts: Sequence[dict[str, Any]], filings: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """``REPORTS_METRIC`` arcs from each staged filing to the facts it reported.

    A fact belongs to the filing with its accession number and the same CIK. A
    filing whose header gave no accession is matched by form and reporting
    period instead: the fact's accession is taken to be that filing's when the
    latest period it reports is the filing's ``period_end_date``. A fact whose
    filing is not among *filings* gets no arc (it keeps its CIK stamp and
    accession).
    """
    by_cik: dict[str, list[dict[str, Any]]] = {}
    for filing in filings:
        by_cik.setdefault(str(filing.get("cik", "")), []).append(filing)
    own_end: dict[tuple[str, str], str] = {}
    for fact in facts:
        key = (fact["cik"], _digits(fact.get("accession_number")))
        own_end[key] = max(own_end.get(key, ""), str(fact["period_end"]))
    arcs: list[dict[str, Any]] = []
    for fact in facts:
        accession = _digits(fact.get("accession_number"))
        for filing in by_cik.get(fact["cik"], []):
            filed_accession = _digits(filing.get("accession_number"))
            if filed_accession:
                hit = filed_accession == accession
            else:
                hit = (_base_form(filing.get("form_type")) == _base_form(fact.get("form_type"))
                       and str(filing.get("period_end_date", ""))[:10] == own_end[(fact["cik"], accession)])
            if hit:
                arcs.append({"from": filing["id"], "to": fact["id"],
                             "value": float(fact["value"]), "currency": fact.get("unit", "")})
    return arcs


_PATTERNS: dict[str, re.Pattern[str]] = {}


def _pattern(key: str) -> re.Pattern[str]:
    if key not in _PATTERNS:
        metric = METRICS[key]
        phrases = [re.escape(metric.label.lower()), *(w for w in metric.words if w not in WEAK_PHRASES)]
        _PATTERNS[key] = re.compile(r"(?<![a-z0-9])(?:" + "|".join(phrases) + r")(?![a-z0-9])")
    return _PATTERNS[key]


def explained_by_fact_rows(
    facts: Sequence[dict[str, Any]],
    chunks: Sequence[dict[str, Any]],
    filings: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """``EXPLAINED_BY`` rows from XBRL API facts to the narrative of the same CIK and fiscal period.

    *chunks* are ``NarrativeChunk`` rows (``id``, ``cik``, ``item_code``,
    ``text``, ``chunk_index``) each with the ``filing_id`` it came from;
    *filings* are the ``Filing`` rows. A fact is linked to a passage of its own
    issuer's filing whose reporting period ends when the fact's period ends --
    the filing's own year, quarter or year-to-date figures, not the prior-year
    comparatives it also prints -- and only inside MD&A and the notes. The
    passage must name the metric as whole words. Deterministic: ties on the
    number of mentions break by document order. A filing whose CIK differs from
    its chunk's is a pipeline fault, not a link.
    """
    filing_by_id = {f["id"]: f for f in filings}
    pools: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for chunk in chunks:
        filing = filing_by_id.get(chunk["filing_id"])
        if filing is None or not str(filing.get("period_end_date", ""))[:10]:
            continue
        if str(filing.get("cik", "")) != str(chunk["cik"]):
            raise ValueError(f"chunk {chunk['id']} (CIK {chunk['cik']}) sits under a filing of CIK {filing.get('cik')}")
        if chunk["item_code"] not in _NARRATIVE_ITEMS.get(_base_form(filing["form_type"]), set()):
            continue
        pools.setdefault((str(chunk["cik"]), str(filing["period_end_date"])[:10]), []).append(chunk)

    rows: list[dict[str, Any]] = []
    for fact in facts:
        if fact.get("provenance_tag") != "STATED" or fact["canonical_name"] not in METRICS:
            continue
        pattern = _pattern(fact["canonical_name"])
        scored = []
        for chunk in pools.get((fact["cik"], str(fact["period_end"])[:10]), []):
            hits = len(pattern.findall(str(chunk["text"]).lower()))
            if hits:
                scored.append((-hits, chunk["chunk_index"], chunk["id"], hits))
        for _, _, chunk_id, hits in sorted(scored)[:MAX_LINKS_PER_FACT]:
            rows.append({"from": fact["id"], "to": chunk_id, "method": "xbrl-label-match", "score": float(hits)})
    return rows


# ---------------------------------------------------------------------------
# One filing: every fact, table or inline XBRL, to the prose of the same filing
# ---------------------------------------------------------------------------

#: Method written on a link made by a statement line item's own label.
LABEL_METHOD = "label-match"
#: Method written on a link made by the canonical metric an XBRL tag maps to.
TOPIC_METHOD = "topic-match"
#: ``period_end`` stored when a column header printed only a year.
_NO_DATE = "0001-01-01"


def _is_current_period(fact: dict[str, Any], filing: dict[str, Any]) -> bool:
    """Whether *fact* is for the period *filing* reports on.

    A 10-K also prints the two prior years and a 10-Q the same quarter a year
    earlier; those figures belong to another filing's MD&A, and linking them
    here would explain FY2024 with prose about FY2025. An 8-K reports an event,
    not a period, so all of its figures are its own. A filing whose own period
    is unknown cannot exclude anything.
    """
    form = _base_form(filing.get("form_type"))
    if form == "8-K":
        return True
    filing_end = str(filing.get("period_end_date") or "")[:10]
    if not filing_end or filing_end == _NO_DATE:
        return True
    end = str(fact.get("period_end") or "")[:10]
    if end and end != _NO_DATE:
        return end == filing_end
    # A header that printed only a year: the filing's own year, on a 10-K.
    return (form == "10-K" and str(fact.get("period_code")) == "FY"
            and fact.get("fiscal_year") not in (None, "", -1)
            and fact.get("fiscal_year") == filing.get("fiscal_year"))


def _topic_key(fact: dict[str, Any]) -> str:
    """The canonical metric key an inline-XBRL fact stands for, else ``""``."""
    name = str(fact.get("canonical_name") or "")
    return name if fact.get("fact_origin") == "xbrl" and name in METRICS else ""


def explained_by_filing_rows(
    facts: Sequence[dict[str, Any]],
    chunks: Sequence[dict[str, Any]],
    filing: dict[str, Any],
) -> list[dict[str, Any]]:
    """``EXPLAINED_BY`` rows from one filing's facts to that filing's own prose.

    *facts* are ``MetricFact`` rows (``id``, ``canonical_name``, ``fact_origin``,
    ``period_end``, ``period_code``, ``fiscal_year``), *chunks* the filing's
    ``NarrativeChunk`` rows (``id``, ``item_code``, ``text``, ``chunk_index``),
    *filing* its ``Filing`` row. Only MD&A and the notes are candidates
    (``_NARRATIVE_ITEMS``; any item of an 8-K). A fact must be for the filing's
    own period (:func:`_is_current_period`) and the passage must name its topic
    as whole words: the metric's phrases for an XBRL fact that maps to one, the
    line item's own label for a statement row. Up to ``MAX_LINKS_PER_FACT``
    passages per fact, most mentions first, ties in document order, so the output
    is identical on every run. ``score`` orders; it never decides a tag.
    """
    form = _base_form(filing.get("form_type"))
    allowed = _NARRATIVE_ITEMS.get(form)
    pool = [c for c in chunks if allowed is None or c["item_code"] in allowed]
    lowered = [(c, str(c["text"]).lower()) for c in pool]
    # One scan per distinct topic: a tag reported in 17 contexts is one topic.
    scanned: dict[tuple[str, str], list[tuple[int, int, str, int]]] = {}
    rows: list[dict[str, Any]] = []
    for fact in facts:
        if not _is_current_period(fact, filing):
            continue
        key = _topic_key(fact)
        if key:
            method, topic, pattern = TOPIC_METHOD, key, _pattern(key)
        elif fact.get("fact_origin") == "xbrl":
            continue  # an unmapped tag has no prose vocabulary
        else:
            label = _label(fact)
            if len(label) < 5 or label in _GENERIC:
                continue  # "tax", "other": says nothing about a passage
            method, topic = LABEL_METHOD, label
            pattern = re.compile(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])")
        if (method, topic) not in scanned:
            hits = []
            for chunk, text in lowered:
                count = len(pattern.findall(text))
                if count:
                    hits.append((-count, chunk["chunk_index"], chunk["id"], count))
            scanned[(method, topic)] = sorted(hits)[:MAX_LINKS_PER_FACT]
        for _, _, chunk_id, count in scanned[(method, topic)]:
            rows.append({"from": fact["id"], "to": chunk_id, "method": method, "score": float(count)})
    return rows
