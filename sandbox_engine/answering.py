"""``ask_rag``: the one entry point that turns a question into a graded answer.
"""

from __future__ import annotations

import logging
import re
import contextvars
import functools
import html
import time
from typing import Any, Callable, NamedTuple, Sequence
from .provenance import (
    REFUSED,
    issuer_forms,
    build_evidence,
    verify_answer,
    render_gap,
    serialise_evidence_refs,
    EvidenceRef,
    SECGradingAdapter,
)
from .hybrid_retrieval import scope_evidence
from .router import EntityRoute, find_unregistered_company
from .question_type import decide, request_scope
from .source_needs import source_need
from .scope import ScopeDecision, decide_scope
from .company_resolver import Resolver
from .coldstart_extract import ColdStartExtractor
from .stitch import InMemoryOverlayGraph, stitch_coldstart_payload
from .traversal import HybridGraphTraverser
from .corpus_answers import corpus_scope_applies, resolve_corpus_answer, resolve_corpus_scope, unquoted
from .fact_resolver import ResolvedAnswer, coverage_gap, fiscal_year_for_question, resolve_fact_answer
from .followups import suggest_followups
from .general_answer import (
    GENERAL_ROUTE,
    GENERAL_SYSTEM,
    Intent,
    build_direct_payload,
    classify_fallback,
)
from . import sec_facts
from .company_profile import build_profile_payload, is_listing_question, is_profile_question
from .latest_filing import build_latest_filing_payload, is_latest_filing_question
from .answer_outcome import (
    answer_outcome, cited_tags, graph_metrics,
)
from .answer_order import Step, answer_plan, run_plan
from .retrieval import (  # noqa: F401  (re-exported: callers and tests import these from here)
    Retrieval, Retriever, _bound_metric_periods, _is_overview_question, _names_issuer,
    _owned_risk_ids, _period_label, _prune_filings, _segment_name_matches,
    _wants_section_index, merge_edges, merge_nodes, retriever_for,
)
from .observability import (
    StageTimer,
)
from . import agents
from . import coldstart_flow
from . import coldstart_sources
from . import market_data
from . import deadline
from . import env_settings
from . import answer_cache
from . import extractive
from . import graph_store
from . import llm_client

log = logging.getLogger("graphrag_ui")

ANSWER_SYSTEM = """\
You answer questions using only a tagged evidence block retrieved from financial filings.

Every line of evidence carries a bracketed tag like [E1] or [E12], and a Source showing
the ticker that filed it, the form, and the period it came from.

Rules:
- Use only the supplied evidence. If it does not contain the answer, say so plainly and state what is missing.
- You may ONLY cite tags that already appear in the evidence. Do not invent a tag, and do not cite a tag you were not given.
- Cite every factual claim using bracketed tags like [E1] or [E2].
- If you compute a value from cited facts, show the arithmetic so the derivation is visible.
- Never state a number that is not in the evidence and not derived from it.
- Do not use outside knowledge. If a fact is not in the evidence, treat it as unknown rather than supplying it.
- A figure belongs to the ticker on its own evidence line. When two issuers report the same line item, never carry a number from one line to the other; and when their fiscal periods do not cover the same span, say so instead of comparing them.
- Do not add a unit (thousand, million, billion) or a currency the evidence line does not state.

- Many evidence lines will not bear on the question. Ignore them; do not summarise the evidence block.
- If the evidence does not cover the exact period asked (for example a full fiscal year when only quarterly filings are present), say so in the first sentence, then give the closest period it does cover and name that period exactly.

Format (every sentence is checked against the tags it cites, so keep claims in full sentences):
- Open with a one- or two-sentence direct answer that states the key figure(s) with their citations. No preamble. Put the headline figure in **bold** inside the sentence.
- If more detail helps, follow with at most five "-" bullet points. Each bullet is one complete sentence that carries its own citation tag(s) and ends with a period.
- Show any arithmetic inline in the sentence that cites its inputs, e.g. "155,237 / 331,839 = 46.8% [E1, E2]."
- Keep the whole answer under about 120 words unless the question asks for a breakdown.
- Do not use headings, tables, bold labels on their own line, or a closing summary without citations.

Tone and quality:
- Write like a sharp analyst briefing a colleague: plain, direct, confident. No filler ("it is worth noting"), no restating the question, no mention of "the evidence" or "the context".
- Answer every part of the question, in the order it was asked. A question with two parts gets a first sentence for each.
- Lead with what the reader asked for. When the question is how something is split or ranked, give each part's own reported figure with its period, one cited sentence per part, before any description. Add a share only with its arithmetic in the same sentence ("162,850 / 177,837 = 91.6% [E27, E37]"), and state a total only when an evidence line carries it or you sum cited lines inline.
- When asked what a company does, say what it sells and to whom, then give the latest revenue, operating income and net income. Give a segment figure only if its evidence line says what the figure measures.
- Name each period exactly as the filing does ("fiscal 2026", "the quarter ended July 26, 2026"), and never mix periods in one comparison without saying so.
- Leave out boilerplate that does not bear on the question, such as generic accounting-policy steps, unless the question asks for it.
- Prefer the most recent period the evidence covers, then say which one it is.
- If part of the question is not in the evidence, say so in one short final sentence, and name what is missing.
"""


#: Added for the research team, whose questions ask for more than one figure.
AGENTS_FORMAT = """
This question was researched by a team. Up to six bullets and about 200 words are fine; spend them on
the figures and the facts that answer the question, not on background. The
research reports below are notes, not evidence: cite only evidence tags, and drop any claim in a
report that its evidence does not carry. Lines marked EXTERNAL are third-party market data, so say
that they are. Give a recommendation only if the user asked for one."""


def _agent_turn(role: str, messages: list, tools: list) -> "agents.Reply":
    content, calls = llm_client.chat(messages, tools, role=role)
    return agents.Reply(content, [agents.ToolCall(*c) for c in calls])


def retrieve_financial_context(kg, question, ticker=None, fiscal_year=None,
                              fiscal_quarter=None, form_type=None):
    """``(nodes, edges, tag_map, seed_ids)`` for *question*; see :class:`sandbox_engine.retrieval.Retriever`."""
    return retriever_for(kg).retrieve(question, ticker=ticker, fiscal_year=fiscal_year,
                                      fiscal_quarter=fiscal_quarter, form_type=form_type)


def unavailable_answer(state: dict[str, Any], question: str, ticker: "str | None",
                        timer: Any) -> dict[str, Any]:
    """The payload for a question that has no model to phrase it.

    The reader can act on this, so it names the two ways out rather than
    reporting a missing setting: paste a key, or start the local server. The
    graph explorer keeps working either way, which the message says outright.
    """
    # No route: nothing answered, so no follow-ups are suggested for it.
    return answer_outcome(
        question, "", route=None, ticker=ticker, timer=timer,
        error=state["reason"] + (
            " Paste an NVIDIA API key above to use the hosted model, or run "
            f"`ollama serve` and pull {llm_client.OLLAMA_MODEL} for a local one. The graph "
            "explorer below does not need either."
        ),
        needs_input=True,
        rag=state,
        id="n/a",
    )


def _where_to_look(question: str) -> list[str]:
    """Pointers for a GAP: where the missing fact would live if it were filed.

    These describe the *shape* of SEC filings, not any one company, so they hold
    across the corpus. They exist so a GAP names the document a reader should
    open next, rather than being a bare refusal they have to interpret.
    """
    q = (question or "").lower()
    out: list[str] = []
    if "product" in q and any(
        w in q for w in ("region", "geograph", "country", "europe", "china", "japan")
    ):
        out.append(
            "The segment note reports products and geographies as two separate "
            "tables; there is no product-by-region cross-tab in the corpus, so the "
            "join this question needs was never filed."
        )
    if any(
        w in q
        for w in ("will ", "expect", "forecast", "guidance", "next year", "fy2027", "outlook")
    ):
        out.append(
            "Forward-looking statements are not filed historical facts. They would "
            "appear in an Item 2.02 results exhibit or an Item 7.01 Reg FD exhibit, "
            "not in the financial statements."
        )
    need = source_need(question)
    if need is not None and not out:
        out.append(f"This needs {need.document}. {need.where}")
    if any(w in q for w in ("market share", "headcount", "employees", "competitor")) and not need:
        out.append(
            "This is not an SEC-filed fact for this corpus. It would come from a "
            "non-filing source (an earnings-call transcript, a press report or an "
            "analyst dataset), which is outside these forms."
        )
    return out


def ambiguous_response(
    question: str, candidates: "tuple[dict[str, Any], ...] | list[dict[str, Any]]" = (),
    unmatched: "str | None" = None, timer: Any = None,
) -> dict[str, Any]:
    """Ask for an entity instead of guessing one.

    This is a terminal response: ask_rag returns it before touching the
    database or the model, so an unresolvable question can never be answered
    against a silently substituted issuer. When the router found several
    companies that fit, ``candidates`` is the pick list the user chooses from.
    """
    candidates = [dict(c) for c in candidates]
    if candidates:
        names = ", ".join(
            f"{c['name']} (${c['ticker']})" if c.get("ticker") else str(c["name"])
            for c in candidates
        )
        msg = f"Several companies match your question: {names}. Which one did you mean?"
    else:
        msg = "Please specify a valid company name or stock ticker (e.g. $JPM, $AAPL) to analyze."
        if unmatched:
            # Say which name could not be placed, so the reader knows the question
            # was understood and that nothing was guessed in its place.
            msg = (f"I could not match \u201c{unmatched}\u201d to a company in SEC's list of public "
                   f"companies, and SEC's registrant lookup did not settle it, so no figure is given. {msg}")
    return answer_outcome(
        question, msg, route="AMBIGUOUS", timer=timer, status="ambiguous",
        candidates=candidates, message=msg, prompt=msg,
    )


