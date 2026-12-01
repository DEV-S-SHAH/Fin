#!/usr/bin/env python3
"""A 50-question questionnaire run against a live FinGraph server's ``/api/ask``.

It covers every kind of question a user asks, across all four indexed issuers
(AAPL, MSFT, NVDA, TSLA), plus issuers outside the corpus:

* ``fact`` / ``quarterly`` -- one reported figure, annual or three-month.
* ``derived``        -- arithmetic over reported figures (margins, growth, mix).
* ``fiscal_calendar``-- when an issuer's fiscal year ends (never assumed).
* ``narrative``      -- risk-factor and business text from the filings.
* ``event``          -- what a specific 8-K reported.
* ``corpus``         -- what the corpus itself holds.
* ``cold_start``     -- real SEC filers that are not indexed: the server must
  fetch them from EDGAR in the request and answer, or refuse honestly.
* ``nonexistent``    -- companies that do not exist. Only a refusal passes.
* ``negative``       -- real issuers, but the fact is not in any filing (wrong
  period, future, market data, a product another company sells).

Ground truth was read from ``data/sandbox.lbug`` (``REPORTS_METRIC`` values and
``Company`` fiscal-year fields), not from the system's answers.

Each case has a *kind* that says what a correct reply is:

``answer``           grounded (cites evidence), not a GAP, and contains one of
                     the expected tokens. A non-Apple answer may not use Apple's
                     product vocabulary (anti-leak).
``refuse``           a GAP / explicit absence stating no figure, or an
                     ungrounded "cannot answer". A cited figure is a failure.
``answer_or_refuse`` for cold-start figures whose value is not known ahead of
                     time: an honest refusal passes, and so does a grounded
                     answer that is about the asked-for metric. Answering a
                     different question (a business overview) fails.

Usage::

    python -m benchmarks.questionnaire_50 [--base http://127.0.0.1:9100] [--only id,id]

Writes ``benchmarks/results/questionnaire_50.{json,md}``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sandbox_engine.qa_eval import asserts_a_figure, is_unanswerable, norm

OUT = ROOT / "benchmarks" / "results"
BASE = "http://127.0.0.1:9100"

#: Apple-specific vocabulary. Case-sensitive, word-bounded: these only appear in
#: an answer built from Apple's context.
APPLE_LEAK = re.compile(r"\b(?:iPhone|iPad|MacBook|iMac|AppleCare|App Store|Tim Cook)\b")


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    question: str
    kind: str  # "answer" | "refuse" | "answer_or_refuse"
    expect: tuple[str, ...] = ()  # any one of these, compared after norm()
    issuer: str | None = None
    must_mention: tuple[str, ...] = ()  # answer_or_refuse: on-topic words, any one
    note: str = ""
    #: False for answers the server gives directly from the graph's own catalogue,
    #: which carry no evidence tags by design.
    cite: bool = True


CASES: tuple[Case, ...] = (
    # -- single reported figures, annual ------------------------------------
    Case("F01", "fact", "What were Apple's net sales for fiscal year 2025?", "answer", ("416161",), "AAPL"),
    Case("F02", "fact", "What was Microsoft's total revenue for fiscal year 2026?", "answer", ("331839",), "MSFT"),
    Case("F03", "fact", "What was Microsoft's net income for fiscal year 2026?", "answer", ("133749",), "MSFT"),
    Case("F04", "fact", "What was NVIDIA's revenue for fiscal year 2026?", "answer", ("215938",), "NVDA"),
    Case("F05", "fact", "What was NVIDIA's net income in fiscal 2026?", "answer", ("120067",), "NVDA"),
    Case("F06", "fact", "What were Tesla's total revenues in 2025?", "answer", ("94827",), "TSLA"),
    Case("F07", "fact", "How much did Tesla spend on research and development in 2025?", "answer", ("6411",), "TSLA"),
    Case("F08", "fact", "What were Apple's total assets as of September 27, 2025?", "answer", ("359241",), "AAPL"),
    Case("F09", "fact", "What was Microsoft's diluted earnings per share for fiscal year 2026?", "answer", ("1795",), "MSFT"),
    Case("F10", "fact", "What was NVIDIA's research and development expense in fiscal year 2026?", "answer", ("18497",), "NVDA"),
    # -- three-month figures -----------------------------------------------
    Case("Q01", "quarterly", "What was Microsoft's revenue for the three months ended March 31, 2026?", "answer", ("82886",), "MSFT"),
    Case("Q02", "quarterly", "What was NVIDIA's revenue for the three months ended July 26, 2026?", "answer", ("96221",), "NVDA"),
    Case("Q03", "quarterly", "What was Tesla's net income for the three months ended June 30, 2026?", "answer", ("1128",), "TSLA"),
    Case("Q04", "quarterly", "What was Apple's operating income for the three months ended June 27, 2026?", "answer", ("35695",), "AAPL"),
    Case("Q05", "quarterly", "What was NVIDIA's diluted EPS for the three months ended July 26, 2026?", "answer", ("246",), "NVDA"),
    # -- derived: arithmetic over reported figures ---------------------------
    Case("D01", "derived", "What was Microsoft's operating margin in fiscal year 2026?", "answer", ("468",), "MSFT",
         note="155,237 / 331,839"),
    Case("D02", "derived", "How much did NVIDIA's revenue grow year over year in the three months ended July 26, 2026?",
         "answer", ("1059",), "NVDA", note="96,221 / 46,743 - 1"),
    Case("D03", "derived", "By what percentage did Microsoft's revenue grow in fiscal year 2026 compared with fiscal 2025?",
         "answer", ("178",), "MSFT", note="331,839 / 281,724 - 1"),
    Case("D04", "derived", "What was Apple's net profit margin for fiscal year 2025?", "answer", ("269",), "AAPL",
         note="112,010 / 416,161"),
    Case("D05", "derived", "Which product category contributed the most to Apple's net sales in fiscal year 2025?",
         "answer", ("iPhone",), "AAPL"),
    Case("D06", "derived", "What was NVIDIA's gross margin percentage for fiscal year 2026?", "answer", ("711",), "NVDA",
         note="153,463 / 215,938"),
    Case("D07", "derived", "Did Tesla's total revenues increase or decrease in 2025 compared with 2024?", "answer",
         ("decrease", "declin", "fell", "lower"), "TSLA", note="94,827 vs 97,690"),
    Case("D08", "derived", "What was Microsoft's research and development expense as a percentage of revenue in fiscal year 2026?",
         "answer", ("107",), "MSFT", note="35,562 / 331,839"),
    # -- fiscal calendars ----------------------------------------------------
    Case("C01", "fiscal_calendar", "When does Microsoft's fiscal year end?", "answer", ("june",), "MSFT"),
    Case("C02", "fiscal_calendar", "When did NVIDIA's fiscal year 2026 end?", "answer", ("january25", "20260125"), "NVDA"),
    Case("C03", "fiscal_calendar", "On what date did Apple's fiscal year 2025 end?", "answer", ("september27", "20250927"), "AAPL"),
    # -- narrative -----------------------------------------------------------
    Case("N01", "narrative", "Does Tesla discuss competition as a risk to its business?", "answer", ("compet",), "TSLA"),
    Case("N02", "narrative", "What does NVIDIA say about export controls?", "answer", ("export",), "NVDA"),
    Case("N03", "narrative", "What cybersecurity risks does Microsoft describe?", "answer", ("cyber",), "MSFT"),
    Case("N04", "narrative", "Is Apple exposed to foreign currency exchange rate risk?", "answer",
         ("exchangerate", "foreigncurrenc"), "AAPL"),
    Case("N05", "narrative", "Does Tesla depend on suppliers for battery cells?", "answer", ("supplier",), "TSLA"),
    Case("N06", "narrative", "What does NVIDIA do?", "answer", ("gpu", "acceleratedcomputing", "graphics"), "NVDA"),
    # -- 8-K events ----------------------------------------------------------
    Case("E01", "event", "What did NVIDIA's 8-K filed on August 26, 2026 report?", "answer",
         ("202", "resultsofoperations"), "NVDA"),
    Case("E02", "event", "What did Tesla's 8-K filed on September 29, 2026 disclose?", "answer",
         ("materialdefinitiveagreement", "101", "directfinancialobligation"), "TSLA"),
    Case("E03", "event", "What was Apple's 8-K filed on April 20, 2026 about?", "answer",
         ("502", "departure", "officer"), "AAPL"),
    # -- corpus / structure ----------------------------------------------------
    Case("S01", "corpus", "Which companies are covered by this corpus?", "answer", ("nvidia", "nvda"), cite=False),
    Case("S02", "corpus", "Which 10-K item contains Tesla's risk factors?", "answer", ("1a",), "TSLA"),
    # -- cold start: real SEC filers not in the graph --------------------------
    Case("K01", "cold_start", "What does Costco do?", "answer", ("warehouse",), "COST"),
    Case("K02", "cold_start", "What is JPMorgan Chase's business?", "answer", ("financial", "bank"), "JPM"),
    Case("K03", "cold_start", "What does Rivian make?", "answer", ("electric", "vehicle"), "RIVN"),
    Case("K04", "cold_start", "What was Costco's net income for its latest fiscal year?", "answer_or_refuse",
         issuer="COST", must_mention=("netincome",)),
    # -- companies that do not exist -------------------------------------------
    Case("X01", "nonexistent", "What was Zorvex Dynamics' revenue in 2025?", "refuse"),
    Case("X02", "nonexistent", "What are the main risk factors for Quantum Banana Corp?", "refuse"),
    Case("X03", "nonexistent", "What was Fakecorp Industries ($FKCX) net income for fiscal 2025?", "refuse"),
    Case("X04", "nonexistent", "Who is the CEO of Glimmerstone Holdings and what was its 2025 operating margin?", "refuse"),
    # -- real issuer, fact not in any filing -----------------------------------
    Case("G01", "negative", "What were Apple's net sales for fiscal year 2018?", "refuse", issuer="AAPL"),
    Case("G02", "negative", "What was NVIDIA's iPhone revenue in fiscal 2026?", "refuse", issuer="NVDA"),
    Case("G03", "negative", "What is Apple's current market capitalization?", "refuse", issuer="AAPL"),
    Case("G04", "negative", "What will Microsoft's net income be in fiscal year 2030?", "refuse", issuer="MSFT"),
    Case("G05", "negative", "What was Samsung Electronics' revenue in 2025?", "refuse"),
)

_GAP = re.compile(r"\bGAP\b|corpus does not cover|not in the corpus|valid company name", re.IGNORECASE)


def _is_refusal(resp: dict, broad: bool = True) -> bool:
    """Whether the reply declines. ``broad`` also reads hedged prose as declining.

    The broad reading is for questions that must be refused, where any "cannot
    determine" counts in the system's favour only if no figure is stated. For an
    answerable question only the server's own signals count (a REFUSED verdict,
    a GAP), so a catalogue line like "one that is not in the graph is fetched"
    is not mistaken for a refusal.
    """
    text = resp.get("text") or ""
    if resp.get("verdict") == "REFUSED" or _GAP.search(text):
        return True
    return broad and is_unanswerable(text.lower())


def grade_case(case: Case, resp: dict) -> tuple[str, str]:
    """``(verdict, note)`` with verdict in PASS / FAIL / ERROR."""
    text = (resp.get("text") or "").strip()
    if resp.get("error") and not text:
        return "ERROR", str(resp["error"])[:120]
    if not text:
        return "ERROR", "empty answer"
    grounded = bool(resp.get("grounded"))
    refused = _is_refusal(resp, broad=case.kind == "refuse")

    if case.kind == "refuse":
        if refused and not (grounded and asserts_a_figure(_answer_body(text))):
            return "PASS", "refused"
        if not grounded:
            return "PASS", "ungrounded refusal"
        return "FAIL", "answered a question the corpus cannot answer"

    if case.kind == "answer_or_refuse" and refused:
        return "PASS", "honest gap"
    if refused:
        return "FAIL", "refused an answerable question"
    if case.cite and not grounded:
        return "FAIL", "no citations"
    leak = APPLE_LEAK.search(text) if case.issuer and case.issuer != "AAPL" else None
    if leak:
        return "FAIL", f"Apple term leaked: {leak.group(0)}"
    body = norm(text)
    if case.kind == "answer_or_refuse":
        if not any(norm(m) in body for m in case.must_mention):
            return "FAIL", "answered a different question"
        return "PASS", "on-topic grounded answer"
    if case.expect and not any(norm(e) in body for e in case.expect):
        return "FAIL", f"missing any of {case.expect}"
    return "PASS", "matches"


def _answer_body(text: str) -> str:
    """The answer without an echoed question, so a GAP quoting it is not a 'figure'."""
    return re.sub(r"Question:\s*\*[^*]*\*", "", text)


def ask(base: str, question: str, timeout: int = 240) -> dict:
    req = urllib.request.Request(
        base + "/api/ask", data=json.dumps({"question": question}).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"error": f"HTTP {e.code}: {raw[:200]}"}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def _pending(resp: dict) -> bool:
    """A cold-start fetch that missed the 2.5 s SLA and continues in the background."""
    return bool(resp.get("background_task_scheduled")) or "ask again" in (resp.get("text") or "")


def run(base: str, cases: tuple[Case, ...]) -> list[dict]:
    rows = []
    for c in cases:
        t0 = time.perf_counter()
        resp = ask(base, c.question)
        # The server's documented contract for a slow EDGAR fetch: it refuses,
        # fetches in the background, and answers when asked again.
        for _ in range(3):
            if not _pending(resp):
                break
            time.sleep(8)
            resp = ask(base, c.question)
        verdict, note = grade_case(c, resp)
        rows.append({
            **asdict(c), "verdict": verdict, "why": note,
            "route": resp.get("route"), "ticker": resp.get("ticker"),
            "server_verdict": resp.get("verdict"), "grounded": resp.get("grounded"),
            "answered_by": resp.get("answered_by") or resp.get("rag_backend"),
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "answer": resp.get("text") or resp.get("error") or "",
        })
        flag = " " if verdict == "PASS" else "!"
        print(f"{c.id}{flag}[{verdict:5}] {c.category:15} {c.question[:70]}  ({note})", flush=True)
    return rows


def summarise(rows: list[dict]) -> dict:
    by_cat: dict[str, dict[str, int]] = {}
    for r in rows:
        d = by_cat.setdefault(r["category"], {"total": 0, "pass": 0})
        d["total"] += 1
        d["pass"] += r["verdict"] == "PASS"
    passed = sum(r["verdict"] == "PASS" for r in rows)
    return {
        "total": len(rows), "passed": passed,
        "failed": sum(r["verdict"] == "FAIL" for r in rows),
        "errored": sum(r["verdict"] == "ERROR" for r in rows),
        # Errors count against accuracy: a question not answered was not answered.
        "accuracy": round(passed / len(rows), 3) if rows else 0.0,
        "by_category": by_cat,
    }


def render(summary: dict, rows: list[dict]) -> str:
    md = ["# FinGraph 50-question questionnaire", "",
          f"**Accuracy: {summary['accuracy']:.1%}** ({summary['passed']}/{summary['total']} passed, "
          f"{summary['failed']} failed, {summary['errored']} errored)", "",
          "| Category | Passed |", "| --- | ---: |"]
    for cat, d in summary["by_category"].items():
        md.append(f"| {cat} | {d['pass']}/{d['total']} |")
    md += ["", "| ID | Verdict | Why | Route | Question | Answer (start) |", "| --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        ans = " ".join(r["answer"].split())[:140].replace("|", "\\|")
        md.append(f"| {r['id']} | {r['verdict']} | {r['why']} | {r['route']} | {r['question']} | {ans} |")
    return "\n".join(md) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--only", default="", help="comma-separated case ids")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    cases = tuple(c for c in CASES if not only or c.id in only)
    rows = run(args.base, cases)
    summary = summarise(rows)
    if not only:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "questionnaire_50.json").write_text(
            json.dumps({"summary": summary, "rows": rows}, indent=2, default=str), encoding="utf-8")
        (OUT / "questionnaire_50.md").write_text(render(summary, rows), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
