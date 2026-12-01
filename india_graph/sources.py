"""Source adapters: each wraps one origin and yields typed records.

These sit behind the :class:`india_graph.records.Source` seam. The orchestrator
loops over them; :class:`india_graph.graph_writer.GraphWriter` writes what they
return. A source never raises for ordinary failures (blocked, non-JSON, empty):
it returns errors in its :class:`SourceResult` and no fabricated records.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from .config import IndiaConfig
from .records import (
    Announcement,
    BoardMeeting,
    CompanyMaster,
    CompanyRef,
    Metric,
    Record,
    ResultFiling,
    SourceResult,
)
from .scrapers.base import ScrapeResult
from .scrapers.bse import BSEScraper
from .scrapers.google_finance import GoogleFinanceScraper
from .scrapers.mca import MCAScraper
from .scrapers.nse import NSEScraper

#: MCA master fields copied onto the Company node.
_MCA_FIELDS = (
    "company_name", "sector", "industry", "roc", "date_of_incorporation",
    "paid_up_capital", "authorized_capital", "registered_office_address", "email",
)


def _ok(result: ScrapeResult) -> bool:
    return bool(result.ok and result.records)


def _errors(*results: ScrapeResult) -> list[str]:
    return [r.error for r in results if r.error and not _ok(r)]


def _quote_metrics(source: str, data: dict[str, Any]) -> list[Metric]:
    """Last price + revenue from a quote-style payload (NSE, Google Finance)."""
    name = data.get("company_name") or data.get("symbol") or "company"
    out: list[Metric] = []
    if data.get("last_price") is not None:
        out.append(Metric(
            name=f"{name} last price", value=data["last_price"], source=source,
            period="latest",
            description=f"{source} last price {data['last_price']} for {name}",
        ))
    if data.get("revenue") is not None:
        period = data.get("revenue_period") or "latest"
        out.append(Metric(
            name=f"{name} revenue", value=data["revenue"], source=source, period=period,
            description=f"{source} revenue {data['revenue']} for {name} ({period})",
        ))
    return out


def _announcements(source: str, result: ScrapeResult) -> list[Record]:
    return [
        Announcement(
            title=r.data.get("title", ""),
            date=r.data.get("date", ""),
            category=r.data.get("category", ""),
            source=source,
            source_url=r.data.get("attachment", ""),
            description=r.data.get("description", ""),
        )
        for r in result.records
        if r.data.get("title")
    ]


class MCASource:
    """Company master from the MCA registry, keyed on CIN."""

    name = "MCA"

    def __init__(self, config: IndiaConfig | None = None, scraper: MCAScraper | None = None):
        self.scraper = scraper or MCAScraper(config)

    def fetch(self, company: CompanyRef) -> SourceResult:
        res = self.scraper.fetch_company(company.cin)
        if not _ok(res):
            return SourceResult(self.name, errors=_errors(res))
        data = res.records[0].data
        fields = {k: data.get(k, "") for k in _MCA_FIELDS}
        return SourceResult(self.name, [CompanyMaster(fields=fields, source=self.name)])


class BSESource:
    """BSE corporate announcements, filtered to the company's scripcode."""

    name = "BSE"

    def __init__(self, config: IndiaConfig | None = None, scraper: BSEScraper | None = None):
        self.scraper = scraper or BSEScraper(config)

    def fetch(self, company: CompanyRef) -> SourceResult:
        ann = self.scraper.fetch_announcements(company.symbol)
        records = _announcements(self.name, ann) if _ok(ann) else []
        return SourceResult(self.name, records, _errors(ann))


class GoogleFinanceSource:
    """Google Finance quote page: last price and revenue (EXTERNAL)."""

    name = "Google Finance"

    def __init__(self, config: IndiaConfig | None = None,
                 scraper: GoogleFinanceScraper | None = None):
        self.scraper = scraper or GoogleFinanceScraper(config)

    def fetch(self, company: CompanyRef) -> SourceResult:
        fin = self.scraper.fetch_financials(company.symbol)
        records: list[Record] = []
        if _ok(fin):
            for r in fin.records:
                records.extend(_quote_metrics(r.source or self.name, r.data))
        return SourceResult(self.name, records, _errors(fin))