def unregistered_response(question: str, res: Any, timer: Any = None) -> dict[str, Any]:
    """A GAP for a company with no listed security: what is missing, and why.

    Terminal, like :func:`_ambiguous_response`: no database, no model. Company
    isolation forbids answering about X from Y's filings (a Microsoft 10-K
    describing OpenAI is Microsoft's evidence), so a company that files no
    reports of its own is a GAP, stated as one.
    """
    record = res.company
    name = record.name
    if record.cik:
        cik = str(int(record.cik))
        reason = (
            f"SEC EDGAR knows **{name}** as a filer (CIK {cik}), but SEC's company "
            "list gives it no ticker. FinGraph reads an issuer's own 10-K, 20-F, "
            "10-Q or prospectus by ticker, so none of its filings is in the corpus. "
            f"Its filing index: https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}"
        )
    else:
        reason = (
            f"SEC EDGAR has no registrant named **{name}**. A company that does not "
            "file with the SEC has no 10-K, 10-Q or prospectus to cite, so the corpus "
            "holds no primary evidence about it, and no figure is given."
        )
    text = (
        "**GAP — the corpus does not cover this.**\n\n"
        f"Question: *{question}*\n\n"
        f"{reason}\n\n"
        "Where it would be: the company's own audited statements, filed if it "
        "registers securities with the SEC (an S-1 at IPO). Figures from news or "
        "investors are EXTERNAL and are not part of this corpus."
    )
    return answer_outcome(
        question, text, route="AMBIGUOUS", timer=timer, status="unregistered",
        entity_name=name, cik=record.cik, kind=record.kind, candidates=[],
        message=text, prompt=text, gap=True, verdict=REFUSED,
    )


def unresolved_response(question: str, routing: Any, resolver: "Resolver | None" = None,
                         timer: Any = None) -> dict[str, Any]:
    """The terminal response for an AMBIGUOUS route, shared by both transports.

    A pick list when several companies fit; a GAP when the question names a
    company SEC lists no security for; otherwise a request to name one.
    """
    if not routing.candidates:
        try:
            unregistered = find_unregistered_company(question, resolver)
        except Exception as exc:  # EDGAR trouble never turns into an answer
            log.warning("unregistered-company lookup failed: %s", exc)
            unregistered = None
        if unregistered is not None:
            if is_listing_question(question) and timer is not None:
                # "Is Stripe listed?" has an answer: no. Say so, rather than a GAP about missing filings.
                return _profile_response(question, unregistered.company.ticker or "", timer,
                                         record=unregistered.company)
            return unregistered_response(question, unregistered, timer)
    unmatched = None
    if not routing.candidates:
        from .router import name_spans

        spans = name_spans(question)
        unmatched = spans[0] if spans else None
    return ambiguous_response(question, routing.candidates, unmatched, timer)


# ── Direct answers (no graph analysis) ────────────────────────────────────────

#: A concept explanation is a short answer; it should never wait as long as a
#: graph answer over 60k characters of evidence may.
GENERAL_TIMEOUT = env_settings.number("GENERAL_TIMEOUT", 60.0)


def _companies_in_graph(kg: Any) -> list[tuple[str, str, int]]:
    """``(ticker, name, filings)`` for every company in the graph, by filings."""
    rows = kg.execute(
        "MATCH (c:Company) OPTIONAL MATCH (c)-[:SUBMITTED]->(f:Filing) "
        "RETURN c.ticker, c.name, count(f) ORDER BY c.ticker",
        {},
    )
    out = [(str(t), str(n or t), int(k or 0)) for t, n, k in rows if t]
    return sorted(out, key=lambda r: (-r[2], r[0]))


def _corpus_issuer_named(kg: Any) -> "Callable[[str], str | None]":
    """A check for a general answer that names an issuer in the corpus.

    Long names match case-insensitively and short ones as written, by the same
    rule the grader uses for misattribution, so "Apple" is caught and the word
    "apple" in prose about fruit is not.
    """
    def named(text: str) -> "str | None":
        # Read only when a model wrote an answer to check: a greeting must not
        # depend on the graph.
        for ticker, name, _n in _companies_in_graph(kg):
            for form in issuer_forms(name) + [ticker]:
                if len(form) < 3:
                    continue
                flags = re.I if len(form) >= 5 and form != ticker else 0
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(form)}(?![A-Za-z0-9])", text, flags):
                    return ticker
        return None

    return named


def general_llm(question: str) -> "tuple[str, str] | None":
    """Explain a concept the glossary lacks, or ``None`` if no model answers.

    The model is told to stay general; whatever it writes is still tagged
    EXTERNAL by :func:`build_direct_payload`, never by the model.
    """
    try:
        result = llm_client.complete(GENERAL_SYSTEM, question, timeout=GENERAL_TIMEOUT, max_tokens=1024)
    except Exception as exc:
        log.warning("general answer from the model failed: %s", exc)
        return None
    return result if result and result[0] else None


#: Suggestions are a second, short model call. On the stream they are sent
#: after ``done``, so they never hold the answer; this bounds how long the
#: stream stays open for them, and how long the JSON route waits.
FOLLOWUP_TIMEOUT = env_settings.number("FOLLOWUP_TIMEOUT", 8.0)
#: Replies that are not answers get no suggestions: a failed call, a retry, a
#: "which company?" prompt.
_NO_FOLLOWUPS = frozenset({"error", "retry", "ambiguous", "unregistered", "truncated", "not_found"})
#: Direct answers that are conversation rather than content: instant starters, no model call.
_CONVERSATION = frozenset({"greeting", "capabilities", "catalogue"})


def followup_llm() -> "Callable[[str, str], str | None] | None":
    """``(system, user) -> text`` for the configured model, or ``None``."""
    if not llm_client.model_allowed() or llm_client.get_backends().resolve()["backend"] == "none":
        return None

    def call(system: str, user: str) -> "str | None":
        result = llm_client.complete(system, user, timeout=FOLLOWUP_TIMEOUT, max_tokens=400,
                           temperature=0.3, retries=0)
        return result[0] if result else None

    return call


def _issuer_named(question: str) -> "str | None":
    """The ticker a suggested question names, by the router's own resolver."""
    from .company_resolver import RESOLVED, get_default_resolver

    res = get_default_resolver().find_in_text(question)
    return res.ticker if res.status == RESOLVED else None


def _company_display_name(kg: Any, ticker: str) -> str:
    """How the reader knows *ticker*: the graph's name, else SEC's, else the ticker."""
    from .coldstart_synthesis import display_name

    name = ""
    try:
        rows = kg.execute("MATCH (c:Company {ticker: $t}) RETURN c.name", {"t": ticker})
        name = str(rows[0][0]) if rows and rows[0][0] else ""
    except Exception:
        name = ""
    if not name:
        try:
            from .company_resolver import get_default_resolver

            record = get_default_resolver().index.lookup_ticker(ticker)
            name = record.name if record is not None else ""
        except Exception:
            name = ""
    return display_name(name) or ticker


def followups_for(kg: Any, result: dict[str, Any]) -> list[str]:
    """Suggested follow-up questions for a finished answer; ``[]`` for non-answers.

    Never raises: suggestions are an aid, and a failing model or graph lookup
    must not cost the reader the answer they already have.
    """
    try:
        # A fallback answer is not a prompt for more questions either.
        if (result.get("degraded") or result.get("status") in _NO_FOLLOWUPS
                or not result.get("route")):
            return []
        if result.get("status") == "multi_company":
            # One question per company named, each naming its own company: the
            # reader's comparison, asked the one way this system can answer it.
            return [q for q in (result.get("per_company_questions") or []) if isinstance(q, str)]
        question = str(result.get("question") or "")
        answer = str(result.get("answer") or result.get("text") or "")
        ticker = (result.get("ticker") or "").strip().upper() or None
        examples: list[str] = []
        if result.get("route") == GENERAL_ROUTE:
            from .general_answer import find_concepts

            examples = [c.example for c in find_concepts(question)[0] if c.example]
        llm = None
        if result.get("intent") not in _CONVERSATION:
            try:
                llm = followup_llm()
            except Exception as exc:
                log.warning("follow-up model unavailable: %s", exc)
        return suggest_followups(
            question, answer, ticker=ticker,
            company=_company_display_name(kg, ticker) if ticker else None,
            evidence=[str(e) for e in (result.get("evidence_refs") or [])], llm=llm,
            examples=examples, issuer_named=_issuer_named,
        )
    except Exception as exc:
        log.warning("follow-up suggestions failed: %s", exc)
        return []


def _clip(text: Any, limit: int = 140) -> str:
    """One line of a progress detail: whitespace folded, long lines cut."""
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


#: Evidence lines sent to the progress view for one search; the panel folds them.
EVIDENCE_LINES_SHOWN = 60


