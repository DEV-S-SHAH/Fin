"""Text of a PDF, one entry per page, so a citation can name the page.

LiteParse does the work in separate processes, so a hostile or broken file is
killed at the deadline instead of hanging the program. Scanned pages are read by
OCRia-nano-1 once ``python -m app setup`` has downloaded it.
"""

from __future__ import annotations

import html
import re
from datetime import date
from functools import lru_cache

MAX_PAGES = 250
_WORKERS = 2
_DEADLINE_SECONDS = 180
_RULE = re.compile(r"^[\s|:\-]+$")
_DATE = re.compile(r"(\d{4})(\d{2})(\d{2})")


@lru_cache(maxsize=1)
def _parser():
    from liteparse import LiteParse

    return LiteParse(output_format="markdown", max_pages=MAX_PAGES, pool_size=_WORKERS,
                     parse_timeout=_DEADLINE_SECONDS, continue_on_page_error=True,
                     extract_document_metadata=True, quiet=True)


def markdown_to_html(markdown: str) -> str:
    """Paragraphs and pipe tables as HTML, so the chunker keeps table headers with their rows."""
    out: list[str] = []
    paragraph: list[str] = []
    table: list[str] = []

    def flush() -> None:
        if paragraph:
            out.append(f"<p>{html.escape(' '.join(paragraph))}</p>")
            paragraph.clear()
        if table:
            out.append(f"<table>{''.join(table)}</table>")
            table.clear()

    for line in map(str.strip, markdown.splitlines()):
        if line.startswith("|"):
            if paragraph:
                flush()
            if not _RULE.match(line):
                cells = line.strip("|").split("|")
                table.append("<tr>" + "".join(f"<td>{html.escape(c.strip())}</td>" for c in cells) + "</tr>")
            continue
        if table or not line:
            flush()
        if line:
            paragraph.append(line.lstrip("#").strip())
    flush()
    return "".join(out)


def read_pdf(data: bytes) -> tuple[list[str], date | None]:
    """``(pages as HTML, date the PDF says it was made)``. Raises ValueError if there is no text.

    Safe to call from several threads at once.
    """
    from liteparse import ParseError

    try:
        result = _parser().parse(data)
    except ParseError as exc:  # includes the deadline
        raise ValueError(f"unreadable PDF: {exc}") from exc
    pages = [""] * max((p.page_num for p in result.pages), default=0)
    for page in result.pages:  # placed by number: a failed page must not renumber the rest
        pages[page.page_num - 1] = markdown_to_html(page.markdown or page.text)
    if not any(pages):
        raise ValueError("no text could be read from this PDF")
    made = _DATE.search((result.doc_meta.creation_date if result.doc_meta else None) or "")
    try:
        return pages, date(*map(int, made.groups())) if made else None
    except ValueError:  # a nonsense date in the file
        return pages, None
