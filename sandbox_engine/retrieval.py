"""Company-scoped retrieval: one module, one interface, the cache inside it.

``Retriever.retrieve(question, ticker=...)`` returns the nodes, edges, tags and
seeds the prompt is built from. Every rule that keeps one issuer's evidence out
of another issuer's answer (AGENTS.md section 2, company isolation) lives in
this file and is tested through that one call (``tests/test_retrieval.py``):

* filings are the issuer's own (``SUBMITTED``), narrowed by its own
  ``FiscalCalendar`` -- never "fiscal year = calendar year";
* a question that names issuers is answered from those issuers' filings only;
* segments, disclosure events, risk factors and causal relations, which are
  keyed by name or have no edge to a filing, are scoped to the issuer's own
  filings (ADR-0002, defect 2).

The cache is owned by a ``Retriever``, which is bound to one graph, so a result
read from one graph can never be served for another and a test gets a fresh
cache by constructing a fresh ``Retriever``. Provenance is not decided here:
``provenance.build_evidence`` tags what this returns.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
import weakref
from collections import Counter, OrderedDict
from typing import Any, Iterable, NamedTuple, Sequence

from .provenance import _Alias, issuer_forms, issuer_in_text
from .question_terms import _terms, _topic_terms


log = logging.getLogger(__name__)


class Retrieval(NamedTuple):
    """What retrieval hands the prompt builder. A 4-tuple, so it unpacks."""

    nodes: list[dict]
    edges: list[dict]
    tag_map: dict[str, str]
    seed_ids: list[str]


def merge_nodes(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse repeated *ids*, then make every remaining label unique.

    Identity in this graph is the id -- ticker, accession number, or a
    content-addressed ``stable_id`` -- never the name. Two rules follow, and
    they pull in opposite directions, so both are applied here rather than
    trusted to each call site:

    1. Same id means same node. Re-emit it once; a repeat is the same node
       arriving by two paths, and appending it twice makes the renderer draw
       two overlapping boxes for one entity.
    2. Same *name* does not mean same node. A name collision must be broken in
       the label, not resolved by merging. Merging on name is how six distinct
       issuers that happen to share a legal name get collapsed into one node
       with one node's edges.
    """
    by_id: dict[str, dict[str, Any]] = {}
    for node in nodes:
        nid = node.get("id")
        if nid is None:
            continue
        existing = by_id.get(nid)
        if existing is None:
            by_id[nid] = dict(node)
            continue
        # Same node, second sighting: keep the richer description rather than
        # letting whichever query ran last overwrite it with a bare one.
        for key, value in node.items():
            if len(str(value or "")) > len(str(existing.get(key) or "")):
                existing[key] = value

    merged = list(by_id.values())
    collisions = Counter(n.get("name", "") for n in merged)
    for node in merged:
        if collisions[node.get("name", "")] > 1:
            hint = node.pop("label_hint", "") or str(node.get("id", ""))
            node["name"] = f"{node['name']} · {hint}"
        else:
            node.pop("label_hint", None)
    return merged