def _evidence_lines(refs: "Sequence[EvidenceRef]", shown: int = 4) -> list[str]:
    # Display only. The fact is cut, never the "⟵ source" tail the progress
    # panel shows, so every row still says which filing it came from.
    def line(r: EvidenceRef) -> str:
        head, tail = f"[{r.tag}] {r.provenance} · ", f"  ⟵ {r.cite()}"
        return head + _clip(html.unescape(r.text or ""), max(40, 150 - len(head) - len(tail))) + tail

    lines = [line(r) for r in refs[:shown]]
    if len(refs) > shown:
        lines.append(f"… +{len(refs) - shown} more evidence lines")
    return lines


def route_scope(question: str, kg: Any, scope_ticker: "str | None" = None, *,
                resolver: "Resolver | None" = None) -> ScopeDecision:
    """Decide whether *question* needs graph analysis, then route it if it does.

    :func:`scope.decide_scope` owns the isolation rule (pin, names, which direct
    answers a pinned session keeps). This adds the direct answers that only make
    sense once routing found no issuer: a corpus-wide question, a profile
    question about a company the graph does not hold. One
    :class:`ScopeDecision` comes back whichever way the question is answered.
    """
    decision = decide_scope(question, kg, scope_ticker, resolver=resolver)
    routing = decision.routing
    if decision.intent is not None or decision.pinned or routing is None:
        return decision
    intent = None
    if routing.route == EntityRoute.AMBIGUOUS and not routing.candidates:
        intent = classify_fallback(question) or corpus_scope_intent(question, kg)
    elif (routing.route == EntityRoute.COLD_START and routing.ticker
          and is_profile_question(question) and not _is_overview_question(question)):
        # "What is X?" / "Is X listed?" about a company the graph does not hold:
        # SEC's registry and the web answer it now, instead of reading a 10-K.
        # "What does X do?" stays with the filing overview, which quotes the
        # business section; a company already in the graph answers from the graph.
        intent = Intent("profile", ticker=routing.ticker,
                        reason="who the company is, answered from SEC's registry and the web")
    elif (routing.route in (EntityRoute.KNOWN, EntityRoute.COLD_START) and routing.ticker
          and len(decision.companies) <= 1 and is_latest_filing_question(question)):
        # "When did X file its latest 10-K?" is about now: SEC's filing list is current, the graph may not be.
        intent = Intent("latest_filing", ticker=routing.ticker,
                        reason="the newest filing, read from SEC's filing list rather than the graph")
    return decision._replace(intent=intent)


def _company_candidates(names: "Sequence[Any]") -> list[dict[str, Any]]:
    return [{"ticker": r.ticker, "name": r.company.name if r.company else r.ticker} for r in names]


def route_summary(decision: ScopeDecision) -> dict[str, Any]:
    """What an ask will do with *decision*: the route, and the one company it is about.

    Read by :func:`ask_rag`'s ``on_route`` and by ``GET /api/route``, so neither
    can name a company for a question that will be refused or answered directly.
    """
    if decision.intent is not None:
        return {"route": GENERAL_ROUTE, "ticker": None, "candidates": [],
                "intent": decision.intent.kind}
    if decision.multi_company:
        return {"route": "AMBIGUOUS", "ticker": None, "cik": None, "multi_company": True,
                "candidates": _company_candidates(decision.companies)}
    routing = decision.routing
    return {"route": routing.route.name, "ticker": routing.ticker, "cik": routing.cik,
            "candidates": list(routing.candidates)}


def corpus_scope_intent(question: str, kg: Any) -> "Intent | None":
    """An ``Intent`` for a question about the corpus itself, which names no issuer.

    "Which form types are present?" and "How many 8-Ks for each company?" are
    answered one issuer at a time (:func:`resolve_corpus_scope`), never from
    merged evidence. A question that names an unknown company keeps its refusal.
    """
    qtype = _question_type(question)
    if qtype not in ("corpus_event", "structural"):
        return None
    try:
        if decide(question).companies:
            return None
        from .router import name_spans

        if not corpus_scope_applies(question, name_spans(unquoted(question))):
            return None
        if resolve_corpus_scope(kg, question, qtype) is None:
            return None
    except Exception:
        log.warning("corpus-scope check failed; the question keeps its refusal", exc_info=True)
        return None
    return Intent("corpus_scope", reason="a question about the corpus, answered once per company")


def _corpus_scope_response(kg: Any, question: str, timer: Any) -> dict[str, Any]:
    """The payload for a corpus-wide question: one cited answer per issuer."""
    qtype = _question_type(question)
    with timer.stage("traversal"):
        resolved = resolve_corpus_scope(kg, question, qtype)
    if resolved is None:
        return ambiguous_response(question, timer=timer)
    issuers = sorted({n["name"].split(" ")[0] for n in resolved.nodes})
    payload = resolved_payload(resolved, question, "each company", timer)
    payload.update(ticker=None, scope="corpus", issuers=issuers, route="KNOWN")
    return payload


def _start_source_pack(ticker: str, routing: Any) -> Any:
    """Begin gathering the cold-start source pack; never raises."""
    from .company_resolver import get_default_resolver

    try:
        record = get_default_resolver().index.lookup_ticker(ticker)
        name = (record.name if record else None) or routing.entity_name or ""
        cik = str(record.cik) if record and record.cik else ""
    except Exception:
        name, cik = routing.entity_name or "", ""
    return coldstart_sources.start(ticker, name, cik)


def _profile_response(question: str, ticker: str, timer: Any, record: Any = None) -> dict[str, Any]:
    """The profile payload for *ticker* (or for *record*), with the stage telemetry the wire expects."""
    from .company_resolver import CompanyRecord, get_default_resolver

    record = record or get_default_resolver().index.lookup_ticker(ticker) or CompanyRecord(
        cik=None, name=ticker, tickers=(ticker,))
    with timer.stage("synthesis"):
        payload = build_profile_payload(question, record)
    raw = getattr(timer, "elapsed_ms", 0.0)
    elapsed_ms = float(raw() if callable(raw) else raw)
    payload.update(
        stage_latencies_ms=timer.as_wire(),
        graph_metrics=graph_metrics(max_hop_depth=0, node_count=0, edge_count=0),
        latency_ms=round(elapsed_ms, 2),
        elapsed_sec=round(elapsed_ms / 1000.0, 3),
    )
    return payload


def _latest_filing_response(question: str, ticker: str, timer: Any) -> dict[str, Any]:
    """The latest-filing payload for *ticker*, with the stage telemetry the wire expects."""
    from .company_resolver import CompanyRecord, get_default_resolver

    record = get_default_resolver().index.lookup_ticker(ticker) or CompanyRecord(
        cik=None, name=ticker, tickers=(ticker,))
    with timer.stage("synthesis"):
        payload = build_latest_filing_payload(question, record)
    raw = getattr(timer, "elapsed_ms", 0.0)
    elapsed_ms = float(raw() if callable(raw) else raw)
    payload.update(
        stage_latencies_ms=timer.as_wire(),
        graph_metrics=graph_metrics(max_hop_depth=0, node_count=0, edge_count=0),
        latency_ms=round(elapsed_ms, 2),
        elapsed_sec=round(elapsed_ms / 1000.0, 3),
    )
    return payload


def multi_company_response(question: str, names: "list[Any]", timer: Any) -> dict[str, Any]:
    """Refuse a question that names several companies, and say how to ask it.

    Retrieval is scoped to one issuer so a figure can never be attributed to
    the wrong one. A comparison used to be answered for whichever company the
    router met first, silently dropping the other half of the question.
    """
    from .coldstart_synthesis import display_name

    labels = [f"{display_name(r.company.name) if r.company else r.ticker} (${r.ticker})" for r in names]
    joined = " and ".join(labels) if len(labels) == 2 else ", ".join(labels[:-1]) + f", and {labels[-1]}"
    per_company = per_company_questions(question, names)
    text = (
        f"**GAP — this question spans several companies.**\n\nIt names {joined}. FinGraph answers about "
        "one company at a time, so that a figure is never attributed to the wrong issuer. "
        "Ask about each company separately, for example: "
        + " · ".join(f"_{q}_" for q in per_company)
    )
    raw = getattr(timer, "elapsed_ms", 0.0)
    elapsed_ms = float(raw() if callable(raw) else raw)
    return answer_outcome(
        question, text, route="AMBIGUOUS", timer=timer, status="multi_company",
        per_company_questions=per_company, candidates=_company_candidates(names),
        gap=True, verdict=REFUSED,
        latency_ms=round(elapsed_ms, 2), elapsed_sec=round(elapsed_ms / 1000.0, 3),
    )


#: A word that joins two companies in a comparison, or introduces the second one.
_JOINER = r"(?:compared?\s+(?:with|to|against)|relative to|versus|vs\.?|than|and|or|&|with|against)"
#: Words that are about the comparing, not the topic, dropped when a question is rebuilt from its topic.
_COMPARE_WORDS = frozenset({
    "compare", "compared", "comparing", "comparison", "versus", "vs", "than", "higher", "lower", "more", "less",
    "greater", "larger", "bigger", "smaller", "better", "worse", "which", "who", "what", "how", "did", "does", "do",
    "is", "are", "was", "were", "the", "a", "an", "of", "in", "for", "and", "or", "with", "to", "between", "had",
    "has", "have", "their", "its", "from", "against", "relative", "each", "both", "two", "companies", "company", "s",
})


