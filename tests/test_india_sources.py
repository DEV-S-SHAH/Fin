"""Source adapters parse realistic payloads into typed records (HTTP mocked).

NSE payload shapes follow the field names nseindia.com's own frontend reads
(corporate-announcements, corporate-board-meetings,
corporates-financial-results). NSE blocks automated clients, so these are
fixtures rather than recorded live responses.
"""

import json

import pandas as pd

from india_graph.records import (
    Announcement,
    BoardMeeting,
    CompanyRef,
    Metric,
    ResultFiling,
)
from india_graph.sources import NSESource, YahooFinanceSource

REL = CompanyRef(cin="L17110MH1973PLC019786", symbol="RELIANCE", name="Reliance Industries Ltd")

NSE_PAYLOADS = {
    "corporate-announcements": [
        {"symbol": "RELIANCE", "desc": "Outcome of Board Meeting",
         "attchmntText": "Board approved unaudited financial results for quarter ended September 30, 2026",
         "attchmntFile": "https://nsearchives.nseindia.com/corporate/RELIANCE_17102026_SE.pdf",
         "an_dt": "17-Oct-2026 19:05:12", "seq_id": "101"},
    ],
    "corporate-board-meetings": [
        {"bm_symbol": "RELIANCE", "bm_date": "17-Oct-2026", "bm_purpose": "Financial Results",
         "bm_desc": "To consider and approve the unaudited financial results for the quarter ended 30-Sep-2026",
         "attachment": "https://nsearchives.nseindia.com/corporate/RELIANCE_bm_intimation.pdf",
         "bm_timestamp": "10-Oct-2026 18:00:00"},
    ],
    "corporates-financial-results": [
        {"symbol": "RELIANCE", "companyName": "Reliance Industries Limited", "period": "Quarterly",
         "audited": "Un-Audited", "consolidated": "Consolidated", "fromDate": "01-Jul-2026",
         "toDate": "30-Sep-2026", "filingDate": "17-Oct-2026 19:30",
         "xbrl": "https://nsearchives.nseindia.com/corporate/xbrl/RELIANCE_Q2.xml"},
    ],
}


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload) if payload is not None else ""
        self.cookies = {}
        self.headers = {}

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def _nse_source(payloads=NSE_PAYLOADS, status=200):
    src = NSESource()
    scraper = src.scraper
    scraper._min_delay_seconds = 0
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append(url)
        for key, payload in payloads.items():
            if f"/api/{key}?" in url:
                return _Resp(status, payload)
        return _Resp(200 if url.rstrip("/").endswith("nseindia.com") else 404)

    scraper._session.get = fake_get
    return src, calls


def _of(records, cls):
    return [r for r in records if isinstance(r, cls)]


def test_nse_board_meetings_become_board_meeting_records():
    src, calls = _nse_source()
    result = src.fetch(REL)
    [bm] = _of(result.records, BoardMeeting)
    assert bm == BoardMeeting(
        meeting_date="2026-10-17", purpose="Financial Results",
        description="To consider and approve the unaudited financial results for the quarter ended 30-Sep-2026",
        source="NSE", source_url="https://nsearchives.nseindia.com/corporate/RELIANCE_bm_intimation.pdf",
    )
    assert any("symbol=RELIANCE" in c and "board-meetings" in c for c in calls)


def test_nse_announcements_use_real_announcements_feed_not_insider_trading():
    src, calls = _nse_source()
    [ann] = _of(src.fetch(REL).records, Announcement)
    assert ann.title.startswith("Board approved unaudited financial results")
    assert ann.category == "Outcome of Board Meeting"
    assert ann.date == "2026-10-17"
    assert ann.source_url.endswith("RELIANCE_17102026_SE.pdf")
    assert not any("corporates-pit" in c for c in calls)


def test_nse_financial_results_become_result_filings():
    src, _ = _nse_source()
    [rf] = _of(src.fetch(REL).records, ResultFiling)
    assert (rf.period, rf.period_start, rf.period_end) == ("Quarterly", "2026-07-01", "2026-09-30")
    assert rf.audited == "Un-Audited" and rf.consolidated == "Consolidated"
    assert rf.filing_date == "2026-10-17"
    assert rf.source_url.endswith(".xml")


def test_nse_blocked_returns_errors_not_records():
    src, _ = _nse_source(status=403)
    result = src.fetch(REL)
    assert result.records == []
    assert result.errors and any("403" in e for e in result.errors)


class _FakeTicker:
    def __init__(self, info, quarterly):
        self.info = info
        self.quarterly_income_stmt = quarterly


def test_yahoo_yields_quarterly_income_statement_metrics_tagged_yahoo():
    q = pd.DataFrame(
        {pd.Timestamp("2026-09-30"): [2581530000000.0, 191630000000.0, float("nan")],
         pd.Timestamp("2026-06-30"): [2486600000000.0, 269940000000.0, 19.95]},
        index=["Total Revenue", "Net Income", "Basic EPS"],
    )
    seen = []

    def factory(sym):
        seen.append(sym)
        return _FakeTicker({"regularMarketPrice": 2950.5, "marketCap": 19960000000000}, q)

    result = YahooFinanceSource(ticker_factory=factory).fetch(REL)
    assert seen == ["RELIANCE.NS"]
    metrics = {(m.name, m.period): m.value for m in _of(result.records, Metric)}
    assert metrics[("Total Revenue", "2026-09-30")] == 2581530000000.0
    assert metrics[("Net Income", "2026-06-30")] == 269940000000.0
    assert metrics[("Basic EPS", "2026-06-30")] == 19.95
    assert ("Basic EPS", "2026-09-30") not in metrics  # NaN is a gap, not a zero
    assert metrics[("last price", "latest")] == 2950.5
    assert {m.source for m in _of(result.records, Metric)} == {"Yahoo Finance"}


def test_yahoo_failure_is_an_error_not_an_exception():
    def factory(sym):
        raise RuntimeError("yahoo down")

    result = YahooFinanceSource(ticker_factory=factory).fetch(REL)
    assert result.records == [] and "yahoo down" in result.errors[0]
