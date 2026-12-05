"""SEC's submissions document: who an issuer is, when its fiscal year ends, what it filed lately.

``data.sec.gov/submissions/CIK##########.json`` is the companion of the Company Facts
document (:mod:`xbrl_companyfacts`). Facts carry the figures; this carries the issuer's
identity, its exact ``fiscalYearEnd`` (``"0930"``) and the accession numbers of its
recent 10-K, 10-Q and 8-K filings, so a cold-start answer can name the filing a
figure came from and put its fiscal year on the issuer's own calendar.

Pure functions plus an injectable fetcher: no test touches the network.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from .xbrl_companyfacts import CompanyIsolationError, calendar_from_fiscal_year_end, canonical_cik

__all__ = ["RECENT_FORMS", "SUBMISSIONS_URL", "entity_profile", "fetch_submissions"]

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
#: Forms whose accession numbers are kept, and how many of each (newest first).
RECENT_FORMS: tuple[str, ...] = ("10-K", "10-Q", "8-K")
_PER_FORM = 5


def fetch_submissions(
    cik: Any, *, get: Callable[[str, float], bytes] | None = None, timeout: float = 60.0
) -> dict[str, Any]:
    """The submissions document for *cik*, through the SSRF-checked SEC client.

    :class:`CompanyIsolationError` when SEC answers for a different CIK.
    """
    from . import sec_http

    wanted = canonical_cik(cik)
    fetch = get or sec_http.sec_get_with_backoff
    doc = json.loads(fetch(SUBMISSIONS_URL.format(cik=wanted), timeout))
    if not isinstance(doc, dict) or canonical_cik(doc.get("cik", "")) != wanted:
        raise CompanyIsolationError(
            f"submissions for CIK {wanted} came back for {doc.get('cik') if isinstance(doc, dict) else '?'}"
        )
    return doc


def _valid_fiscal_year_end(value: Any) -> str | None:
    try:
        calendar_from_fiscal_year_end(value)
    except ValueError:
        return None
    return str(value).strip()


def entity_profile(doc: dict[str, Any], *, expected_cik: Any) -> dict[str, Any]:
    """Identity, fiscal year-end and recent 10-K/10-Q/8-K accessions from a submissions *doc*.

    ``fiscal_year_end`` is ``None`` when SEC omits it or it is not a real ``MMDD``:
    the caller then falls back to the year-ends in the issuer's own facts rather
    than trusting a guess.
    """
    cik = canonical_cik(doc.get("cik", ""))
    if canonical_cik(expected_cik) != cik:
        raise CompanyIsolationError(f"submissions for CIK {cik} offered for CIK {canonical_cik(expected_cik)}")
    recent = (doc.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []

    def col(name: str, i: int) -> str:
        values = recent.get(name) or []
        return str(values[i]) if i < len(values) and values[i] is not None else ""

    kept: dict[str, int] = {}
    filings: list[dict[str, str]] = []
    for i, form in enumerate(forms):
        form = str(form).strip().upper()
        if form not in RECENT_FORMS or not col("accessionNumber", i) or kept.get(form, 0) >= _PER_FORM:
            continue
        kept[form] = kept.get(form, 0) + 1
        filings.append({
            "form": form,
            "accession_number": col("accessionNumber", i),
            "filing_date": col("filingDate", i),
            "report_date": col("reportDate", i),
            "primary_document": col("primaryDocument", i),
        })
    return {
        "cik": cik,
        "name": str(doc.get("name") or ""),
        "tickers": [str(t).upper() for t in doc.get("tickers") or []],
        "exchanges": [str(e) for e in doc.get("exchanges") or []],
        "sic": str(doc.get("sic") or ""),
        "sic_description": str(doc.get("sicDescription") or ""),
        "state_of_incorporation": str(doc.get("stateOfIncorporation") or ""),
        "fiscal_year_end": _valid_fiscal_year_end(doc.get("fiscalYearEnd")),
        "recent_filings": filings,
    }