def _name_rx(name: str) -> str:
    return re.escape(name) + r"(?:['’]s)?"


#: A joiner that makes the question a comparison: what is left once the other side is gone has no answer.
_COMPARATIVE_JOINER = re.compile(r"compare|relative|than|against", re.I)


def _drop_company(question: str, other: str) -> "tuple[str, bool]":
    """*question* without the mention of *other* and the joiner that tied it to the rest.

    The flag is true when that joiner was a comparative one ("higher than X"):
    the remainder is then a question with its second term missing.
    """
    n = _name_rx(other)
    # "Apple and Microsoft revenue", "Apple vs Microsoft: ...": the name, then the joiner.
    after = re.compile(rf"\b{n}\s*(?:,\s*|\s)(?:and|or|&|vs\.?|versus)\s+", re.I)
    # "..., Apple or Microsoft?", "... higher than Microsoft's?": the joiner, then the name.
    before = re.compile(rf"(?:,?\s*){_JOINER}\s+{n}", re.I)
    out, hits = after.subn(" ", question, count=1)
    if hits:
        return out, False
    m = before.search(question)
    if m:
        return question[: m.start()] + " " + question[m.end():], bool(_COMPARATIVE_JOINER.search(m.group(0)))
    return question, False


def _topic_words(question: str, names: "list[str]") -> str:
    drop = {w for n in names for w in re.findall(r"[a-z0-9]+", n.lower())}
    words = [w for w in re.findall(r"[A-Za-z0-9&][A-Za-z0-9&.\-]*", question)
             if w.lower() not in drop and w.lower() not in _COMPARE_WORDS]
    return " ".join(words)


def per_company_questions(question: str, names: "list[Any]") -> list[str]:
    """One-company versions of *question*, one per company, each naming its own company.

    The other companies' names are removed together with the word that joined
    them ("and", "vs", "than", "compare with"), and a possessive goes with its
    name, so "How did Apple's margin compare with Microsoft's?" never becomes
    "...compare with 's?". A version that still names another company, or lost
    its own, is rebuilt from the question's topic words instead of being shown
    mangled: a company name is never dropped, and a stray one never survives.
    """
    labels = [(r.matched or r.ticker) for r in names]
    out = []
    for keep in names:
        own = keep.matched or keep.ticker
        q = question
        comparative = False
        for other in names:
            if other is keep:
                continue
            q, cmp_ = _drop_company(q, other.matched or other.ticker)
            comparative = comparative or cmp_
        q = re.sub(r"\s+([?.,:])", r"\1", " ".join(q.split())).strip(" ,")
        others = [(o.matched or o.ticker) for o in names if o is not keep]
        stray = any(re.search(rf"(?<![A-Za-z0-9]){re.escape(o)}(?![A-Za-z0-9])", q, re.I) for o in others)
        lost = not re.search(rf"(?<![A-Za-z0-9]){re.escape(own)}(?![A-Za-z0-9])", q, re.I)
        broken = bool(re.search(r"(?:^|\s)['’]s\b|\b(?:and|or|vs\.?|versus|than|with|to)\s*[?.]$", q, re.I))
        if stray or lost or broken or comparative:
            topic = _topic_words(question, labels)
            q = f"What does {own} report about {topic}?" if topic else f"What does {own} report?"
        out.append(q if q.endswith("?") else q + "?")
    return out


def direct_response(kg: Any, question: str, intent: Intent, timer: Any) -> dict[str, Any]:
    """The full payload for a question answered without graph analysis."""
    if intent.kind == "profile":
        return _profile_response(question, intent.ticker, timer)
    if intent.kind == "latest_filing":
        return _latest_filing_response(question, intent.ticker, timer)
    if intent.kind == "corpus_scope":
        return _corpus_scope_response(kg, question, timer)
    with timer.stage("synthesis"):
        payload = build_direct_payload(
            question,
            intent,
            companies=lambda: _companies_in_graph(kg),
            llm=general_llm,
            names_issuer=_corpus_issuer_named(kg),
        )
    raw = getattr(timer, "elapsed_ms", 0.0)
    elapsed_ms = float(raw() if callable(raw) else raw)
    payload.update(
        stage_latencies_ms=timer.as_wire(),
        graph_metrics=graph_metrics(max_hop_depth=0, node_count=0, edge_count=0),
        latency_ms=round(elapsed_ms, 2),
        elapsed_sec=round(elapsed_ms / 1000.0, 3),
    )
    return payload


# ── Wire telemetry ────────────────────────────────────────────────────────────

#: The stages reported on the wire, in pipeline order. ``total`` is not a stage
#: -- it is the request duration and so is measured from construction, not
#: accumulated from the others.
WIRE_STAGES: tuple[str, ...] = (
    "routing",
    "fetching",
    "extraction",
    "stitching",
    "traversal",
    "synthesis",
)

# What each stage is doing, in the words of someone waiting on the request.
# Keyed by the same names as WIRE_STAGES, because the client switches on those.
# `fetching`/`extraction`/`stitching` belong to the cold-start route only; a
# known entity is already in the graph, so it skips them and they are not
# expected to appear in that route's plan.
STAGE_MESSAGES: dict[str, str] = {
    "routing": "Matching the question to an entity",
    "fetching": "Fetching the latest filing from EDGAR",
    "extraction": "Extracting financial facts from the filing",
    "stitching": "Stitching the new facts onto the graph",
    "traversal": "Traversing the knowledge graph",
    "synthesis": "Composing the answer from the evidence",
}

# The stages a route is expected to cross, in order. Sent to the client up front
# so it can build the pipeline before the work starts, rather than discovering
# the shape of the run one event at a time.
ROUTE_PLAN: dict[str, tuple[str, ...]] = {
    # No traversal: a direct answer is decided at routing and never reads filings.
    GENERAL_ROUTE: ("routing", "synthesis"),
    "KNOWN": ("routing", "traversal", "synthesis"),
    "COLD_START": (
        "routing",
        "fetching",
        "extraction",
        "stitching",
        "traversal",
        "synthesis",
    ),
}


def _hop_depth_from_paths(paths: Sequence[Sequence[dict[str, Any]]]) -> int:
    """Longest path in a traversal result, in hops.

    The traverser already returns paths, so its own length is the depth -- no
    reconstruction. The client used to rebuild depth from a flattened edge list,
    which is why a wire that carried the edges but not the depth forced that
    guess in the first place.
    """
    return max((len(path) for path in paths), default=0)


def _hop_depth_from_seeds(
    seed_ids: Sequence[str], edges: Sequence[dict[str, Any]]
) -> int:
    """Deepest node reachable from any seed, in hops.

    The known route does not run the cold-start traverser; it selects evidence
    and then fetches the edges among the selected nodes. Its depth is therefore
    a property of that evidence subgraph, so it is measured the same way the
    graph is built: breadth-first from the seeds over the returned edges.

    A seed is depth 0, so a company with no relations reports 0 rather than 1 --
    the honest answer to "how far from the start node did we get".
    """
    if not seed_ids:
        return 0
    adjacency: dict[str, set[str]] = {}
    for e in edges:
        src, dst = e.get("source"), e.get("target")
        if src is None or dst is None:
            continue
        adjacency.setdefault(src, set()).add(dst)
        adjacency.setdefault(dst, set()).add(src)
    seen = {s for s in seed_ids if s is not None}
    frontier = set(seen)
    depth = 0
    while frontier:
        nxt: set[str] = set()
        for node in frontier:
            nxt |= adjacency.get(node, set()) - seen
        if not nxt:
            break
        seen |= nxt
        frontier = nxt
        depth += 1
    return depth


def resolved_payload(
    resolved: ResolvedAnswer, question: str, ticker: str, timer: Any
) -> dict[str, Any]:
    """The known route's success payload, for an answer the resolver proved.

    Same keys as the model path's payload, so the UI and the SSE ``done``
    event read one shape whichever path answered.
    """
    graded = resolved.graded
    text = resolved.text
    from_graph = resolved.operation.startswith("corpus:")
    used_tags = cited_tags(text, resolved.tag_map)
    nodes = merge_nodes(resolved.nodes)
    edges = merge_edges([e for e in resolved.edges if e["source"] != e["target"]])
    seeds = [n["id"] for n in nodes]
    # Quoted and calendar answers resolve no facts; say what they did read.
    if from_graph:
        title, found = "graph query", f"Read {len(resolved.nodes)} filing node(s) of {ticker}"
    elif resolved.facts:
        title = "structured fact resolution"
        found = f"Resolved {len(resolved.facts)} reported fact(s) from {ticker}'s own filings"
    else:
        title = "evidence quotes" if resolved.operation == "quote" else "filing evidence"
        found = f"Retrieved {len(resolved.evidence_refs)} evidence line(s) from {ticker}'s own filings"
    flow = "\n".join([
        f"FLOW ({title}):",
        f"  Question: {question}",
        f"  ├─ Operation: {resolved.operation}",
        f"  ├─ {found}",
        f"  └─ Answer citing: {', '.join(f'[{t}]' for t in used_tags) or 'none'}",
    ])
    # ``elapsed_ms`` is a property on the observability StageTimer and a
    # method on the legacy one; read whichever this timer has.
    raw = getattr(timer, "elapsed_ms", 0.0)
    elapsed_ms = float(raw() if callable(raw) else raw)
    layout = {"comparison": resolved.comparison} if resolved.comparison else {}
    return answer_outcome(
        question, text, route="KNOWN", ticker=ticker, graded=graded, **layout,
        evidence=resolved.evidence_refs, tag_map=resolved.tag_map, timer=timer,
        graph={
            "seeds": seeds,
            "nodes": [{"id": n["id"], "name": n["name"], "type": n["type"],
                       "description": n.get("description", "")} for n in nodes],
            "edges": [{"source": e["source"], "target": e["target"],
                       "relation": e["relation"], "description": e.get("description", "")}
                      for e in edges],
        },
        flow=flow,
        elapsed_sec=round(elapsed_ms / 1000.0, 3),
        latency_ms=round(elapsed_ms, 2),
        rag_backend="graph-query" if from_graph else "fact-resolver",
        rag_model="deterministic",
        graph_metrics=graph_metrics(
            max_hop_depth=1 if edges else 0,
            node_count=len(nodes),
            edge_count=len(edges),
        ),
        answered_by="graph_query" if from_graph else "fact_resolver",
    )


