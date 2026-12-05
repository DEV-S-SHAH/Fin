"""Parallel hybrid retrieval, scoped strictly by company CIK.

One :class:`~sandbox_engine.query_plan.QueryPlan` in, one :class:`Bundle` out.
For each issuer in the plan three paths run side by side:

1. **Fact lookup** -- exact Cypher over ``MetricFact`` (``m.cik = $cik``,
   canonical metric names, the plan's fiscal periods). Figures are ``Decimal``;
   differences, percentage changes and ratios come from :mod:`fact_math` with
   the arithmetic kept (``DERIVED``).
2. **Narrative search** -- BM25 and HNSW over ``NarrativeChunk``, candidates
   traversed from ``Company{cik} -> Filing`` (narrowed to the plan's fiscal
   period) *before* ranking, then fused with Reciprocal Rank Fusion
   (:func:`indexes.search_narrative`).
3. **Graph expansion** -- one hop from the matched ``MetricFact`` nodes across
   ``EXPLAINED_BY`` to the MD&A and notes passages that explain them. Both ends
   must carry the issuer's CIK.

An issuer the graph does not hold takes the **cold path** instead of the first
two: its XBRL facts are fetched live into the LRU overlay
(:mod:`coldstart_overlay`, inside the Tier-1 2.5s budget) and its narrative
ingestion is queued in the background; until that lands its text is a reported
``GAP``, never a neighbour's.

A live quote is a fourth, optional task. It is stored apart from filed figures
(``Bundle.quotes``) and becomes ``EXTERNAL`` evidence only.

**Isolation.** Every row is read with the issuer's CIK in the query, and
:func:`enforce_isolation` re-checks the finished bundle before anything is
synthesised: a row whose CIK or ticker is not the one it was retrieved for
raises :class:`CrossCompanyLeakError` (a ``CompanyIsolationError``). Retrieval
fails closed; it never drops the row and carries on.

**Provenance** is assigned in :func:`to_evidence`, by code: ``STATED`` for filed
rows, ``DERIVED`` for computed ones, ``EXTERNAL`` for a quote. Nothing here asks
a model.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Optional

from . import fact_math
from .coldstart_overlay import ColdFactsLoader
from .embedding import Embedder
from .indexes import search_narrative
from .provenance import DERIVED, EXTERNAL, GAP, STATED, Evidence, Source
from .query_plan import Issuer, Period, QueryIntent, QueryPlan
from .xbrl_companyfacts import CompanyIsolationError

__all__ = [
    "Bundle",
    "CrossCompanyLeakError",
    "Driver",
    "Fact",
    "Gap",
    "HybridEngine",
    "IssuerResult",
    "NarrativeItem",
    "Quote",
    "enforce_isolation",
    "scope_evidence",
    "to_evidence",
]

log = logging.getLogger("sandbox_engine.hybrid_retrieval")

#: ``execute(cypher, params) -> rows``: ``KnowledgeGraph.execute`` or any adapter over a connection.
Reader = Callable[[str, dict], "list[list[Any]]"]

_LOWEST = re.compile(r"\b(?:lowest|smallest|least|worst|minimum|fewest)\b", re.I)
_SCREEN_LIMIT = 10


class CrossCompanyLeakError(CompanyIsolationError):
    """A retrieved row belongs to an issuer the plan did not ask about, or to a different one than its bucket's."""


# ---------------------------------------------------------------------------
# Result types. Every row carries its own CIK, so isolation can be re-checked.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Fact:
    id: str
    cik: str
    ticker: str
    metric: str
    value: Decimal
    unit: str
    fiscal_year: Optional[int]
    fiscal_period: str
    period_end: str
    form_type: str
    accession: str
    provenance: str            # STATED | DERIVED, from the node
    label: str
    raw_tag: str
    origin: str                # "graph" | "overlay"

    @property
    def period(self) -> str:
        return f"FY{self.fiscal_year} {self.fiscal_period}".strip() if self.fiscal_year else self.fiscal_period


@dataclass(frozen=True)
class NarrativeItem:
    id: str
    cik: str
    ticker: str
    form_type: str
    item_code: str
    section_path: str
    text: str
    score: float


