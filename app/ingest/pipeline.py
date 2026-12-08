"""Load one filing: chunk, embed, store. Re-running it changes nothing."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

import psycopg

from ..models.embed import Embedder
from ..store.db import vector_literal
from .chunk import chunk_filing

#: Bump when chunking changes, so stored filings are rebuilt.
PIPELINE_VERSION = "3"
_NAME = re.compile(r"^(?P<form>[^_]+)_(?P<filed>\d{4}-\d{2}-\d{2})_")


@dataclass(frozen=True)
class Filing:
    """A filing ready to load: whose it is, what it is and its HTML."""

    cik: str
    ticker: str
    company: str
    form: str
    filed: date
    path: str
    html: str
    source: str = "sec"  # or "private", or "web"
    url: str = ""
    pages: tuple[str, ...] = ()  # for a PDF: each page's HTML, so chunks can name their page


def _cover_fact(html: str, name: str) -> str:
    """A value from the filing's own inline XBRL cover page."""
    found = re.search(rf'name="dei:{name}"[^>]*>(.*?)</ix:nonNumeric>', html, re.S)
    value = " ".join(re.sub(r"<[^>]+>", "", found[1]).split()) if found else ""
    if not value:
        raise ValueError(f"filing has no dei:{name}")
    return value.replace("&amp;", "&")


def read_filing(path: Path) -> Filing:
    """A saved filing named ``<form>_<filed date>_<document>.htm``; identity comes from its cover page."""
    named = _NAME.match(path.name)
    if not named:
        raise ValueError(f"unexpected filing name: {path.name}")
    html = path.read_text(encoding="utf-8", errors="replace")
    return Filing(
        cik=_cover_fact(html, "EntityCentralIndexKey").zfill(10),
        ticker=_cover_fact(html, "TradingSymbol").upper(),
        company=_cover_fact(html, "EntityRegistrantName"),
        form=named["form"],
        filed=date.fromisoformat(named["filed"]),
        path=str(path),
        html=html,
    )


_BATCH = 64


def _embed_input(company: str, ticker: str, form: str, filed: date, section: str, text: str) -> str:
    """The prefix says whose passage this is; it is embedded but not stored as filing text."""
    return f"{company} ({ticker}) {form} {filed} {section}\n{text}"


def ingest_filing(conn: psycopg.Connection, filing: Filing, embedder: Embedder, *, embed: bool = True) -> int:
    """Chunks written; 0 when the stored copy is already up to date.

    With ``embed=False`` the text is searchable by keyword at once and
    :func:`embed_pending` adds meaning search afterwards.
    """
    digest = hashlib.sha256(filing.html.encode()).hexdigest()
    fingerprint = f"{PIPELINE_VERSION}:{embedder.name}:{digest}"
    document = Path(filing.path).name
    held = conn.execute("SELECT fingerprint FROM filing WHERE cik = %s AND document = %s",
                        (filing.cik, document)).fetchone()
    if held and held[0] == fingerprint:
        return 0

    if filing.pages:
        chunks = [replace(c, section=f"Page {number}")
                  for number, page in enumerate(filing.pages, start=1)
                  for c in chunk_filing(page, count_tokens=embedder.count_tokens)]
    else:
        chunks = chunk_filing(filing.html, count_tokens=embedder.count_tokens)
    if not chunks:
        raise ValueError(f"no text found in {document}")
    vectors: list[str | None] = [None] * len(chunks)
    if embed:
        vectors = [vector_literal(v) for v in embedder.embed_documents(
            [_embed_input(filing.company, filing.ticker, filing.form, filing.filed, c.section, c.text)
             for c in chunks])]
    with conn.transaction():
        conn.execute(
            "INSERT INTO company (cik, ticker, name) VALUES (%s, %s, %s) "
            "ON CONFLICT (cik) DO UPDATE SET ticker = EXCLUDED.ticker, name = EXCLUDED.name",
            (filing.cik, filing.ticker, filing.company),
        )
        conn.execute("DELETE FROM filing WHERE cik = %s AND document = %s", (filing.cik, document))
        filing_id = conn.execute(
            "INSERT INTO filing (cik, form, filed, document, fingerprint, source, url) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (filing.cik, filing.form, filing.filed, document, fingerprint, filing.source, filing.url),
        ).fetchone()[0]
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO chunk (filing_id, cik, seq, section, kind, text, embedding) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [(filing_id, filing.cik, seq, c.section, c.kind, c.text, v)
                 for seq, (c, v) in enumerate(zip(chunks, vectors, strict=True))],
            )
    return len(chunks)


def is_stored(conn: psycopg.Connection, cik: str, document: str, embedder: Embedder) -> bool:
    """True when this filing is loaded by the current pipeline, so it need not be downloaded again."""
    return conn.execute(
        "SELECT 1 FROM filing WHERE cik = %s AND document = %s AND starts_with(fingerprint, %s)",
        (cik, document, f"{PIPELINE_VERSION}:{embedder.name}:"),
    ).fetchone() is not None


def embed_pending(conn: psycopg.Connection, embedder: Embedder, cik: str) -> int:
    """Embed this company's chunks that have none yet, a batch at a time. Safe to interrupt and rerun."""
    rows = conn.execute(
        "SELECT c.id, co.name, co.ticker, f.form, f.filed, c.section, c.text FROM chunk c "
        "JOIN filing f ON f.id = c.filing_id JOIN company co ON co.cik = c.cik "
        "WHERE c.cik = %s AND c.embedding IS NULL ORDER BY c.id", (cik,)).fetchall()
    for start in range(0, len(rows), _BATCH):
        batch = rows[start:start + _BATCH]
        vectors = embedder.embed_documents([_embed_input(*row[1:]) for row in batch])
        with conn.cursor() as cursor:
            cursor.executemany("UPDATE chunk SET embedding = %s WHERE id = %s",
                               [(vector_literal(v), row[0]) for row, v in zip(batch, vectors, strict=True)])
    return len(rows)