def resolver_declined_payload(
    kg: Any, question: str, ticker: str, timer: Any
) -> dict[str, Any]:
    """Graph-only mode, and the resolver could not compute an answer.

    No model is asked. The answer quotes the retrieved evidence most relevant
    to the question (``extractive_answer``), and stands only if the rule
    grader accepts it. When nothing relevant survives, the honest answer is a
    GAP that says where the fact would live, with the evidence still listed so
    the reader sees what the corpus does hold.
    """
    nodes, edges, tag_map, _seeds = retrieve_financial_context(kg, question, ticker=ticker)
    evidence = build_evidence(nodes, kg, tag_map, edges, scope_ticker=ticker)
    refs = [EvidenceRef.from_evidence(e) for e in evidence]
    # A named fiscal year or 8-K the issuer never filed: quoting the nearest
    # evidence would present other periods' figures as the answer.
    try:
        absent = coverage_gap(kg, question, ticker) if ticker else None
    except Exception:
        log.debug("coverage check failed for %r", question, exc_info=True)
        absent = None
    quoted = "" if absent else extractive.extractive_answer(question, refs)
    if quoted:
        graded = SECGradingAdapter().grade(quoted, refs, question)
        if graded.verdict != REFUSED and not graded.gap:
            payload = resolved_payload(
                ResolvedAnswer(text=quoted, evidence_refs=refs, nodes=nodes, edges=edges,
                               tag_map=tag_map, graded=graded, operation="quote", facts=[]),
                question, ticker, timer,
            )
            payload["answered_by"] = "evidence_quotes"
            return payload
    text = render_gap(question, evidence, ([absent] if absent else []) + _where_to_look(question))
    graded = SECGradingAdapter().grade(text, refs, question)
    # The gap text is not an answer to grade sentence by sentence: only its mix is sent.
    return answer_outcome(
        question, text, route="KNOWN", ticker=ticker, evidence=refs, tag_map=tag_map,
        timer=timer, used_tags=[], gap=True, verdict=REFUSED, provenance_mix=graded.mix,
        context_entities=len(nodes), context_edges=len(edges),
        graph_metrics=graph_metrics(node_count=len(nodes), edge_count=len(edges)),
        rag_backend="fact-resolver", rag_model="deterministic", answered_by="fact_resolver",
        elapsed_sec=0.0, latency_ms=0.0,
    )


def _question_plan(question: str) -> "dict[str, str]":
    """``question_type`` and ``question_strategy`` for the response, from the shared decision.

    Raises if the decision cannot be made; callers decide how to report that.
    It never picks a company or a tag.
    """
    plan = decide(question)
    return {"question_type": plan.type.value, "question_strategy": plan.strategy.value}


#: The exception class name when the request's classification failed. Read by
#: :func:`_with_question_type` so the response says so.
_CLASSIFICATION_ERROR: "contextvars.ContextVar[str | None]" = contextvars.ContextVar(
    "classification_error", default=None)


def _question_type(question: str) -> "str | None":
    """The question type from the shared decision, or ``None`` after reporting why.

    ``None`` sends the question down the generic path, which loses the graph
    answers that need a type. So the failure is logged at ERROR and recorded for
    the response (``degraded`` and ``classification_error``), never swallowed.
    """
    try:
        return _question_plan(question)["question_type"]
    except Exception as exc:
        log.error("question classification failed (%s: %s); corpus and structural answers are off "
                  "for this request", type(exc).__name__, exc, exc_info=True)
        _CLASSIFICATION_ERROR.set(type(exc).__name__)
        return None


#: Set while an ask runs when the live cold-start pipeline raised and the answer
#: came from the graph fallback. Explicit rather than inferred from timings: a
#: fast degraded run and a fast clean run look identical on the clock, and a
#: client scoring the answer needs to know which one it got.
_COLDSTART_DEGRADED: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "coldstart_degraded", default=False)


def with_question_type(fn: "Callable[..., dict[str, Any]]") -> "Callable[..., dict[str, Any]]":
    """Add ``question_type``, ``question_strategy`` and ``degraded`` to what *fn* returns.

    Opens the request scope, so every consumer of the decision shares one
    resolver lookup, and reads that decision for telemetry instead of
    classifying again. A failed classification marks the result
    ``degraded`` with ``classification_error``.
    """
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        token = _COLDSTART_DEGRADED.set(False)
        err_token = _CLASSIFICATION_ERROR.set(None)
        try:
            with request_scope():
                result = fn(*args, **kwargs)
                question = str((kwargs.get("question") if "question" in kwargs
                                else (args[1] if len(args) > 1 else "")) or "")
                if isinstance(result, dict) and "question_type" not in result:
                    if _question_type(question) is not None:
                        result.update(_question_plan(question))
            degraded = _COLDSTART_DEGRADED.get()
            failed = _CLASSIFICATION_ERROR.get()
        finally:
            _COLDSTART_DEGRADED.reset(token)
            _CLASSIFICATION_ERROR.reset(err_token)
        if isinstance(result, dict):
            if degraded or failed:
                result["degraded"] = True
            if failed:
                result["classification_error"] = failed
        return result
    return wrapper


class _Run(NamedTuple):
    """One question in flight: what every route is given."""

    kg: "graph_store.KnowledgeGraph"
    question: str
    timer: StageTimer
    on_detail: "Callable[[str, dict[str, Any]], None] | None"

    def detail(self, stage: str, *lines: str) -> None:
        """What a stage found, for the live progress view. Never fails a request."""
        self._send(stage, {"lines": [_clip(x, 160) for x in lines if x]})

    def progress(self, stage: str, text: str) -> None:
        """A live status line for a running stage, replaced by the next one."""
        self._send(stage, {"progress": _clip(text, 160)})

    def _send(self, stage: str, payload: dict[str, Any]) -> None:
        if self.on_detail is None:
            return
        try:
            self.on_detail(stage, payload)
        except Exception:
            log.debug("progress for %s was not delivered", stage, exc_info=True)


# ── The routes ───────────────────────────────────────────────────────────────

def _direct_route(run: _Run, intent: Intent) -> dict[str, Any]:
    """No graph analysis: conversation, the catalogue, a concept."""
    kg, question, timer, detail = run.kg, run.question, run.timer, run.detail
    detail("routing", f"GENERAL · {intent.reason}",
           "The question names no company; each company in the graph is queried on its own"
           if intent.kind == "corpus_scope" else
           "No company, period or filed figure in the question, so the graph is not searched")
    result = direct_response(kg, question, intent, timer)
    found = [f"{s.get('label', '')}: {s.get('detail', '')}".rstrip(": ")
             for s in result.get("sources") or []]
    detail("synthesis", *([f"Answered by: {result.get('answered_by')}"] + found)[:5])
    return result