@dataclass(frozen=True)
class Driver:
    """An MD&A or notes passage that explains a fact (``EXPLAINED_BY``)."""

    fact_id: str
    metric: str
    chunk: NarrativeItem
    method: str
    score: float


@dataclass(frozen=True)
class Quote:
    ticker: str
    cik: str
    price: float
    currency: str
    time: Optional[int]


@dataclass(frozen=True)
class Gap:
    ticker: str
    cik: str
    what: str
    where: str

    def __str__(self) -> str:
        return f"GAP — {self.ticker}: {self.what} ({self.where})"


@dataclass(frozen=True)
class Calculation:
    """A computed figure and the issuers whose facts it used (all must be in the plan)."""

    label: str
    result: fact_math.Computed
    ciks: tuple[str, ...]
    tickers: tuple[str, ...]
    operands: tuple[Fact, ...]


@dataclass
class IssuerResult:
    issuer: Issuer
    route: str = "none"                    # "graph" | "overlay" | "none"
    facts: list[Fact] = field(default_factory=list)
    narrative: list[NarrativeItem] = field(default_factory=list)
    drivers: list[Driver] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    background_queued: bool = False


@dataclass
class Bundle:
    plan: QueryPlan
    issuers: dict[str, IssuerResult] = field(default_factory=dict)     # keyed by CIK
    calculations: list[Calculation] = field(default_factory=list)
    ranking: list[Fact] = field(default_factory=list)                   # screening only
    quotes: list[Quote] = field(default_factory=list)                   # EXTERNAL, never mixed with facts
    elapsed_ms: float = 0.0

    @property
    def gaps(self) -> list[Gap]:
        return [g for r in self.issuers.values() for g in r.gaps]

    @property
    def facts(self) -> list[Fact]:
        return [f for r in self.issuers.values() for f in r.facts]


# ---------------------------------------------------------------------------
# Cypher: the one place a path's CIK predicate is written.
# ---------------------------------------------------------------------------

