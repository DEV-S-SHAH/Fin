"""Text of a PDF, one entry per page, so a citation can name the page."""

from __future__ import annotations

import html
import io
from datetime import date

MAX_PAGES = 250


def read_pdf(data: bytes) -> tuple[list[str], date | None]:
    """``(pages as HTML, date the PDF says it was made)``. Raises ValueError if there is no text."""
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        texts = [reader.pages[i].extract_text() or "" for i in range(min(len(reader.pages), MAX_PAGES))]
        made = reader.metadata.creation_date if reader.metadata else None
    except (PyPdfError, ValueError, KeyError, OSError) as exc:
        raise ValueError(f"unreadable PDF: {exc}") from exc
    if not any(t.strip() for t in texts):
        raise ValueError("no text in this PDF (it may be scanned images)")
    return [f"<p>{html.escape(t)}</p>" for t in texts], made.date() if made else None
