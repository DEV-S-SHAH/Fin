"""When a company last filed a 10-K, 10-Q or 8-K: read from SEC now, not from the graph.

"When did Apple file its latest 10-K?" asks about the present. The graph holds the
filings that were loaded into it, and the newest of those may be a year old, so
answering from it names a filing that is no longer the latest. SEC's submissions
list is current and one short call, so this answers from it.

Provenance is assigned here, by code: the date is read from SEC's own record, not
from the filed corpus, so the sentence is :data:`~sandbox_engine.provenance.EXTERNAL`
and the verdict is ``QUALIFIED``. When SEC cannot be reached the answer says so; it
never falls back to an older date and calls it the latest.

Company isolation: only this issuer's CIK is sent.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable, Optional

from .answer_outcome import answer_outcome
from .company_profile import fetch_sec_submissions
from .company_resolver import CompanyRecord
from .general_answer import _external_grade

__all__ = ["LATEST_FILING_ROUTE", "is_latest_filing_question", "build_latest_filing_payload"]

LATEST_FILING_ROUTE = "LATEST_FILING"

_FORMS = (
    (re.compile(r"\b10-?k\b|annual report", re.I), "10-K", "annual report (10-K)"),
    (re.compile(r"\b10-?q\b|quarterly report", re.I), "10-Q", "quarterly report (10-Q)"),
    (re.compile(r"\b8-?k\b", re.I), "8-K", "current report (8-K)"),
)
_LATEST = r"(?:latest|most recent|newest|last|recent)"
_ASK = re.compile(
    rf"\bwhen\b.*\b{_LATEST}\b.*\b(?:10-?[kq]|8-?k|annual report|quarterly report)\b"
    rf"|\bwhen\b.*\b(?:10-?[kq]|8-?k)\b.*\b{_LATEST}\b"
    rf"|\b{_LATEST}\b.*\b(?:10-?[kq]|8-?k|annual report|quarterly report)\b.*\b(?:filed|filing date|date)\b"
    rf"|\bdate\b.*\b{_LATEST}\b.*\b(?:10-?[kq]|8-?k)\b",
    re.I,
)
#: A figure or content question about that filing ("what did the latest 10-K say about X") is not a date question.
_CONTENT = re.compile(r"\b(?:say|says|said|show|shows|revenue|income|risk|risks|mention|mentions|state[sd]?)\b", re.I)


def _form_of(question: str) -> Optional[tuple[str, str]]:
    for pattern, form, label in _FORMS:
        if pattern.search(question):
            return form, label
    return None


def is_latest_filing_question(question: str) -> bool:
    q = (question or "").strip()
    return bool(q) and len(q) <= 200 and bool(_ASK.search(q)) and _form_of(q) is not None and not _CONTENT.search(q)


def _long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def build_latest_filing_payload(
    question: str,
    record: CompanyRecord,
    *,
    fetch_sec: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    """The full response for a "latest filing" question about one resolved company."""
    fetch_sec = fetch_sec or fetch_sec_submissions
    name, ticker = record.name, record.ticker or ""
    form, label = _form_of(question) or ("10-K", "annual report (10-K)")
    try:
        sec = fetch_sec(record.cik) if record.cik else None
    except Exception:
        sec = None
    recent = ((sec or {}).get("filings") or {}).get("recent") or {}
    rows = [(d, i) for i, (f, d) in enumerate(zip(recent.get("form") or [], recent.get("filingDate") or []))
            if f == form and d]
    sources: list[dict[str, Any]] = []
    if not sec:
        claims = [f"SEC's filing list for {name} could not be reached right now, so I can't say when its latest "
                  f"{form} was filed."]
    elif not rows:
        claims = [f"{name} has no {form} among its recent SEC filings."]
    else:
        filed, i = max(rows)
        claim = f"{name}'s latest {label} was filed on {_long_date(filed)}"
        period = (recent.get("reportDate") or [""] * (i + 1))[i]
        claim += f", for the period ended {_long_date(period)}." if period else "."
        claims = [claim]
        accession = (recent.get("accessionNumber") or [""] * (i + 1))[i]
        document = (recent.get("primaryDocument") or [""] * (i + 1))[i]
        cik = str(int(record.cik))
        url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"
               if accession and document else f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}")
        sources.append({"kind": "sec", "label": f"SEC EDGAR — {form} filed {filed}", "detail": accession or f"CIK {cik}",
                        "url": url})
    text = "\n".join(claims)
    graded = _external_grade(text, claims, reason="SEC's filing list, read now; not the filed corpus")
    return answer_outcome(
        question, text, route=LATEST_FILING_ROUTE, ticker=ticker or None, graded=graded, sources=sources,
        graph=None, context_entities=0,
        flow="\n".join(["FLOW (latest filing — read from SEC now):", f"  Question: {question}",
                        f"  ├─ Company: {name}" + (f" ({ticker})" if ticker else ""),
                        "  └─ Answered by: SEC submissions list"]),
        intent="latest_filing", entity_name=name, answered_by="latest_filing",
        rag_backend="direct", rag_model="deterministic",
    )
