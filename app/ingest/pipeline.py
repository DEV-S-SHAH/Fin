"""Load one filing: chunk, embed, store. Re-running it changes nothing."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg

from ..models.embed import Embedder
from ..store.db import vector_literal
from .chunk import chunk_filing

#: Bump when chunking changes, so stored filings are rebuilt.
PIPELINE_VERSION = "1"
_NAME = re.compile(r"^(?P<form>[^_]+)_(?P<filed>\d{4}-\d{2}-\d{2})_")


@dataclass(frozen=True)
class Filing:
    cik: str
    ticker: str
    company: str
    form: str
    filed: date
    path: str
    html: str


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


def ingest_filing(conn: psycopg.Connection, filing: Filing, embedder: Embedder) -> int:
    """Chunks written; 0 when the stored copy is already up to date."""
    digest = hashlib.sha256(filing.html.encode()).hexdigest()
    version = f"{PIPELINE_VERSION}:{embedder.name}:{digest}"
    held = conn.execute("SELECT version FROM filing WHERE path = %s", (filing.path,)).fetchone()
    if held and held[0] == version:
        return 0

    chunks = chunk_filing(filing.html, count_tokens=embedder.count_tokens)
    # The prefix says whose passage this is; it is embedded but not stored as filing text.
    vectors = embedder.embed_documents(
        [f"{filing.company} ({filing.ticker}) {filing.form} {filing.filed} {c.section}\n{c.text}" for c in chunks]
    )
    with conn.transaction():
        conn.execute(
            "INSERT INTO company (cik, ticker, name) VALUES (%s, %s, %s) "
            "ON CONFLICT (cik) DO UPDATE SET ticker = EXCLUDED.ticker, name = EXCLUDED.name",
            (filing.cik, filing.ticker, filing.company),
        )
        conn.execute("DELETE FROM filing WHERE path = %s", (filing.path,))
        filing_id = conn.execute(
            "INSERT INTO filing (cik, form, filed, path, version) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (filing.cik, filing.form, filing.filed, filing.path, version),
        ).fetchone()[0]
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO chunk (filing_id, cik, seq, section, kind, text, embedding) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [(filing_id, filing.cik, seq, c.section, c.kind, c.text, vector_literal(v))
                 for seq, (c, v) in enumerate(zip(chunks, vectors, strict=True))],
            )
    return len(chunks)
