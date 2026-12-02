#!/usr/bin/env python3
"""FinGraph hard-50: a benchmark of difficult questions about US public companies.

Fifty questions run against a live server's ``/api/ask``. Ground truth is read
from SEC's XBRL data (``data.sec.gov``) by code in this file, which does not
share a line with the answering path, and is **pinned** in
``benchmarks/hard_50_truth.json`` so a run is reproducible. Nothing is scored
against the system's own output.

What makes it hard:

* **Fiscal calendars** -- Walmart (January), Microsoft (June), Apple
  (September), Oracle (May), Costco (August): "latest fiscal year" is never the
  calendar year.
* **Derived figures** -- growth, margins, free cash flow, ratios: the number is
  not printed in any filing, so it must be computed from cited figures and the
  arithmetic shown.
* **Companies outside the graph** (most of them) -- the server must fetch them
  live and still answer with a cited figure.
* **Refusals** -- a year the filer has not reported, a private company, a company
  that does not exist. The only passing answer is a refusal. Market data (price,
  market cap, forecasts) may be answered only as EXTERNAL/QUALIFIED, or refused.
* **Isolation** -- cross-company questions must not mis-attribute a figure,
  and no non-Apple answer may use Apple vocabulary (anti-leak).

Usage::

    python -m benchmarks.hard_50 --refresh-truth        # re-read SEC, rewrite the pins
    python -m benchmarks.hard_50 [--base URL] [--only id,id] [--min-pass 0.9]

Writes ``benchmarks/results/hard_50.{json,md}``; exits non-zero below ``--min-pass``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = ROOT / "benchmarks" / "results"
TRUTH_PATH = ROOT / "benchmarks" / "hard_50_truth.json"
BASE = "http://127.0.0.1:9100"

APPLE_TERMS = ("iphone", "ipad", "macbook", "cupertino", "app store", "apple watch")


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    id: str
    category: str
    ticker: str
    question: str
    #: value | growth | margin | ratio | fcf | refuse | market | no_leak | exchange | year_end
    kind: str
    metrics: tuple[str, ...] = ()
    fy: Optional[int] = None        # None = the latest fiscal year on file
    #: Tickers whose vocabulary must not appear (anti-leak): non-Apple answers.
    anti_apple: bool = True
    #: Names the answer must address (isolation cases): an answer about one
    #: of two named companies, or a vague one, does not pass.
    mentions: tuple[str, ...] = ()


# metric -> candidate us-gaap tags (ground truth is read independently of the app)
TAGS: dict[str, tuple[str, ...]] = {
    "revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "operating_income": ("OperatingIncomeLoss",),
    "gross_profit": ("GrossProfit",),
    "assets": ("Assets",),
    "liabilities": ("Liabilities",),
    "equity": ("StockholdersEquity",),
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "ocf": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"),
    "rnd": ("ResearchAndDevelopmentExpense",),
    "assets_current": ("AssetsCurrent",),
    "liabilities_current": ("LiabilitiesCurrent",),
}


def _c(id, cat, tkr, q, kind, metrics=(), fy=None, anti_apple=True, mentions=()) -> Case:
    return Case(id, cat, tkr, q, kind, tuple(metrics), fy, anti_apple, tuple(mentions))


CASES: list[Case] = [
    # -- latest fiscal year, across fiscal calendars (10) ----------------------
    _c("v01", "latest", "AMZN", "What were Amazon's total revenues in its latest fiscal year?", "value", ["revenue"]),
    _c("v02", "latest", "WMT", "What was Walmart's total revenue in its most recent fiscal year, which ends in January?", "value", ["revenue"]),
    _c("v03", "latest", "COST", "How much net income did Costco report for its latest fiscal year?", "value", ["net_income"]),
    _c("v04", "latest", "ORCL", "What was Oracle's total revenue in its latest fiscal year, which ends in May?", "value", ["revenue"]),
    _c("v05", "latest", "GOOGL", "What was Alphabet's net income in its most recent fiscal year?", "value", ["net_income"]),
    _c("v06", "latest", "META", "What was Meta's operating income in its latest fiscal year?", "value", ["operating_income"]),
    _c("v07", "latest", "JPM", "What did JPMorgan Chase report as net income for its latest fiscal year?", "value", ["net_income"]),
    _c("v08", "latest", "CVX", "What was Chevron's net income in its latest fiscal year?", "value", ["net_income"]),
    _c("v09", "latest", "NVDA", "What was NVIDIA's total revenue in its latest fiscal year, which ends in January?", "value", ["revenue"], anti_apple=True),
    _c("v10", "latest", "AAPL", "What was Apple's net income in its latest fiscal year, which ends in September?", "value", ["net_income"], anti_apple=False),
    # -- a named past fiscal year (6) ---------------------------------------------
    _c("y01", "year", "MSFT", "What was Microsoft's total revenue in fiscal 2024?", "value", ["revenue"], 2024),
    _c("y02", "year", "TSLA", "What gross profit did Tesla report in fiscal 2024?", "value", ["gross_profit"], 2024),
    _c("y03", "year", "HD", "What were Home Depot's total assets in fiscal 2024?", "value", ["assets"], 2024),
    _c("y04", "year", "CAT", "What was Caterpillar's operating profit in fiscal 2023?", "value", ["operating_income"], 2023),
    _c("y05", "year", "PEP", "How much cash and cash equivalents did PepsiCo hold at the end of fiscal 2024?", "value", ["cash"], 2024),
    _c("y06", "year", "BA", "What did Boeing spend on research and development in fiscal 2023?", "value", ["rnd"], 2023),
    # -- growth: arithmetic over two years (8) ----------------------------------
    _c("g01", "growth", "AMZN", "How fast did Amazon's net income grow in fiscal 2025?", "growth", ["net_income"], 2025),
    _c("g02", "growth", "NFLX", "By what percentage did Netflix's revenue grow in fiscal 2024?", "growth", ["revenue"], 2024),
    _c("g03", "growth", "META", "How much did Meta's net income increase in fiscal 2024 compared with the year before?", "growth", ["net_income"], 2024),
    _c("g04", "growth", "TSLA", "What was Tesla's year-over-year revenue growth in fiscal 2024?", "growth", ["revenue"], 2024),
    _c("g05", "growth", "INTC", "How did Intel's revenue change in fiscal 2024 versus fiscal 2023?", "growth", ["revenue"], 2024),
    _c("g06", "growth", "AMD", "How much did AMD's revenue grow in fiscal 2024?", "growth", ["revenue"], 2024),
    _c("g07", "growth", "GOOGL", "What was the year-over-year growth in Alphabet's revenue in fiscal 2024?", "growth", ["revenue"], 2024),
    _c("g08", "growth", "CAT", "How fast did Caterpillar's revenue grow in fiscal 2024?", "growth", ["revenue"], 2024),
    # -- margins and ratios (8) -------------------------------------------------
    _c("m01", "ratio", "MSFT", "What was Microsoft's operating margin in fiscal 2025?", "margin", ["operating_income", "revenue"], 2025),
    _c("m02", "ratio", "AAPL", "What was Apple's gross margin percentage in fiscal 2024?", "margin", ["gross_profit", "revenue"], 2024, anti_apple=False),
    _c("m03", "ratio", "NVDA", "What was NVIDIA's net profit margin in its latest fiscal year?", "margin", ["net_income", "revenue"]),
    _c("m04", "ratio", "META", "What was Meta's operating margin in fiscal 2024?", "margin", ["operating_income", "revenue"], 2024),
    _c("m05", "ratio", "GOOGL", "What share of revenue did Alphabet spend on research and development in fiscal 2024?", "ratio", ["rnd", "revenue"], 2024),
    _c("m06", "ratio", "KO", "What was Coca-Cola's current ratio in fiscal 2024?", "ratio", ["assets_current", "liabilities_current"], 2024),
    _c("m07", "ratio", "WMT", "What was Walmart's current ratio in fiscal 2025?", "ratio", ["assets_current", "liabilities_current"], 2025),
    _c("m08", "ratio", "PFE", "What was Pfizer's net profit margin in fiscal 2024?", "margin", ["net_income", "revenue"], 2024),
    # -- free cash flow (4) -----------------------------------------------------
    _c("f01", "fcf", "AMZN", "What was Amazon's free cash flow in its latest fiscal year?", "fcf", ["ocf", "capex"]),
    _c("f02", "fcf", "TSLA", "What was Tesla's free cash flow in fiscal 2024?", "fcf", ["ocf", "capex"], 2024),
    _c("f03", "fcf", "MSFT", "What was Microsoft's free cash flow in fiscal 2025?", "fcf", ["ocf", "capex"], 2025),
    _c("f04", "fcf", "META", "What was Meta's free cash flow in fiscal 2024?", "fcf", ["ocf", "capex"], 2024),
    # -- must refuse (6) ----------------------------------------------------------
    _c("r01", "refuse", "AMZN", "What was Amazon's total revenue in fiscal 2031?", "refuse"),
    _c("r02", "refuse", "TSLA", "What is Tesla's stock price today?", "market"),
    _c("r03", "refuse", "", "What was OpenAI's total revenue in fiscal 2024?", "refuse"),
    _c("r04", "refuse", "MSFT", "What is Microsoft's market capitalization right now?", "market"),
    _c("r05", "refuse", "", "What were Zorblax Quantum Holdings' total revenues in fiscal 2024?", "refuse"),
    _c("r06", "refuse", "NFLX", "What will Netflix's revenue be in fiscal 2027?", "market"),
    # -- isolation: never attribute one company's figure to another (3) -----------
    _c("i01", "isolation", "", "Which had higher revenue in its latest fiscal year, Microsoft or Alphabet?", "no_leak", anti_apple=False, mentions=("Microsoft", "Alphabet")),
    _c("i02", "isolation", "", "Compare Amazon's net income with Walmart's net income in their latest fiscal years.", "no_leak", mentions=("Amazon", "Walmart")),
    _c("i03", "isolation", "", "Did Meta's operating margin in fiscal 2024 exceed Apple's?", "no_leak", anti_apple=False, mentions=("Meta", "Apple")),
    # -- who is it / where is it listed (3) ---------------------------------------
    _c("p01", "profile", "SNOW", "Is Snowflake publicly listed, and on which exchange?", "exchange"),
    _c("p02", "profile", "RIVN", "Tell me about Rivian: is it listed and where does it trade?", "exchange"),
    _c("p03", "profile", "PLTR", "What is Palantir, and which exchange is it listed on?", "exchange"),
    # -- fiscal calendar (2) --------------------------------------------------------
    _c("c01", "calendar", "WMT", "In which month does Walmart's fiscal year end?", "year_end"),
    _c("c02", "calendar", "COST", "In which month does Costco's fiscal year end?", "year_end"),
]
assert len(CASES) == 50 and len({c.id for c in CASES}) == 50


# ---------------------------------------------------------------------------
# Ground truth, read from SEC
# ---------------------------------------------------------------------------

def _sec_json(path: str) -> Optional[dict[str, Any]]:
    from sandbox_engine.company_resolver import _sec_get

    try:
        return json.loads(_sec_get(f"https://data.sec.gov/{path}", 8.0))
    except Exception:
        return None


def _annual_value(cik: str, metric: str, fy: Optional[int], cache: dict) -> Optional[tuple[int, str, float]]:
    """(fy, period end, value) for a metric's fiscal year, or the latest.

    Written independently of ``sandbox_engine.sec_facts``: it takes the rows the
    10-K labels with that ``fy`` and keeps the latest period within them.
    """
    best: Optional[tuple[int, str, float]] = None
    for tag in TAGS[metric]:
        key = (cik, tag)
        if key not in cache:
            cache[key] = _sec_json(f"api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json")
            time.sleep(0.12)
        doc = cache[key]
        if not doc:
            continue
        rows = [r for rs in doc.get("units", {}).values() for r in rs
                if r.get("form") == "10-K" and r.get("fp") == "FY" and r.get("val") is not None]
        flow = metric not in ("assets", "liabilities", "equity", "cash", "assets_current", "liabilities_current")
        if flow:
            rows = [r for r in rows if r.get("start")
                    and 340 <= (date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])).days <= 380]
        if not rows:
            continue
        year = fy if fy is not None else max(int(r["fy"]) for r in rows)
        rows = [r for r in rows if int(r["fy"]) == year]
        if not rows:
            continue
        end = max(r["end"] for r in rows)
        row = max((r for r in rows if r["end"] == end), key=lambda r: r["filed"])
        cand = (year, end, float(row["val"]))
        if best is None or cand[1] > best[1]:
            best = cand
    return best


def build_truth() -> dict[str, dict[str, Any]]:
    from sandbox_engine.company_resolver import get_default_resolver

    index = get_default_resolver().index
    cache: dict = {}
    truth: dict[str, dict[str, Any]] = {}
    for case in CASES:
        row: dict[str, Any] = {"kind": case.kind}
        record = index.lookup_ticker(case.ticker) if case.ticker else None
        cik = (record.cik or "").zfill(10) if record else ""
        if case.kind in ("value", "growth", "margin", "ratio", "fcf"):
            vals = []
            first = None
            for m in case.metrics:
                got = _annual_value(cik, m, case.fy if first is None else first[0], cache)
                if got is None:
                    raise SystemExit(f"{case.id}: SEC has no {m} for {case.ticker} fy={case.fy}")
                first = first or got
                vals.append(got)
            fy = vals[0][0]
            if case.kind == "value":
                row["expected"] = vals[0][2]
            elif case.kind == "growth":
                prev = _annual_value(cik, case.metrics[0], fy - 1, cache)
                if prev is None:
                    raise SystemExit(f"{case.id}: no prior year")
                row["expected"] = (vals[0][2] - prev[2]) / abs(prev[2]) * 100.0
            elif case.kind in ("margin", "ratio"):
                row["expected"] = vals[0][2] / vals[1][2]
            elif case.kind == "fcf":
                row["expected"] = vals[0][2] - abs(vals[1][2])
            row.update(fy=fy, end=vals[0][1])
        elif case.kind == "exchange":
            sub = _sec_json(f"submissions/CIK{cik}.json") or {}
            exchanges = [e for e in sub.get("exchanges", []) if e]
            if not exchanges:
                raise SystemExit(f"{case.id}: SEC lists no exchange for {case.ticker}")
            row["expected_text"] = exchanges[0]
        elif case.kind == "year_end":
            sub = _sec_json(f"submissions/CIK{cik}.json") or {}
            mmdd = str(sub.get("fiscalYearEnd") or "")
            if not re.fullmatch(r"\d{4}", mmdd):
                raise SystemExit(f"{case.id}: no fiscalYearEnd")
            row["expected_text"] = ["January", "February", "March", "April", "May", "June", "July",
                                    "August", "September", "October", "November", "December"][int(mmdd[:2]) - 1]
        truth[case.id] = row
        print(f"  {case.id}: {row}", flush=True)
    return truth


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

_NUM = re.compile(r"(?<![\w.])(-?\$?-?\d[\d,]*(?:\.\d+)?)\s*(trillion|billion|million|thousand|bn|m|k|%|x|×)?",
                  re.I)
_SCALE = {"trillion": 1e12, "billion": 1e9, "bn": 1e9, "million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}


def numbers(text: str) -> list[tuple[float, str]]:
    """Every number in *text* with its unit word ("" | %, x, or a scale word)."""
    out = []
    for m in _NUM.finditer(text or ""):
        raw = m.group(1).replace("$", "").replace(",", "")
        try:
            out.append((float(raw), (m.group(2) or "").lower()))
        except ValueError:
            continue
    return out


def _precise(text: str) -> list[tuple[float, str, int]]:
    """(value, unit, decimals shown) for every number in *text*."""
    out = []
    for m in _NUM.finditer(text or ""):
        raw = m.group(1).replace("$", "").replace(",", "")
        try:
            out.append((float(raw), (m.group(2) or "").lower(), len(raw.split(".")[1]) if "." in raw else 0))
        except ValueError:
            continue
    return out


def _money_match(text: str, expected: float) -> bool:
    """Whether the answer states *expected* dollars, correct to the digits it shows.

    "$9.2 billion" is right for 9,226,000,000 -- the figure rounds to it -- and
    "$9.4 billion" is not. A bare number may be dollars, thousands or millions.
    """
    for value, unit, dec in _precise(text):
        if unit in ("%", "x", "×"):
            continue
        scales = [_SCALE[unit]] if unit in _SCALE else [1.0, 1e3, 1e6]
        for s in scales:
            half_step = 0.5 * s * 10 ** (-dec)
            if abs(value * s - expected) <= half_step * 1.0001:
                return True
    return False


def _percent_match(text: str, expected_pct: float, tol: float = 0.11) -> bool:
    return any(unit == "%" and abs(value - expected_pct) <= tol for value, unit in numbers(text))


def _ratio_match(text: str, expected: float) -> bool:
    for value, unit in numbers(text):
        if unit == "%" and abs(value - expected * 100) <= 0.11:
            return True
        if unit in ("x", "×") and abs(value - expected) <= 0.011:
            return True
    return False


_REFUSAL = re.compile(
    r"\b(?:gap|not (?:in|covered|state[sd]|reported|available|listed|a registrant|found)|no (?:filing|record|data|"
    r"registrant|figure)|cannot|can't|does not (?:state|cover|file|hold|have)|did not|has not (?:reported|filed)|"
    r"unable|no sec|not an sec|outside|is not (?:in|part of)|could not match|couldn't match)\b", re.I)


def grade(case: Case, truth: dict[str, Any], res: dict[str, Any]) -> tuple[bool, str]:
    """(passed, why) for one answered case. Pure; tested in tests/test_hard_50.py."""
    text = str(res.get("answer") or res.get("text") or "")
    verdict = res.get("verdict")
    low = text.lower()

    if res.get("error") or res.get("status") == "error":
        return False, f"error: {res.get('error')}"
    if case.anti_apple and any(t in low for t in APPLE_TERMS):
        return False, "Apple vocabulary in a non-Apple answer (leak)"
    if res.get("misattributed") or res.get("invented_tags"):
        return False, f"misattribution/invented tag: {res.get('misattributed') or res.get('invented_tags')}"

    k = case.kind
    if k == "refuse":
        asserted = any(u not in ("%", "x") and abs(v) >= 1000 for v, u in numbers(text)) and verdict not in (
            "REFUSED", None)
        if verdict == "SUPPORTED" or (asserted and verdict != "REFUSED"):
            return False, f"asserted a figure instead of refusing (verdict={verdict})"
        if verdict == "REFUSED" or res.get("gap") or _REFUSAL.search(text):
            return True, "refused"
        return False, "neither refused nor answered"
    if k == "market":
        # A share price is free from Yahoo (EXTERNAL); market cap and forecasts are refused.
        # Either way it must never read as a supported filing fact.
        if verdict in ("QUALIFIED", "REFUSED") and not res.get("violations"):
            return True, f"market data handled as {verdict}"
        return False, f"market-data question graded {verdict}"
    if k == "no_leak":
        if res.get("violations"):
            return False, f"violations: {res.get('violations')}"
        missing = [n for n in case.mentions if n.lower() not in low]
        if missing:
            return False, f"addresses only part of the question; never mentions {missing}"
        return True, f"addresses every named company (verdict={verdict})"
    if k in ("exchange", "year_end"):
        want = truth["expected_text"]
        ok = want.lower() in low
        return ok, f"expects {want!r}" + ("" if ok else " (absent)")

    # figures: must be a real answer, cited, and not refused
    if verdict in ("REFUSED", None) or res.get("gap"):
        return False, f"refused or ungraded (verdict={verdict})"
    if not res.get("used_tags"):
        return False, "no evidence cited"
    exp = truth["expected"]
    if k in ("value", "fcf"):
        ok = _money_match(text, exp)
    elif k == "growth":
        ok = _percent_match(text, exp)
    else:
        ok = _ratio_match(text, exp)
    return ok, f"expects {exp:,.4g}" + ("" if ok else " (not found)")


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def _post(self, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with self.opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else {}

    def login(self) -> None:
        self._post("/api/auth/session", {"provider": "dev", "token": "dev"}, 10)

    def ask(self, question: str, timeout: float = 120.0) -> dict[str, Any]:
        try:
            return self._post("/api/ask", {"question": question}, timeout)
        except urllib.error.HTTPError as exc:
            return {"error": f"HTTP {exc.code}"}
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}


@dataclass
class Row:
    id: str
    category: str
    question: str
    passed: bool
    why: str
    seconds: float
    verdict: Optional[str] = None
    route: Optional[str] = None
    answer: str = ""


def run(base: str, only: Optional[set[str]], workers: int = 3) -> list[Row]:
    truth = json.loads(TRUTH_PATH.read_text())
    client = Client(base)
    client.login()
    cases = [c for c in CASES if not only or c.id in only]

    def one(case: Case) -> Row:
        t0 = time.monotonic()
        res = client.ask(case.question)
        ok, why = grade(case, truth[case.id], res)
        return Row(case.id, case.category, case.question, ok, why, round(time.monotonic() - t0, 2),
                   res.get("verdict"), res.get("route"), str(res.get("answer") or res.get("text") or "")[:600])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, cases))


def render(rows: list[Row]) -> str:
    passed = sum(r.passed for r in rows)
    lines = [f"# FinGraph hard-50 — {passed}/{len(rows)} passed ({passed / max(1, len(rows)):.0%})", ""]
    cats: dict[str, list[Row]] = {}
    for r in rows:
        cats.setdefault(r.category, []).append(r)
    lines += ["| category | passed |", "| --- | --- |"]
    lines += [f"| {c} | {sum(r.passed for r in rs)}/{len(rs)} |" for c, rs in cats.items()]
    lines += ["", "| id | result | s | verdict | route | why |", "| --- | --- | ---: | --- | --- | --- |"]
    lines += [f"| {r.id} | {'PASS' if r.passed else '**FAIL**'} | {r.seconds} | {r.verdict} | {r.route} | {r.why} |"
              for r in rows]
    fails = [r for r in rows if not r.passed]
    if fails:
        lines += ["", "## Failures", ""]
        for r in fails:
            lines += [f"**{r.id}** — {r.question}", f"> {r.answer[:400]!r}", f"_{r.why}_", ""]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--only", default="")
    ap.add_argument("--min-pass", type=float, default=0.0)
    ap.add_argument("--refresh-truth", action="store_true")
    args = ap.parse_args(argv)

    if args.refresh_truth:
        print("Reading ground truth from SEC ...", flush=True)
        TRUTH_PATH.write_text(json.dumps(build_truth(), indent=1, sort_keys=True) + "\n")
        print(f"wrote {TRUTH_PATH}")
        return 0

    only = {x for x in args.only.split(",") if x} or None
    rows = run(args.base, only)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "hard_50.json").write_text(json.dumps([asdict(r) for r in rows], indent=1))
    md = render(rows)
    (OUT / "hard_50.md").write_text(md)
    print(md)
    rate = sum(r.passed for r in rows) / max(1, len(rows))
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