def _period_clause(periods: tuple[Period, ...]) -> tuple[str, dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    for i, p in enumerate(periods):
        parts = []
        if p.fiscal_year is not None:
            parts.append(f"m.fiscal_year = $fy{i}")
            params[f"fy{i}"] = int(p.fiscal_year)
        if p.fiscal_period:
            parts.append(f"m.fiscal_period = $fp{i}")
            params[f"fp{i}"] = p.fiscal_period
        if parts:
            clauses.append("(" + " AND ".join(parts) + ")")
    return (" AND (" + " OR ".join(clauses) + ")" if clauses else ""), params


_FACT_COLUMNS = ("m.id, m.cik, m.ticker, m.canonical_name, m.value, m.unit, m.fiscal_year, m.fiscal_period, "
                 "m.period_end, m.form_type, m.accession_number, m.provenance_tag, m.reported_label, m.raw_tag")


def _decimal(value: Any) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _fact(row: list[Any], origin: str) -> Fact:
    return Fact(id=str(row[0]), cik=str(row[1]), ticker=str(row[2]), metric=str(row[3]), value=_decimal(row[4]),
                unit=str(row[5] or ""), fiscal_year=int(row[6]) if row[6] is not None else None,
                fiscal_period=str(row[7] or ""), period_end=str(row[8] or ""), form_type=str(row[9] or ""),
                accession=str(row[10] or ""), provenance=str(row[11] or STATED), label=str(row[12] or ""),
                raw_tag=str(row[13] or ""), origin=origin)


def _pick(facts: list[Fact], plan: QueryPlan) -> list[Fact]:
    """One fact per ``(metric, fiscal year, fiscal period)``; with no period asked, the latest year only.

    Within a slot the latest period end wins, then the highest id, so the same
    rows always give the same answer.
    """
    best: dict[tuple[str, Optional[int], str], Fact] = {}
    for f in facts:
        key = (f.metric, f.fiscal_year, f.fiscal_period)
        held = best.get(key)
        if held is None or (f.period_end, f.id) > (held.period_end, held.id):
            best[key] = f
    chosen = list(best.values())
    if not plan.periods:
        latest: dict[str, Fact] = {}
        for f in chosen:
            # Annual figures first: a quarterly 10-Q fact is "latest" but is not what "revenue" asks for.
            rank = (f.fiscal_period == "FY", f.period_end, f.id)
            held = latest.get(f.metric)
            if held is None or rank > (held.fiscal_period == "FY", held.period_end, held.id):
                latest[f.metric] = f
        chosen = list(latest.values())
    return sorted(chosen, key=lambda f: (f.metric, -(f.fiscal_year or 0), f.fiscal_period))


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------

class _Rows(list):
    def get_all(self) -> "list[list[Any]]":
        return self


class _Conn:
    """Adapts a ``Reader`` to the ``conn.execute(...).get_all()`` shape :mod:`indexes` uses."""

    def __init__(self, read: Reader) -> None:
        self._read = read

    def execute(self, cypher: str, params: Optional[dict] = None) -> _Rows:
        return _Rows(self._read(cypher, params or {}))


class HybridEngine:
    """Runs the three retrieval paths for every issuer of a plan, in parallel."""

    def __init__(
        self,
        read: Reader,
        *,
        cold: Optional[ColdFactsLoader] = None,
        embedder: Optional[Embedder] = None,
        fetch_quote: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
        enqueue: Optional[Callable[[str], bool]] = None,
        narrative_k: int = 5,
        drivers_per_issuer: int = 6,
        max_workers: int = 8,
    ) -> None:
        self._read = read
        self._conn = _Conn(read)
        self._cold = cold
        self._embedder = embedder
        self._fetch_quote = fetch_quote
        self._enqueue = enqueue
        self._k = narrative_k
        self._drivers = drivers_per_issuer
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="hybrid")

    # -- routing, per issuer -------------------------------------------------
    def _in_graph(self, issuers: list[Issuer]) -> set[str]:
        if not issuers:
            return set()
        ciks = [i.cik for i in issuers] + [i.cik.lstrip("0") for i in issuers]
        rows = self._read("MATCH (c:Company) WHERE c.cik IN $ciks RETURN c.cik", {"ciks": ciks})
        return {str(r[0]).zfill(10) for r in rows}

    def _graph_issuers(self) -> list[Issuer]:
        rows = self._read("MATCH (c:Company) WHERE c.cik <> '' RETURN c.ticker, c.cik, c.name ORDER BY c.ticker", {})
        return [Issuer(str(r[0]), str(r[1]), str(r[2] or "")) for r in rows]

    # -- the paths -----------------------------------------------------------
    def _facts_graph(self, issuer: Issuer, plan: QueryPlan) -> list[Fact]:
        if not plan.metrics:
            return []
        period_sql, params = _period_clause(plan.periods)
        rows = self._read(
            f"MATCH (m:MetricFact) WHERE m.cik = $cik AND m.canonical_name IN $names{period_sql} "
            f"RETURN {_FACT_COLUMNS} ORDER BY m.period_end DESC, m.id",
            {"cik": issuer.cik, "names": list(plan.metrics), **params},
        )
        return _pick([_fact(r, "graph") for r in rows], plan)

    def _facts_cold(self, issuer: Issuer, plan: QueryPlan) -> list[Fact]:
        if self._cold is None:
            raise RuntimeError("no cold-start facts loader is configured")
        wanted = set(plan.metrics)
        rows = [r for r in self._cold.facts_for(issuer) if r["canonical_name"] in wanted and r["cik"] == issuer.cik]
        facts = [
            Fact(id=r["id"], cik=r["cik"], ticker=r["ticker"], metric=r["canonical_name"], value=_decimal(r["value"]),
                 unit=r["unit"], fiscal_year=r["fiscal_year"], fiscal_period=r["fiscal_period"],
                 period_end=r["period_end"], form_type=r["form_type"], accession=r["accession_number"],
                 provenance=r["provenance_tag"], label=r["reported_label"], raw_tag=r["raw_tag"], origin="overlay")
            for r in rows
            if not plan.periods or any(
                (p.fiscal_year is None or p.fiscal_year == r["fiscal_year"])
                and (p.fiscal_period is None or p.fiscal_period == r["fiscal_period"]) for p in plan.periods)
        ]
        return _pick(facts, plan)

    def _narrative(self, issuer: Issuer, plan: QueryPlan) -> list[NarrativeItem]:
        seen: dict[str, NarrativeItem] = {}
        for period in plan.periods or (Period(),):
            for hit in search_narrative(self._conn, issuer.cik, plan.text or plan.question, self._k,
                                        fiscal_year=period.fiscal_year, fiscal_period=period.fiscal_period,
                                        embedder=self._embedder):
                seen.setdefault(hit.id, NarrativeItem(hit.id, issuer.cik, hit.ticker, hit.form_type, hit.item_code,
                                                      hit.section_path, hit.text, hit.score))
        return sorted(seen.values(), key=lambda n: (-n.score, n.id))[: self._k]

    def _expand(self, issuer: Issuer, plan: QueryPlan) -> list[Driver]:
        """One hop ``MetricFact -[EXPLAINED_BY]-> NarrativeChunk``; both ends are this issuer's."""
        if not plan.metrics:
            return []
        period_sql, params = _period_clause(plan.periods)
        rows = self._read(
            "MATCH (m:MetricFact)-[e:EXPLAINED_BY]->(n:NarrativeChunk) "
            f"WHERE m.cik = $cik AND n.cik = $cik AND m.canonical_name IN $names{period_sql} "
            "RETURN m.id, m.canonical_name, n.id, n.cik, n.ticker, n.form_type, n.item_code, n.section_path, "
            "n.text, e.method, e.score ORDER BY e.score DESC, n.id LIMIT $limit",
            {"cik": issuer.cik, "names": list(plan.metrics), "limit": int(self._drivers), **params},
        )
        return [Driver(str(r[0]), str(r[1]),
                       NarrativeItem(str(r[2]), str(r[3]), str(r[4]), str(r[5] or ""), str(r[6] or ""),
                                     str(r[7] or ""), str(r[8] or ""), float(r[10] or 0.0)),
                       str(r[9] or ""), float(r[10] or 0.0)) for r in rows]

    def _quote(self, issuer: Issuer) -> Optional[Quote]:
        if self._fetch_quote is None:
            return None
        data = self._fetch_quote(issuer.ticker)
        if not data:
            return None
        return Quote(issuer.ticker, issuer.cik, float(data["price"]), str(data.get("currency", "")), data.get("time"))

    # -- orchestration ---------------------------------------------------------
    def retrieve(self, plan: QueryPlan) -> Bundle:
        started = time.monotonic()
        bundle = Bundle(plan)
        screening = plan.intent is QueryIntent.SCREENING
        issuers = list(plan.issuers) if not screening else self._graph_issuers()
        present = self._in_graph(issuers)

        jobs: list[tuple[str, Issuer, "Future[Any]"]] = []
        for issuer in issuers:
            bundle.issuers[issuer.cik] = IssuerResult(issuer, route="graph" if issuer.cik in present else "overlay")
            sub = self._pool.submit
            if issuer.cik in present:
                jobs.append(("facts", issuer, sub(self._facts_graph, issuer, plan)))
                if not screening:
                    jobs.append(("narrative", issuer, sub(self._narrative, issuer, plan)))
                    jobs.append(("drivers", issuer, sub(self._expand, issuer, plan)))
            else:
                jobs.append(("facts", issuer, sub(self._facts_cold, issuer, plan)))
            if plan.wants_quote and not screening:
                jobs.append(("quote", issuer, sub(self._quote, issuer)))

        for kind, issuer, future in jobs:
            result = bundle.issuers[issuer.cik]
            try:
                value = future.result()
            except Exception as exc:  # noqa: BLE001 - every path failure is a reported gap, not a crash
                log.warning("%s path for %s failed: %s: %s", kind, issuer.ticker, type(exc).__name__, exc)
                result.gaps.append(Gap(issuer.ticker, issuer.cik, f"{kind} unavailable",
                                       f"{type(exc).__name__}: {exc}"))
                continue
            if kind == "facts":
                result.facts = value
            elif kind == "narrative":
                result.narrative = value
            elif kind == "drivers":
                result.drivers = value
            elif kind == "quote" and value is not None:
                bundle.quotes.append(value)

        for result in bundle.issuers.values():
            self._finish_issuer(result, plan, screening)
        if screening:
            bundle.ranking = self._rank(bundle, plan)
        else:
            bundle.calculations = _calculations(bundle)
        enforce_isolation(bundle)
        bundle.elapsed_ms = round((time.monotonic() - started) * 1000, 2)
        return bundle

    def _finish_issuer(self, result: IssuerResult, plan: QueryPlan, screening: bool) -> None:
        issuer = result.issuer
        have = {(f.metric, f.fiscal_year) for f in result.facts}
        for metric in plan.metrics:
            for period in plan.periods or (Period(),):
                if not any(m == metric and (period.fiscal_year is None or y == period.fiscal_year) for m, y in have):
                    result.gaps.append(Gap(issuer.ticker, issuer.cik, f"no {metric} for {period.label}",
                                           "MetricFact" if result.route == "graph" else "SEC XBRL company facts"))
        if result.route == "overlay" and not screening:
            # The graph holds none of this issuer's text: say so, and ingest it for the next question.
            queued = False
            if self._enqueue is not None:
                try:
                    queued = bool(self._enqueue(issuer.ticker))
                except Exception:  # noqa: BLE001
                    log.warning("could not queue %s for background ingestion", issuer.ticker, exc_info=True)
            result.background_queued = queued
            result.gaps.append(Gap(issuer.ticker, issuer.cik, "no filing narrative indexed yet",
                                   "NarrativeChunk; ingestion queued in the background" if queued
                                   else "NarrativeChunk; ingestion already queued or unavailable"))
        elif result.route == "graph" and not screening and not result.narrative:
            result.gaps.append(Gap(issuer.ticker, issuer.cik, "no narrative passage matches", "NarrativeChunk"))

    def _rank(self, bundle: Bundle, plan: QueryPlan) -> list[Fact]:
        if not plan.metrics:
            return []
        metric = plan.metrics[0]
        facts = [f for r in bundle.issuers.values() for f in r.facts if f.metric == metric]
        # Only like for like: the same fiscal year and unit as the most common slot.
        if facts:
            year = max((f.fiscal_year or 0 for f in facts))
            facts = [f for f in facts if (f.fiscal_year or 0) == year] if not plan.periods else facts
        ordered = sorted(facts, key=lambda f: (f.value, f.ticker), reverse=not _LOWEST.search(plan.question))
        return ordered[:_SCREEN_LIMIT]

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


