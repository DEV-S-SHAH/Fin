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
# After its number a heading ends, is punctuated or goes on with a title ("Item 2.02 Results");
# "Item 7 of this report ..." is a sentence.
_ENDS = r"(?=\s*(?:$|[:|\-–—]|\.(?!\d))|\s+(?-i:[A-Z]))"
_ITEM = re.compile(r"^(?:part\s+([ivx]+)\W+)?item\s+(\d{1,2}(?:\.\d{2})?[a-c]?)" + _ENDS, re.I)
_PART = re.compile(r"^part\s+([ivx]+)" + _ENDS, re.I)
_PERIOD = re.compile(r"^(?:[A-Z][a-z]+\.? \d{1,2}, )?(?:19|20)\d\d$")
_UNITS = re.compile(r"\bin (?:millions|thousands|billions)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"“(•])")
_HEADING_CHARS = 160

CountTokens = Callable[[str], int]


@dataclass(frozen=True)
class Chunk:
    """One retrievable piece of a filing and the SEC item it came from."""

    section: str
    kind: str  # "text" | "table"
    text: str


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


Cell = tuple[int, int, str]  # first grid column, column after the last, text


@dataclass(frozen=True)
class _Row:
    """A table row's non-empty cells, placed on the table's column grid."""

    cells: tuple[Cell, ...]

    @property
    def line(self) -> str:
        return " | ".join(text for _, _, text in self.cells)

    @property
    def values(self) -> list[Cell]:
        return [c for c in self.cells if c[0] > 0]


def _row(raw: list[tuple[str, int]]) -> _Row:
    """Filings put "$" and "%" in cells of their own: glue them back to their figure."""
    out: list[Cell] = []
    prefix, prefix_at, column = "", None, 0
    for text, span in raw:
        start, column = column, column + span
        if not text:
            continue
        if text in ("$", "("):
            prefix, prefix_at = prefix + text, start if prefix_at is None else prefix_at
        elif text in ("%", ")", ")%") and out:
            out[-1] = (out[-1][0], column, out[-1][2] + text)
        else:
            out.append((start if prefix_at is None else prefix_at, column, prefix + text))
            prefix, prefix_at = "", None
    return _Row(tuple(out))


def _aligned(row: _Row, columns: list[Cell]) -> str:
    """The row as text, with "—" for a column it leaves empty, so no figure changes column."""
    values = row.values
    if not 0 < len(values) < len(columns):
        return row.line
    placed: dict[int, str] = {}
    for start, end, text in values:
        under = [i for i, (left, right, _) in enumerate(columns) if start < right and end > left]
        if len(under) != 1 or under[0] in placed:
            return row.line
        placed[under[0]] = text
    label = [text for start, _, text in row.cells if start == 0]
    return " | ".join(label + [placed.get(i, "—") for i in range(len(columns))])


class _Blocks(HTMLParser):
    """Document order list of ``("text", str)`` and ``("table", [_Row])``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, object]] = []
        self._open: list[tuple[str, bool]] = []  # (tag, hides its content)
        self._hidden = 0
        self._text: list[str] = []
        self._tables = 0
        self._rows: list[_Row] = []
        self._cells: list[tuple[str, int]] = []
        self._span = 1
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
        if self._tables == 1 and tag in ("td", "th"):
            span = dict(attrs).get("colspan") or "1"
            self._span = int(span) if span.isdigit() else 1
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
            self._cells.append((_clean(self._cell), self._span))
            self._cell = []
        elif self._tables == 1 and tag == "tr":
            row = _row(self._cells)
            if row.cells:
                self._rows.append(row)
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


def _is_header(row: _Row) -> bool:
    """Column titles: nothing in the label column, or a row of years or period-end dates."""
    return row.cells[0][0] > 0 or bool(row.values) and all(_PERIOD.match(t) for _, _, t in row.values)


def _table_chunks(rows: list[_Row], caption: str, budget: int, count: CountTokens) -> list[str]:
    head = 1
    while head < len(rows) - 1 and _is_header(rows[head]):
        head += 1
    columns = next((r.values for r in reversed(rows[:head]) if len(r.values) > 1), [])
    header = "\n".join(([caption] if caption else []) + [r.line for r in rows[:head]])
    lines = [_aligned(r, columns) for r in rows[head:]]
    if count(header) > budget // 2:  # not a real header: too big to repeat
        return _pack([header] + lines, budget, count, "\n")
    body = _pack(lines, budget - count(header), count, "\n")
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
        if kind == "table" and len(value) == 1 and _ITEM.match(value[0].line):  # type: ignore[arg-type,index]
            kind, value = "text", value[0].line.replace(" | ", " ")  # type: ignore[index]
        if kind == "table":
            rows: list[_Row] = value  # type: ignore[assignment]
            flush()
            if any(ch.isdigit() for row in rows for ch in row.line):
                chunks.extend(Chunk(section, "table", t)
                              for t in _table_chunks(rows, caption, max_tokens, count_tokens))
            else:  # a layout table (bullets, signatures): prose
                pending.extend(row.line.replace(" | ", " ") for row in rows)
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
            part = f"Part {item[1].upper()} " if item[1] else part
            section = f"{part}Item {item[2].upper()}"
        if item or part_heading:
            continue
        caption = text if short and _UNITS.search(text) else ""
        pending.extend(_SENTENCE.split(text))
    flush()
    return chunks
