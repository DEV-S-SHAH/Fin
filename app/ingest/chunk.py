"""Filing HTML to chunks: split by SEC item, then paragraph; tables by row with their header.

Deterministic and model-free. The token counter is passed in, so the budget is
measured with the tokenizer of whichever model will embed the chunk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Callable

#: Leaves room for the company/form/section prefix inside a 512-token embedding window.
MAX_TOKENS = 350

_BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "body"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
_SKIP = {"script", "style", "ix:header", "head"}
_HIDDEN = re.compile(r"display\s*:\s*none", re.I)
_ITEM = re.compile(r"^(?:part\s+[ivx]+\W+)?item\s+(\d{1,2}(?:\.\d{2})?[a-c]?)\b", re.I)
_PART = re.compile(r"^part\s+([ivx]+)\b", re.I)
_UNITS = re.compile(r"\bin (?:millions|thousands|billions)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"“(•])")
_HEADING_CHARS = 160

CountTokens = Callable[[str], int]


@dataclass(frozen=True)
class Chunk:
    section: str
    kind: str  # "text" | "table"
    text: str


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


def _row(cells: list[str]) -> str:
    """Filings put "$" and "%" in cells of their own: glue them back to their figure."""
    out: list[str] = []
    prefix = ""
    for cell in filter(None, cells):
        if cell in ("$", "("):
            prefix += cell
        elif cell in ("%", ")", ")%") and out:
            out[-1] += cell
        else:
            out.append(prefix + cell)
            prefix = ""
    return " | ".join(out)


class _Blocks(HTMLParser):
    """Document order list of ``("text", str)`` and ``("table", [(first_cell_empty, row)])``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, object]] = []
        self._open: list[tuple[str, bool]] = []  # (tag, hides its content)
        self._hidden = 0
        self._text: list[str] = []
        self._tables = 0
        self._rows: list[tuple[bool, str]] = []
        self._cells: list[str] = []
        self._cell: list[str] = []

    def _flush(self) -> None:
        text = _clean(self._text)
        self._text = []
        if text:
            self.blocks.append(("text", text))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _VOID:
            hides = tag in _SKIP or bool(_HIDDEN.search(dict(attrs).get("style") or ""))
            self._open.append((tag, hides))
            self._hidden += hides
        if tag == "table":
            if not self._tables:
                self._flush()
            self._tables += 1
        elif tag in _BLOCK:
            (self._cell if self._tables else self._text).append(" ")
            if not self._tables:
                self._flush()

    def handle_endtag(self, tag: str) -> None:
        if any(t == tag for t, _ in self._open):
            while self._open:
                closed, hides = self._open.pop()
                self._hidden -= hides
                if closed == tag:
                    break
        if self._tables == 1 and tag in ("td", "th"):
            self._cells.append(_clean(self._cell))
            self._cell = []
        elif self._tables == 1 and tag == "tr":
            line = _row(self._cells)
            if line:
                self._rows.append((not self._cells[0], line))
            self._cells = []
        elif tag == "table" and self._tables:
            self._tables -= 1
            if not self._tables:
                if self._rows:
                    self.blocks.append(("table", self._rows))
                self._rows = []
        elif tag in _BLOCK and not self._tables:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            (self._cell if self._tables else self._text).append(data)

    def close(self) -> None:
        super().close()
        self._flush()


def _split_words(text: str, budget: int, count: CountTokens) -> list[str]:
    pieces: list[str] = []
    current: list[str] = []
    used = 0
    for word in text.split():
        cost = count(word)
        if current and used + cost > budget:
            pieces.append(" ".join(current))
            current, used = [], 0
        current.append(word)
        used += cost
    if current:
        pieces.append(" ".join(current))
    return pieces


def _pack(units: list[str], budget: int, count: CountTokens, joiner: str) -> list[str]:
    """Join *units* in order into strings of at most *budget* tokens."""
    pieces: list[str] = []
    current: list[str] = []
    used = 0
    for unit in units:
        parts = [unit] if count(unit) <= budget else _split_words(unit, budget, count)
        for part in parts:
            cost = count(part)
            if current and used + cost > budget:
                pieces.append(joiner.join(current))
                current, used = [], 0
            current.append(part)
            used += cost
    if current:
        pieces.append(joiner.join(current))
    return pieces


def _table_chunks(rows: list[tuple[bool, str]], caption: str, budget: int, count: CountTokens) -> list[str]:
    head = 1
    while head < len(rows) - 1 and rows[head][0]:
        head += 1
    header = "\n".join(([caption] if caption else []) + [line for _, line in rows[:head]])
    if count(header) > budget // 2:  # not a real header: too big to repeat
        return _pack([header] + [line for _, line in rows[head:]], budget, count, "\n")
    body = _pack([line for _, line in rows[head:]], budget - count(header), count, "\n")
    return [f"{header}\n{part}" for part in body] or [header]


def chunk_filing(html: str, *, count_tokens: CountTokens, max_tokens: int = MAX_TOKENS) -> list[Chunk]:
    parser = _Blocks()
    parser.feed(html)
    parser.close()

    chunks: list[Chunk] = []
    section, part, caption = "Cover", "", ""
    pending: list[str] = []

    def flush() -> None:
        for text in _pack(pending, max_tokens, count_tokens, " "):
            chunks.append(Chunk(section, "text", text))
        pending.clear()

    for kind, value in parser.blocks:
        # Some filers set an item heading as a one-row table. A table of contents has many rows.
        if kind == "table" and len(value) == 1 and _ITEM.match(value[0][1]):  # type: ignore[arg-type,index]
            kind, value = "text", value[0][1].replace(" | ", " ")  # type: ignore[index]
        if kind == "table":
            rows: list[tuple[bool, str]] = value  # type: ignore[assignment]
            flush()
            if any(ch.isdigit() for _, line in rows for ch in line):
                chunks.extend(Chunk(section, "table", t)
                              for t in _table_chunks(rows, caption, max_tokens, count_tokens))
            else:  # a layout table (bullets, signatures): prose
                pending.extend(line.replace(" | ", " ") for _, line in rows)
            caption = ""
            continue
        text: str = value  # type: ignore[assignment]
        short = len(text) <= _HEADING_CHARS
        item = _ITEM.match(text) if short else None
        part_heading = _PART.match(text) if short else None
        if part_heading:
            flush()
            part = f"Part {part_heading[1].upper()} "
        if item:
            flush()
            section = f"{part}Item {item[1].upper()}"
        if item or part_heading:
            continue
        caption = text if short and _UNITS.search(text) else ""
        pending.extend(_SENTENCE.split(text))
    flush()
    return chunks
