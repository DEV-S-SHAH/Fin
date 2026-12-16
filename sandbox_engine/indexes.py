"""Scoped search over ``NarrativeChunk``: BM25 and cosine, fused by rank.

Search is graph-first (ADR-0005, kept by ADR-0007). :func:`search_chunks` takes
a :class:`~sandbox_engine.scope.CompanyScope` and builds the candidate set by
traversing ``Company -> Filing -> NarrativeChunk`` for that issuer *before* any
text ranking, and only those chunks are read and ranked, so another issuer's
text cannot be returned. A ticker with no ingested text returns ``[]``: the
caller reports a GAP, it does not get a nearest neighbour from someone else.

Ranking runs over the candidates in memory; there is no index to build or drop.
A score is never provenance. :class:`ChunkHit` has no tag; retrieval assigns it.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import numpy as np

from .embedding import Embedder, default_embedder
from .scope import CompanyScope

__all__ = ["ChunkHit", "rrf_fuse", "search_chunks", "search_narrative"]

TABLE = "NarrativeChunk"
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


def _bm25(words: list[str], documents: dict[str, str]) -> list[str]:
    """Ids with at least one query word, best BM25 score first."""
    counts = {i: Counter(w.lower() for w in _WORD.findall(text)) for i, text in documents.items()}
    average = sum(sum(c.values()) for c in counts.values()) / len(counts)
    scores: dict[str, float] = {}
    for word in set(words):
        holding = [i for i, c in counts.items() if word in c]
        weight = math.log(1 + (len(counts) - len(holding) + 0.5) / (len(holding) + 0.5))
        for i in holding:
            tf, length = counts[i][word], sum(counts[i].values())
            scores[i] = scores.get(i, 0.0) + weight * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / average))
    return sorted(scores, key=lambda i: (-scores[i], i))


def _nearest(vector: list[float], stored: dict[str, str]) -> list[str]:
    """Ids with an embedding, most similar first (cosine)."""
    ids = [i for i, text in stored.items() if text]
    if not ids:
        return []
    matrix = np.array([np.array(stored[i].split(","), dtype=np.float32) for i in ids])
    target = np.asarray(vector, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1) * (np.linalg.norm(target) or 1.0)
    similarity = matrix @ target / np.where(norms == 0, 1.0, norms)
    return [ids[n] for n in np.argsort(-similarity, kind="stable")]


def _search_within(
    conn: Any, allowed: set[str] | None, query: str, k: int, embedder: Embedder | None
) -> list[ChunkHit]:
    """Top *k* of *allowed* (``None`` = unscoped) by BM25 and cosine fused with RRF."""
    words = [w.lower() for w in _WORD.findall(query)]
    if not words or k <= 0 or (allowed is not None and not allowed):
        return []
    fields = "n.id, n.ticker, n.form_type, n.item_code, n.section_path, n.text, n.embedding"
    statement = f"MATCH (n:{TABLE}) " + ("" if allowed is None else "WHERE n.id IN $ids ") + f"RETURN {fields}"
    rows = conn.execute(statement, {} if allowed is None else {"ids": sorted(allowed)}).get_all()
    by_id = {str(r[0]): r for r in rows}
    if not by_id:
        return []
    depth = max(k * 4, 20)
    vector = (embedder or default_embedder()).embed(query)
    rankings = [_bm25(words, {i: r[5] or "" for i, r in by_id.items()})[:depth],
                _nearest(vector, {i: r[6] for i, r in by_id.items()})[:depth]]
    fused = dict(rrf_fuse(rankings))
    return [ChunkHit(i, *by_id[i][1:6], fused[i]) for i in list(fused)[:k]]


def search_chunks(
    conn: Any,
    scope: CompanyScope,
    query: str,
    k: int = 5,
    embedder: Embedder | None = None,
) -> list[ChunkHit]:
    """Top *k* chunks for *query* within *scope*, BM25 and cosine fused by rank."""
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
