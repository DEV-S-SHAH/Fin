"""Fetch what a question needs, when it is asked. There is no daily job.

A company topic checked in the last day is served from the database. Filings
already stored are never downloaded again.
"""

from __future__ import annotations

import re
from typing import Callable

import psycopg

from .graph import build as graph
from .ingest.pipeline import Filing, ingest_filing, is_stored
from .models.embed import Embedder
from .sources import sec

_GOVERNANCE = re.compile(
    r"\b(board|director|meeting|vote|voting|shareholder|stockholder|executive|officer|compensation|"
    r"governance|chair\w*|committee|connect\w*|related|linked|relationship|interlock)\w*", re.I)
_BOARD_ITEMS = {"5.01", "5.02", "5.03", "5.07"}


def topic_of(question: str) -> str:
    return "governance" if _GOVERNANCE.search(question) else "business"


def _wanted(topic: str, index: list[sec.FilingRef]) -> list[sec.FilingRef]:
    def latest(count: int, keep: Callable[[sec.FilingRef], bool]) -> list[sec.FilingRef]:
        return [r for r in index if keep(r)][:count]

    if topic == "governance":
        return (latest(2, lambda r: r.form == "DEF 14A")  # proxy: board meetings, committees, pay
                + latest(6, lambda r: r.form == "8-K" and bool(_BOARD_ITEMS & set(r.items.split(",")))))
    return (latest(1, lambda r: r.form == "10-K") + latest(2, lambda r: r.form == "10-Q")
            + latest(4, lambda r: r.form == "8-K"))


def find_company(conn: psycopg.Connection, ticker: str) -> sec.Company:
    """From the database if known, otherwise from SEC."""
    rows = conn.execute("SELECT cik, ticker, name FROM company WHERE ticker = %s", (ticker.upper(),)).fetchall()
    if len(rows) == 1:
        return sec.Company(*rows[0])
    found = sec.company(ticker)  # unknown, or a reused ticker: SEC says whose it is now
    conn.execute(
        "INSERT INTO company (cik, ticker, name) VALUES (%s, %s, %s) ON CONFLICT (cik) DO NOTHING",
        (found.cik, found.ticker, found.name))
    return found


def sync(conn: psycopg.Connection, company: sec.Company, question: str, embedder: Embedder,
         report: Callable[[str], None]) -> None:
    topic = topic_of(question)
    fresh = conn.execute(
        "SELECT 1 FROM checked WHERE cik = %s AND topic = %s AND at > now() - interval '1 day'",
        (company.cik, topic)).fetchone()
    if fresh:
        return
    report(f"checking SEC for {company.name} ({topic})")
    index = sec.filings(company.cik)
    complete = True
    for ref in _wanted(topic, index):
        name = f"{ref.form}_{ref.filed}_{ref.document}"
        if is_stored(conn, company.cik, name, embedder):
            continue
        url = ref.url(company.cik)
        report(f"reading {ref.form} filed {ref.filed}")
        try:
            html = sec.fetch(url).decode("utf-8", errors="replace")
            ingest_filing(conn, Filing(company.cik, company.ticker, company.name, ref.form, ref.filed,
                                       name, html, url=url), embedder)
        except (sec.SecError, ValueError) as exc:
            complete = False
            report(f"skipped {ref.form} filed {ref.filed}: {exc}")
    if topic == "governance":
        complete = graph.build(conn, company.cik, index, report) and complete
    if complete:  # otherwise try again on the next question
        conn.execute(
            "INSERT INTO checked (cik, topic, at) VALUES (%s, %s, now()) "
            "ON CONFLICT (cik, topic) DO UPDATE SET at = now()", (company.cik, topic))