# ---------------------------------------------------------------------------
# Decimal comparisons
# ---------------------------------------------------------------------------

def _calculations(bundle: Bundle) -> list[Calculation]:
    plan = bundle.plan
    out: list[Calculation] = []
    for metric in plan.metrics:
        # Across periods of one issuer: each year against the one before it.
        for result in bundle.issuers.values():
            series = sorted((f for f in result.facts if f.metric == metric and f.fiscal_year),
                            key=lambda f: (f.fiscal_period, -(f.fiscal_year or 0)))
            for new in series:
                old = next((f for f in series if f.fiscal_period == new.fiscal_period
                            and f.fiscal_year == (new.fiscal_year or 0) - 1 and f.unit == new.unit), None)
                if old is None:
                    continue
                issuer = result.issuer
                tag = f"{issuer.ticker} {metric} {new.period} vs FY{old.fiscal_year}"
                out.append(Calculation(f"{tag}: change", fact_math.delta(new.value, old.value, new.unit),
                                       (issuer.cik,), (issuer.ticker,), (new, old)))
                pct = fact_math.pct_change(new.value, old.value)
                if pct is not None:
                    out.append(Calculation(f"{tag}: % change", pct, (issuer.cik,), (issuer.ticker,), (new, old)))
        # Across issuers: the same metric and period, first named issuer against the second.
        if len(bundle.issuers) >= 2:
            results = list(bundle.issuers.values())
            for a, b in zip(results, results[1:]):
                fa = next((f for f in a.facts if f.metric == metric), None)
                fb = next((f for f in b.facts if f.metric == metric), None)
                if fa is None or fb is None or fa.unit != fb.unit or fa.fiscal_period != fb.fiscal_period:
                    continue
                ratio = fact_math.ratio(fa.value, fb.value)
                tag = f"{a.issuer.ticker} vs {b.issuer.ticker} {metric}"
                out.append(Calculation(f"{tag}: difference", fact_math.delta(fa.value, fb.value, fa.unit),
                                       (a.issuer.cik, b.issuer.cik), (a.issuer.ticker, b.issuer.ticker), (fa, fb)))
                if ratio is not None:
                    out.append(Calculation(f"{tag}: ratio", ratio, (a.issuer.cik, b.issuer.cik),
                                           (a.issuer.ticker, b.issuer.ticker), (fa, fb)))
    return out


