"""Keyword and meaning search over one company's chunks, fused by rank."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import psycopg

from ..models.embed import Embedder
from ..store.db import vector_literal

_RRF_K = 60
_POOL = 30

# Any word may match: a natural question rarely has all its words in one passage.
_KEYWORD = """
WITH q AS (SELECT replace(plainto_tsquery('english', %(query)s)::text, '&', '|')::tsquery AS terms)
SELECT c.id FROM chunk c, q
WHERE c.cik = %(cik)s AND c.words @@ q.terms
ORDER BY ts_rank_cd(c.words, q.terms, 1) DESC, c.id LIMIT %(pool)s
"""
_MEANING = """
SELECT id FROM chunk WHERE cik = %(cik)s AND embedding IS NOT NULL
ORDER BY embedding <=> %(vector)s::public.vector, id LIMIT %(pool)s
"""
_ROWS = """
SELECT c.id, c.cik, co.ticker, f.form, f.filed, f.document, c.section, c.kind, c.text, f.url, f.source
FROM chunk c JOIN filing f ON f.id = c.filing_id JOIN company co ON co.cik = c.cik
WHERE c.cik = %(cik)s AND c.id = ANY(%(ids)s)
"""


@dataclass(frozen=True)
class Hit:
    """A retrieved chunk as evidence. Its tag and provenance are set here, never by a model."""

    chunk_id: int
    cik: str
    ticker: str
    form: str
    filed: date
    document: str
    section: str
    kind: str
    text: str
    url: str
    source: str
    score: float
    matched_by: tuple[str, ...]
    tag: str

    @property
    def provenance(self) -> str:
        """Quoted from an SEC filing, or from outside that record (the web, or the user's file)."""
        return "STATED" if self.source == "sec" else "EXTERNAL"


def search(conn: psycopg.Connection, cik: str, query: str, *, embedder: Embedder, k: int = 5) -> list[Hit]:
    """The best *k* passages of company *cik*. Database errors propagate."""
    if not (cik.isdigit() and len(cik) == 10):
        raise ValueError(f"a search must name one company by 10-digit CIK, not {cik!r}")
    if not query.strip():
        return []
    params = {"cik": cik, "query": query, "pool": _POOL}
    rankings = {"keyword": [r[0] for r in conn.execute(_KEYWORD, params)]}
    params["vector"] = vector_literal(embedder.embed_query(query))
    rankings["meaning"] = [r[0] for r in conn.execute(_MEANING, params)]

    scores: dict[int, float] = {}
    for ids in rankings.values():
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (_RRF_K + rank)
    best = sorted(scores, key=lambda i: (-scores[i], i))[:k]
    rows = {r[0]: r for r in conn.execute(_ROWS, {"cik": cik, "ids": best})}
    return [
        Hit(*rows[i], score=scores[i], matched_by=tuple(name for name, ids in rankings.items() if i in ids),
            tag=f"E{n}")
        for n, i in enumerate(best, start=1)
    ]
