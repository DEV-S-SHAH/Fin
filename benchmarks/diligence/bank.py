"""Parse a due-diligence question bank.

Format (the one a person pastes)::

    company: Meta Platforms        # optional header lines
    ticker: META

    A. Business model and revenue — Questions 1–12
    Documents: 10-K, 10-Q, earnings presentation
    1. What are Meta's main sources of revenue?
    ...

Sections start with ``<LETTER>. <title> — Questions a–b``; ``Documents:`` lines
name the filings the section expects; ``<n>. <text>`` is a question.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_SECTION = re.compile(r"^([A-Z])\.\s+(.+?)\s*(?:[—–-]+\s*Questions?\s+\d+\s*[–-]\s*\d+)?\s*$")
_QUESTION = re.compile(r"^(\d{1,3})\.\s+(.+\S)\s*$")
_HEADER = re.compile(r"^(company|ticker)\s*:\s*(.+?)\s*$", re.I)


@dataclass(frozen=True)
class Question:
    number: int
    text: str
    section: str          # "A"
    section_title: str    # "Business model and revenue"
    documents: tuple[str, ...]


@dataclass(frozen=True)
class Bank:
    company: str
    ticker: str
    questions: tuple[Question, ...]


def parse_bank(text: str) -> Bank:
    company = ticker = ""
    section = title = ""
    documents: tuple[str, ...] = ()
    questions: list[Question] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        head = _HEADER.match(line)
        if head and not questions and not section:
            if head.group(1).lower() == "company":
                company = head.group(2)
            else:
                ticker = head.group(2).upper()
            continue
        if line.lower().startswith("documents:"):
            documents = tuple(d.strip() for d in line.split(":", 1)[1].split(",") if d.strip())
            continue
        q = _QUESTION.match(line)
        if q and section:
            questions.append(Question(int(q.group(1)), q.group(2), section, title, documents))
            continue
        s = _SECTION.match(line)
        if s and not _QUESTION.match(line):
            section, title, documents = s.group(1), s.group(2).strip(), ()
    if not questions:
        raise ValueError("no questions found in bank")
    return Bank(company, ticker, tuple(questions))


def load_bank(path: str | Path) -> Bank:
    return parse_bank(Path(path).read_text(encoding="utf-8"))
