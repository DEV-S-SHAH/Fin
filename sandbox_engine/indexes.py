"""Native HNSW and BM25 indexes on ``NarrativeChunk``, and scoped search.

LadybugDB's ``vector`` extension provides the HNSW index on
``NarrativeChunk.embedding`` and its ``fts`` extension a BM25 index on
``NarrativeChunk.text``. Both are *derived*: the FTS index is static, so it does
not see rows loaded after it was built, and neither index accepts a bulk
``COPY`` while it exists. The loader therefore drops them before a load and
rebuilds them after (:func:`ensure_indexes` with ``refresh=True``).

Search is graph-first (ADR-0005, kept by ADR-0007). :func:`search_chunks` takes
a :class:`~sandbox_engine.scope.CompanyScope` and builds the candidate set by
traversing ``Company -> Filing -> NarrativeChunk`` for that issuer *before* any
text ranking. The indexes only order those candidates: a hit outside the scope
is discarded, and the index is asked for more results until the candidates are
covered, so a scoped search cannot be starved by another issuer's better match
and cannot leak it either. A ticker with no ingested text returns ``[]``: the
caller reports a GAP, it does not get a nearest neighbour from someone else.

A score is never provenance. :class:`ChunkHit` has no tag; retrieval assigns it.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from .embedding import Embedder, default_embedder
from .scope import CompanyScope

__all__ = [
    "BM25_INDEX", "HNSW_INDEX", "ChunkHit", "drop_indexes", "ensure_indexes",
    "index_status", "load_extensions", "rrf_fuse", "search_chunks", "search_narrative",
]

log = logging.getLogger("sandbox_engine.indexes")

TABLE = "NarrativeChunk"
BM25_INDEX = "narrative_bm25"
HNSW_INDEX = "narrative_hnsw"
#: Reciprocal-rank-fusion constant: damps the gap between rank 1 and rank 2.
_RRF_K = 60
_WORD = re.compile(r"[A-Za-z0-9]+")


@dataclass(frozen=True)
class ChunkHit:
    """One ranked chunk. ``score`` orders hits; it is not evidence quality."""

    id: str
    ticker: str
    form_type: str
    item_code: str
    section_path: str
    text: str
    score: float


def load_extensions(conn: Any) -> None:
    """``INSTALL`` (first use only; needs the extension server) and ``LOAD``."""
    for name in ("fts", "vector"):
        try:
            conn.execute(f"LOAD EXTENSION {name}")
        except Exception:  # noqa: BLE001 - not installed yet
            conn.execute(f"INSTALL {name}")
            conn.execute(f"LOAD EXTENSION {name}")


def index_status(conn: Any) -> dict[str, bool]:
    """Which native indexes exist on ``NarrativeChunk``. Never raises."""
    found: set[str] = set()
    try:
        for row in conn.execute("CALL SHOW_INDEXES() RETURN *").get_all():
            if row[0] == TABLE:
                found.add(str(row[1]))
    except Exception:  # noqa: BLE001 - extension not loaded: nothing indexed
        pass
    return {"bm25": BM25_INDEX in found, "hnsw": HNSW_INDEX in found}


def drop_indexes(conn: Any) -> None:
    """Drop both indexes if present (a bulk ``COPY`` needs the table unindexed)."""
    status = index_status(conn)
    if status["bm25"]:
        conn.execute(f"CALL DROP_FTS_INDEX('{TABLE}', '{BM25_INDEX}')")
    if status["hnsw"]:
        conn.execute(f"CALL DROP_VECTOR_INDEX('{TABLE}', '{HNSW_INDEX}')")


def ensure_indexes(conn: Any, refresh: bool = False) -> dict[str, bool]:
    """Create whichever index is missing; with ``refresh`` rebuild both.

    Idempotent: a second call with ``refresh=False`` does nothing.
    """
    load_extensions(conn)
    if refresh:
        drop_indexes(conn)
    status = index_status(conn)
    if not status["bm25"]:
        conn.execute(f"CALL CREATE_FTS_INDEX('{TABLE}', '{BM25_INDEX}', ['text'])")
    if not status["hnsw"]:
        conn.execute(f"CALL CREATE_VECTOR_INDEX('{TABLE}', '{HNSW_INDEX}', 'embedding')")
    return index_status(conn)


def _candidates(conn: Any, scope: CompanyScope) -> set[str] | None:
    """Chunk ids reachable from the scope's issuers; ``None`` means unscoped."""
    if scope.is_global:
        return None
    tickers = scope.get_tickers()
    rows = conn.execute(
        "MATCH (c:Company)-[:SUBMITTED]->(:Filing)-[:HAS_CHUNK]->(n:NarrativeChunk) "
        "WHERE c.ticker IN $tickers RETURN DISTINCT n.id",
        {"tickers": tickers},
    ).get_all()
    return {str(r[0]) for r in rows}