# ---------------------------------------------------------------------------
# The pre-synthesis isolation check
# ---------------------------------------------------------------------------

def enforce_isolation(bundle: Bundle) -> None:
    """Raise :class:`CrossCompanyLeakError` if anything in *bundle* is not its issuer's.

    Run before evidence is built, so a leak cannot reach a prompt. Checked: every
    row's CIK and ticker equal the bucket it sits in; every bucket is an issuer
    of the plan (or, for a screen, of the graph); every calculation uses only
    the plan's issuers; every quote belongs to a plan issuer.
    """
    allowed = {i.cik: i.ticker for i in bundle.plan.issuers} if bundle.plan.issuers else \
        {cik: r.issuer.ticker for cik, r in bundle.issuers.items()}
    problems: list[str] = []
    for cik, result in bundle.issuers.items():
        if cik not in allowed or result.issuer.cik != cik:
            problems.append(f"bucket {cik} is not an issuer of this plan")
            continue
        ticker = allowed[cik]
        rows = [("fact", f.id, f.cik, f.ticker) for f in result.facts]
        rows += [("narrative", n.id, n.cik, n.ticker) for n in result.narrative]
        rows += [("driver", d.chunk.id, d.chunk.cik, d.chunk.ticker) for d in result.drivers]
        for kind, ident, row_cik, row_ticker in rows:
            if row_cik != cik or row_ticker.upper() != ticker:
                problems.append(f"{kind} {ident} is {row_ticker}/{row_cik}, retrieved for {ticker}/{cik}")
    for calc in bundle.calculations:
        stray = [c for c in calc.ciks if c not in allowed]
        stray += [f.id for f in calc.operands if f.cik not in calc.ciks]
        if stray:
            problems.append(f"calculation '{calc.label}' uses {stray}")
    for quote in bundle.quotes:
        if allowed.get(quote.cik) != quote.ticker:
            problems.append(f"quote {quote.ticker}/{quote.cik} is not an issuer of this plan")
    if problems:
        raise CrossCompanyLeakError("cross-company evidence blocked before synthesis: " + "; ".join(problems))