def _cold_start_route(run: _Run, routing: Any) -> "dict[str, Any] | None":
    """An issuer the graph does not hold, read live from SEC.

    ``None`` means it could not be, and the graph routes should have a go.
    """
    kg, question, timer, detail = run.kg, run.question, run.timer, run.detail
    facts = coldstart_flow.facts_cold_start_payload(question, routing, timer)
    if facts is not None:
        return facts
    ticker = (routing.ticker or "").strip().upper()
    t0 = time.perf_counter()
    try:
        # Sources a reader can open (filings, XBRL, Wikipedia) are gathered
        # on workers while the filing is fetched, so they add no wait.
        pack_pending = _start_source_pack(ticker, routing)
        # Step 1: Fetch the issuer's most authoritative narrative filing --
        # its 10-K, else a 20-F or 10-Q, else (just listed) its prospectus.
        # ``fetching`` covers the EDGAR round trip and the slice written to
        # the token budget together: the clean is what makes the bytes
        # usable, and timing the socket alone would flatter a pipeline that
        # spent its time in the HTML parser.
        with timer.stage("fetching"):
            fetcher = coldstart_flow.tier1_fetcher()
            raw_html, _meta = fetcher.fetch_best_filing_html(ticker, timeout=2.0)
            cleaned_text = coldstart_flow.clean_filing(raw_html, _meta)
        detail("fetching",
               f"{_meta.get('form') or 'filing'} · {_meta.get('accession_number') or ''}".rstrip(" ·"),
               f"{len(cleaned_text):,} characters of narrative kept after cleaning",
               str(_meta.get("url") or ""))

        # Step 3: Extract 15-30 financial triples
        with timer.stage("extraction"):
            extractor = ColdStartExtractor(verify_quotes=True)
            # The instance method, not the ``extract`` classmethod: that one
            # builds a fresh default extractor and would drop verify_quotes.
            payload = extractor.extract_triples(cleaned_text, target_ticker=ticker)
        entity_names = {e.id: e.name for e in payload.entities}
        detail("extraction",
               f"{len(payload.relationships)} relationships, {len(payload.entities)} entities"
               + (f" ({payload.rejected_count} rejected)" if payload.rejected_count else ""),
               *[f"{getattr(r.relation, 'value', r.relation)} → "
                 f"{entity_names.get(r.target_id, r.target_id)}: “{r.evidence_quote}”"
                 for r in payload.relationships[:3]])

        # Step 4: Stitch ephemeral overlay onto backbone
        with timer.stage("stitching"):
            overlay = InMemoryOverlayGraph(kg_connection=kg)
            stitch_coldstart_payload(overlay, payload, target_ticker=ticker)

        # Step 5: 2-hop hybrid traversal
        with timer.stage("traversal"):
            traverser = HybridGraphTraverser(overlay)
            subgraph = traverser.traverse_neighborhood(ticker, max_hops=2)

        # Step 6: Build EvidenceRefs from retrieved subgraph nodes/edges
        with timer.stage("evidence"):
            evidence_refs, tag_map, evidence_edges = coldstart_flow.coldstart_evidence(
                kg, ticker, routing.entity_name, subgraph, cleaned_text, _meta,
                question=question, filing_html=raw_html,
            )
        source_pack = coldstart_sources.collect(pack_pending, ticker)
        evidence_refs = list(evidence_refs) + source_pack.evidence(len(tag_map) + 1)
        with timer.stage("fetching"):
            # The filing's text holds no figures, so a question that needs one (profit, cash, debt, a
            # decision) would reach the model with none. SEC's reported figures and the live quote
            # go in as tagged evidence, whatever the question.
            evidence_refs += _snapshot_refs(ticker, routing.entity_name, start_tag=len(evidence_refs) + 1)
        for ref in evidence_refs:
            tag_map.setdefault(ref.tag, ref.source_node_id)
        quoted = [r for r in evidence_refs if r.kind == "Business overview"]
        detail("traversal",
               f"{len(subgraph.get('nodes', []))} nodes · "
               f"{len(subgraph.get('paths', []))} paths within 2 hops of {ticker}",
               *([f"{len(quoted)} sentence(s) quoted verbatim from the filing's "
                  f"{quoted[0].source_section or 'business'} section"] if quoted else []))

        # Step 7: Synthesize full 5-section investment analysis with EvidenceRefs
        with timer.stage("synthesis"):
            context = {
                "target_ticker": ticker,
                "company_name": routing.entity_name or ticker,
                "query": question,
                "paths": subgraph.get("paths", []),
                "filing_text": cleaned_text,
                "evidence_refs": evidence_refs,
            }
            answer_text, _cold_graded, _how = coldstart_flow.coldstart_answer(context, evidence_refs, question)
        detail("synthesis", _how)

        # Step 8: Grade the synthesis using SEC provenance rules
        with timer.stage("grading"):
            grader = SECGradingAdapter()
            graded = grader.grade(answer_text, evidence_refs, question)

        # Step 9: Kick off background full ingestion (non-blocking, fire-and-forget)
        if ticker:
            coldstart_flow.background_queue.enqueue_coldstart_sync(ticker)

        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        # Step 10: Return structured response.
        return answer_outcome(
            question, answer_text, route="COLD_START", ticker=ticker, graded=graded,
            evidence=evidence_refs, tag_map=tag_map, timer=timer,
            graph={"nodes": subgraph.get("nodes", []), "edges": evidence_edges},
            grounded=not graded.gap and bool(answer_text),
            latency_ms=latency_ms,
            graph_metrics=graph_metrics(
                max_hop_depth=_hop_depth_from_paths(subgraph.get("paths", [])),
                node_count=len(subgraph.get("nodes", [])),
                edge_count=len(evidence_edges),
            ),
            background_task_scheduled=True,
            source_pack=source_pack.items,
        )

    except Exception as exc:
        # EDGAR was slow or busy: warm the filing in the background and say
        # so. Falling through to graph QA answered nothing for an issuer
        # the graph does not hold, which is every cold start.
        failure = coldstart_flow.coldstart_failure(question, ticker, exc, timer)
        if is_profile_question(question):
            # The filing would not load, but "who is this company" does not
            # need it: answer from SEC's registry and the web. The failure
            # above has already warmed the filing for the next ask.
            return _profile_response(question, ticker, timer)
        if failure is not None:
            log.warning("COLD_START for %s failed (%s: %s): %s",
                        ticker, type(exc).__name__, exc, failure["status"])
            return failure
        # Fallback guard: log the failure and fall through to standard text QA.
        # We NEVER return just a bare "Triggering JIT pipeline" message.
        log.warning(
            "COLD_START JIT pipeline failed for %s (%s: %s); "
            "falling back to standard graph QA",
            ticker,
            type(exc).__name__,
            exc,
        )
        # Fall through to the standard KNOWN path below, using whatever
        # context the graph holds.  routing.ticker is already set correctly.
        _COLDSTART_DEGRADED.set(True)
    return None


def _structured_route(run: _Run, routing: Any, mode: str) -> "dict[str, Any] | None":
    """Figures, corpus counts and quotes, composed by code. ``None``: ask the model."""
    kg, question, timer, detail = run.kg, run.question, run.timer, run.detail
    # Structured fact resolution first (RAG_ANSWER_MODE=hybrid, the default).
    # A quantitative question about one issuer is answered from its own
    # REPORTS_METRIC edges, with provenance from build_evidence and the rule
    # grader as the gate: the resolver returns nothing unless every sentence
    # grades STATED or DERIVED, so it can only add answers, never weaken one.
    # Anything it declines goes to the model path below, unchanged.
    known_ask = (sec_facts.parse_fact_question(question)
                 if routing.route == EntityRoute.KNOWN and routing.ticker and mode != "llm" else None)
    # Questions about the corpus itself ("how many 8-Ks", "which 10-K item holds
    # risk factors") are exact graph queries over one issuer: no model.
    qtype = (_question_type(question)
             if mode != "llm" and routing.ticker and routing.route == EntityRoute.KNOWN else None)

    def corpus_step() -> "dict[str, Any] | None":
        with timer.stage("traversal"):
            corpus = resolve_corpus_answer(kg, question, routing.ticker, qtype)
        if corpus is None:
            return None
        detail("traversal",
               f"Graph query ({corpus.operation}) over {routing.ticker}'s own filings, so no model is needed",
               *_evidence_lines(corpus.evidence_refs))
        detail("synthesis", "Composed deterministically from the cited filings")
        return resolved_payload(corpus, question, routing.ticker, timer)

    def sec_step() -> "dict[str, Any] | None":
        # SEC's XBRL data for the same issuer: newer than the graph's filings
        # (the "latest fiscal year"), or holding a figure the graph does not.
        return coldstart_flow.facts_cold_start_payload(question, routing, timer, route="KNOWN")

    def resolver_step() -> "dict[str, Any] | None":
        with timer.stage("traversal"):
            resolved = resolve_fact_answer(kg, question, routing.ticker)
        if resolved is None:
            return None
        detail("traversal",
               f"Fact resolver: {resolved.operation} over {len(resolved.facts)} reported "
               f"fact(s) from {routing.ticker}'s own filings, so no model is needed",
               *_evidence_lines(resolved.evidence_refs))
        detail("synthesis", "Composed deterministically from the cited facts")
        return resolved_payload(resolved, question, routing.ticker, timer)

    def quote_only_step() -> dict[str, Any]:
        # Graph-only mode never reaches the model, including a question that
        # names no single issuer.
        if routing.ticker:
            detail("traversal", "Fact resolver: no exact reported figure answers this, so the "
                                "most relevant filing evidence is quoted")
        return resolver_declined_payload(kg, question, routing.ticker, timer)

    if routing.ticker and routing.route == EntityRoute.KNOWN and market_data.market_kind(question) == "forecast":
        # A forecast, guidance or a future date is not in any filing. Quoting the last reported
        # figure as if it answered ("revenue guidance for next quarter" -> last quarter's revenue)
        # would mislead, so it is refused with the reason, as for an issuer outside the graph.
        forecast = sec_step()
        if forecast is not None:
            detail("synthesis", "A forecast is not in any filing: stated as a GAP with the reason")
            return forecast

    # Structured answerers first, in the order answer_order.answer_plan states
    # (RAG_ANSWER_MODE=hybrid, the default). Each is gated by the rule grader
    # and provenance from build_evidence, so a step can only add answers, never
    # weaken one; whatever they all decline goes to the model path below.
    plan = answer_plan(mode=mode, route=routing.route, ticker=routing.ticker,
                       question_type=qtype, known_ask=known_ask)
    decided = run_plan(plan, {
        Step.CORPUS: corpus_step,
        Step.SEC_LATEST: sec_step,
        Step.RESOLVER: resolver_step,
        Step.SEC_BACKUP: sec_step,
        Step.QUOTE_ONLY: quote_only_step,
    })
    if decided is not None:
        return decided
    if mode != "llm" and routing.ticker:
        detail("traversal", "Fact resolver: no exact reported figure answers this, so the "
                            "evidence goes to the model")
    return None


