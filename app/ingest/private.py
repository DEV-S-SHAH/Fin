"""Add a company document the user holds (minutes, memos, decks) to the same database.

It is stored as ``private``: retrieval labels it EXTERNAL, and nothing sends it anywhere.
"""

from __future__ import annotations

import html
import re
from datetime import date
from pathlib import Path

import psycopg

from ..models.embed import Embedder
from ..sources.sec import Company
from .pipeline import Filing, ingest_filing

SUFFIXES = (".pdf", ".docx", ".txt", ".md", ".htm", ".html")


def _paragraphs(blocks: list[str]) -> str:
    return "".join(f"<p>{html.escape(b)}</p>" for b in blocks if b.strip())


def _as_html(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".htm", ".html"):
        return path.read_text(encoding="utf-8", errors="replace")
    if suffix in (".txt", ".md"):
        return _paragraphs(re.split(r"\n\s*\n", path.read_text(encoding="utf-8", errors="replace")))
    if suffix == ".pdf":
        from pypdf import PdfReader

        return _paragraphs([page.extract_text() or "" for page in PdfReader(path).pages])
    if suffix == ".docx":
        from docx import Document

        document = Document(str(path))
        tables = "".join(
            "<table>" + "".join(
                "<tr>" + "".join(f"<td>{html.escape(c.text)}</td>" for c in row.cells) + "</tr>"
                for row in table.rows) + "</table>"
            for table in document.tables)
        return _paragraphs([p.text for p in document.paragraphs]) + tables
    raise ValueError(f"unsupported file type {suffix}; use one of {', '.join(SUFFIXES)}")


def add_document(conn: psycopg.Connection, company: Company, path: Path, embedder: Embedder) -> int:
    """Chunks written; 0 if this file is already stored unchanged. Dated by the file's last change."""
    filing = Filing(company.cik, company.ticker, company.name, "internal", date.fromtimestamp(path.stat().st_mtime),
                    f"private:{path.name}", _as_html(path), source="private")
    return ingest_filing(conn, filing, embedder)