def merge_edges(edges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse repeated ``(source, target, relation)`` triples.

    The retrieval path fans out over several Cypher queries, so the same edge
    can be reached more than once -- a filing's edge to its net-sales metric
    arrives once per query that touches that pair. Duplicates are not merely
    redundant rows: the renderer draws one arrow per entry, so the graph comes
    back looking like it has parallel edges the database does not have.
    """
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for edge in edges:
        key = (edge.get("source"), edge.get("target"), edge.get("relation"))
        if key in seen:
            continue
        seen.add(key)
        out.append(edge)
    return out


#: Spellings a question may use for a segment name the filing abbreviates.
#: Filers write "U.S." in a country table and "United States" in prose, so a
#: substring test over the raw question misses the segment a question is plainly
#: asking about. Kept to abbreviations that are genuinely ambiguous in a filing
#: and so worth expanding; an ordinary name already matches itself.
_SEGMENT_ALIASES: dict[str, tuple[str, ...]] = {
    "u.s": ("united states", "usa", "america", "united states of america"),
    "us": ("united states", "usa", "u.s", "america"),
    "uk": ("united kingdom", "britain", "great britain"),
    "uae": ("united arab emirates",),
    "greater china": ("china", "mainland china"),
    "rest of asia pacific": ("asia pacific", "rest of asia", "asia"),
    "rest of world": ("other countries", "other"),
    "other countries": ("rest of world", "other"),
    "emea": ("europe", "middle east", "africa"),
    "apac": ("asia pacific", "asia"),
}


def _segment_name_matches(name_l: str, q_low: str) -> bool:
    """Whether a segment name, or a known spelling of it, occurs in the question.

    Matched on word boundaries rather than as a bare substring, so "us" does not
    fire on "because", "industry" or "focus" -- all of which a substring test
    would match, seeding the United States segment for a question that never
    mentioned a country.
    """
    if not name_l:
        return False
    candidates = (name_l,) + _SEGMENT_ALIASES.get(name_l, ())
    return any(
        re.search(rf"(?<![a-z0-9]){re.escape(candidate)}(?![a-z0-9])", q_low)
        for candidate in candidates
    )


def _period_label(period_code, period_end) -> str:
    """A period a reader can check, from a metric's own period columns.

    ``period_code`` is the span (``3M``, ``6M``, ``9M``, ``FY``) and
    ``period_end`` the date it closes on. Two things are deliberately *not*
    rendered: an absent code yields no word rather than the string ``None``,
    and ``period_end`` is dropped when it is the ``0001-01-01`` sentinel that
    stands for "the column header printed only a year" -- 1319 of Microsoft's
    1897 metrics carry it, and printing it would be worse than printing nothing.
    """
    bits: list[str] = []
    code = str(period_code or "").strip()
    if code:
        bits.append(code)
    end_year = getattr(period_end, "year", None)
    if end_year and end_year > 1900:
        bits.append(f"ending {period_end.isoformat()}")
    if not bits:
        return ""
    return "period " + " ".join(bits)


#: Periods of one concept kept per issuer for an ordinary question. Three covers
#: "the latest quarter", "last quarter" and the comparative alongside them.
_MAX_PERIODS_PER_ISSUER = 3
#: ...and for a question that asks for the series itself.
_MAX_PERIODS_PER_ISSUER_SERIES = 16
_SERIES_WORDS = (
    "trend", "trends", "over the", "each quarter", "each year", "every quarter",
    "every year", "history", "historical", "by quarter", "by year", "yearly",
    "quarterly", "trajectory", "progression", "last n", "past n",
)


def _bound_metric_periods(
    candidates: list[tuple],
    q_low: str,
    filer: dict[str, str],
    metric_filers: dict[str, set[str]],
) -> list[tuple]:
    """Keep the most recent periods of each concept, per issuer.

    Grouping is by concept *and* issuer, so two companies reporting the same
    measure never crowd each other out -- trimming a comparison to one company
    would be worse than the token saving. Within a group the newest period ends
    first, and an undated period sorts last because the graph does not know
    which of them is the "most recent" the question asked for.
    """
    cap = (
        _MAX_PERIODS_PER_ISSUER_SERIES
        if any(word in q_low for word in _SERIES_WORDS)
        else _MAX_PERIODS_PER_ISSUER
    )
    groups: dict[tuple[str, str], list[tuple]] = {}
    for mid, _cname, _stype, _aclass, period_end, concept in candidates:
        issuers = sorted(
            {filer[acc] for acc in metric_filers.get(mid, set()) if acc in filer}
        )
        key = (concept, issuers[0] if issuers else "")
        groups.setdefault(key, []).append(
            (str(period_end or ""), mid, _cname, _stype, _aclass)
        )
    kept: list[tuple] = []
    for entries in groups.values():
        # Newest end date first; the second pass pins an undated period last
        # even though reverse sorting put its empty key at the tail already.
        entries.sort(key=lambda e: e[0], reverse=True)
        entries.sort(key=lambda e: e[0] == "")
        for _end, mid, cname, stype, aclass in entries[:cap]:
            kept.append((mid, cname, stype, aclass, None, ""))
    return kept


def _names_issuer(question: str, ticker: str, legal_name: str | None) -> bool:
    """Whether the question names this issuer, by ticker or by trading name.

    The stored legal names are "Apple Inc" and "MICROSOFT CORPORATION", neither
    of which appears in "Compare Apple and Microsoft" -- so a verbatim test finds
    no issuer in almost every real question and the scoping does nothing. The
    corporate suffix is what a person drops when they write the company, so it is
    stripped and the distinctive remainder matched on word boundaries. A short
    remainder ("3M", "IBM") is not matched here at all: a question is where a
    quantity gets written as "3M miles", and scoping that to 3M would pull the
    wrong filer into the prompt. The grader reads answers rather than questions
    and takes the opposite trade, which is why the two pass the same helper with
    different answers to that question -- not because either is the correct one
    in general.
    """
    for spelling in issuer_forms(ticker) + issuer_forms(legal_name):
        if issuer_in_text(question, _Alias(
            form=spelling.lower(),
            originals=frozenset({spelling}),
            issuers=frozenset({ticker}),
        ), short_names=False):
            return True
    return False


#: Words that make a question about the filing's structure. "risk" used to be
#: here, which sent every Section header of every selected filing (222 lines
#: for one Microsoft question) to the model alongside the risk factors, which
#: have their own layer and are what such a question actually needs.
_SECTION_INDEX_CUES = ("item", "section", "10-k", "10-q", "10k", "10q", "mda",
                       "management's", "management analysis")


def _wants_section_index(q_low: str) -> bool:
    """Whether a (lowercased) question is about the filing's item structure."""
    return any(cue in q_low for cue in _SECTION_INDEX_CUES)


#: Unanchored filings kept per form type: enough for "the latest 10-K" or "the
#: last few 8-Ks", far short of an issuer's whole filing history.
_FILINGS_KEPT_PER_FORM = 3


def _prune_filings(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    filing_meta: dict[str, tuple[str, str]],
    keep_per_form: int = _FILINGS_KEPT_PER_FORM,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop Filing nodes that carry nothing the question retrieved.

    A filing is kept when an edge runs from it to a retrieved non-company node
    (it reports a figure, holds a chunk, a section or an event), or when it is
    among the *keep_per_form* newest of its form by period end. *filing_meta*
    maps filing id -> ``(form_type, period_end)``. Edges touching a dropped
    filing go with it; node order is preserved.
    """
    types = {n["id"]: n.get("type") for n in nodes}
    anchored = {
        e["source"] for e in edges
        if types.get(e["source"]) == "Filing"
        and types.get(e["target"]) not in (None, "Company", "Filing")
    }
    by_form: dict[str, list[tuple[str, str]]] = {}
    for nid, kind in types.items():
        if kind == "Filing" and nid not in anchored:
            form, period_end = filing_meta.get(nid, ("", ""))
            by_form.setdefault(form or "", []).append((str(period_end or ""), nid))
    newest: set[str] = set()
    for entries in by_form.values():
        entries.sort(reverse=True)
        newest.update(nid for _end, nid in entries[:keep_per_form])
    dropped = {nid for nid, kind in types.items()
               if kind == "Filing" and nid not in anchored and nid not in newest}
    if not dropped:
        return nodes, edges
    return (
        [n for n in nodes if n["id"] not in dropped],
        [e for e in edges if e["source"] not in dropped and e["target"] not in dropped],
    )


def _owned_risk_ids(
    filing_ids: "Iterable[str]",
    risk_rows: "Iterable[Sequence[Any]]",
    causal_rows: "Iterable[Sequence[Any]]",
) -> tuple[set[str], set[str]]:
    """``(risk_factor_ids, causal_relation_ids)`` disclosed in *filing_ids*.

    ``RiskFactor`` and ``CausalRelation`` have no edge to a filing, so a graph
    query cannot scope them to one issuer, and ranking them by keyword alone
    handed a Microsoft question Tesla's risk factors. Their ids are
    content-addressed by the extractor (``ufgs_extract.extract_risk_factors``)
    from the filing id, so the owning filing is read back by recomputing the id,
    not guessed.

    *risk_rows* are ``(id, rf_header)``; *causal_rows* are
    ``(id, relation_type, subject_type, subject_name, object_name)``.
    """
    from .parser import stable_id

    filings = [f for f in filing_ids if f]
    rf_ids: set[str] = set()
    for rid, header in risk_rows:
        prefix = (header or "")[:60]
        if any(stable_id(fid, prefix) == rid for fid in filings):
            rf_ids.add(rid)
    cr_ids: set[str] = set()
    if rf_ids:
        for cid, rtype, stype, sname, oname in causal_rows:
            subject = (stype, sname)
            if any(stable_id(rid, rtype, subject, oname or "") == cid for rid in rf_ids):
                cr_ids.add(cid)
    return rf_ids, cr_ids


_OVERVIEW_RE = re.compile(
    r"^\s*(?:what|tell me)\b.{0,60}?\b(?:do|does|make|makes|sell|sells|business|overview)\b\s*\??\s*$"
    r"|\bwhat (?:is|are) .{0,40}?\bbusiness\b|\bdescribe .{0,40}?\bbusiness\b",
    re.I,
)


#: ``Item 1. Business`` but not ``Item 1A``/``1B``/``1C``.
_BUSINESS_ITEM_RE = re.compile(r"^\s*item\s+1\s*[.:\-\u2013\u2014]", re.I)
#: In units of ``_BIZ_WEIGHT`` (2 points each): four business terms' worth.
_BUSINESS_ITEM_BONUS = 4


def _is_overview_question(question: str) -> bool:
    """"What does NVIDIA do?" / "What is X's business?": the business itself."""
    return bool(_OVERVIEW_RE.search(question or ""))


_DEFAULT_CACHE_SIZE = 128


def _cache_key(question: str, ticker: str | None, fiscal_year: int | None,
               fiscal_quarter: str | None, form_type: str | None) -> tuple:
    q_hash = hashlib.sha256(question.lower().encode()).hexdigest()[:16]
    return (q_hash, ticker or "", fiscal_year or 0, fiscal_quarter or "", form_type or "")


class Retriever:
    """Company-scoped retrieval over one graph, with its own result cache."""

    def __init__(self, kg: Any, *, cache_size: int = _DEFAULT_CACHE_SIZE) -> None:
        self.kg = kg
        self.cache_size = cache_size
        self._cache: "OrderedDict[tuple, Retrieval]" = OrderedDict()
        #: The server answers on threads; an LRU reorders on every hit.
        self._lock = threading.Lock()

    def retrieve(
        self,
        question: str,
        *,
        ticker: str | None = None,
        fiscal_year: int | None = None,
        fiscal_quarter: str | None = None,
        form_type: str | None = None,
    ) -> Retrieval:
        """Nodes, edges, tags and seeds for *question*, scoped to *ticker*.

        ``fiscal_year`` / ``fiscal_quarter`` are resolved through the issuer's
        own fiscal calendar; ``form_type`` narrows to one form. Callers get
        copies, so mutating a result never changes what the next ask is served.
        """
        key = _cache_key(question, ticker, fiscal_year, fiscal_quarter, form_type)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
        if hit is None:
            hit = _retrieve(self.kg, question, ticker, fiscal_year, fiscal_quarter, form_type)
            if self.cache_size > 0:
                with self._lock:
                    self._cache[key] = hit
                    while len(self._cache) > self.cache_size:
                        self._cache.popitem(last=False)
        return Retrieval(list(hit.nodes), list(hit.edges), dict(hit.tag_map), list(hit.seed_ids))


_RETRIEVERS: "weakref.WeakKeyDictionary[Any, Retriever]" = weakref.WeakKeyDictionary()


def retriever_for(kg: Any) -> Retriever:
    """The retriever bound to *kg*, made on first use and dropped with the graph."""
    try:
        found = _RETRIEVERS.get(kg)
        if found is None:
            found = _RETRIEVERS.setdefault(kg, Retriever(kg))
        return found
    except TypeError:  # not weak-referenceable: no sharing, so no stale cache
        log.debug("%s cannot be weak-referenced; retrieval is uncached for it", type(kg).__name__)
        return Retriever(kg, cache_size=0)


def _retrieve(
    kg: Any,
    question: str,
    ticker: str | None = None,
    fiscal_year: int | None = None,
    fiscal_quarter: str | None = None,
    form_type: str | None = None,
) -> Retrieval:
    """Retrieves relevant entities and relations matching the question and tags them [E1], [E2]...

    Returns a :class:`Retrieval` ``(nodes, edges, tag_map, seed_ids)``. There is no formatted
    context string: the prompt is assembled from the evidence block, which
    carries each line's provenance, so a parallel rendering of the same graph
    would be a second thing to keep in step and nothing would read it.
    
    Temporal filters:
    - fiscal_year: Filter to specific fiscal year (e.g., 2024)
    - fiscal_quarter: Filter to specific quarter (e.g., "Q1", "FY")
    - form_type: Filter to specific form type (e.g., "10-K", "10-Q", "8-K")
    """
    q_low = question.lower()

    # Identify candidate seeds
    seed_nodes: list[dict] = []
    seen_ids: set[str] = set()
    #: Metric ids the question's own words matched. Drives the segment
    #: traversal below, which is what makes "long-lived assets in the United
    #: States" findable when the segment is spelled "U.S".
    matched_metrics: list[str] = []

    def add_node(nid: str, name: str, etype: str, desc: str = "", hint: str = ""):
        if nid not in seen_ids:
            seen_ids.add(nid)
            seed_nodes.append({"id": nid, "name": name, "label_hint": hint, "type": etype, "description": desc})

    # Include the core company - specifically filtered to resolved entity if given
    if ticker:
        companies = kg.execute("MATCH (c:Company {ticker: $ticker}) RETURN c.ticker, c.name, c.cik", {"ticker": ticker})
    else:
        companies = kg.execute("MATCH (c:Company) RETURN c.ticker, c.name, c.cik")
    for c in companies:
        add_node(c[0], c[1], "Company", f"Ticker: {c[0]}, CIK: {c[2]}", hint=c[0])

    # Build temporal filters for filings query
    temporal_where = []
    temporal_params: dict[str, Any] = {}
    if ticker:
        temporal_params["ticker"] = ticker
    if fiscal_year is not None:
        temporal_where.append("f.fiscal_year = $fiscal_year")
        temporal_params["fiscal_year"] = fiscal_year
    if fiscal_quarter is not None:
        temporal_where.append("f.fiscal_period = $fiscal_quarter")
        temporal_params["fiscal_quarter"] = fiscal_quarter
    if form_type is not None:
        temporal_where.append("f.form_type = $form_type")
        temporal_params["form_type"] = form_type

    # Fiscal-calendar-aware period range filtering.
    # Resolve fiscal_year/quarter to calendar dates using the issuer's
    # FiscalCalendar, so FY2026 means AAPL's Oct 2025-Sep 2026 but MSFT's
    # Jul 2025-Jun 2026 -- never assume fiscal year = calendar year.
    if ticker and fiscal_year is not None:
        try:
            from ingestion.registry import get_registry
            _registry = get_registry()
            _company = _registry.get(ticker)
            if _company is not None:
                _cal = _company.fiscal_calendar
                _fy_start, _fy_end = _cal.date_range_for_fiscal_year(fiscal_year)
                temporal_where.append(
                    "f.period_end_date >= $fy_start AND f.period_end_date <= $fy_end"
                )
                temporal_params["fy_start"] = _fy_start.isoformat()
                temporal_params["fy_end"] = _fy_end.isoformat()
                # If a quarter is also given, narrow to that quarter's range.
                if fiscal_quarter is not None:
                    _q_num = None
                    for _token in str(fiscal_quarter).upper():
                        if _token.isdigit():
                            _q_num = int(_token)
                            break
                    if _q_num is not None and 1 <= _q_num <= 4:
                        _fq_start, _fq_end = _cal.date_range_for_fiscal_quarter(
                            fiscal_year, _q_num
                        )
                        temporal_where.append(
                            "f.period_end_date >= $fq_start "
                            "AND f.period_end_date <= $fq_end"
                        )
                        temporal_params["fq_start"] = _fq_start.isoformat()
                        temporal_params["fq_end"] = _fq_end.isoformat()
        except Exception:
            # If the registry is unavailable, fall back to the fiscal_year /
            # fiscal_period filters above alone.
            pass

    temporal_where_clause = " AND ".join(temporal_where) if temporal_where else "1=1"

    # Check filings. The filer is part of the label: "10-K FY2026 (FY)" is what
    # every issuer's annual report looks like, so without it a multi-company
    # graph renders one indistinguishable box per filing.
    filer: dict[str, str] = {}
    if ticker:
        filings = kg.execute(
            f"MATCH (c:Company {{ticker: $ticker}})-[:SUBMITTED]->(f:Filing) "
            f"WHERE {temporal_where_clause} "
            f"RETURN f.accession_number, f.form_type, f.fiscal_year, f.fiscal_period, f.period_end_date",
            temporal_params,
        )
        for f in filings:
            filer[f[0]] = ticker
    else:
        try:
            for acc, tick in kg.execute(
                "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN f.accession_number, c.ticker"
            ):
                filer[acc] = tick
        except Exception:
            pass
        filings = kg.execute(
            f"MATCH (f:Filing) WHERE {temporal_where_clause} "
            f"RETURN f.accession_number, f.form_type, f.fiscal_year, f.fiscal_period, f.period_end_date",
            temporal_params,
        )
    #: Issuers the question names. "Compare Apple and Microsoft" must not answer
    #: with NVIDIA's revenue: the words match every issuer equally well, so
    #: without this the prompt carries a third company's figures and the model
    #: picks whichever it saw last. Only the filer of a named issuer is evidence
    #: for a question about that issuer.
    named: set[str] = {
        tick
        for tick, lname, _cik in companies
        if _names_issuer(question, tick, lname)
    }
    #: The filings the question's own words selected. A metric is in scope only
    #: when one of these reported it.
    filing_ids: set[str] = set()
    for f in filings:
        acc, form, fy, fp, ped = f[0], f[1], f[2], f[3], f[4]
        # Filter filings to resolved company if ticker is known
        if ticker and filer.get(acc) and filer[acc] != ticker:
            continue
        hint = filer.get(acc, acc)
        if named and hint not in named:
            continue
        # match 10-k, 10-q, 8-k, annual, quarterly, 2025
        if ("10-k" in q_low or "annual" in q_low or "year" in q_low) and form == "10-K":
            add_node(acc, f"{form} FY{fy} ({fp})", "Filing", f"Form {form}, Fiscal Year {fy}, Period Ended {ped}", hint)
        elif ("10-q" in q_low or "quarter" in q_low or "q3" in q_low) and form == "10-Q":
            add_node(acc, f"{form} FY{fy} ({fp})", "Filing", f"Form {form}, Fiscal Year {fy}, Period Ended {ped}", hint)
        elif ("8-k" in q_low or "event" in q_low or "press release" in q_low or "disclosure" in q_low) and form == "8-K":
            add_node(acc, f"{form} ({ped})", "Filing", f"Form {form} Current Report, Filed {ped}", hint)
        else:
            # If general query, include all filings
            add_node(acc, f"{form} FY{fy} ({fp})", "Filing", f"Form {form}, Fiscal Year {fy}, Period Ended {ped}", hint)
        filing_ids.add(acc)

    # Which filing reported which metric.
    #
    # Metric names are period-scoped, so "revenue" matches every Net Sales node
    # in the graph -- every period of every issuer, 251 nodes and 84k characters
    # of prompt for a two-company comparison, and the model has to guess which
    # few lines answer the question. Filtering on the filings already selected
    # removes the issuers the question never named and the forms it never asked
    # for, and it can only narrow: a metric reachable from a selected filing is
    # exactly the evidence that filing offers.
    metric_filers: dict[str, set[str]] = {}
    if filing_ids:
        for acc, mid in kg.execute(
            "MATCH (f:Filing)-[:REPORTS_METRIC]->(m:FinancialMetric) "
            "WHERE f.accession_number IN $accs AND coalesce(m.fact_origin, '') <> 'xbrl' "
            "RETURN f.accession_number, m.metric_id",
            {"accs": sorted(filing_ids)},
        ):
            metric_filers.setdefault(mid, set()).add(acc)
    else:
        for acc, mid in kg.execute(
            "MATCH (f:Filing)-[:REPORTS_METRIC]->(m:FinancialMetric) "
            "WHERE coalesce(m.fact_origin, '') <> 'xbrl' "
            "RETURN f.accession_number, m.metric_id"
        ):
            metric_filers.setdefault(mid, set()).add(acc)

    # Check metrics - bound to candidate metric IDs when available
    if metric_filers:
        metrics = kg.execute(
            "MATCH (m:FinancialMetric) WHERE m.metric_id IN $mids "
            "RETURN m.metric_id, m.canonical_name, m.statement_type, m.account_class, m.period_end",
            {"mids": sorted(metric_filers.keys())},
        )
    else:
        metrics = kg.execute(
            "MATCH (m:FinancialMetric) RETURN m.metric_id, m.canonical_name, "
            "m.statement_type, m.account_class, m.period_end"
        )
    # Question text with punctuation collapsed so "shareholders' equity" (straight
    # or curly apostrophe) always matches a stored "shareholders' equity" label.
    q_norm = re.sub(r"[^a-z0-9\s]", " ", q_low)
    q_norm = re.sub(r"\s+", " ", q_norm).strip()
    candidates: list[tuple] = []
    for m in metrics:
        mid, cname, stype, aclass = m[0], m[1], m[2], m[3]
        name_clean = re.sub(r"\(.*?\)", "", cname).strip().lower()
        keywords = [re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", name_clean)).strip()]
        if "sales" in name_clean or "revenue" in name_clean:
            keywords.extend(["sales", "revenue", "top line", "margin", "profit"])
        if "profit" in name_clean:
            keywords.extend(["profit", "gross margin", "margin"])
        if "income" in name_clean:
            keywords.extend(["income", "operating income", "net income",
                             "earnings", "operating margin", "margin"])
        if "research" in name_clean:
            keywords.extend(["r&d", "research", "development"])
        if "operating expense" in name_clean:
            keywords.extend(["opex", "operating expense", "expenses"])
        if "cost" in name_clean:
            keywords.extend(["cost", "cogs"])

        if any(kw and kw in q_norm for kw in keywords):
            if metric_filers.get(mid, set()) & filing_ids:
                candidates.append((mid, cname, stype, aclass, m[4], name_clean))

    # Bound how many periods of one concept reach the prompt.
    #
    # "Compare Apple and Microsoft revenue in the most recent quarter" matches
    # every period either company ever reported, and the model then has to pick
    # the right quarter out of a wall of them -- which is how a FY2025 annual and
    # a Q3 quarter both reach the answer. Keeping the most recent few per issuer
    # per concept keeps the periods a question about "the latest" or "last
    # quarter" can mean, and a question that really does want the series says so
    # ("over the last eight quarters", "trend", "each year") and gets the cap
    # raised instead of being silently truncated.
    for mid, cname, stype, aclass, _pend, _concept in _bound_metric_periods(
        candidates, q_low, filer, metric_filers
    ):
        add_node(mid, cname, "FinancialMetric", f"Statement: {stype}, Class: {aclass}")
        matched_metrics.append(mid)

    segments = kg.execute("MATCH (s:Segment) RETURN s.segment_id, s.dimension_name, s.dimension_type")
    # Company isolation. Segment nodes are keyed by name and shared across
    # issuers, so the unscoped list above put NVIDIA's, Tesla's and
    # Microsoft's segments into every Apple answer. With an issuer resolved,
    # keep only segments its own filings break a metric down by.
    if ticker:
        own_segments: set[str] = set()
        for query in (
            "MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing)"
            "-[:REPORTS_METRIC]->(m:MetricFact)-[:HAS_SEGMENT]->(s:Segment) "
            "RETURN DISTINCT s.name",
            "MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing)"
            "-[:CONTAINS_SECTION]->(sec:Section)<-[:REPORTED_IN]-(r:MetricFact)"
            "-[:BROKEN_DOWN_BY]->(s:Segment) RETURN DISTINCT s.name",
        ):
            try:
                own_segments |= {row[0] for row in kg.execute(query, {"ticker": ticker}) if row[0]}
            except Exception:
                continue
        segments = [s for s in segments if s[1] in own_segments]

    # Segments that a metric the question already matched is broken down by.
    #
    # This is the path a question like "how much did it invest in the United
    # States" needs, and name matching cannot supply it: the segment is stored
    # as "U.S" while the question says "United States", so an exact-name test
    # never fires for it. Worse, the segments that *do* match by name --
    # "China", "Other countries" -- then arrive carrying whichever metric
    # connects to them, which is net sales, so the model is handed China
    # 64,377 when it asked about long-lived assets. Traversal from the matched
    # metric is the structural answer: if the question named the measure, the
    # dimensions that measure is broken down by are what it is asking about,
    # whatever those dimensions happen to be called.
    if matched_metrics:
        by_name = {
            (row[1] or ""): (row[0], row[2])
            for row in segments
        }
        try:
            for sname, sdtype in kg.execute(
                "MATCH (m:FinancialMetric)-[d:DISAGGREGATED_BY]->(s:Segment) "
                "RETURN DISTINCT s.dimension_name, s.dimension_type"
            ):
                hit = by_name.get(sname or "")
                if hit:
                    add_node(hit[0], sname, "Segment",
                             f"Dimension type: {hit[1] or sdtype}")
        except Exception:
            pass

    # Check segments
    for s in segments:
        sid, name, dtype = s[0], s[1], s[2]
        name_l = (name or "").lower()
        dtype_l = (dtype or "").lower()
        if (_segment_name_matches(name_l, q_low) or dtype_l in q_low
                or "segment" in q_low or "breakdown" in q_low
                or "geograph" in q_low or "product" in q_low):
            add_node(sid, name, "Segment", f"Dimension type: {dtype}")

    # Check disclosure events
    # Scoped to the issuer's own filings when one is resolved: an unscoped
    # list put every Tesla and Microsoft 8-K item into an Apple question that
    # merely used the word "item".
    if ticker:
        events = kg.execute(
            "MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing)"
            "-[:DISCLOSES_EVENT]->(e:DisclosureEvent) "
            "RETURN e.event_id, e.item_code, e.item_title, e.summary",
            {"ticker": ticker},
        )
    else:
        events = kg.execute("MATCH (e:DisclosureEvent) RETURN e.event_id, e.item_code, e.item_title, e.summary")
    for e in events:
        eid, code, title, summary = e[0], e[1], e[2], e[3]
        if (code or "") in q_low or "8-k" in q_low or "event" in q_low or "item" in q_low or "press release" in q_low or "operation" in q_low:
            clean_title = re.sub(r"&[a-z0-9#]+;", " ", (title or "")).strip()
            add_node(eid, f"Item {code}: {clean_title}", "DisclosureEvent", f"Summary: {(summary or '')[:160]}")

    # If too few nodes matched (e.g. broad general question), populate with top metrics
    if len(seen_ids) <= 3:
        for m in metrics:
            mid, cname, stype, aclass = m[0], m[1], m[2], m[3]
            if any(term in mid.lower() for term in ["netsales", "grossprofit", "operatingincome", "netincome", "researchdevelopment"]):
                add_node(mid, cname, "FinancialMetric", f"Statement: {stype}, Class: {aclass}")
        for s in segments[:10]:
            add_node(s[0], s[1], "Segment", f"Dimension type: {s[2]}")

    # Narrative prose. The Item 1 business description, MD&A and risk-factor
    # text live in DocumentChunk nodes, which none of the seed rules above
    # reach (they only match filings, metrics, segments and events) -- so a
    # general question like "what does apple do?" used to get an
    # entity-and-edge-only context with nothing to answer from. Pull a bounded
    # set of chunks from each seeded narrative filing, preferring the ones
    # whose text mentions the question's own terms, and let the answer be
    # grounded in the issuer's prose rather than its table rows.
    _STOP = {"what", "does", "do", "is", "are", "was", "were", "has", "have",
             "the", "a", "an", "and", "or", "of", "to", "in", "for", "on",
             "it", "this", "that", "with", "how", "much", "many", "did"}
    # Terms that mark a chunk as *describing the business itself*, not one
    # metric or one line item. A general question ("what does apple do?")
    # rarely shares words with the answer: the opening Item 1 sentence is "The
    # Company designs, manufactures and markets smartphones..." -- no "apple",
    # no "do" -- so a literal keyword match alone would keep picking the
    # "Apple News"/"Apple TV" service paragraphs and miss the hardware line.
    _BIZ_TERMS = ("design", "manufactur", "products", "services", "market",
                  "sells", "sale of", "operat", "develop", "hardware",
                  "software", "device", "wearab", "smartphone", "computer",
                  "tablet", "subsidiar", "segment")
    _BIZ_WEIGHT = 2
    keywords = set(re.findall(r"[a-z0-9]+", q_low)) - _STOP
    chunk_hits: list[dict[str, Any]] = []
    # One query for every filing at once. It used to be run once per filing with
    # no WHERE, so each run returned every chunk in the corpus -- ~4,700 of
    # them -- and the caller discarded all but one filing's worth: ~4,700 rows
    # transferred per filing, twelve times over, to arrive at the same set.
    #
    # The WHERE and the RETURN name the same property, and that is the part that
    # matters. `Filing.id` is `stable_id("filing", ticker, form_type, ...)`, a
    # hash, while the accession list below is built from
    # `MATCH (f:Filing) RETURN f.accession_number, ...`. The two are equal only
    # while the corpus holds no real SEC accession numbers, because
    # `accession_number` falls back to that same hash when there is none. Bind
    # the hash against an accession list and the filter matches nothing -- and
    # a chunk query that matches nothing raises no error and drops every
    # narrative passage from every answer. Asking for the property the
    # accession list was actually read from keeps the two in step on either
    # schema: `accession_number` is renamed to `id` by the engine translation,
    # so both sides move together.
    narrative_forms = {
        f[0]: f[1] for f in filings
        if f[1] in ("10-K", "10-Q") and f[0] in seen_ids
    }
    if narrative_forms:
        rows = [
            (acc, cid, ctext or "", csection or "", narrative_forms[acc], (ctext or "").lower())
            for acc, cid, ctext, csection in kg.execute(
                "MATCH (f:Filing)-[:CONTAINS_CHUNK]->(c:DocumentChunk) "
                "WHERE f.accession_number IN $accs "
                "RETURN f.accession_number, c.id, c.text, c.section",
                {"accs": sorted(narrative_forms)},
            )
            if narrative_forms.get(acc)
        ]
        # Each question word counts by how rare it is in this issuer's own
        # prose (inverse document frequency). Raw substring counts let words
        # that are in every chunk -- the issuer's name, "risk", "our" -- and the
        # business-description terms below outrank the question's actual topic,
        # so "battery cells" questions were answered from product-defect text.
        q_stems = _topic_terms(question, [c[1] for c in companies] + [ticker or ""]) \
            or _terms(question)[0]
        stem_res = {st: re.compile(rf"\b{re.escape(st)}") for st in q_stems}
        df = {st: sum(1 for r in rows if rx.search(r[5])) for st, rx in stem_res.items()}
        idf = {st: math.log((len(rows) + 1) / (n + 1)) for st, n in df.items() if n}
        # Business-description terms only help a question about the business
        # itself ("what does NVIDIA do?"), never a topical one.
        overview = _is_overview_question(question)
        for acc, cid, ctext, csection, form, text_low in rows:
            q_score = sum(w for st, w in idf.items() if stem_res[st].search(text_low))
            biz_score = sum(1 for term in _BIZ_TERMS if term in text_low) if overview else 0
            if overview and _BUSINESS_ITEM_RE.match(str(csection or "")):
                # The business description is Item 1 by definition. Word counts
                # alone cannot tell it from a risk factor or a rebate programme
                # that mentions as many products and markets.
                biz_score += _BUSINESS_ITEM_BONUS
            if not overview and q_score <= 0:
                continue
            chunk_hits.append(
                {"filing": acc, "id": cid, "text": ctext, "section": csection,
                 "score": q_score + _BIZ_WEIGHT * biz_score, "form": form}
            )
    # Best score first, then 10-K before 10-Q, then a stable tie-break. Never
    # more than ``_MAX_CHUNK_CONTEXT`` chunks total, so the prompt stays
    # bounded.
    _MAX_CHUNK_CONTEXT = 8
    _MAX_RISK_FACTORS = 6
    _MAX_CAUSAL = 10
    selected_chunks = []
    seen_passages: set[str] = set()
    for c in sorted(chunk_hits, key=lambda c: (-c["score"], c["form"] != "10-K", c["id"])):
        # The same paragraph repeats in every year's filing; one copy is enough.
        key = re.sub(r"\W+", " ", c["text"][:200].lower()).strip()
        if key in seen_passages:
            continue
        seen_passages.add(key)
        selected_chunks.append(c)
        if len(selected_chunks) >= _MAX_CHUNK_CONTEXT:
            break
    for c in selected_chunks:
        text = re.sub(r"\s+", " ", c["text"]).strip()
        add_node(
            c["id"],
            f"{c['section']} chunk: {text[:48]}{'…' if len(text) > 48 else ''}",
            "DocumentChunk",
            text,
            hint=c["form"],
        )

    # UFGS structural layer: Section nodes (item index -> title). The parser
    # extracts every regulated item of a 10-K/10-Q (Item 1 Business, Item 7
    # MD&A, Item 1C Cybersecurity, ...) but those nodes were never sent to the
    # model, so "what is the title of 10-K Item 7" was unanswerable even though
    # the title sits in the graph. Pull the section index of every seeded
    # narrative filing when the question is about the document structure.
    section_nodes: list[dict[str, Any]] = []
    if _wants_section_index(q_low):
        for sacc, sid, scode, stitle in kg.execute(
            "MATCH (f:Filing)-[:CONTAINS_SECTION]->(s:Section) "
            "RETURN f.id, s.id, s.item_code, s.section_title"
        ):
            if sacc not in seen_ids:
                continue
            section_nodes.append(
                {"filing": sacc, "id": sid, "code": scode, "title": stitle}
            )
            add_node(
                sid,
                f"Item {scode}: {stitle}",
                "Section",
                f"Item {scode} · {stitle}",
                hint=sacc,
            )

    # UFGS causal layer: RiskFactor nodes (Item 1A) and CausalRelation
    # statements. Both live in the graph but no retrieval rule reached them, so
    # every question about the risk narrative or the typed causal edges came
    # back "not in context". Risk factors surface when the question is about
    # risks; causal statements when it is about drivers, exposures, suppliers,
    # customers, currency or margins.
    #
    # Neither node type has an edge to a filing, so with an issuer in scope the
    # ones its own filings disclosed are found by id (``_owned_risk_ids``);
    # everything else is another company's and never reaches the prompt.
    _risk_scope: list[tuple[set[str], set[str]]] = []

    def risk_scope() -> tuple[set[str], set[str]] | None:
        """The scoped issuer's own (risk factor ids, causal ids); None unscoped."""
        if not ticker:
            return None
        if not _risk_scope:
            own_filing_ids = [
                r[0] for r in kg.execute(
                    "MATCH (c:Company {ticker: $ticker})-[:SUBMITTED]->(f:Filing) "
                    "WHERE f.form_type IN ['10-K', '10-K/A'] RETURN f.id",
                    {"ticker": ticker},
                )
            ]
            _risk_scope.append(_owned_risk_ids(
                own_filing_ids,
                kg.execute("MATCH (n:RiskFactor) RETURN n.id, n.rf_header"),
                kg.execute(
                    "MATCH (n:CausalRelation) RETURN n.id, n.relation_type, "
                    "n.subject_type, n.subject_name, n.object_name"
                ),
            ))
        return _risk_scope[0]

    if any(t in q_low for t in ("risk", "threat", "exposure", "factor", "1a",
                                "uncertain", "macro", "econom", "inflation",
                                "currency", "exchange", "supply")):
        rf_descs: list[str] = []
        for rid, rcode, header, rtext in kg.execute(
            "MATCH (n:RiskFactor) RETURN n.id, n.item_code, n.rf_header, n.rf_text"
        ):
            if (scope := risk_scope()) is not None and rid not in scope[0]:
                continue
            low =(header or "").lower() + " " + (rtext or "").lower()
            score = sum(1 for kw in keywords if kw in low)
            rf_descs.append((score, rid, rcode, header, rtext))
        # An issuer repeats most risk factors in every year's 10-K; the same
        # header three times would spend half the slots on one risk.
        seen_headers: set[str] = set()
        distinct_rfs = []
        for entry in sorted(rf_descs, key=lambda t: (-t[0], t[1])):
            header_key = re.sub(r"\s+", " ", (entry[3] or "").lower()).strip()
            if header_key in seen_headers:
                continue
            seen_headers.add(header_key)
            distinct_rfs.append(entry)
        for score, rid, rcode, header, rtext in distinct_rfs[:_MAX_RISK_FACTORS]:
            text =re.sub(r"\s+", " ", rtext or "").strip()
            add_node(
                rid,
                f"Risk factor ({rcode}): {(header or '')[:50]}",
                "RiskFactor",
                f"{header}\n{text[:600]}",
                hint="10-K",
            )
    if any(t in q_low for t in ("causal", "drives", "driven", "margin",
                                "expos", "impact", "driver", "supplier",
                                "customer", "competitor", "macro", "inflation",
                                "interest rate", "currency", "fx", "commod",
                                "offset", "risk")):
        causal_descs: list[dict[str, Any]] = []
        for cid, rtype, subj, obj, quote in kg.execute(
            "MATCH (n:CausalRelation) RETURN n.id, n.relation_type, "
            "n.subject_name, n.object_name, n.source_quote"
        ):
            if (scope := risk_scope()) is not None and cid not in scope[1]:
                continue
            line =f"{subj} {rtype} {obj}".lower()
            score = sum(1 for kw in keywords if kw in line)
            causal_descs.append(
                {"id": cid, "type": rtype, "subject": subj, "object": obj,
                 "quote": quote, "score": score}
            )
        for c in sorted(causal_descs, key=lambda c: (-c["score"], c["id"]))[:_MAX_CAUSAL]:
            quote = re.sub(r"\s+", " ", c["quote"] or "").strip()
            desc = f"{c['subject']} {c['type']} {c['object']}"
            if quote:
                desc += f" — \"{quote[:240]}\""
            add_node(
                c["id"],
                f"{c['subject']} → {c['object']}",
                "CausalRelation",
                desc,
                hint=c["type"],
            )

    # Now fetch connecting edges
    retrieved_edges: list[dict] = []
    retrieved_nodes = list(seed_nodes)

    # Map tag IDs E1, E2, ...
    tag_map: dict[str, str] = {}     # tag -> node_id

    for idx, node in enumerate(retrieved_nodes, start=1):
        # One direction only. The reverse map existed to render the context
        # string, and with that gone it was written on every node of every
        # question and read by nothing.
        tag_map[f"E{idx}"] = node["id"]

    # Query specific relationships between retrieved nodes
    node_ids = set(seen_ids)

    # 1. Company -> Filing
    for r in kg.execute("MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN c.ticker, f.accession_number"):
        if r[0] in node_ids and r[1] in node_ids:
            retrieved_edges.append({
                "source": r[0], "target": r[1],
                "relation": "SUBMITTED",
                "description": "Company filed report with the SEC",
            })

    # 2. Filing -> FinancialMetric
    #
    # The period and the as-printed column header live on the *Metric node*, not
    # on the edge. ``REPORTS_METRIC`` carries only ``value`` and ``currency``, so
    # asking it for ``scale``/``period_type``/``raw_label`` returns three nulls
    # and every figure reaches the prompt as "Reported : value=416,161.00 USD
    # (), period=None" -- a number with no unit, no column header and no period,
    # which is why a FY2025 annual and a Q3 quarter were indistinguishable once
    # they were in the prompt. ``Metric.period_code`` is spelled that way
    # (buffer.py) precisely so this translation does not rewrite it onto the
    # segment edge's ``period``; reading it here is what it was named for.
    for r in kg.execute(
        "MATCH (f:Filing)-[x:REPORTS_METRIC]->(m:FinancialMetric) "
        "WHERE coalesce(m.fact_origin, '') <> 'xbrl' "
        "RETURN f.accession_number, m.metric_id, x.value, x.currency, "
        "m.reported_label, m.period_code, m.period_end"
    ):
        f_acc, m_id, val, curr, label, pcode, pend = (r[0], r[1], r[2], r[3], r[4], r[5], r[6])
        if f_acc in node_ids and m_id in node_ids:
            desc = f"Reported {label or ''}: value={val:,.2f} {curr or ''}".rstrip()
            period = _period_label(pcode, pend)
            if period:
                desc += f", {period}"
            retrieved_edges.append({
                "source": f_acc, "target": m_id,
                "relation": "REPORTS_METRIC",
                "description": desc,
                "value": val, "period_type": pcode,
            })

    # 3. FinancialMetric -> Segment
    #
    # The period is read as ``period_type`` -- the display name the rel's
    # ``period`` column is published under. Asking for ``fiscal_year`` and
    # ``fiscal_period`` instead yields nulls, and the evidence then reads
    # "FYNone None", which leaves the model unable to tell a FY2025 figure
    # from a FY2024 one. The measure's own name is included because the
    # segment value is meaningless without it: "segment value=40,274" on its
    # own could be revenue, assets or anything else, and the model reads the
    # line rather than the graph. ``d.scale`` is not asked for at all: the
    # table has no such column, so it was a literal NULL rendering as an empty
    # "()" after every segment figure.
    for r in kg.execute(
        "MATCH (m:FinancialMetric)-[d:DISAGGREGATED_BY]->(s:Segment) "
        "RETURN m.metric_id, s.segment_id, d.value, d.period_type, "
        "m.canonical_name"
    ):
        m_id, s_id, val, period, measure = r[0], r[1], r[2], r[3], r[4]
        if m_id in node_ids and s_id in node_ids:
            desc = (f"{measure or 'value'}: segment value={val:,.2f}, "
                    f"period {period or 'unstated'}")
            retrieved_edges.append({
                "source": m_id, "target": s_id,
                "relation": "DISAGGREGATED_BY",
                "description": desc,
                "value": val, "period_type": period,
            })

    # 4. Filing -> DisclosureEvent
    for r in kg.execute("MATCH (f:Filing)-[:DISCLOSES_EVENT]->(e:DisclosureEvent) RETURN f.accession_number, e.event_id"):
        if r[0] in node_ids and r[1] in node_ids:
            retrieved_edges.append({
                "source": r[0], "target": r[1],
                "relation": "DISCLOSES_EVENT",
                "description": "Filing discloses event",
            })

    # 5. Filing -> DocumentChunk (narrative prose selected above)
    for c in selected_chunks:
        if c["filing"] in node_ids and c["id"] in node_ids:
            retrieved_edges.append({
                "source": c["filing"], "target": c["id"],
                "relation": "CONTAINS_CHUNK",
                "description": f"{c['form']} {c['section']} prose",
            })

    # 6. Filing -> Section (UFGS structural index)
    if section_nodes:
        for s in section_nodes:
            if s["filing"] in node_ids and s["id"] in node_ids:
                retrieved_edges.append({
                    "source": s["filing"], "target": s["id"],
                    "relation": "CONTAINS_SECTION",
                    "description": f"Item {s['code']} · {s['title']}",
                })

    # Dedupe before anything reads the edges, not only at the JSON boundary:
    # the same edge is reachable from more than one of the queries above, and a
    # repeated "[E7] --REPORTS_METRIC--> [E9]" costs prompt budget while
    # telling the model nothing new.
    retrieved_edges = merge_edges(retrieved_edges)

    # Filings that carry nothing retrieved are dropped before tags are final,
    # so the model reads E1..En over evidence that is actually there.
    retrieved_nodes, retrieved_edges = _prune_filings(
        retrieved_nodes, retrieved_edges,
        {f[0]: (f[1] or "", str(f[4] or "")) for f in filings},
    )
    tag_map = {f"E{idx}": node["id"] for idx, node in enumerate(retrieved_nodes, start=1)}
    seed_ids = [n["id"] for n in retrieved_nodes[:5]]

    # No context string is built here. It used to be: every node and every edge
    # rendered to a tagged "[E1] --REPORTS_METRIC--> [E9]" line, joined, and
    # returned as the first value -- and the one caller unpacked it into a name
    # it never read, because the prompt is assembled from the evidence block
    # instead, which carries the provenance each line needs. Fifteen thousand
    # characters of formatting per question for a string nobody saw.
    return Retrieval(retrieved_nodes, retrieved_edges, tag_map, seed_ids)