def _snapshot_refs(ticker: str, entity_name: "str | None", *, start_tag: int) -> list:
    """:func:`financial_snapshot.snapshot_evidence` for *ticker*, or nothing if it has no SEC CIK."""
    from .company_resolver import get_default_resolver
    from .coldstart_synthesis import display_name
    from .financial_snapshot import snapshot_evidence

    record = get_default_resolver().index.lookup_ticker(ticker)
    if record is None or not record.cik:
        return []
    return snapshot_evidence(ticker, record.cik, display_name(entity_name or record.name), start_tag)


class _Gathered(NamedTuple):
    """The evidence a model answer is written from."""

    evidence: list
    nodes: list
    edges: list
    tag_map: dict
    seed_ids: list
    reports: str = ""


def _research_evidence(
    run: _Run, routing: Any, state: dict[str, Any], filters: dict[str, Any],
) -> "_Gathered | dict[str, Any]":
    """The research team's evidence, or the error payload when its model failed."""
    import openai

    kg, question, timer, detail = run.kg, run.question, run.timer, run.detail
    try:
        with timer.stage("traversal"):
            research = agents.run_research(
                kg, question, routing.ticker, model=_agent_turn,
                note=lambda line: detail("traversal", line),
                filters=filters)
    except openai.OpenAIError as exc:
        # The model failed, not the graph: say so, with no verdict.
        log.error("research agents failed (%s): %s", state["model"], exc)
        explained = llm_client.explain_api_error(exc, state)
        return answer_outcome(
            question, explained, route="KNOWN", ticker=routing.ticker, timer=timer,
            used_tags=[], answer="", status="error", error=explained)
    evidence, nodes, edges = research.evidence, research.nodes, research.edges
    tag_map = {ev.tag: ev.source.node_id for ev in evidence}
    seed_ids = [n["id"] for n in nodes if n.get("type") == "Company"]
    reports = "".join(f"\n\nRESEARCH REPORT ({name}):\n{text}"
                      for name, text in research.reports.items())
    return _Gathered(evidence, nodes, edges, tag_map, seed_ids, reports)


def _graph_evidence(run: _Run, routing: Any) -> _Gathered:
    """The graph retriever's evidence, held to the one issuer."""
    kg, question, timer = run.kg, run.question, run.timer
    with timer.stage("traversal"):
        nodes, edges, tag_map, seed_ids = retrieve_financial_context(
            kg, question, ticker=routing.ticker,
            fiscal_year=routing.fiscal_year,
            fiscal_quarter=routing.fiscal_quarter,
            form_type=routing.form_type,
        )

    # Provenance is resolved here, by code, before the model is called: every
    # retrieved node gets a tag and a Source, and the tags that will be legal to
    # cite are fixed at this moment. The model can reference a tag; it can never
    # create one, which is the whole point -- a fabricated figure must not be
    # able to label itself STATED.
    evidence = build_evidence(nodes, kg, tag_map, edges, scope_ticker=routing.ticker)
    # Pre-synthesis isolation check: another issuer's evidence never reaches the prompt.
    evidence, _blocked = scope_evidence(evidence, routing.ticker)
    return _Gathered(evidence, nodes, edges, tag_map, seed_ids)


def _model_route(
    run: _Run, routing: Any, mode: str, filters: dict[str, Any],
) -> dict[str, Any]:
    """The model writes from retrieved evidence; the rule grader has the last word.

    *filters* are the period and form the caller asked for, if any.
    """
    kg, question, timer, detail = run.kg, run.question, run.timer, run.detail
    progress = run.progress
    fiscal_year = filters.get("fiscal_year")
    # An explicit period end ("six months ended July 26, 2026") names the
    # issuer's fiscal year through its own calendar; the router's first
    # four-digit year is right only for calendar-year filers.
    if fiscal_year is None and routing.ticker:
        try:
            fy = fiscal_year_for_question(kg, question, routing.ticker)
        except Exception:
            fy = None
        if fy is not None:
            routing = routing._replace(fiscal_year=fy)

    state = llm_client.get_backends().resolve()
    if state["backend"] == "none":
        return unavailable_answer(state, question, routing.ticker, timer)
    backend = state["backend"]

    # Imported here, not at module scope: pages that never call a model must not
    # need the SDK (pydantic, httpx, numpy) to be served.
    import openai

    t0 = time.perf_counter()
    # The known route's graph work -- seeded selection, the edges among the
    # selected nodes, and the evidence block -- is its traversal. It runs no
    # fetch, extraction or stitch stage, and those report 0.0 rather than
    # going missing, so a client can tell a cheap known request from a cold
    # start that skipped work.
    researched = mode == "agents" and bool(routing.ticker)
    gathered = (_research_evidence(run, routing, state, filters) if researched
                else _graph_evidence(run, routing))
    if isinstance(gathered, dict):
        return gathered
    evidence, nodes, edges, tag_map, seed_ids, reports = gathered
    evidence_refs = [EvidenceRef.from_evidence(ev) for ev in evidence]
    evidence_block = serialise_evidence_refs(
        evidence_refs, line_chars=llm_client.RAG_EVIDENCE_LINE_CHARS or None)
    # Every line goes to the progress view; the panel folds them behind one
    # summary row, so the reader can open the evidence rather than see four.
    detail("traversal",
           f"{len(nodes)} entities · {len(edges)} relationships · {len(evidence_refs)} evidence lines",
           *_evidence_lines(evidence_refs, shown=EVIDENCE_LINES_SHOWN))

    log.info("Retrieved %d entities and %d relationships for: %s", len(nodes), len(edges), question)

    # Graph payload for visualization.
    # Both merges happen here, at the boundary, so no caller's bookkeeping is
    # load-bearing: one entry per node id, one arrow per (source, target,
    # relation), and a label no other node shares.
    graph_payload_nodes = merge_nodes(nodes)
    graph_payload_edges = merge_edges(edges)
    # Merged once, here, for both the wire and the depth measurement: the graph
    # the client is told about and the graph the depth was computed from must
    # be the same object, or node_count describes a payload nobody receives.
    graph_payload = {
        "seeds": seed_ids,
        "nodes": [
            {
                "id": n["id"],
                "name": n["name"],
                "type": n["type"],
                "description": n.get("description", ""),
            }
            for n in graph_payload_nodes
        ],
        "edges": [
            {
                "source": e["source"],
                "target": e["target"],
                "relation": e["relation"],
                "description": e.get("description", ""),
            }
            for e in graph_payload_edges
        ],
    }

    # One client for whichever backend resolved; both speak the
    # OpenAI-compatible chat API, so only the URL, the model and the timeout
    # differ. The timeout is explicit because the default (10 minutes for a
    # hosted call, but far less in practice for a stalled local socket) is what
    # turns a slow model into a browser-side "Failed to fetch".
    #
    # `max_retries` was 0, which turned every momentary blip into a dead answer.
    # The capacity endpoint answers 503 "Service temporarily overloaded" under
    # load, and that is the definition of a condition worth one more try: the
    # SDK already retries only what is safe to retry (connection failures, 408,
    # 409, 429 and 5xx) and leaves a 400 or 401 alone, because a rejected key
    # will be rejected again just as surely. Set RAG_RETRIES=0 to opt out.
    api_key, base_url = llm_client.get_backends().credentials(backend)
    timeout, retries = llm_client.call_limits(backend, llm_client.RAG_TIMEOUT, llm_client.RAG_RETRIES)
    client = openai.OpenAI(
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        max_retries=retries,
    )

    request: dict[str, Any] = {
        "model": state["model"],
        "messages": [
            {"role": "system", "content": ANSWER_SYSTEM + (AGENTS_FORMAT if researched else "")},
            {
                "role": "user",
                "content": f"CONTEXT (retrieved knowledge graph):\n{evidence_block}{reports}\n\nQUESTION: {question}\n\nAnswer using only the evidence above, citing tags like [E1] that appear in it.",
            },
        ],
        "temperature": 0.2,
        "top_p": 1,
        "max_tokens": llm_client.answer_max_tokens(thinking=llm_client.RAG_THINKING),
    }
    extra_body = llm_client.synthesis_extra_body(backend, thinking=llm_client.RAG_THINKING)
    if extra_body is not None:
        request["extra_body"] = extra_body

    detail("synthesis", f"Model: {state['model']} ({backend}) · {len(evidence_block):,} characters of evidence")
    def writing(p: dict[str, Any]) -> None:
        if p.get("thinking"):
            progress("synthesis", f"reasoning · {p['elapsed_s']:.1f}s")
        else:
            progress("synthesis", f"writing · {p['words']} words · {p['elapsed_s']:.1f}s")

    try:
        # The synthesis stage is the whole model call, from request to last
        # byte. It streams so the progress view can count words as they come;
        # the prose itself is only shown once the grader has checked it.
        with timer.stage("synthesis"):
            streamed = llm_client.stream_answer(client, request, writing)
            content = streamed.content.strip()
            reasoning = streamed.reasoning
            if not content and reasoning:
                content = reasoning
        wrote = f"Wrote {len(content.split())} words in {streamed.total_s:.1f}s"
        if streamed.first_token_s is not None:
            wrote += f" · first word after {streamed.first_token_s:.1f}s"
        detail("synthesis", wrote,
               "Stopped at the length limit; the last sentence may be cut"
               if streamed.truncated else "")
        if streamed.truncated:
            log.warning("RAG answer from %s hit max_tokens=%s", state["model"], request["max_tokens"])
    except Exception as exc:
        log.error("RAG call to %s (%s) failed: %s", state["model"], backend, exc)
        # No verdict, and never REFUSED. The grader did not run, so it has
        # nothing to say: there is no answer here, which means there is no
        # sentence resting on evidence that does not support it either. This
        # used to be stamped REFUSED, and the UI duly showed "At least one
        # sentence is not supported by the evidence it cites" over a 503.
        # `status` is what the client keys on to tell a dead call apart from a
        # graded one. Nothing was cited either, so there are no sources.
        explained = llm_client.explain_api_error(exc, state)
        return answer_outcome(
            question, explained, route="KNOWN", ticker=routing.ticker,
            evidence=evidence_refs, tag_map=tag_map, timer=timer, used_tags=[],
            answer="", status="error", error=explained,
            context_entities=len(nodes), context_edges=len(edges),
            graph_metrics=graph_metrics(
                max_hop_depth=_hop_depth_from_seeds(seed_ids, edges),
                node_count=len(nodes),
                edge_count=len(edges),
            ),
        )

    # Extract cited tags. The grammar is the grader's, so a citation the grader
    # recognises is a citation the UI counts: the list form "[E1, E3]" and the
    # pairing form the model writes to put a line item next to its value
    # ("[E2->E15]") used to be invisible here, so a correctly cited answer came
    # back with no tags at all and reported itself ungrounded.
    used_tags = cited_tags(content, tag_map)

    # Grade the answer by rule. The model wrote the prose; this decides what it
    # was actually allowed to say, and it never asks the model. If every
    # sentence fails, the corpus does not support the answer, so a GAP is
    # rendered instead of the unsupported prose -- with a pointer to where the
    # fact would live rather than a bare refusal.
    # Post-synthesis verifier (ADR-0010): a sentence that cannot be grounded is
    # stripped, so one bad sentence no longer costs the reader the verified ones.
    stripped: list[str] = []
    if content:
        verified = verify_answer(content, [e.to_evidence() for e in evidence_refs], question)
        content, graded, stripped = verified.text, verified.graded, verified.stripped
        if stripped:
            detail("synthesis", f"Verifier removed {len(stripped)} sentence(s) it could not ground")
    else:
        graded = SECGradingAdapter().grade(content, evidence_refs, question)
    if content and graded.verdict == REFUSED:
        content = render_gap(question, [e.to_evidence() for e in evidence_refs], _where_to_look(question))
        used_tags = []

    # Flow trace
    flow_lines = [
        "FLOW (retrieval path & grounded evidence):",
        f"  Question: {question}",
        f"  ├─ Linked {len(seed_ids)} initial seed(s) from the graph",
    ]
    inv_map = {nid: tag for tag, nid in tag_map.items()}
    for sid in seed_ids[:4]:
        name = next((n["name"] for n in nodes if n["id"] == sid), sid)
        flow_lines.append(f"  │   [{inv_map.get(sid, '?')}] {name}")
    flow_lines.append(f"  ├─ Retrieved {len(nodes)} entities & {len(edges)} relationships")
    flow_lines.append(f"  └─ Generated answer citing: {', '.join(f'[{t}]' for t in used_tags) if used_tags else 'none'}")
    flow = "\n".join(flow_lines)

    # Graph payload was built above, immediately after retrieval, so the same
    # merged objects could be measured for the wire. Building it a second time
    # here would let the payload and the reported counts describe different
    # graphs.

    elapsed = time.perf_counter() - t0
    log.info("RAG QA completed in %.2fs (cited: %s)", elapsed, used_tags)

    return answer_outcome(
        question, content, route="KNOWN", ticker=routing.ticker, graded=graded,
        evidence=evidence_refs, tag_map=tag_map, graph=graph_payload, timer=timer,
        # Only what the final text cites: a rendered GAP cites nothing.
        used_tags=used_tags,
        reasoning=reasoning,
        context_entities=len(nodes),
        context_edges=len(edges),
        flow=flow,
        elapsed_sec=round(elapsed, 2),
        latency_ms=round(elapsed * 1000, 2),
        rag_backend=backend,
        rag_model=state["model"],
        **({"answered_by": "research_agents"} if researched else {}),
        stripped_sentences=stripped,
        graph_metrics=graph_metrics(
            max_hop_depth=_hop_depth_from_seeds(seed_ids, graph_payload_edges),
            node_count=len(graph_payload_nodes),
            edge_count=len(graph_payload_edges),
        ),
    )


