"""Tests for the listed-company directory (NSE equity list -> typeahead JSON)."""

import json
from datetime import datetime, timedelta, timezone

from india_graph.directory import CompanyDirectory

NSE_CSV = (
    "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
    "20MICRONS,20 Microns Limited,EQ,06-OCT-2008,5,1,INE144J01027,5\n"
    "RELIANCE,Reliance Industries Limited,EQ,29-NOV-1995,10,1,INE002A01018,10\n"
)


def _fetch_ok(calls):
    def fetch(url):
        calls.append(url)
        return 200, NSE_CSV.encode()
    return fetch


def _fetch_blocked(url):
    return 403, b"Access Denied"


def test_refresh_builds_directory_from_nse_equity_list(tmp_path):
    calls = []
    d = CompanyDirectory(tmp_path / "dir.json", fetch=_fetch_ok(calls))
    snap = d.snapshot()
    assert {"symbol": "RELIANCE", "name": "Reliance Industries Limited",
            "isin": "INE002A01018", "exchange": "NSE"} in snap["companies"]
    assert len(snap["companies"]) == 2
    assert snap["errors"] == []
    assert snap["version"]
    assert calls and calls[0].startswith("https://nsearchives.nseindia.com/")


def test_fresh_file_is_served_without_refetching(tmp_path):
    calls = []
    CompanyDirectory(tmp_path / "dir.json", fetch=_fetch_ok(calls)).snapshot()
    calls2 = []
    snap = CompanyDirectory(tmp_path / "dir.json", fetch=_fetch_ok(calls2)).snapshot()
    assert calls2 == []
    assert len(snap["companies"]) == 2


def test_stale_file_is_refetched_after_a_week(tmp_path):
    path = tmp_path / "dir.json"
    CompanyDirectory(path, fetch=_fetch_ok([])).snapshot()
    payload = json.loads(path.read_text())
    payload["generated_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    path.write_text(json.dumps(payload))
    calls = []
    CompanyDirectory(path, fetch=_fetch_ok(calls)).snapshot()
    assert len(calls) == 1


def test_failed_refresh_keeps_stale_list_and_reports_error(tmp_path):
    path = tmp_path / "dir.json"
    CompanyDirectory(path, fetch=_fetch_ok([])).snapshot()
    payload = json.loads(path.read_text())
    payload["generated_at"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    path.write_text(json.dumps(payload))
    snap = CompanyDirectory(path, fetch=_fetch_blocked).snapshot()
    assert len(snap["companies"]) == 2
    assert any("403" in e for e in snap["errors"])


def test_no_file_and_blocked_fetch_falls_back_to_nifty_50(tmp_path):
    snap = CompanyDirectory(tmp_path / "dir.json", fetch=_fetch_blocked).snapshot()
    symbols = [c["symbol"] for c in snap["companies"]]
    assert "RELIANCE" in symbols
    assert any("403" in e for e in snap["errors"])
    assert not (tmp_path / "dir.json").exists()  # a fallback is never cached


def test_find_by_symbol_and_isin(tmp_path):
    d = CompanyDirectory(tmp_path / "dir.json", fetch=_fetch_ok([]))
    assert d.find(symbol="reliance")["isin"] == "INE002A01018"
    assert d.find(isin="INE144J01027")["symbol"] == "20MICRONS"
    assert d.find(symbol="NOPE") is None


def test_failed_refresh_is_not_retried_on_every_request(tmp_path):
    calls = []

    def blocked(url):
        calls.append(url)
        return 403, b""

    d = CompanyDirectory(tmp_path / "dir.json", fetch=blocked)
    d.snapshot()
    snap = d.snapshot()
    assert len(calls) == 1
    assert any("403" in e for e in snap["errors"])  # the failure stays visible
