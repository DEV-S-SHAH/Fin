"""Keyword and meaning search over one company's chunks, fused by rank."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

import numpy as np

from ..models.embed import Embedder
from ..store.db import Store

_RRF_K = 60
_POOL = 30
#: Words too common to count as a keyword match.
_STOPWORDS = frozenset("a an and are as at be by did do does for from had has have how in is it its many "
                       "of on or that the their this to was were what when which who will with would".split())
_ROWS = """
SELECT c.id, c.cik, co.ticker, f.form, f.filed, f.document, c.section, c.kind, c.text, f.url, f.source
FROM chunk c JOIN filing f ON f.cik = c.cik AND f.document = c.document JOIN company co ON co.cik = c.cik
WHERE c.cik = ? AND c.id IN ({})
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


def _keyword(store: Store, cik: str, query: str) -> list[int]:
    """Any word may match: a natural question rarely has all its words in one passage."""
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in _STOPWORDS]
    if not words:
        return []
    return [r[0] for r in store.rows(
        "SELECT c.id FROM chunk_words JOIN chunk c ON c.id = chunk_words.rowid "
        "WHERE chunk_words MATCH ? AND c.cik = ? ORDER BY bm25(chunk_words), c.id LIMIT ?",
        (" OR ".join(f'"{w}"' for w in words), cik, _POOL))]


def _meaning(store: Store, cik: str, vector: list[float]) -> list[int]:
    """Nearest passages by cosine, computed exactly over this company's chunks."""
    rows = store.rows("SELECT id, embedding FROM chunk WHERE cik = ? AND embedding IS NOT NULL ORDER BY id", (cik,))
    if not rows:
        return []
    matrix = np.array([np.array(r[1].split(","), dtype=np.float32) for r in rows])
    target = np.asarray(vector, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1) * (np.linalg.norm(target) or 1.0)
    similarity = matrix @ target / np.where(norms == 0, 1.0, norms)
    return [rows[i][0] for i in np.argsort(-similarity, kind="stable")[:_POOL]]


def search(store: Store, cik: str, query: str, *, embedder: Embedder, k: int = 5) -> list[Hit]:
    """The best *k* passages of company *cik*. Database errors propagate."""
    if not (cik.isdigit() and len(cik) == 10):
        raise ValueError(f"a search must name one company by 10-digit CIK, not {cik!r}")
    if not query.strip():
        return []
    store.load_passages(cik)
    rankings = {"keyword": _keyword(store, cik, query), "meaning": _meaning(store, cik, embedder.embed_query(query))}

    scores: dict[int, float] = {}
    for ids in rankings.values():
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (_RRF_K + rank)
    best = sorted(scores, key=lambda i: (-scores[i], i))[:k]
    rows = {r[0]: r for r in store.rows(_ROWS.format(", ".join("?" * len(best))), (cik, *best))}
    return [
        Hit(*rows[i][:4], date.fromisoformat(rows[i][4]), *rows[i][5:], score=scores[i],
            matched_by=tuple(name for name, ids in rankings.items() if i in ids), tag=f"E{n}")
        for n, i in enumerate(best, start=1)
    ]