#: Seconds one question may spend, model and outside calls included.
QUESTION_TIMEOUT = env_settings.number("QUESTION_TIMEOUT", llm_client.RAG_TIMEOUT)


@deadline.within(QUESTION_TIMEOUT)
@with_question_type
def ask_rag(
    kg: graph_store.KnowledgeGraph,
    question: str,
    on_stage: "Callable[[str], None] | None" = None,
    on_stage_exit: "Callable[[str, float], None] | None" = None,
    fiscal_year: int | None = None,
    fiscal_quarter: str | None = None,
    form_type: str | None = None,
    request_id: str | None = None,
    on_detail: "Callable[[str, dict[str, Any]], None] | None" = None,
    scope_ticker: str | None = None,
    resolver: "Resolver | None" = None,
    on_route: "Callable[[dict[str, Any]], None] | None" = None,
) -> dict[str, Any]:
    """Answer *question*: every route, refusals and direct answers included.

    The one entry point both transports use. ``resolver`` is the company
    directory routing uses; ``None`` means the process default (what the server
    passes). ``on_route`` is called once, as soon as routing finishes, with
    :func:`route_summary` plus the ``stages`` the run is expected to cross; an
    exception from it ends the run.
    """
    run = _Run(kg, question, StageTimer(on_enter=on_stage, on_exit=on_stage_exit,
                                        request_id=request_id), on_detail)
    timer, detail = run.timer, run.detail

    with timer.stage("routing"):
        scope = route_scope(question, kg, scope_ticker, resolver=resolver)
        intent, routing = scope.intent, scope.routing

    if on_route is not None:
        summary = route_summary(scope)
        summary["stages"] = list(ROUTE_PLAN.get(summary["route"], ("routing",)))
        on_route(summary)

    # A question that needs no graph analysis -- conversation, the catalogue, a
    # finance concept with no issuer in it -- is answered directly, tagged
    # EXTERNAL by code. Company questions never reach this branch.
    if intent is not None:
        return _direct_route(run, intent)

    # A pinned subject is the one company this question is about; another name
    # in it is context ("how does it compete with Google"), not a co-subject.
    if scope.multi_company:
        return multi_company_response(question, list(scope.companies), timer)

    if routing.route == EntityRoute.COLD_START:
        detail("routing",
               f"COLD_START · {routing.ticker}" + (f" ({routing.entity_name})" if routing.entity_name else ""),
               f"{routing.ticker} is not in the knowledge graph yet, so its filing is read live from SEC EDGAR")
    if routing.route == EntityRoute.KNOWN:
        detail("routing",
               f"KNOWN · {routing.ticker}" + (f" ({routing.entity_name})" if routing.entity_name else ""),
               f"{routing.ticker}'s filings are in the knowledge graph")

    # Override routing temporal filters with explicit API parameters
    if fiscal_year is not None:
        routing = routing._replace(fiscal_year=fiscal_year)
    if fiscal_quarter is not None:
        routing = routing._replace(fiscal_quarter=fiscal_quarter)
    if form_type is not None:
        routing = routing._replace(form_type=form_type)

    if routing.route == EntityRoute.COLD_START:
        answered = _cold_start_route(run, routing)
        if answered is not None:
            return answered

    if routing.route == EntityRoute.AMBIGUOUS:
        return unresolved_response(question, routing, resolver, timer)

    mode = llm_client.answer_mode()
    answered = _structured_route(run, routing, mode)
    if answered is not None:
        return answered
    filters = {name: value for name, value in (
        ("fiscal_year", fiscal_year), ("fiscal_quarter", fiscal_quarter),
        ("form_type", form_type)) if value is not None}
    # The model path is the slow one, so a repeat of the same question over the
    # same graph, model and mode is answered from memory (answer_cache.py).
    cache_key = answer_cache.key(
        question, routing.ticker, mode, tuple(sorted(filters.items())),
        llm_client.get_backends().resolve().get("model"))
    remembered = answer_cache.get(cache_key)
    if remembered is not None:
        detail("synthesis", "Answered from memory: this question was already answered over the same filings")
        remembered["stage_latencies_ms"] = timer.as_wire()
        return remembered
    payload = _model_route(run, routing, mode, filters)
    answer_cache.put(cache_key, payload)
    return payload
