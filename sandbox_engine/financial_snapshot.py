"""The reported figures behind a company, as citable evidence for any question.

Cold start reads a filing's narrative (business, risks), so a question that
needs numbers ("is it profitable?", "can it afford its capex?", "should I buy
it?") reached a model that held none. SEC publishes every tagged figure of
every 10-K, so the core ones are offered alongside the text, whatever the
question: the model cites what it needs and the grader checks it. Nothing here
looks at the question's wording.

Reported figures are ``STATED`` and cite the accession; free cash flow is
``DERIVED``; the live share price is ``EXTERNAL`` and so is never presented as
a filing's. Failing to fetch any of it only leaves the evidence as it was.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from . import market_data, sec_facts
from .fact_render import Ledger, money
from .provenance import EXTERNAL, Evidence, EvidenceRef, Source
from .sec_facts import AnnualFact
from .xbrl_metrics import METRICS, Metric

__all__ = ["snapshot_evidence", "SNAPSHOT_METRICS"]

log = logging.getLogger(__name__)

#: What describes a business's size, profitability, cash generation and balance sheet.
SNAPSHOT_METRICS = ("revenue", "operating_income", "net_income", "eps", "ocf", "capex",
                    "cash", "long_term_debt")
#: Fiscal years of each figure offered: the latest and the one before, enough to see a direction.
YEARS = 2

_FCF = Metric("fcf", "free cash flow (operating cash flow less capital expenditures)", ())


def _free_cash_flow(ocf: list[AnnualFact], capex: list[AnnualFact]) -> list[AnnualFact]:
    spent = {f.fy: f for f in capex}
    return [AnnualFact("computed", f.fy, f.end, f.value - spent[f.fy].value, "USD", f.accn, f.filed, f.form,
                       derived=f"net cash from operating activities {money(f.value, digits=3)} − "
                               f"capital expenditures {money(spent[f.fy].value, digits=3)}")
            for f in ocf if f.fy in spent and spent[f.fy].end == f.end]


def snapshot_evidence(
    ticker: str, cik: str, name: str, start_tag: int, *,
    fetch_concept: Callable[[str, str], Optional[dict[str, Any]]] = sec_facts.fetch_concept,
    fetch_quote: Callable[[str], Optional[dict[str, Any]]] = market_data.fetch_quote,
) -> list[EvidenceRef]:
    """Tagged evidence of *name*'s core reported figures and live quote, numbered from ``E<start_tag>``."""
    def series(key: str) -> list[AnnualFact]:
        try:
            return sec_facts._series_for(METRICS[key], cik, fetch_concept, ticker) if cik else []
        except Exception:
            log.info("snapshot: %s unavailable for %s", key, ticker, exc_info=True)
            return []

    def quote() -> Optional[dict[str, Any]]:
        try:
            return fetch_quote(ticker)
        except Exception:
            log.info("snapshot: quote unavailable for %s", ticker, exc_info=True)
            return None

    with ThreadPoolExecutor(max_workers=len(SNAPSHOT_METRICS) + 1) as pool:
        quote_job = pool.submit(quote)
        got = dict(zip(SNAPSHOT_METRICS, pool.map(series, SNAPSHOT_METRICS)))
        live = quote_job.result()
    got["fcf"] = _free_cash_flow(got["ocf"], got["capex"])

    ledger = Ledger(ticker, name, cik or "0")
    for key in (*SNAPSHOT_METRICS, "fcf"):
        metric = _FCF if key == "fcf" else METRICS[key]
        for fact in got[key][-YEARS:]:
            ledger.cite(metric, fact)
    evidence = list(ledger.evidence)

    if live and live.get("price"):
        when = (datetime.fromtimestamp(live["time"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                if live.get("time") else "the latest session")
        price = (f"${live['price']:,.2f}" if live.get("currency") == "USD"
                 else f"{live['price']:,.2f} {live.get('currency', '')}".strip())
        evidence.append(Evidence(
            tag="", kind="Market quote", provenance=EXTERNAL,
            text=f"Yahoo Finance quotes {name} ({ticker}) at {price} as of {when}; third-party data, not an SEC filing.",
            source=Source(node_id=f"{ticker}:quote", label=f"{ticker} quote (Yahoo Finance)",
                          form_type="Yahoo Finance", section="regularMarketPrice", ticker=ticker)))

    return [EvidenceRef.from_evidence(replace(ev, tag=f"E{start_tag + i}")) for i, ev in enumerate(evidence)]