class NSESource:
    """NSE announcements, board meetings, financial-results filings and quote."""

    name = "NSE"

    def __init__(self, config: IndiaConfig | None = None, scraper: NSEScraper | None = None):
        self.scraper = scraper or NSEScraper(config)

    def fetch(self, company: CompanyRef) -> SourceResult:
        sym = company.symbol
        ann = self.scraper.fetch_announcements(sym)
        bms = self.scraper.fetch_board_meetings(sym)
        res = self.scraper.fetch_result_filings(sym)
        fin = self.scraper.fetch_financials(sym)
        records: list[Record] = []
        if _ok(ann):
            records.extend(_announcements(self.name, ann))
        if _ok(bms):
            records.extend(
                BoardMeeting(
                    meeting_date=r.data.get("meeting_date", ""),
                    purpose=r.data.get("purpose", ""),
                    description=r.data.get("description", ""),
                    source=self.name,
                    source_url=r.data.get("attachment", ""),
                )
                for r in bms.records
            )
        if _ok(res):
            records.extend(
                ResultFiling(
                    period=r.data.get("period", ""),
                    period_start=r.data.get("period_start", ""),
                    period_end=r.data.get("period_end", ""),
                    audited=r.data.get("audited", ""),
                    consolidated=r.data.get("consolidated", ""),
                    filing_date=r.data.get("filing_date", ""),
                    source=self.name,
                    source_url=r.data.get("xbrl", ""),
                )
                for r in res.records
            )
        if _ok(fin):
            for r in fin.records:
                records.extend(_quote_metrics(self.name, r.data))
        return SourceResult(self.name, records, _errors(ann, bms, res, fin))


def _yf_ticker(symbol: str) -> Any:
    import yfinance as yf  # type: ignore  # optional dependency

    return yf.Ticker(symbol)


#: Income-statement rows surfaced from Yahoo Finance quarterly statements.
_YAHOO_ROWS = ("Total Revenue", "Operating Revenue", "Net Income", "Basic EPS", "Diluted EPS")


class YahooFinanceSource:
    """Yahoo Finance (via yfinance): quote and quarterly income statement.

    An aggregator, not a disclosure: its records carry source "Yahoo Finance",
    which provenance maps to EXTERNAL. Missing (NaN) cells are skipped, never
    reported as zero.
    """

    name = "Yahoo Finance"

    def __init__(self, ticker_factory: Callable[[str], Any] = _yf_ticker,
                 quarters: int = 4) -> None:
        self._ticker_factory = ticker_factory
        self._quarters = quarters

    def fetch(self, company: CompanyRef) -> SourceResult:
        yf_symbol = f"{company.symbol}.NS"
        try:
            ticker = self._ticker_factory(yf_symbol)
            info = ticker.info if isinstance(ticker.info, dict) else {}
            stmt = ticker.quarterly_income_stmt
        except Exception as exc:  # noqa: BLE001 — yfinance fails in many ways
            return SourceResult(self.name, errors=[f"Yahoo Finance {yf_symbol}: {exc}"])

        records: list[Record] = []
        for key, label in (("regularMarketPrice", "last price"), ("marketCap", "market cap")):
            value = info.get(key)
            if _is_number(value):
                records.append(Metric(name=label, value=value, source=self.name, period="latest"))

        if stmt is not None and not getattr(stmt, "empty", True):
            columns = list(stmt.columns)[: self._quarters]
            for row in _YAHOO_ROWS:
                if row not in stmt.index:
                    continue
                for col in columns:
                    value = stmt.loc[row, col]
                    if not _is_number(value):
                        continue
                    period = _period_label(col)
                    unit = "INR/share" if "EPS" in row else "INR"
                    records.append(Metric(name=row, value=float(value), unit=unit,
                                          period=period, source=self.name))
        return SourceResult(self.name, records)


def _period_label(column: Any) -> str:
    """Statement column (a pandas Timestamp) as an ISO date string."""
    return str(column.date() if hasattr(column, "date") else column)[:10]


def _is_number(value: Any) -> bool:
    try:
        return value is not None and not math.isnan(float(value))
    except (TypeError, ValueError):
        return False


def default_sources(config: IndiaConfig | None = None) -> list[Any]:
    """The live sources, in build order."""
    return [
        MCASource(config),
        NSESource(config),
        BSESource(config),
        YahooFinanceSource(),
        GoogleFinanceSource(config),
    ]
