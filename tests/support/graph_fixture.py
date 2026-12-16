"""Synthetic parsed filings for graph tests.

Builds :class:`~sandbox_engine.parser.ExtractionResult` objects by hand, so
schema, load and search tests run in milliseconds without parsing real HTML.
The prose is deliberately distinct per company so isolation failures are
visible in the returned text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sandbox_engine.buffer import StageBuffer
from sandbox_engine import memory_graph
from sandbox_engine.parser import ExtractionResult

PROSE = {
    "AAPL": [
        ("Item 7. Management's Discussion", "iPhone net sales grew because of strong demand for iPhone 17 in Greater China."),
        ("Item 1A. Risk Factors", "Supply chain concentration in Asia could disrupt manufacturing of Apple products."),
    ],
    "MSFT": [
        ("Item 7. Management's Discussion", "Azure cloud revenue grew because of consumption growth in commercial cloud."),
        ("Item 1A. Risk Factors", "Cybersecurity incidents could harm Microsoft cloud customers and reputation."),
    ],
}


def make_result(ticker: str, cik: str, year: int = 2025, form: str = "10-K") -> ExtractionResult:
    filing_id = f"{ticker}|{cik}|{form}|{year}"
    metric_id = f"m-{ticker}-{year}-rev"
    fact_id = f"x-{ticker}-{year}-rev"
    chunks = {
        f"c-{ticker}-{year}-{i}": {"id": f"c-{ticker}-{year}-{i}", "section": heading, "text": text}
        for i, (heading, text) in enumerate(PROSE[ticker])
    }
    return ExtractionResult(
        company={"ticker": ticker, "name": f"{ticker} Inc.", "cik": cik, "sic_code": "3571",
                 "sector": "tech", "fiscal_year_end_month": 9 if ticker == "AAPL" else 6,
                 "fiscal_year_end_day_rule": "last"},
        filing={"id": filing_id, "form_type": form, "fiscal_year": year, "fiscal_period": "FY",
                "filing_date": f"{year}-10-31", "accession_number": f"{cik}-{year % 100}-000001",
                "period_end_date": f"{year}-09-27"},
        metrics={metric_id: {"id": metric_id, "canonical_name": f"Net Sales (FY-{year}-09-27)",
                             "statement_category": "income", "period_code": "FY",
                             "period_start": f"{year - 1}-09-29", "period_end": f"{year}-09-27",
                             "period_days": 364, "period_cumulative": 0,
                             "reported_label": "Net sales", "form_type": form}},
        raw_facts={fact_id: {"id": fact_id, "xbrl_tag": "us-gaap:Revenues", "as_filed_label": "Net sales",
                             "reported_value": 391035000000.0, "unit": "USD", "period_type": "duration",
                             "period_start": f"{year - 1}-09-29", "period_end": f"{year}-09-27",
                             "scale": 6, "decimals": -6, "context_ref": "c-1"}},
        chunks=chunks,
        edges={
            "SUBMITTED": [{"from": ticker, "to": filing_id}],
            "REPORTS_METRIC": [{"from": filing_id, "to": metric_id, "value": 391035.0, "currency": "USD"}],
            "HAS_CHUNK": [{"from": filing_id, "to": cid} for cid in chunks],
        },
    )


def stage(tmp: Path, *results: ExtractionResult, name: str = "staging") -> StageBuffer:
    buffer = StageBuffer(tmp / name, batch_rows=10)
    for result in results:
        buffer.add_result(result)
    buffer.spill()
    return buffer


def load(path: Path, buffer: StageBuffer) -> dict[str, Any]:
    report = memory_graph.load_file(buffer, path)
    database = memory_graph.Database(path)
    try:
        return {"report": report, "counts": memory_graph.counts(database)}
    finally:
        database.close()