def _count(conn: Any) -> int:
    return int(conn.execute(f"MATCH (n:{TABLE}) RETURN count(n)").get_all()[0][0])


def _ranked(conn: Any, words: str, vector: list[float], n: int) -> tuple[list[str], list[str]]:
    bm25 = conn.execute(
        f"CALL QUERY_FTS_INDEX('{TABLE}', '{BM25_INDEX}', $q, top := {int(n)}) "
        "RETURN node.id, score ORDER BY score DESC",
        {"q": words},
    ).get_all()
    hnsw = conn.execute(
        f"CALL QUERY_VECTOR_INDEX('{TABLE}', '{HNSW_INDEX}', $v, {int(n)}) "
        "RETURN node.id, distance ORDER BY distance",
        {"v": vector},
    ).get_all()
    return [str(r[0]) for r in bm25], [str(r[0]) for r in hnsw]


def rrf_fuse(rankings: "list[list[str]]", k: int = _RRF_K) -> list[tuple[str, float]]:
    """Reciprocal Rank Fusion: ``score(d) = sum over rankings of 1 / (k + rank)``, ranks from 1.

    Best first; ties break on id so the order is the same on every run. Only
    ranks are read, never the BM25 or distance scores, which are not on one scale.
    """
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(dict.fromkeys(ranking), start=1):
            fused[chunk_id] = fused.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))


def _search_within(
    conn: Any, allowed: set[str] | None, query: str, k: int, embedder: Embedder | None
) -> list[ChunkHit]:
    """Top *k* of *allowed* (``None`` = unscoped) by BM25 and HNSW fused with RRF."""
    words = " ".join(_WORD.findall(query))
    if not words or k <= 0:
        return []
    if allowed is not None and not allowed:
        return []
    total = _count(conn)
    if total == 0:
        return []
    vector = (embedder or default_embedder()).embed(query)

    n = max(k * 4, 20)
    while True:
        bm25_ids, hnsw_ids = _ranked(conn, words, vector, min(n, total))
        if allowed is not None:
            bm25_ids = [i for i in bm25_ids if i in allowed]
            hnsw_ids = [i for i in hnsw_ids if i in allowed]
        if len(set(bm25_ids) | set(hnsw_ids)) >= k or n >= total:
            break
        n *= 4

    fused = dict(rrf_fuse([bm25_ids, hnsw_ids]))
    top = list(fused)[:k]
    if not top:
        return []
    rows = conn.execute(
        f"MATCH (n:{TABLE}) WHERE n.id IN $ids "
        "RETURN n.id, n.ticker, n.form_type, n.item_code, n.section_path, n.text",
        {"ids": top},
    ).get_all()
    by_id = {str(r[0]): r for r in rows}
    return [
        ChunkHit(i, by_id[i][1], by_id[i][2], by_id[i][3], by_id[i][4], by_id[i][5], fused[i])
        for i in top if i in by_id
    ]


def search_chunks(
    conn: Any,
    scope: CompanyScope,
    query: str,
    k: int = 5,
    embedder: Embedder | None = None,
) -> list[ChunkHit]:
    """Top *k* chunks for *query* within *scope*, BM25 and HNSW fused by rank."""
    if not " ".join(_WORD.findall(query)) or k <= 0:
        return []
    return _search_within(conn, _candidates(conn, scope), query, k, embedder)


def search_narrative(
    conn: Any,
    cik: str,
    query: str,
    k: int = 5,
    *,
    fiscal_year: int | None = None,
    fiscal_period: str | None = None,
    embedder: Embedder | None = None,
) -> list[ChunkHit]:
    """Top *k* chunks of one issuer, by CIK, optionally of one fiscal period.

    The candidate set is traversed first -- ``Company{cik} -> Filing ->
    NarrativeChunk``, narrowed by the filing's own ``fiscal_year`` and
    ``fiscal_period`` (set from the issuer's calendar at ingestion) -- and only
    then ranked, so another issuer's better match cannot be returned. A CIK with
    no matching text returns ``[]``: a gap, not a neighbour.
    """
    digits = str(cik).strip()
    if not digits.isdigit() or int(digits) == 0 or len(digits) > 10:
        raise ValueError(f"not a CIK: {cik!r}")
    where, params = ["c.cik = $cik"], {"cik": digits.zfill(10)}
    if fiscal_year is not None:
        where.append("f.fiscal_year = $fy")
        params["fy"] = int(fiscal_year)
    if fiscal_period is not None:
        where.append("f.fiscal_period = $fp")
        params["fp"] = fiscal_period
    rows = conn.execute(
        "MATCH (c:Company)-[:SUBMITTED]->(f:Filing)-[:HAS_CHUNK]->(n:NarrativeChunk) "
        f"WHERE {' AND '.join(where)} RETURN DISTINCT n.id",
        params,
    ).get_all()
    return _search_within(conn, {str(r[0]) for r in rows}, query, k, embedder)