# ---------------------------------------------------------------------------
# Evidence: tags are assigned here, by code
# ---------------------------------------------------------------------------

def _money(x: Decimal, unit: str) -> str:
    if unit == "USD":
        return f"${fact_math.plain(x)}"
    if unit == "USD/shares":
        return f"${x:,.2f}"
    if unit == "pure":
        return fact_math.plain(x)
    return f"{fact_math.plain(x)} {unit}".strip()


def _source(f: Fact) -> Source:
    return Source(node_id=f.id, label=f"{f.ticker} {f.metric} {f.period}", form_type=f.form_type,
                  accession=f.accession, period_end=f.period_end, fiscal_year=str(f.fiscal_year or ""),
                  fiscal_period=f.fiscal_period, ticker=f.ticker, cik=f.cik)


def to_evidence(bundle: Bundle) -> tuple[list[Evidence], dict[str, str]]:
    """``(evidence, tag_map)``; calls :func:`enforce_isolation` first, so a leak never reaches a prompt.

    Order: filed figures, computed figures, MD&A drivers, narrative, the
    ``EXTERNAL`` quote, then the ``GAP`` entries (what was asked for and not found). Tags are ``E1``, ``E2``... and exist only for what was
    retrieved.
    """
    enforce_isolation(bundle)
    evidence: list[Evidence] = []

    def add(text: str, source: Source, provenance: str, kind: str) -> None:
        evidence.append(Evidence(tag=f"E{len(evidence) + 1}", text=text, source=source, provenance=provenance, kind=kind))

    ordered = list(bundle.issuers.values())
    for r in ordered:
        for f in r.facts:
            add(f"{r.issuer.name or f.ticker} {f.metric.replace('_', ' ')} {f.period}: {_money(f.value, f.unit)}"
                + (f" ({f.label})" if f.provenance == DERIVED and f.label else ""),
                _source(f), DERIVED if f.provenance == DERIVED else STATED, "XBRL fact")
    for calc in bundle.calculations:
        operands = "; ".join(f"{o.ticker} {o.period} = {_money(o.value, o.unit)}" for o in calc.operands)
        add(f"{calc.label} = {calc.result.arithmetic} [{operands}]", _source(calc.operands[0]), DERIVED, "Computed")
    for r in ordered:
        for d in r.drivers:
            n = d.chunk
            add(f"{n.text}", Source(node_id=n.id, label=f"{n.ticker} {n.section_path}", form_type=n.form_type,
                                    item_code=n.item_code, section=n.section_path, ticker=n.ticker, cik=n.cik),
                STATED, "MD&A driver")
        for n in r.narrative:
            add(n.text, Source(node_id=n.id, label=f"{n.ticker} {n.section_path}", form_type=n.form_type,
                               item_code=n.item_code, section=n.section_path, ticker=n.ticker, cik=n.cik),
                STATED, "Narrative")
    for q in bundle.quotes:
        price = f"${q.price:,.2f}" if q.currency == "USD" else f"{q.price:,.2f} {q.currency}"
        add(f"Yahoo Finance quotes {q.ticker} at {price}.",
            Source(node_id=f"{q.ticker}:quote", label=f"{q.ticker} quote (Yahoo Finance)", form_type="Yahoo Finance",
                   section="regularMarketPrice", ticker=q.ticker, cik=q.cik),
            EXTERNAL, "Market quote")
    for r in ordered:
        # A missing metric or unreported period is a ledger entry too, tagged GAP by
        # code, so the answer can cite the gap instead of omitting it (ADR-0010).
        for g in r.gaps:
            add(f"{g.ticker}: {g.what}. Not found in {g.where}.",
                Source(node_id=f"{g.cik}:gap:{g.what}", label=f"{g.ticker} gap", section=g.where,
                       ticker=g.ticker, cik=g.cik),
                GAP, "Gap")
    seen: set[str] = set()
    unique = []
    for ev in evidence:                       # a narrative chunk can arrive as a driver and as a search hit
        key = (ev.source.node_id, ev.kind if ev.kind in ("XBRL fact", "Computed", "Market quote") else "text")
        if key in seen:
            continue
        seen.add(key)
        unique.append(ev)
    for i, ev in enumerate(unique, start=1):
        ev.tag = f"E{i}"
    return unique, {ev.tag: ev.source.node_id for ev in unique}


def scope_evidence(evidence: "list[Evidence]", ticker: Optional[str]) -> "tuple[list[Evidence], list[Evidence]]":
    """``(kept, blocked)``: the pre-synthesis check for the single-issuer model path.

    With a *ticker*, a line whose :class:`Source` names a *different* filer is blocked,
    so another issuer's evidence cannot reach the prompt. A line with no filer (a glossary
    node, a segment) is kept: it asserts nothing about an issuer. Tags are not renumbered,
    so a block never shifts what the model may cite.
    """
    if not ticker:
        return list(evidence), []
    want = ticker.strip().upper()
    kept: list[Evidence] = []
    blocked: list[Evidence] = []
    for ev in evidence:
        who = (ev.source.ticker or "").strip().upper()
        (blocked if who and who != want else kept).append(ev)
    if blocked:
        log.warning("blocked %d evidence line(s) of another issuer before synthesis (scope %s): %s",
                    len(blocked), want, sorted({e.source.ticker for e in blocked}))
    return kept, blocked
