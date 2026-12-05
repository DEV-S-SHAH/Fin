"""Turn XBRL annual series into a cited answer sentence for each operation.

Pure: series in, text and evidence out. No network, no fetching, no model. A
figure that is printed is always cited, and arithmetic is printed with it, so
the grader can re-do the sum from the figures shown (AGENTS.md: ``DERIVED`` =
arithmetic shown).

``render`` raises :class:`Gap` with the reason when the series cannot back the
question, never a guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .fact_ask import FactAsk
from .provenance import DERIVED, EXTERNAL, STATED, Evidence, Source
from .xbrl_metrics import METRICS, Metric

YAHOO_FORM = "Yahoo Finance"
#: Components that may be absent without the total being unknowable: a company
#: with no current debt has no such tag. Said aloud in the answer, taken as zero.
OPTIONAL_COMPONENTS = frozenset({"debt_current", "securities_current", "securities_noncurrent", "long_term_debt"})


class Gap(Exception):
    """The series cannot answer; the message says what is missing.

    ``kind`` is ``no-concept`` when the filer does not tag the figure at all (its
    text may still state it) and ``no-period`` when the figure exists but not for
    the period asked (nothing else can supply it).
    """

    def __init__(self, message: str, kind: str = "no-period"):
        super().__init__(message)
        self.kind = kind


def money(value: float, per_share: bool = False, digits: int = 2) -> str:
    if per_share:
        return f"${value:,.2f}"
    sign = "-" if value < 0 else ""
    v = abs(value)
    # The grader re-does arithmetic from the figures as shown, so a sentence that
    # shows a subtraction prints three decimals (SEC reports in whole millions,
    # which three decimals of a billion holds exactly): 139.510 − 131.819 = 7.691.
    for scale, word in ((1e12, "trillion"), (1e9, "billion"), (1e6, "million")):
        if v >= scale:
            return f"{sign}${v / scale:,.{digits}f} {word}"
    return f"{sign}${v:,.0f}"


def exact(value: float, per_share: bool) -> str:
    return f"${value:,.2f}" if per_share else f"${value:,.0f}"


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def fy_label(fact: Any) -> str:
    return f"fiscal {fact.fy} (year ended {fact.end})"


@dataclass
class Rendered:
    text: str
    evidence: list[Evidence] = field(default_factory=list)
    nodes: list[dict[str, Any]] = field(default_factory=list)
    edges: list[dict[str, Any]] = field(default_factory=list)
    tag_map: dict[str, str] = field(default_factory=dict)


class Ledger:
    """Assigns ``E<n>`` tags to the facts an answer cites, once each, in citing order."""

    def __init__(self, ticker: str, name: str, cik: str):
        self.ticker, self.name, self.cik = ticker, name, str(cik).zfill(10)
        self.evidence: list[Evidence] = []
        self.nodes: list[dict[str, Any]] = [{"id": ticker, "name": name, "type": "Company",
                                             "description": f"SEC registrant, CIK {self.cik}"}]
        self.edges: list[dict[str, Any]] = []
        self.tag_map: dict[str, str] = {}
        self._tags: dict[tuple[str, str], str] = {}
        self._filings: set[str] = set()

    def cite(self, metric: Metric, fact: Any) -> str:
        key = (metric.key, fact.end)
        if key in self._tags:
            return f"[{self._tags[key]}]"
        tag = f"E{len(self._tags) + 1}"
        self._tags[key] = tag
        node_id = f"{self.ticker}:{metric.key}:{fact.end}"
        external = fact.form == YAHOO_FORM
        derived = getattr(fact, "derived", "")
        if derived:
            text = (f"{self.name} {metric.label} of {exact(fact.value, metric.per_share)} "
                    f"({money(fact.value, metric.per_share)}) for {fy_label(fact)}, computed as {derived}; "
                    f"the filing does not report it as a line item.")
        else:
            text = (f"{self.name} reported {metric.label} of {exact(fact.value, metric.per_share)} "
                    f"({money(fact.value, metric.per_share)}; {money(fact.value, metric.per_share, 3)}) "
                    f"for {fy_label(fact)}"
                    + (", according to Yahoo Finance (not an SEC filing)." if external else "."))
        source = Source(
            node_id=node_id, label=f"{self.ticker} {fact.form} fiscal {fact.fy}", form_type=fact.form,
            filing_date=fact.filed, accession=fact.accn,
            section=f"XBRL us-gaap:{fact.tag}" if not derived else "XBRL (computed)",
            period_end=fact.end, fiscal_year=str(fact.fy), fiscal_period="FY",
            ticker=self.ticker, cik=self.cik,
        )
        self.evidence.append(Evidence(
            tag=tag, text=text, source=source,
            provenance=EXTERNAL if external else (DERIVED if derived else STATED),
            kind="Yahoo Finance metric" if external else "Reported metric"))
        self.tag_map[tag] = node_id
        self.nodes.append({"id": node_id, "name": f"{metric.label.title()} FY{fact.fy}", "type": "Metric",
                           "description": text})
        if fact.accn and fact.accn not in self._filings:
            self._filings.add(fact.accn)
            self.nodes.append({"id": fact.accn, "name": f"{self.ticker} {fact.form} FY{fact.fy}", "type": "Filing",
                               "description": f"Filed {fact.filed}, period ended {fact.end}"})
            self.edges.append({"source": self.ticker, "target": fact.accn, "relation": "SUBMITTED", "description": ""})
        self.edges.append({"source": fact.accn or self.ticker, "target": node_id, "relation": "REPORTS_METRIC",
                           "description": ""})
        return f"[{tag}]"

    def finish(self, text: str) -> Rendered:
        return Rendered(text, self.evidence, self.nodes, self.edges, self.tag_map)


def _at(series: Sequence[Any], fy: int) -> Any:
    return next((f for f in series if f.fy == fy), None)


def _via(*facts: Any) -> str:
    return " (third-party data from Yahoo Finance, not an SEC filing)" if any(f.form == YAHOO_FORM for f in facts) else ""


def render(ask: FactAsk, *, name: str, ticker: str, cik: str,
           series: Mapping[str, Sequence[Any]]) -> Rendered:
    """The cited answer for *ask* over ``series[metric key]`` (annual facts, oldest first)."""
    led = Ledger(ticker, name, cik)
    keys = list(ask.metrics)
    ms = [METRICS[k] for k in keys]
    optional = {k for k in keys if k in OPTIONAL_COMPONENTS} if ask.op == "sum" else set()
    required = [k for k in keys if k not in optional]
    for k in required:
        if not series.get(k):
            raise Gap(f"SEC's XBRL data for {name} has no annual {METRICS[k].label}.", "no-concept")
    if not required:   # every component may be absent, but not all of them
        required = [k for k in keys if series.get(k)]
        if not required:
            raise Gap(f"SEC's XBRL data for {name} has no annual {' or '.join(METRICS[k].label for k in keys)}.",
                      "no-concept")

    if ask.op in ("table",):
        return _table(ask, led, ms, series)
    if ask.op == "compare":
        return _compare(ask, led, ms, series)

    primary = [k for k in keys if series.get(k)] if ask.op == "sum" else keys
    fy = ask.fy if ask.fy is not None else min(series[k][-1].fy for k in required)
    picked: dict[str, Any] = {}
    for k in primary:
        match = _at(series[k], fy)
        if match is None:
            if k in optional:
                continue
            have = ", ".join(str(f.fy) for f in series[k][-4:])
            raise Gap(f"{name} has not reported {METRICS[k].label} for fiscal {fy} in a 10-K "
                      f"(latest years on file: {have}).")
        picked[k] = match
    m0, a0 = ms[0], picked[keys[0]] if keys[0] in picked else None

    if ask.op == "value":
        return led.finish(f"{name}'s {m0.label} was {money(a0.value, m0.per_share)} in {fy_label(a0)}"
                          f"{_via(a0)} {led.cite(m0, a0)}.")
    if ask.op == "growth":
        prior = _at(series[keys[0]], fy - 1)
        if prior is None:
            raise Gap(f"{name}'s 10-Ks give no {m0.label} for fiscal {fy - 1}, "
                      f"so the change into fiscal {fy} cannot be computed.")
        if not prior.value:
            raise Gap(f"{name}'s {m0.label} for fiscal {fy - 1} is zero, so a growth rate cannot be formed.")
        change = (a0.value - prior.value) / abs(prior.value)
        m3 = lambda v: money(v, m0.per_share, 3)  # noqa: E731
        return led.finish(
            f"{name}'s {m0.label} {'grew' if change >= 0 else 'fell'} {pct(abs(change))} in {fy_label(a0)}: "
            f"({m3(a0.value)} − {m3(prior.value)}) ÷ {m3(prior.value)} = {pct(change)}{_via(a0, prior)} "
            f"{led.cite(m0, a0)}{led.cite(m0, prior)}.")
    if ask.op == "fcf":
        o, c = picked["ocf"], picked["capex"]
        f = o.value - c.value
        return led.finish(
            f"{name}'s free cash flow was {money(f)} in {fy_label(o)}: operating cash flow "
            f"{money(o.value, digits=3)} − capital expenditures {money(c.value, digits=3)} "
            f"= {money(f, digits=3)}{_via(o, c)} {led.cite(METRICS['ocf'], o)}{led.cite(METRICS['capex'], c)}.")
    if ask.op in ("margin", "ratio"):
        a, b = picked[keys[0]], picked[keys[1]]
        if not b.value:
            raise Gap(f"{name}'s {ms[1].label} for fiscal {fy} is zero, so no ratio can be formed.")
        r = a.value / b.value
        shown = f"{r:.2f}x" if ask.label in ("current ratio", "total liabilities to equity") or " to " in ask.label \
            and ask.op == "ratio" and "tax" not in ask.label else pct(r)
        return led.finish(
            f"{name}'s {ask.label} was {shown} in {fy_label(a)}: {ms[0].label} {money(a.value)} ÷ "
            f"{ms[1].label} {money(b.value)} = {shown} {_via(a, b)} {led.cite(ms[0], a)}{led.cite(ms[1], b)}.")
    if ask.op == "sum":
        return _sum(ask, led, ms, picked, fy, name)
    raise Gap(f"{name}: operation {ask.op!r} is not supported.")


def _sum(ask: FactAsk, led: Ledger, ms: list[Metric], picked: dict[str, Any], fy: int, name: str) -> Rendered:
    any_fact = next(iter(picked.values()))
    total = 0.0
    parts: list[str] = []
    cites = ""
    absent: list[str] = []
    for m, sign in zip(ms, ask.signs or (1,) * len(ms)):
        fact = picked.get(m.key)
        if fact is None:
            absent.append(m.label)
            continue
        total += sign * fact.value
        c = led.cite(m, fact)
        cites += c
        parts.append(f"{'' if not parts and sign > 0 else ('+ ' if sign > 0 else '− ')}{m.label} "
                     f"{money(fact.value, digits=3)} {c}")
    expr = " ".join(parts)
    # A component the filer does not tag is not a reported zero: say so, and leave it out of the sum.
    note = f"; {name} reports no {' or '.join(absent)}, which is left out" if absent else ""
    return led.finish(f"{name}'s {ask.label} was {money(total, digits=3)} at {fy_label(any_fact)}: {expr} "
                      f"= {money(total, digits=3)}{_via(any_fact)} {cites}{note}.")


def _rows(ask: FactAsk, series: Mapping[str, Sequence[Any]], who: str = "", labels: str = "") -> list[int]:
    keys = list(ask.metrics)
    common = set.intersection(*(({f.fy for f in series[k]}) for k in keys))
    if len(ask.fys) >= 2:
        # The years the question named, every one: a year the filer has not reported is said, never left out.
        missing = sorted(y for y in set(ask.fys) if y not in common)
        if missing:
            have = ", ".join(str(y) for y in sorted(common)[-4:])
            raise Gap(f"{who} has not reported {labels} for fiscal {', '.join(map(str, missing))} in a 10-K "
                      f"(latest years on file: {have}).")
        return sorted(set(ask.fys))
    return sorted(common)[-max(ask.years, 2):]


def _table(ask: FactAsk, led: Ledger, ms: list[Metric], series: Mapping[str, Sequence[Any]]) -> Rendered:
    keys = list(ask.metrics)
    years = _rows(ask, series, led.name, " and ".join(m.label for m in ms))
    if len(years) < 2 and len(keys) == 1:
        raise Gap(f"{led.name}'s 10-Ks give {ms[0].label} for fewer than two fiscal years.")
    if not years:
        raise Gap(f"{led.name}'s 10-Ks do not report {' and '.join(m.label for m in ms)} for the same fiscal year.")
    label = ask.label or ms[0].label
    named = [str(y) for y in years]
    span = (f"for fiscal {', '.join(named[:-1])} and {named[-1]}" if len(ask.fys) >= 2
            else f"over the last {len(years)} fiscal years")
    lines = [f"{led.name}'s {label} {span}:"]
    firsts: list[tuple[int, float, str]] = []
    prev: Any = None
    for fy in years:
        facts = [_at(series[k], fy) for k in keys]
        if len(keys) == 1:
            a = facts[0]
            c = led.cite(ms[0], a)
            line = f"fiscal {fy} (year ended {a.end}): {money(a.value, ms[0].per_share)} {c}"
            if prev is not None and prev.value:
                ch = (a.value - prev.value) / abs(prev.value)
                m3 = lambda v: money(v, ms[0].per_share, 3)  # noqa: E731
                line = (f"fiscal {fy} (year ended {a.end}): {money(a.value, ms[0].per_share)}; vs fiscal {prev.fy}: "
                        f"({m3(a.value)} − {m3(prev.value)}) ÷ {m3(prev.value)} = {pct(ch)} "
                        f"{led.cite(ms[0], a)}{led.cite(ms[0], prev)}")
            prev = a
            firsts.append((fy, a.value, c))
        else:
            a, b = facts
            if ask.signs:   # difference, e.g. working capital
                v = a.value * ask.signs[0] + b.value * ask.signs[1]
                c = led.cite(ms[0], a) + led.cite(ms[1], b)
                line = (f"fiscal {fy} (year ended {a.end}): {ms[0].label} {money(a.value, digits=3)} − "
                        f"{ms[1].label} {money(b.value, digits=3)} = {money(v, digits=3)} {c}")
            else:
                if not b.value:
                    continue
                v = a.value / b.value
                shown = pct(v) if "margin" in label or "tax rate" in label else f"{v:.2f}x"
                c = led.cite(ms[0], a) + led.cite(ms[1], b)
                line = (f"fiscal {fy} (year ended {a.end}): {shown} ({ms[0].label} {money(a.value)} ÷ "
                        f"{ms[1].label} {money(b.value)}) {c}")
            firsts.append((fy, v, c))
        lines.append(line + ".")
    if len(firsts) >= 2:
        (f0, v0, c0), (f1, v1, c1) = firsts[0], firsts[-1]
        word = "higher" if v1 > v0 else "lower" if v1 < v0 else "unchanged"
        lines.append(f"The latest year (fiscal {f1}) is {word} than the earliest shown (fiscal {f0}) {c0}{c1}.")
    text = " ".join(lines)
    return led.finish(text)


def _compare(ask: FactAsk, led: Ledger, ms: list[Metric], series: Mapping[str, Sequence[Any]]) -> Rendered:
    keys = list(ask.metrics)
    fy = ask.fy if ask.fy is not None else min(series[k][-1].fy for k in keys)
    parts: list[str] = []
    changes: list[float] = []
    for k, m in zip(keys, ms):
        now, before = _at(series[k], fy), _at(series[k], fy - 1)
        if now is None or before is None or not before.value:
            raise Gap(f"{led.name}'s 10-Ks lack {m.label} for fiscal {fy} and {fy - 1}, so its growth cannot be compared.")
        ch = (now.value - before.value) / abs(before.value)
        changes.append(ch)
        m3 = lambda v: money(v, m.per_share, 3)  # noqa: E731
        parts.append(f"{m.label} {'grew' if ch >= 0 else 'fell'} {pct(abs(ch))} ({m3(now.value)} − {m3(before.value)}) ÷ "
                     f"{m3(before.value)} = {pct(ch)} {led.cite(m, now)}{led.cite(m, before)}")
    verdict = ("so " + (ms[0].label if changes[0] > changes[1] else ms[1].label) + " grew faster"
               if changes[0] != changes[1] else "so they grew at the same rate")
    return led.finish(f"In fiscal {fy}, {parts[0]}, while {parts[1]}; {verdict}.")
