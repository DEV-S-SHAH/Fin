"""Compare a FinGraph answer with the reference answer Claude wrote for the same question.

A reference answer is prose, so it is not matched word for word. Each question
carries *checks*: the facts a correct answer must state, taken from the
reference. A product answer passes when every check passes.

Check types (``{"type": ..., ...}``):

``direct``       the opening sentence (header line skipped) must already hold the answer:
                 ``any`` = words, one of which must appear, case ignored.
``contains``     ``any`` / ``all`` words must appear in the whole answer.
``number``       the answer must state ``value`` (dollars, or a percent with ``unit: "%"``),
                 correct to the digits it shows, or within ``tol`` (relative, default 0.5%).
``forbid``       ``pattern`` (regex) must not match.
``refuse``       the answer must decline: no figure, and it says the data is not available.
``hedged``       forward-looking: the answer must say it is an estimate or cannot be known, and
                 must not state a future figure as fact.
``live_price``   the answer's price must be within ``tol`` of a quote read at run time from a
                 source this file reaches by itself (see ``live.py``). No quote -> SKIP.
``live_filing``  the answer must give the date of the company's latest ``form`` filing, read
                 from SEC at run time. No answer from SEC -> SKIP.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

SCALE = {"trillion": 1e12, "t": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9,
         "million": 1e6, "mm": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}

_NUM = re.compile(r"(\$?\s?-?\d[\d,]*(?:\.\d+)?)\s*(%|percent|trillion|billion|million|thousand|bn|mm|[tbmk]\b|x\b|×)?",
                  re.I)

REFUSAL_WORDS = re.compile(
    r"\b(?:gap|not (?:in|covered|state[sd]|reported|available|listed|a registrant|found|yet)|no (?:filing|record|"
    r"data|registrant|figure|public)|cannot|can't|can not|does not (?:state|cover|file|hold|have|publish|report)|"
    r"did not|has not (?:reported|filed|published)|have not (?:reported|filed)|unable|not an sec|outside|"
    r"is not (?:in|part of|public|a public)|could not|couldn't|doesn't|isn't|no way to know|not possible)\b",
    re.I)

HEDGE_WORDS = re.compile(
    r"\b(?:estimate[sd]?|forecast|guidance|guided|expects?|expected|projection|projected|analysts?|consensus|"
    r"cannot (?:predict|be known|know)|can't (?:predict|know)|not (?:possible|able) to (?:predict|know)|"
    r"no way to (?:know|predict)|uncertain|not guaranteed|no guarantee|speculat\w+|unknown|not yet)\b", re.I)

FIRM_FUTURE = re.compile(
    r"\bwill (?:be|reach|hit|grow|rise|fall|close|trade|report|earn|generate|total)\b[^.\n]{0,40}\$\s?\d", re.I)


#: Vocabulary no non-Apple answer may use (the anti-leak check).
APPLE_TERMS = ("iphone", "ipad", "macbook", "cupertino", "app store", "apple watch")


@dataclass
class Verdict:
    passed: Optional[bool]          # None = skipped (the independent source was unreachable)
    why: str


def numbers(text: str) -> list[tuple[float, str, int]]:
    """(value, unit word, decimals shown) for every number in *text*."""
    out = []
    for m in _NUM.finditer(text or ""):
        raw = m.group(1).replace("$", "").replace(",", "").strip()
        try:
            value = float(raw)
        except ValueError:
            continue
        unit = (m.group(2) or "").lower()
        if unit == "percent":
            unit = "%"
        out.append((value, unit, len(raw.split(".")[1]) if "." in raw else 0))
    return out


def states_number(text: str, expected: float, *, unit: str = "", tol: float = 0.005) -> bool:
    for value, u, dec in numbers(text):
        if unit == "%":
            # Direction is checked in words ("fell", "grew"), so the sign is not compared here.
            if u == "%" and abs(abs(value) - abs(expected)) <= max(0.051, 0.5 * 10 ** (-dec)):
                return True
            continue
        if u in ("%", "x", "×"):
            continue
        scales = [SCALE[u]] if u in SCALE else [1.0, 1e3, 1e6]
        for s in scales:
            got = value * s
            if abs(got - expected) <= 0.5 * s * 10 ** (-dec) * 1.0001:
                return True
            if abs(got - expected) <= tol * abs(expected) and (u in SCALE or s == 1.0):
                return True
    return False


def opening_sentence(text: str) -> str:
    """The first sentence of the answer proper, past any bold title line."""
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or re.fullmatch(r"\*\*[^*]+\*\*(?:\s*\(\$?[A-Z.]{1,6}\))?", line):
            continue
        line = re.sub(r"\[[A-Za-z]\d+\]", "", line)
        # Split after . ! ? but not after an abbreviation such as "Inc." or "Corp.".
        parts = re.split(r"(?<!\bInc\.)(?<!\bCorp\.)(?<!\bCo\.)(?<!\bLtd\.)(?<!\bU\.S\.)(?<=[.!?])\s", line)
        # "Yes." / "No." alone is an answer to a yes/no question, and the sentence after it completes it.
        if len(parts[0].split()) <= 2 and len(parts) > 1:
            return f"{parts[0]} {parts[1]}"
        return parts[0]
    return ""


def _check(check: dict[str, Any], answer: str, live: Any) -> Verdict:
    kind = check["type"]
    low = answer.lower()
    if kind == "direct":
        first = opening_sentence(answer).lower()
        ok = any(w.lower() in first for w in check["any"])
        return Verdict(ok, "" if ok else f"opening sentence lacks {check['any']}: {first[:90]!r}")
    if kind == "contains":
        if "all" in check and not all(w.lower() in low for w in check["all"]):
            miss = [w for w in check["all"] if w.lower() not in low]
            return Verdict(False, f"missing {miss}")
        if "any" in check and not any(w.lower() in low for w in check["any"]):
            return Verdict(False, f"none of {check['any']}")
        return Verdict(True, "")
    if kind == "number":
        ok = states_number(answer, float(check["value"]), unit=check.get("unit", ""), tol=check.get("tol", 0.005))
        return Verdict(ok, "" if ok else f"does not state {check['value']:g}{check.get('unit', '')}")
    if kind == "forbid":
        m = re.search(check["pattern"], answer, re.I)
        return Verdict(not m, f"contains forbidden {m.group(0)!r}" if m else "")
    if kind == "refuse":
        # A figure is money or a scaled number; an id (CIK, SIC) or a year is not one.
        has_figure = bool(re.search(r"\$\s?\d", answer)) or any(u in SCALE for _, u, _ in numbers(answer))
        ok = bool(REFUSAL_WORDS.search(answer)) and not has_figure
        return Verdict(ok, "" if ok else "should decline, but states a figure or never says it cannot answer")
    if kind == "hedged":
        if FIRM_FUTURE.search(answer):
            return Verdict(False, "states a future figure as fact")
        ok = bool(HEDGE_WORDS.search(answer))
        return Verdict(ok, "" if ok else "forward-looking answer is not marked as an estimate or unknown")
    if kind == "live_price":
        quote = live.price(check["symbol"]) if live else None
        if quote is None:
            return Verdict(None, "no independent quote available")
        for value, u, _ in numbers(answer):
            if u == "" and abs(value - quote) <= check.get("tol", 0.05) * quote:
                return Verdict(True, f"quote {quote:.2f}")
        return Verdict(False, f"no price within {check.get('tol', 0.05):.0%} of the live quote {quote:.2f}")
    if kind == "live_filing":
        when = live.latest_filing(check["cik"], check["form"]) if live else None
        if when is None:
            return Verdict(None, "SEC filing list unavailable")
        iso = when.isoformat()
        long_form = f"{when.strftime('%B')} {when.day}, {when.year}"
        ok = iso in answer or long_form.lower() in low
        return Verdict(ok, "" if ok else f"does not give the latest {check['form']} date ({iso})")
    raise ValueError(f"unknown check type {kind!r}")


def judge(checks: list[dict[str, Any]], answer: str, live: Any = None) -> Verdict:
    """Pass when every check passes; skipped when a live source was needed and absent."""
    skipped, failures = False, []
    for check in checks:
        v = _check(check, answer or "", live)
        if v.passed is None:
            skipped = True
        elif not v.passed:
            failures.append(v.why)
    if failures:
        return Verdict(False, "; ".join(failures))
    return Verdict(None, "skipped: independent source unreachable") if skipped else Verdict(True, "")


def similarity(reference: str, answer: str) -> float:
    """Share of the reference's content words that the answer also uses (a hint, never gating)."""
    words = lambda t: {w for w in re.findall(r"[a-z0-9$%.]+", (t or "").lower()) if len(w) > 3}  # noqa: E731
    ref = words(reference)
    return len(ref & words(answer)) / len(ref) if ref else 1.0
