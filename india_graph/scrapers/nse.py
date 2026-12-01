"""NSE India scraper.

NSE (nseindia.com) is protected by aggressive Akamai anti-bot measures and
frequently returns 403 Access Denied from cloud/IP ranges. This scraper:

1. Calls the live NSE JSON endpoints the nseindia.com frontend uses
   (announcements, board meetings, financial results, quote) with rotated UA,
   jitter and session cookies.
2. Never fabricates data — a blocked endpoint returns an error. Yahoo Finance
   is a separate EXTERNAL source (india_graph.sources.YahooFinanceSource), not
   a silent fallback here, so provenance stays honest.

Provenance integrity comes first: blocked sources return errors, never guessed
numbers.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .base import BaseScraper, ScrapedRecord, ScrapeResult

_NSE_DATE_FORMATS = (
    "%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y",
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d",
)


def iso_date(value: Any) -> str:
    """NSE dates ("17-Oct-2026 19:05:12") as ISO "2026-10-17"; unknown kept raw."""
    text = str(value or "").strip()
    for fmt in _NSE_DATE_FORMATS:
        try:
            # Only the calendar date is kept, so no timezone is involved.
            return datetime.strptime(text, fmt).date().isoformat()  # noqa: DTZ007
        except ValueError:
            continue
    return text


class NSEScraper(BaseScraper):
    """Scraper for NSE India (nseindia.com)."""

    source_name = "NSE"
    allowed_hosts = ("www.nseindia.com", "nseindia.com")

    # Endpoints used by the NSE website frontend.
    HOMEPAGE = "https://www.nseindia.com"
    # corporates-pit is the insider-trading (PIT) feed, not announcements.
    CORPORATE_ANNOUNCEMENTS = (
        "https://www.nseindia.com/api/corporate-announcements?index=equities&symbol={symbol}"
    )
    BOARD_MEETINGS = (
        "https://www.nseindia.com/api/corporate-board-meetings?index=equities&symbol={symbol}"
    )
    FINANCIAL_RESULTS = (
        "https://www.nseindia.com/api/corporates-financial-results"
        "?index=equities&symbol={symbol}&period={period}"
    )
    COMPANY_INFO = "https://www.nseindia.com/api/company-info?symbol={symbol}"
    QUOTE_EQUITY = "https://www.nseindia.com/api/quote-equity?symbol={symbol}"

    def __init__(self, config=None):
        super().__init__(config)
        self._cookies: dict[str, str] = {}
        self._session_ready = False

    # -- HTTP ---------------------------------------------------------------

    def _ensure_session(self, symbol: str) -> None:
        """Load the NSE homepage once to obtain session cookies."""
        if self._session_ready:
            return
        self._session_ready = True
        try:
            resp = self._get(self.HOMEPAGE, timeout=10.0)
            self._cookies = dict(resp.cookies)
        except Exception:  # noqa: BLE001 — graceful session setup failure
            self._cookies = {}

    def _api_headers(self) -> dict[str, str]:
        h = self._headers()
        h.update({
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Host": "www.nseindia.com",
        })
        return h

    # -- public interface ---------------------------------------------------

    def fetch_company(self, cin: str) -> ScrapeResult:
        """NSE does not key on CIN. Return an empty result — MCA is the CIN source."""
        return ScrapeResult(
            ok=True,
            records=[],
            error="NSE does not key on CIN; use MCA for company master data",
            source=self.source_name,
        )

    def _fetch_list(self, url: str, label: str, record_type: str, limit: int) -> ScrapeResult:
        """GET an NSE JSON list endpoint and normalize each item."""
        self._ensure_session("")
        try:
            resp = self._get(url, timeout=10.0)
        except Exception as exc:  # noqa: BLE001 — graceful request failure
            return ScrapeResult(ok=False, error=f"NSE {label} request failed: {exc}",
                                source=self.source_name)
        if resp.status_code != 200:
            # NSE blocked (403 Akamai, etc.) — return error, not fabricated data.
            return ScrapeResult(
                ok=False,
                error=f"NSE {label} HTTP {resp.status_code} (NSE may be blocking this network)",
                source=self.source_name, http_status=resp.status_code,
            )
        try:
            payload = resp.json()
        except (ValueError, json.JSONDecodeError):
            return ScrapeResult(ok=False, error=f"NSE {label} response was not JSON",
                                source=self.source_name, http_status=resp.status_code)
        items = payload.get("data", []) if isinstance(payload, dict) else payload
        records = [
            rec for item in (items if isinstance(items, list) else [])[:limit]
            if (rec := self.normalize(item, record_type)) is not None
        ]
        return ScrapeResult(ok=True, records=records, source=self.source_name,
                            http_status=resp.status_code)

    def fetch_announcements(self, cin: str, limit: int = 50) -> ScrapeResult:
        """Recent corporate announcements. *cin* is the NSE symbol (legacy name)."""
        return self._fetch_list(self.CORPORATE_ANNOUNCEMENTS.format(symbol=cin),
                                "announcements", "announcement", limit)

    def fetch_board_meetings(self, symbol: str, limit: int = 20) -> ScrapeResult:
        """Board meeting intimations (date, purpose, attachment)."""
        return self._fetch_list(self.BOARD_MEETINGS.format(symbol=symbol),
                                "board meetings", "board_meeting", limit)

    def fetch_result_filings(self, symbol: str, period: str = "Quarterly",
                             limit: int = 8) -> ScrapeResult:
        """Financial-results filings (period, audited/consolidated, XBRL link)."""
        return self._fetch_list(self.FINANCIAL_RESULTS.format(symbol=symbol, period=period),
                                "financial results", "result_filing", limit)

    def fetch_financials(self, cin: str, limit: int = 8) -> ScrapeResult:
        """Latest quote (price, market cap) from NSE quote-equity.

        Returns an error (not fabricated data) when NSE is blocked.
        """
        symbol = cin

        # --- Try live NSE first ---
        self._ensure_session(symbol)
        url = self.QUOTE_EQUITY.format(symbol=symbol)
        resp = None
        nse_error: str | None
        try:
            resp = self._get(url, timeout=10.0)
        except Exception as exc:  # noqa: BLE001 — graceful request failure
            nse_error = f"NSE financials request failed: {exc}"
        else:
            nse_error = None
            if resp.status_code != 200:
                return ScrapeResult(
                    ok=False,
                    error=f"NSE quote HTTP {resp.status_code} (NSE may be blocking this network)",
                    source=self.source_name, http_status=resp.status_code,
                )
            try:
                payload = resp.json()
            except (ValueError, json.JSONDecodeError):
                payload = None
                nse_error = nse_error or "NSE financials response was not JSON"

            if isinstance(payload, dict):
                rec = self.normalize(payload, "financial")
                if rec:
                    return ScrapeResult(
                        ok=True,
                        records=[rec],
                        source=self.source_name,
                        http_status=resp.status_code,
                    )
                nse_error = nse_error or "NSE financials payload contained no usable data"

        return ScrapeResult(
            ok=False,
            error=nse_error or "NSE quote request failed",
            source=self.source_name,
            http_status=getattr(resp, "status_code", None),
        )

    def normalize(self, raw: Any, record_type: str) -> ScrapedRecord | None:
        """Normalize a NSE JSON payload into a ScrapedRecord."""
        if not isinstance(raw, dict):
            return None
        if record_type == "announcement":
            return ScrapedRecord(
                record_type="announcement",
                source=self.source_name,
                source_id=str(raw.get("seq_id") or raw.get("announcementId") or raw.get("id", "")),
                data={
                    "title": raw.get("attchmntText") or raw.get("subject", ""),
                    "date": iso_date(raw.get("an_dt") or raw.get("announcementDate")
                                     or raw.get("date", "")),
                    "category": raw.get("desc") or raw.get("category", ""),
                    "attachment": raw.get("attchmntFile") or raw.get("attachment", ""),
                    "symbol": raw.get("symbol", ""),
                },
            )
        if record_type == "board_meeting":
            return ScrapedRecord(
                record_type="board_meeting",
                source=self.source_name,
                source_id=f"{raw.get('bm_symbol', '')}:{raw.get('bm_date', '')}",
                data={
                    "meeting_date": iso_date(raw.get("bm_date", "")),
                    "purpose": raw.get("bm_purpose", ""),
                    "description": raw.get("bm_desc", ""),
                    "attachment": raw.get("attachment", ""),
                    "symbol": raw.get("bm_symbol", ""),
                },
            )
        if record_type == "result_filing":
            return ScrapedRecord(
                record_type="result_filing",
                source=self.source_name,
                source_id=str(raw.get("seqNumber") or f"{raw.get('symbol')}:{raw.get('toDate')}"),
                data={
                    "period": raw.get("period", ""),
                    "period_start": iso_date(raw.get("fromDate", "")),
                    "period_end": iso_date(raw.get("toDate", "")),
                    "audited": raw.get("audited", ""),
                    "consolidated": raw.get("consolidated", ""),
                    "filing_date": iso_date(raw.get("filingDate", "")),
                    "xbrl": raw.get("xbrl", ""),
                    "symbol": raw.get("symbol", ""),
                },
            )
        if record_type == "financial":
            return ScrapedRecord(
                record_type="financial",
                source=self.source_name,
                source_id=str(raw.get("symbol", "")),
                data={
                    "symbol": raw.get("symbol", ""),
                    "last_price": raw.get("priceInfo", {}).get("lastPrice"),
                    "change": raw.get("priceInfo", {}).get("change"),
                    "p_change": raw.get("priceInfo", {}).get("pChange"),
                    "previous_close": raw.get("priceInfo", {}).get("previousClose"),
                    "vwap": raw.get("priceInfo", {}).get("vwap"),
                    "lower_circuit": raw.get("priceInfo", {}).get("low"),
                    "upper_circuit": raw.get("priceInfo", {}).get("high"),
                    "total_traded_volume": raw.get("securityWAP", {}).get("quantityTraded"),
                    "market_cap": raw.get("marketInfo", {}).get("marketCap"),
                    "company_name": raw.get("info", {}).get("companyName"),
                    "sector": raw.get("info", {}).get("sector"),
                    "industry": raw.get("info", {}).get("industry"),
                    "listing_date": raw.get("info", {}).get("listingDate"),
                    "face_value": raw.get("info", {}).get("faceValue"),
                    "revenue": raw.get("revenue"),
                    "revenue_period": raw.get("revenue_period"),
                },
            )
        return None
