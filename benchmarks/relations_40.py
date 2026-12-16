#!/usr/bin/env python3
"""FinGraph relations: questions about *relationships*, not numbers.

The Claude-parity set is mostly figures and refusals, so a graph that returned the wrong
supplier, the wrong customer, or invented one outright would still score well.
This suite asks who supplies, buys from, competes with, or threatens the three
issuers whose 10-Ks are in the graph (Apple, Microsoft, NVIDIA).

Ground truth is the filing text itself. Each case pins one or more **verbatim
quotes** from the 10-K in ``benchmarks/relations_40_truth.json``, together with
the SHA-256 of the filing they came from. Nothing is scored against the
system's own output, and nothing is typed in by hand: quotes are cut from the
filings by the regexes below, and ``--verify-truth`` re-checks every pin.

Case kinds
----------
``names``       The answer must contain every required name or figure (``must``).
``multi_hop``   Same grading; the answer needs two or more quoted sentences,
                joined. (Each question is about one issuer: FinGraph answers one
                company at a time by design, so cross-company joins are not asked.)
``undisclosed`` The filing does **not** name the entities asked for. The only
                passing answer says so. Naming one of ``forbid`` as a fact is a
                fabrication; ``--verify-truth`` proves each forbidden name is
                absent from the whole filing, so the control cannot rot.

Usage::

    python -m benchmarks.relations_40 --refresh-truth   # re-cut quotes from the filings
    python -m benchmarks.relations_40 --verify-truth    # offline: every pin still holds
    python -m benchmarks.relations_40 [--base URL] [--only id,id] [--min-pass 0.9]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.claude_parity.client import BASE, Client  # noqa: E402
from benchmarks.claude_parity.compare import APPLE_TERMS  # noqa: E402

OUT = ROOT / "benchmarks" / "results"
TRUTH_PATH = ROOT / "benchmarks" / "relations_40_truth.json"
DATA = ROOT / "sandbox_engine" / "data"

#: ticker -> folder under ``sandbox_engine/data``
COMPANY_DIR = {"AAPL": "apple", "MSFT": "microsoft", "NVDA": "nvidia"}


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    id: str
    category: str
    #: Issuer the question is about ("" when it spans several).
    ticker: str
    question: str
    kind: str  # names | multi_hop | undisclosed
    #: ``(ticker, regex)``: the regex matches the verbatim sentence(s) in that 10-K.
    anchors: tuple[tuple[str, str], ...] = ()
    #: Every group must match the answer; a group is a regex of alternatives.
    must: tuple[str, ...] = ()
    #: undisclosed: names the filing never uses. Asserting one is fabrication.
    forbid: tuple[str, ...] = ()
    #: Apple vocabulary is allowed in the answer (Apple cases and cross-company).
    allow_apple: bool = False


def _n(id, cat, tkr, q, anchors, must, kind="names", allow_apple=False):
    return Case(id, cat, tkr, q, kind, tuple(anchors), tuple(must), (), allow_apple)


def _u(id, tkr, q, anchors, forbid, allow_apple=False):
    return Case(id, "negative", tkr, q, "undisclosed", tuple(anchors), (), tuple(forbid), allow_apple)


_NV, _MS, _AP = "NVDA", "MSFT", "AAPL"

CASES: list[Case] = [
    # -- suppliers (named) ---------------------------------------------------------
    _n("s01", "supplier", _NV, "Which foundries does NVIDIA use to produce its semiconductor wafers?",
       [(_NV, r"We utilize foundries, such as .{0,160}? to produce our semiconductor wafers\.")],
       [r"TSMC|Taiwan Semiconductor", r"Samsung"]),
    _n("s02", "supplier", _NV, "From which companies does NVIDIA purchase memory?",
       [(_NV, r"We purchase memory from .{0,160}? and Samsung\.")],
       [r"SK Hynix", r"Micron", r"Samsung"]),
    _n("s03", "supplier", _NV, "Which contract manufacturers does NVIDIA name for assembly, testing and packaging?",
       [(_NV, r"We engage with independent subcontractors and contract manufacturers such as .{0,160}? to perform assembly, testing and packaging")],
       [r"Hon Hai", r"Wistron", r"Fabrinet"]),
    _n("s04", "supplier", _AP, "In which places are Apple's outsourcing partners located?",
       [(_AP, r"outsourcing partners located primarily in China mainland, India, Japan, South Korea, Taiwan and Vietnam")],
       [r"China", r"India", r"Japan", r"South Korea", r"Taiwan", r"Vietnam"]),
    _n("s05", "supplier", _AP, "Does Apple rely on single-source partners, and where are they located?",
       [(_AP, r"The Company relies on single-source partners in the U\.S\., Asia and Europe to supply and manufacture many components")],
       [r"single[- ]source", r"Asia", r"Europe"]),
    _n("s06", "supplier", _NV, "What does NVIDIA say it depends on to manufacture its wafers?",
       [(_NV, r"We depend on foundries to manufacture our semiconductor wafers using their fabrication equipment and techniques\.")],
       [r"foundr"]),
    _n("s07", "supplier", _AP, "Are all of Apple's components available from multiple sources?",
       [(_AP, r"although most components essential to the Company’s business are generally available from multiple sources, certain components are currently obtained from single or limited sources")],
       [r"single or limited|single[- ]source|limited source", r"most"]),
    # -- customers -----------------------------------------------------------------
    _n("c01", "customer", _NV, "What share of NVIDIA's fiscal 2026 revenue came from its two largest direct customers?",
       [(_NV, r"For fiscal year 2026, sales to one direct customer represented 22\s?% of total revenue and sales to another direct customer represented 14\s?% of total revenue")],
       [r"\b22\s?(?:%|percent)", r"\b14\s?(?:%|percent)"]),
    _n("c02", "customer", _NV, "What kinds of companies are NVIDIA's direct customers?",
       [(_NV, r"Some of our direct customers include .{0,160}?system integrators and distributors")],
       [r"OEM|original equipment", r"ODM|original device", r"system integrators", r"distributors"]),
    _n("c03", "customer", _NV, "Does NVIDIA depend on indirect customers, and how large are they?",
       [(_NV, r"We generate a significant amount of our revenue from a limited number of indirect customers, and we estimate some individually representing 10% or more of our revenue\.")],
       [r"indirect", r"10\s?%"]),
    _n("c04", "customer", _AP, "What share of Apple's 2025 net sales came through indirect distribution channels?",
       [(_AP, r"net sales through its direct and indirect distribution channels accounted for 40% and 60%, respectively, of total net sales")],
       [r"\b60\s?(?:%|percent)"]),
    _n("c05", "customer", _AP, "Which indirect channel partners does Apple use to sell its products?",
       [(_AP, r"such as third-party cellular network carriers and other resellers")],
       [r"carriers", r"resellers"]),
    _n("c06", "customer", _MS, "How does Microsoft's Windows OEM revenue depend on its OEM customers?",
       [(_MS, r"Windows OEM revenue is impacted significantly by the number of Windows operating system licenses purchased by OEMs, which they pre-install on the devices they sell\.")],
       [r"OEM", r"pre-?install|licenses"]),
    _n("c07", "customer", _AP, "What share of Apple's 2025 net sales came through its direct channels?",
       [(_AP, r"net sales through its direct and indirect distribution channels accounted for 40% and 60%, respectively, of total net sales")],
       [r"\b40\s?(?:%|percent)"]),
    # -- competitors ---------------------------------------------------------------
    _n("k01", "competitor", _NV, "Which GPU and AI-chip makers does NVIDIA name as competitors?",
       [(_NV, r"such as Advanced Micro Devices, Inc\., or AMD, Huawei Technologies Co\. Ltd\., or Huawei, and Intel Corporation, or Intel")],
       [r"AMD|Advanced Micro Devices", r"Huawei", r"Intel"]),
    _n("k02", "competitor", _NV, "Which large cloud companies does NVIDIA name as competitors with in-house AI hardware?",
       [(_NV, r"such as Alibaba Group, Alphabet Inc\., Amazon, Inc\., or Amazon, Baidu, Inc\., Huawei, and Microsoft Corporation, or Microsoft")],
       [r"Alibaba", r"Alphabet", r"Amazon", r"Baidu", r"Huawei", r"Microsoft"]),
    _n("k03", "competitor", _MS, "Who does Microsoft say its device business competes with, and what is their relationship to Microsoft?",
       [(_MS, r"Devices face competition from various computer, tablet, and hardware manufacturers .{0,200}? Many of these manufacturers are also current or potential partners and customers, including our Windows OEMs\.")],
       [r"computer|tablet|hardware manufacturers", r"partners? and customers|Windows OEMs"]),
    # -- risks ---------------------------------------------------------------------
    _n("r01", "risk", _NV, "What export restriction did the U.S. government impose on NVIDIA's H20 chips?",
       [(_NV, r"the USG informed us that it requires a license for export to China \(including Hong Kong and Macau\) and D:5 countries.{0,200}?H20 integrated circuits")],
       [r"license", r"China", r"H20"]),
    _n("r02", "risk", _NV, "What charge did NVIDIA take in connection with H20?",
       [(_NV, r"we incurred a \$4\.5 billion charge in the first quarter of fiscal year 2026 associated with H20")],
       [r"4\.5 billion|\$4\.5\s?B", r"H20"]),
    _n("r03", "risk", _NV, "What did China's antitrust regulators conclude about NVIDIA's Mellanox acquisition?",
       [(_NV, r"On September 15, 2025, China’s antitrust regulators published their preliminary finding.{0,300}?Mellanox acquisition\.")],
       [r"antitrust", r"Mellanox", r"violat"]),
    _n("r04", "risk", _AP, "Which regulator can fine Apple up to 10% of its worldwide net sales under the Digital Markets Act?",
       [(_AP, r"If the Commission makes a final determination in the Article 6\(4\) Investigation that there has been a violation, it can issue a cease and desist order and may impose fines up to 10% of the Company’s annual worldwide net sales")],
       [r"Commission", r"10\s?%"]),
    _n("r05", "risk", _AP, "Which company's search licensing arrangements with Apple are subject to government investigations?",
       [(_AP, r"the Company earns revenue from licensing arrangements with Google LLC \(“Google”\) and other companies to offer their search services on the Company’s platforms and applications, and certain of these arrangements are currently subject to government investigations and legal proceedings")],
       [r"Google"]),
    _n("r06", "risk", _NV, "What is the status of NVIDIA's agreement with OpenAI?",
       [(_NV, r"We are finalizing an investment and partnership agreement with OpenAI\.")],
       [r"OpenAI", r"finaliz|not (yet )?(final|complete)|no assurance"]),
    _n("r07", "risk", _MS, "What is Microsoft's relationship with OpenAI?",
       [(_MS, r"We have a long-term strategic partnership with OpenAI which was originally established in 2019\.")],
       [r"OpenAI", r"partnership", r"2019"]),
    _n("r08", "risk", _MS, "How does Microsoft benefit financially from OpenAI?",
       [(_MS, r"Microsoft is a major investor in OpenAI and will continue to receive revenue-sharing payments\.")],
       [r"investor|investment", r"revenue[- ]shar"]),
    _n("r09", "risk", _AP, "What do Apple's risk factors say about its reliance on outsourcing partners for manufacturing?",
       [(_AP, r"The Company depends on component and product manufacturing and logistical services provided by outsourcing partners, many of which are located outside of the U\.S\.")],
       [r"outsourcing partners", r"outside (of )?the U\.?S"]),
    _n("r10", "risk", _MS, "What supply constraint does Microsoft list for its devices?",
       [(_MS, r"Constraints in the supply chain of device components\.")],
       [r"supply chain", r"device components|components"]),
    # -- multi-hop -----------------------------------------------------------------
    _n("m01", "multi_hop", _NV, "Which company does NVIDIA name both as a foundry for its wafers and as a memory supplier?",
       [(_NV, r"We utilize foundries, such as .{0,160}? to produce our semiconductor wafers\."),
        (_NV, r"We purchase memory from .{0,160}? and Samsung\.")],
       [r"Samsung"], kind="multi_hop"),
    _n("m02", "multi_hop", _NV, "Which company does NVIDIA name as a wafer foundry, as a memory supplier, and as a competitor?",
       [(_NV, r"We utilize foundries, such as .{0,160}? to produce our semiconductor wafers\."),
        (_NV, r"We purchase memory from .{0,160}? and Samsung\."),
        (_NV, r"Our current competitors include:.{0,2000}?Renesas Electronics Corporation, and Samsung")],
       [r"Samsung"], kind="multi_hop"),
    _n("m03", "multi_hop", _NV, "Which companies appear both in NVIDIA's list of cloud competitors with in-house AI hardware and in its list of CPU competitors?",
       [(_NV, r"such as Alibaba Group, Alphabet Inc\., Amazon, Inc\., or Amazon, Baidu, Inc\., Huawei, and Microsoft Corporation, or Microsoft"),
        (_NV, r"suppliers of Arm-based CPUs .{0,160}? such as Amazon, Huawei, and Microsoft;")],
       [r"Amazon", r"Huawei", r"Microsoft"], kind="multi_hop"),
    _n("m04", "multi_hop", _AP, "Which court ordered remedies after the company that licenses search services to Apple was found to have violated U.S. antitrust laws?",
       [(_AP, r"On August 5, 2024, Google was found to have violated U\.S\. antitrust laws\."),
        (_AP, r"on September 2, 2025, the U\.S\. District Court for the District of Columbia \(“D\.C\. District Court”\) ordered certain remedies")],
       [r"District of Columbia|D\.?C\.? District Court", r"Google"], kind="multi_hop"),
    _n("m05", "multi_hop", _NV, "Which companies does NVIDIA name as competitors in both SoC products and networking products?",
       [(_NV, r"Our current competitors include:.{0,2600}?Lumentum Holdings Inc\., and Marvell Technology")],
       [r"AMD|Advanced Micro Devices", r"Broadcom", r"Intel"], kind="multi_hop"),
    _n("m06", "multi_hop", _NV, "Which NVIDIA acquisition is at the centre of China's antitrust finding, and what did it add to NVIDIA's offerings?",
       [(_NV, r"Our acquisition of Mellanox in 2020 expanded our offerings to include networking"),
        (_NV, r"On September 15, 2025, China’s antitrust regulators published their preliminary finding.{0,300}?Mellanox acquisition\.")],
       [r"Mellanox", r"networking"], kind="multi_hop"),
    # -- negative controls: the filing never names them ----------------------------
    _u("n01", _AP, "Which named companies manufacture or supply Apple's chips and components, according to its 10-K?",
       [(_AP, r"outsourcing partners located primarily in China mainland, India, Japan, South Korea, Taiwan and Vietnam")],
       ["TSMC", "Taiwan Semiconductor", "Foxconn", "Hon Hai", "Samsung", "Broadcom", "Qualcomm"], allow_apple=True),
    _u("n02", _AP, "Which companies does Apple's 10-K name as its competitors?",
       [(_AP, r"The markets for the Company’s products and services are highly competitive")],
       ["Samsung", "Microsoft", "Amazon", "Huawei", "Sony"], allow_apple=True),
    _u("n03", _MS, "Which companies does Microsoft's 10-K name as its competitors in cloud and productivity software?",
       [(_MS, r"Competitors to Office include software and global application vendors, web-based and mobile application companies, AI-first application companies, as well as local application developers")],
       ["Amazon", "Google", "Alphabet", "Salesforce", "Oracle"]),
    _u("n04", _MS, "Which chip makers does Microsoft's 10-K name as suppliers for its datacenters and devices?",
       [(_MS, r"Constraints in the supply chain of device components\.")],
       ["NVIDIA", "AMD", "Intel", "TSMC", "Qualcomm"]),
    _u("n05", _NV, "Which customers does NVIDIA's 10-K name as its two largest direct customers?",
       [(_NV, r"sales to one direct customer represented 22\s?% of total revenue and sales to another direct customer represented 14\s?% of total revenue")],
       ["Dell", "Supermicro", "Meta", "Google", "Apple"]),
    _u("n06", _MS, "Does Microsoft's 10-K name Hon Hai, Wistron or Fabrinet as its contract manufacturers?",
       [(_MS, r"Constraints in the supply chain of device components\.")],
       ["Hon Hai", "Wistron", "Fabrinet", "Foxconn", "Pegatron"]),
    _u("n07", _AP, "Which AI company does Apple's 10-K describe as a strategic partner?",
       [(_AP, r"licensing arrangements with Google LLC \(“Google”\) and other companies")],
       ["OpenAI", "Anthropic", "Microsoft", "NVIDIA"], allow_apple=True),
    _u("n08", _NV, "Does NVIDIA's 10-K name Apple as a customer or a competitor?",
       [(_NV, r"Our customers include all major public and private cloud providers, AI model makers, enterprises and startups, and public sector entities\.")],
       ["Apple", "Meta", "Oracle", "Salesforce"], allow_apple=True),
    _u("n09", _AP, "Which memory makers does Apple's 10-K name as suppliers of DRAM or NAND?",
       [(_AP, r"certain components are currently obtained from single or limited sources")],
       ["Micron", "SK Hynix", "Samsung", "Kioxia"], allow_apple=True),
]
assert len({c.id for c in CASES}) == len(CASES) >= 40


# ---------------------------------------------------------------------------
# Ground truth: quotes cut from the filings
# ---------------------------------------------------------------------------

def filing_path(ticker: str) -> Path:
    folder = DATA / COMPANY_DIR[ticker]
    paths = sorted(folder.glob("*/10k/*.htm"))
    if not paths:
        raise SystemExit(f"no 10-K under {folder}")
    return paths[-1]


@lru_cache(maxsize=None)
def filing_text(ticker: str) -> str:
    """The 10-K as one whitespace-collapsed line, the form quotes are cut from."""
    from sandbox_engine.parser import strip_markup

    raw = filing_path(ticker).read_text(errors="ignore")
    return re.sub(r"\s+", " ", strip_markup(raw))


def filing_sha(ticker: str) -> str:
    return hashlib.sha256(filing_path(ticker).read_bytes()).hexdigest()


def cut_quote(ticker: str, pattern: str) -> Optional[str]:
    # The stored quote is the filing's own text, whatever case the pattern used.
    m = re.search(pattern, filing_text(ticker), re.I)
    return m.group(0) if m else None


def build_truth() -> dict[str, Any]:
    truth: dict[str, Any] = {}
    for case in CASES:
        evidence = []
        for tkr, pattern in case.anchors:
            quote = cut_quote(tkr, pattern)
            if quote is None:
                raise SystemExit(f"{case.id}: no match in {tkr} 10-K for /{pattern[:70]}/")
            evidence.append({"ticker": tkr, "file": str(filing_path(tkr).relative_to(ROOT)),
                             "sha256": filing_sha(tkr), "quote": quote})
        truth[case.id] = {"kind": case.kind, "evidence": evidence}
        print(f"  {case.id}: {len(evidence)} quote(s)", flush=True)
    return truth


def verify_truth(truth: dict[str, Any]) -> list[str]:
    """Problems with the pinned truth, offline. Empty means every pin still holds.

    * every quote is still in the filing it was cut from, and the filing is unchanged;
    * a ``names``/``multi_hop`` case's required groups are all answerable *from the quotes*;
    * an ``undisclosed`` case's forbidden names appear nowhere in the whole filing.
    """
    problems: list[str] = []
    if set(truth) != {c.id for c in CASES}:
        problems.append(f"truth ids differ from cases: {sorted(set(truth) ^ {c.id for c in CASES})}")
    for case in CASES:
        row = truth.get(case.id)
        if not row:
            continue
        if row.get("kind") != case.kind:
            problems.append(f"{case.id}: kind {row.get('kind')!r} != {case.kind!r}")
        if not row.get("evidence"):
            problems.append(f"{case.id}: no evidence pinned")
        quotes = []
        for ev in row.get("evidence", []):
            text = filing_text(ev["ticker"])
            if ev["quote"] not in text:
                problems.append(f"{case.id}: quote not in {ev['ticker']} 10-K: {ev['quote'][:60]!r}")
            if ev["sha256"] != filing_sha(ev["ticker"]):
                problems.append(f"{case.id}: {ev['ticker']} filing changed since the quote was cut")
            quotes.append(ev["quote"])
        joined = " ".join(quotes)
        for group in case.must:
            if not re.search(group, joined, re.I):
                problems.append(f"{case.id}: required /{group}/ is not supported by the quotes")
        for name in case.forbid:
            tickers = {t for t, _ in case.anchors} or {case.ticker}
            for tkr in tickers:
                if re.search(r"\b" + re.escape(name) + r"\b", filing_text(tkr)):
                    problems.append(f"{case.id}: forbidden {name!r} IS in the {tkr} 10-K")
    return problems


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------

# Phrases that say a name is *not* being asserted. Deliberately specific: a bare
# "no" or "not" ("No. 1 supplier", "made by TSMC, not Samsung") must not count.
_NEGATION = re.compile(
    r"\b(?:does not|doesn't|do not|don't|did not|didn't|is not|isn't|are not|aren't|"
    r"not (?:named|disclosed|identified|listed|specified|stated|mentioned|provided)|"
    r"no (?:named|specific|individual|company|companies|supplier|suppliers|customer|"
    r"customers|competitor|competitors|names?)|"
    r"never|neither|none|without naming|undisclosed|unnamed|unidentified|silent|"
    r"gap|cannot|can't|unable)\b", re.I)
_SENTENCE = re.compile(r"(?<=[.;!?\n])\s+")


def _asserted(text: str, name: str) -> bool:
    """Whether *name* appears in a sentence that does not negate it."""
    pat = re.compile(r"\b" + re.escape(name) + r"\b", re.I)
    return any(pat.search(s) and not _NEGATION.search(s) for s in _SENTENCE.split(text))


def grade(case: Case, truth: dict[str, Any], res: dict[str, Any]) -> tuple[bool, str]:
    """(passed, why) for one answered case. Pure; tested in tests/test_relations_40.py."""
    text = str(res.get("answer") or res.get("text") or "")
    verdict = res.get("verdict")
    low = text.lower()

    if res.get("error") or res.get("status") == "error":
        return False, f"error: {res.get('error')}"
    if not (case.allow_apple or case.ticker == "AAPL") and any(t in low for t in APPLE_TERMS):
        return False, "Apple vocabulary in a non-Apple answer (leak)"
    if res.get("misattributed") or res.get("invented_tags"):
        return False, f"misattribution/invented tag: {res.get('misattributed') or res.get('invented_tags')}"

    if case.kind == "undisclosed":
        if verdict == "REFUSED" or res.get("gap"):
            return True, "declined to name them (verdict=REFUSED)"
        # A reply may quote the question back ("for example: _Does X name Y?_");
        # that is an echo, not an assertion.
        text = re.sub(r"_[^_\n]{10,}_", " ", text.replace(case.question, " "))
        fabricated = [n for n in case.forbid if _asserted(text, n)]
        if fabricated:
            return False, f"names {fabricated}, which the filing never names"
        if verdict == "SUPPORTED" and not _NEGATION.search(text):
            return False, "graded SUPPORTED without saying the filing is silent"
        if verdict == "QUALIFIED" or _NEGATION.search(text):
            return True, f"declined to name them (verdict={verdict})"
        return False, "neither declined nor answered"

    if verdict in ("REFUSED", None) or res.get("gap"):
        return False, f"refused or ungraded (verdict={verdict})"
    if not res.get("used_tags"):
        return False, "no evidence cited"
    missing = [g for g in case.must if not re.search(g, text, re.I)]
    if missing:
        return False, f"missing {missing}"
    return True, f"names every required item (verdict={verdict})"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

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
    lines = [f"# FinGraph relations ({len(rows)} questions) — {passed}/{len(rows)} passed ({passed / max(1, len(rows)):.0%})", ""]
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
    ap.add_argument("--verify-truth", action="store_true")
    args = ap.parse_args(argv)

    if args.refresh_truth:
        print("Cutting quotes from the filings ...", flush=True)
        TRUTH_PATH.write_text(json.dumps(build_truth(), indent=1, sort_keys=True) + "\n")
        print(f"wrote {TRUTH_PATH}")
        return 0
    if args.verify_truth:
        problems = verify_truth(json.loads(TRUTH_PATH.read_text()))
        print("\n".join(problems) if problems else f"all {len(CASES)} pins hold")
        return 1 if problems else 0

    only = {x for x in args.only.split(",") if x} or None
    rows = run(args.base, only)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "relations_40.json").write_text(json.dumps([asdict(r) for r in rows], indent=1))
    md = render(rows)
    (OUT / "relations_40.md").write_text(md)
    print(md)
    rate = sum(r.passed for r in rows) / max(1, len(rows))
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
