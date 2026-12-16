"""Answer for a company that is not in the graph, from a live SEC fetch.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any
from .provenance import (
    REFUSED,
    build_evidence_refs,
    verify_answer,
    EvidenceRef,
    SECGradingAdapter,
)
from .filing_passages import passages_for, rank_passages
from .passage_answer import quote_answer
from .source_needs import source_need
from .tier1_fetch import FilingNotFoundError, SECRuntimeFetcher, is_transient
from .tier1_clean import PROSPECTUS_FORMS, SectionNotFoundError, clean_and_truncate_section
from .coldstart_synthesis import ANSWER_SYSTEM_PROMPT as COLDSTART_ANSWER_PROMPT, ColdStartSynthesizer
from . import sec_facts
from .answer_outcome import (
    answer_outcome, cited_tags, graph_metrics,
)
from .retrieval import (  # noqa: F401  (re-exported: callers and tests import these from here)
    Retrieval, Retriever, _bound_metric_periods, _is_overview_question, _names_issuer,
    _owned_risk_ids, _period_label, _prune_filings, _segment_name_matches,
    _wants_section_index, merge_edges, merge_nodes, retriever_for,
)
from .background import BackgroundIngestQueue
from . import env_settings
from . import extractive
from . import llm_client

log = logging.getLogger("graphrag_ui")

background_queue = BackgroundIngestQueue()


#: Fetched filings, on disk. A filed document never changes, so a company asked
#: about once is answered from here afterwards, with no EDGAR round trip.
FILING_CACHE_DIR = Path(env_settings.setting(
    "FINGRAPH_FILING_CACHE",
    str(Path(__file__).resolve().parents[1] / "data" / "cache" / "sec_filings"),
))
#: The budget for a background warm-up. Nobody waits on it, so it is not held
#: to the 2.5 s Tier-1 SLA that the request path keeps.
WARMUP_BUDGET_SECONDS = env_settings.number("COLDSTART_WARMUP_BUDGET", 30.0)
WARMUP_SOCKET_SECONDS = env_settings.number("COLDSTART_WARMUP_SOCKET", 15.0)
#: A warm-up after a section fell past the request cap reads the document
#: whole (up to this), so the cached copy holds the section.
WARMUP_MAX_DOCUMENT_BYTES = env_settings.number("COLDSTART_WARMUP_MAX_BYTES", 64 * 1024 * 1024)
#: Warm-ups in flight at once, across all tickers: each is an EDGAR client
#: and SEC asks automated clients to stay under ten requests a second.
MAX_CONCURRENT_WARMUPS = 2
#: How often start-up pre-warm re-checks for a free warm-up slot.
PREWARM_SLOT_POLL_SECONDS = 0.5
_TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")

WARMING: set[str] = set()
WARMING_LOCK = threading.Lock()


def tier1_fetcher() -> SECRuntimeFetcher:
    """The request-path fetcher: Tier-1 SLA, backed by the filing cache."""
    return SECRuntimeFetcher(cache_dir=FILING_CACHE_DIR)


def warm_fetch(ticker: str, full: bool = False) -> None:
    """Fetch *ticker*'s filing into the cache on the warm-up budget (nobody waits)."""
    fetcher = SECRuntimeFetcher(
        cache_dir=FILING_CACHE_DIR,
        total_budget=WARMUP_BUDGET_SECONDS,
        socket_timeout=WARMUP_SOCKET_SECONDS,
    )
    if full:
        fetcher.max_document_bytes = WARMUP_MAX_DOCUMENT_BYTES
    fetcher.fetch_best_filing_html(ticker, timeout=WARMUP_BUDGET_SECONDS)


def warm_filing_cache(ticker: str, full: bool = False) -> bool:
    """Fetch *ticker*'s filing into the cache in the background.

    Called when a live fetch missed the Tier-1 budget -- a slow EDGAR, a 429 --
    so that asking again is answered from disk; with *full*, when the section
    lay past the request's byte cap, so the whole document is cached. One
    warm-up per ticker, and at most :data:`MAX_CONCURRENT_WARMUPS` in all.
    Returns whether one was started.
    """
    clean = (ticker or "").strip().upper()
    if not _TICKER_RE.match(clean) or clean == "UNKNOWN":
        return False
    with WARMING_LOCK:
        if clean in WARMING or len(WARMING) >= MAX_CONCURRENT_WARMUPS:
            return False
        WARMING.add(clean)

    def run() -> None:
        try:
            warm_fetch(clean, full)
            log.info("filing cache warmed for %s", clean)
        except Exception as exc:
            log.warning("filing cache warm-up for %s failed: %s", clean, exc)
        finally:
            with WARMING_LOCK:
                WARMING.discard(clean)

    threading.Thread(target=run, name=f"warm-{clean}", daemon=True).start()
    return True


#: Companies the studio's starter chips ask about that the graph does not hold
#: ("What does Snowflake do?"). A copy of ``OUTSIDE`` in studio/samples.js;
#: tests/test_filing_prewarm.py keeps the two the same list.
SAMPLE_COLDSTART_COMPANIES = (
    "Nvidia", "Amazon", "Alphabet", "Meta", "Rivian", "Snowflake", "Netflix", "Walmart",
)


def sample_coldstart_tickers(held: "set[str]") -> "list[str]":
    """Primary tickers of the starter-chip companies, minus those already in the graph."""
    from .company_resolver import get_default_resolver

    index = get_default_resolver().index
    tickers: list[str] = []
    for name in SAMPLE_COLDSTART_COMPANIES:
        matches = index.search(name, limit=1)
        if not matches or not matches[0].record.tickers:
            continue
        ticker = matches[0].record.tickers[0].upper()
        if ticker not in held and ticker not in tickers:
            tickers.append(ticker)
    return tickers


def prewarm_filing_cache(tickers: "Any") -> "threading.Thread | None":
    """Warm *tickers*' filings into the cache, one after another, in one thread.

    Run at start-up so the first click on a starter chip is answered from disk
    rather than racing EDGAR inside the 2.5 s Tier-1 budget. Sequential on
    purpose: SEC asks automated clients to stay under ten requests a second and
    nobody is waiting. A ticker a request-path warm-up already holds is left to
    it, and one failure does not stop the rest. Returns the thread, or ``None``
    when there was nothing valid to warm.
    """
    queue: list[str] = []
    for raw in tickers or ():
        clean = (raw or "").strip().upper()
        if _TICKER_RE.match(clean) and clean != "UNKNOWN" and clean not in queue:
            queue.append(clean)
    if not queue:
        return None

    def run() -> None:
        for ticker in queue:
            # Take a slot only when one is free, so the request path keeps its
            # MAX_CONCURRENT_WARMUPS; nobody is waiting on this thread.
            while True:
                with WARMING_LOCK:
                    if ticker in WARMING:
                        held = None  # another warm-up already has this filing
                        break
                    if len(WARMING) < MAX_CONCURRENT_WARMUPS:
                        WARMING.add(ticker)
                        held = ticker
                        break
                time.sleep(PREWARM_SLOT_POLL_SECONDS)
            if held is None:
                continue
            try:
                warm_fetch(ticker)
                log.info("filing cache pre-warmed for %s", ticker)
            except Exception as exc:
                log.warning("filing cache pre-warm for %s failed: %s", ticker, exc)
            finally:
                with WARMING_LOCK:
                    WARMING.discard(ticker)

    thread = threading.Thread(target=run, name="prewarm-filings", daemon=True)
    thread.start()
    return thread


class _CutSectionError(SectionNotFoundError):
    """The section was not found in a document cut at the request's byte cap."""


def clean_filing(raw_html: str, meta: dict[str, Any]) -> str:
    """The filing's narrative section; says whether a miss was the byte cap's doing."""
    try:
        return clean_and_truncate_section(
            raw_html, form_type=meta.get("form") or "10-K", max_tokens=6000
        )
    except SectionNotFoundError as exc:
        if meta.get("truncated"):
            raise _CutSectionError(f"{exc} (document read to its byte cap)") from exc
        raise


def coldstart_failure(question: str, ticker: str, exc: BaseException,
                       timer: Any) -> "dict[str, Any] | None":
    """What to tell the reader when the live cold start failed, or ``None``.

    * a transient fetch failure (timeout, 429, outage) -- warm the cache in the
      background and say to ask again;
    * the section lay past the byte cap -- warm the whole document, same reply;
    * no usable filing exists -- a GAP that says so and where it would be.

    ``None`` leaves the caller's own fallback in charge (an unexpected error).
    """
    if isinstance(exc, _CutSectionError):
        return edgar_retry_payload(question, ticker, exc, timer, warm_filing_cache(ticker, full=True))
    if is_transient(exc):
        return edgar_retry_payload(question, ticker, exc, timer, warm_filing_cache(ticker))
    if isinstance(exc, (FilingNotFoundError, SectionNotFoundError)):
        return no_filing_payload(question, ticker, exc, timer)
    return None


def no_filing_payload(question: str, ticker: str, exc: BaseException, timer: Any) -> dict[str, Any]:
    """A GAP: EDGAR has no filing FinGraph can read for this issuer."""
    text = (
        f"GAP: SEC EDGAR has no filing FinGraph can read a business description from for "
        f"{ticker} — no recent 10-K, 20-F, 10-Q or IPO prospectus with a findable "
        f"business section — so this cannot be answered from {ticker}'s own filings. "
        f"Its filings are listed at https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
        f"&CIK={ticker}."
    )
    payload = edgar_retry_payload(question, ticker, exc, timer, warming=False)
    payload.update(text=text, answer=text, status="not_found", gap=True, verdict=REFUSED,
                   background_task_scheduled=False)
    return payload


def _edgar_retry_message(ticker: str, warming: bool) -> str:
    return (
        f"SEC EDGAR did not return {ticker}'s filing in time, so nothing was answered "
        f"rather than guessed. "
        + ("Its filing is being fetched in the background now — ask again in a few "
           "seconds and it will be answered from the cached filing."
           if warming else "Please ask again in a moment.")
    )


def edgar_retry_payload(question: str, ticker: str, exc: BaseException,
                         timer: Any, warming: bool) -> dict[str, Any]:
    """``status: retry``: the live fetch missed its budget; not a refusal."""
    text = _edgar_retry_message(ticker, warming)
    return answer_outcome(
        question, text, route="COLD_START", ticker=ticker, timer=timer, status="retry",
        error=f"{type(exc).__name__}: {exc}", background_task_scheduled=warming,
    )


def coldstart_evidence(
    kg: Any, ticker: str, entity_name: "str | None", subgraph: dict[str, Any],
    filing_text: str, meta: dict[str, Any],
    question: str = "", filing_html: str = "",
) -> "tuple[list[EvidenceRef], dict[str, str], list[dict[str, Any]]]":
    """Evidence for a cold-start answer: the overlay's facts plus the filing's own words.

    The overlay holds what rule (or model) extraction found -- often only risk
    relationships, which cannot answer "what does the company do". The filing
    states that itself, so its business overview is quoted verbatim
    (:func:`coldstart_rules.business_overview`) and cited as STATED, sourced to
    the exact filing that was fetched: form, accession, filing date. Shared by
    the JSON and streaming paths so both cite the same lines.

    With *question* and the filing's HTML, the citable excerpts are the passages
    of every Item that best answer the question (:mod:`filing_passages`), each
    cited to its own Item; without them, the opening of Item 1 in order.
    """
    from .coldstart_rules import business_overview
    from .provenance import Evidence, Source, STATED

    nodes = subgraph.get("nodes", [])
    edges = [hop for path in subgraph.get("paths", []) for hop in path]
    tag_map = {f"E{i + 1}": node.get("id", "") for i, node in enumerate(nodes)}
    refs = build_evidence_refs(nodes, kg, tag_map, edges)
    # The overlay keys the issuer's Company node on a hash; the graph keys it
    # on the ticker, and the grader reads a Company line's issuer from that
    # key. Left as a hash, any question naming the ticker ("What does $ANT
    # do?") graded as a misattribution. Same convention as the graph.
    from dataclasses import replace as _replace
    refs = [
        _replace(r, source_node_id=ticker)
        if r.kind == "Company" and (r.source_ticker or "").upper() == ticker.upper() else r
        for r in refs
    ]

    section, quotes = business_overview(filing_text, entity_name or ticker)
    ranked: list[Any] = []
    if question and filing_html:
        try:
            ranked = rank_passages(
                passages_for(filing_html, str(meta.get("form") or "10-K"), str(meta.get("accession_number") or "")),
                question, limit=COLDSTART_EXCERPTS, drop_terms=[entity_name or "", ticker])
        except Exception:
            log.debug("passage ranking failed for %s", ticker, exc_info=True)
    excerpts = [] if ranked else _filing_excerpts(filing_text)
    if quotes or excerpts or ranked:
        form = str(meta.get("form") or "")
        accession = str(meta.get("accession_number") or "")
        source = Source(
            node_id=f"filing:{accession or ticker}",
            label=f"{ticker} {form}".strip(),
            form_type=form,
            filing_date=str(meta.get("filing_date") or ""),
            accession=accession,
            section=section,
            period_end=str(meta.get("report_date") or ""),
            ticker=ticker,
            cik=str(meta.get("cik") or ""),
        )
        overview = []
        for quote in quotes:
            tag = f"E{len(tag_map) + 1}"
            tag_map[tag] = source.node_id
            overview.append(EvidenceRef.from_evidence(
                Evidence(tag=tag, text=quote, source=source, provenance=STATED, kind="Business overview")
            ))
        # The filing's text, tagged, so a model can cite whatever it uses and
        # the grader can check it. The no-model answer does not list these.
        for excerpt in excerpts:
            tag = f"E{len(tag_map) + 1}"
            tag_map[tag] = source.node_id
            overview.append(EvidenceRef.from_evidence(
                Evidence(tag=tag, text=excerpt, source=source, provenance=STATED, kind="Filing excerpt")
            ))
        for passage in ranked:
            tag = f"E{len(tag_map) + 1}"
            tag_map[tag] = source.node_id
            overview.append(EvidenceRef.from_evidence(
                Evidence(tag=tag, text=passage.text, source=_replace(source, section=passage.section),
                         provenance=STATED, kind="Filing excerpt")
            ))
        refs = overview + refs
    return refs, tag_map, edges


#: How much of the fetched filing is offered to a model as citable excerpts.
COLDSTART_EXCERPTS = env_settings.number("COLDSTART_EXCERPTS", 24)
_EXCERPT_CHARS = 700


def _filing_excerpts(text: str, limit: int | None = None) -> list[str]:
    """The cleaned filing text as citable blocks of whole sentences, in order."""
    limit = COLDSTART_EXCERPTS if limit is None else limit
    flat = " ".join((text or "").split())
    if not flat or limit <= 0:
        return []
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z“\"(])", flat)
    blocks: list[str] = []
    current = ""
    for sentence in sentences:
        if current and len(current) + 1 + len(sentence) > _EXCERPT_CHARS:
            blocks.append(current)
            if len(blocks) >= limit:
                return blocks
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current and len(blocks) < limit:
        blocks.append(current)
    return blocks


#: Verbs of a personal investment decision. A company's own buying ("did Meta buy back shares")
#: is a fact about the company, not a request to decide for the asker.
_DECISION = re.compile(r"\b(?:buy|buying|sell|selling|invest(?:ing)?|purchase|purchasing)\b", re.I)
_COMPANY_ACTED = re.compile(r"\b(?:did|does|has|have|had|was|were|will)\b[^?]{0,40}\b(?:buy|sell|purchase|invest)", re.I)
_DECLINES = re.compile(r"\b(?:cannot|can't|can not|unable to|not able to)\b[^.]{0,60}\b(?:recommend|advise|tell|say|decide|make)", re.I)
DECISION_PREFACE = ("I can't tell you whether to buy, sell or hold: no analyst's view or SEC filing can stand "
                    "in for your own goals, time horizon and risk tolerance.")


def decision_framing(question: str, text: str) -> str:
    """*text*, opened by declining when the question asks the answerer to decide for the asker.

    A model is told to open that way but does not always. The sentence is not a
    claim about the company, so it carries no figure and needs no citation.
    """
    if not (_DECISION.search(question or "") and not _COMPANY_ACTED.search(question or "")):
        return text
    opening = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    if _DECLINES.search(opening):
        return text
    return f"{DECISION_PREFACE}\n\n{text}"


def coldstart_answer(
    context: dict[str, Any], refs: "list[EvidenceRef]", question: str,
) -> "tuple[str, Any, str]":
    """The cold-start answer: the model's, when it holds up; else the filing's own words.

    Returns ``(text, graded, how)``, where *how* says which answer was given and
    why, for the progress view. The model's prose is graded against the tagged
    evidence like any answer; one the grader refuses is replaced by the
    deterministic answer -- verbatim quotes from the filing -- rather than shown.
    """
    grader = SECGradingAdapter()
    model = llm_client.model_client()
    if model is not None:
        client, name, extra = model
        try:
            text = "".join(
                ColdStartSynthesizer(system_prompt=COLDSTART_ANSWER_PROMPT, report=False)
                .stream_synthesis(context, client, name, extra)
            ).strip()
        except Exception as exc:
            log.warning("cold-start model call to %s failed: %s", name, exc)
            text, why = "", f"Model {name} failed ({type(exc).__name__}); quoting the filing instead"
        else:
            why = ""
        if text:
            verified = verify_answer(text, [r.to_evidence() for r in refs], question)
            if verified.graded.verdict != REFUSED:
                how = f"Model: {name}"
                if verified.stripped:
                    how += f" (verifier removed {len(verified.stripped)} ungrounded sentence(s))"
                framed = decision_framing(question, verified.text)
                if framed != verified.text:
                    regraded = grader.grade(framed, refs, question)
                    if regraded.verdict != REFUSED:
                        return framed, regraded, how + "; opened by declining to make the decision"
                return verified.text, verified.graded, how
            why = f"The grader refused {name}'s answer; quoting the filing instead"
    else:
        why = "No model available; quoting the filing's own words"
    need = source_need(question)
    if not _is_overview_question(question):
        # The overview answers "what does X do?", not "what was X's net
        # income?". Quote the fetched filing where it addresses the question,
        # or say plainly that the text read does not. A question whose answer
        # is in another document (insider trades, a share price) is not
        # answered by the nearest 10-K sentence.
        quoted = "" if need is not None and need.exclusive else _passage_quotes(question, refs, context) or extractive.extractive_answer(
            question, refs,
            issuer_names=(str(context.get("company_name") or ""), str(context.get("target_ticker") or "")),
        )
        if quoted:
            graded = grader.grade(quoted, refs, question)
            if graded.verdict != REFUSED and not graded.gap:
                return quoted, graded, why.replace("own words", "passages that address the question")
        text = _coldstart_gap(context, refs, question)
        return text, grader.grade(text, refs, question), "Nothing in the fetched filing's text addresses this"
    text = "".join(ColdStartSynthesizer().stream_synthesis(context))
    return text, grader.grade(text, refs, question), why


def _passage_quotes(question: str, refs: "list[EvidenceRef]", context: dict[str, Any]) -> str:
    """Quotes from the question-ranked filing passages, in rank order; ``""`` if none speak to it."""
    passages = [(r.tag, r.text, "|" in r.text and r.text.count("|") >= 3)
                for r in refs if r.kind == "Filing excerpt"]
    from .fact_resolver import named_concepts

    return quote_answer(question, passages, required=named_concepts(question),
                        issuer_names=(str(context.get("company_name") or ""), str(context.get("target_ticker") or "")))


def _coldstart_gap(context: dict[str, Any], refs: "list[EvidenceRef]", question: str) -> str:
    """A cold-start GAP: which filing was read, and that it does not state the answer."""
    name = context.get("company_name") or context.get("target_ticker") or "The company"
    filing = next((r for r in refs if r.kind in ("Business overview", "Filing excerpt")), None)
    read = (f"its {filing.source_form_type} filed {filing.source_filing_date}"
            if filing and filing.source_form_type else "its latest narrative filing")
    need = source_need(question)
    if need is not None:
        return (
            "**GAP — this is not in the filing FinGraph read.**\n\n"
            f"Question: *{question}*\n\n"
            f"{name}'s {read.removeprefix('its ')} was read in full, and it does not answer this: "
            f"the answer is in {need.document}, which FinGraph does not read for {name}. "
            "Nothing is stated rather than guessed.\n\n"
            f"**Where this would be found:** {need.where}"
        )
    return (
        "**GAP — the fetched filing does not state this.**\n\n"
        f"Question: *{question}*\n\n"
        f"{name} is not in the knowledge graph, so FinGraph fetched {read} from SEC EDGAR. "
        "None of the text read from it addresses the question, so nothing is stated "
        "rather than guessed.\n\n"
        + (
            "**Where this would be found:** a company this new has filed a prospectus and no 10-K "
            "yet; its first 10-K or 10-Q will carry the audited statements. The prospectus's "
            "own risk, business and financial-data sections were searched."
            if filing and filing.source_form_type.upper() in PROSPECTUS_FORMS else
            "**Where this would be found:** the financial statements (Item 8) of the 10-K, which "
            "the background ingestion of this issuer adds to the graph; ask again once it completes."
        )
    )


def facts_cold_start_payload(question: str, routing: Any, timer: Any,
                              route: str = "COLD_START") -> "dict[str, Any] | None":
    """A figure question about an issuer outside the graph, answered from SEC XBRL.

    Cold start reads only a filing's Item 1, so "What were Amazon's total
    revenues?" used to end in a GAP. SEC publishes every tagged figure of every
    10-K, so the figure is read there instead (:mod:`sec_facts`): ``STATED``
    with the accession cited, arithmetic ``DERIVED``, and a year the filer has
    not reported a ``GAP``. ``None`` means this is not a figure question (or
    the issuer has no CIK), and the caller carries on to its filing route.
    Shared by the JSON and streaming transports.
    """
    from .company_resolver import get_default_resolver

    from . import market_data

    kind = market_data.market_kind(question)
    if route == "KNOWN" and kind and kind != "forecast":
        return None   # an issuer in the graph keeps its own market-data handling (a forecast has none: refuse it)
    if not routing.ticker or not (kind or sec_facts.is_fact_question(
            question, names=(routing.entity_name or "", routing.ticker))):
        return None
    record = get_default_resolver().index.lookup_ticker(routing.ticker)
    if record is None or not record.cik:
        return None
    ticker = routing.ticker.upper()
    from .coldstart_synthesis import display_name

    name = display_name(routing.entity_name or record.name)
    with timer.stage("fetching"):
        if kind:
            # Price, market cap, forecast: not in any filing. Yahoo's quote is
            # EXTERNAL (QUALIFIED); the rest is refused with the reason.
            answer = market_data.answer_market_question(
                question, ticker, name, fetch_quote=market_data.fetch_quote)
        else:
            answer = sec_facts.answer_fact_question(
                question, cik=record.cik, ticker=ticker, name=name,
                fetch_concept=sec_facts.fetch_concept,
                # Yahoo is EXTERNAL: it may stand in for a company outside the
                # graph, never displace a STATED answer for one inside it.
                fetch_yahoo=sec_facts.fetch_yahoo_series if route == "COLD_START" else None)
    if answer is None:
        return None
    if answer.gap and not kind and route == "COLD_START" and answer.gap_kind == "no-concept":
        # XBRL does not tag this figure; the filing's own text may still state it,
        # so the narrative route gets its turn before the question is a GAP.
        return None

    refs = [EvidenceRef.from_evidence(e) for e in answer.evidence]
    graded = SECGradingAdapter().grade(answer.text, refs, question)
    used = cited_tags(answer.text, answer.tag_map)
    ingest = route == "COLD_START" and not answer.gap and answer.ask is not None
    if ingest:
        # An issuer the user asked about is worth keeping: ingest its history
        # in the background so the next question is answered from the graph.
        background_queue.enqueue_coldstart_sync(ticker)
    raw = getattr(timer, "elapsed_ms", 0.0)
    elapsed_ms = float(raw() if callable(raw) else raw)
    return answer_outcome(
        question, answer.text, route=route, ticker=ticker, graded=graded, evidence=refs,
        tag_map=answer.tag_map, timer=timer,
        graph={"seeds": [ticker], "nodes": answer.nodes, "edges": answer.edges},
        grounded=bool(used) and not graded.gap,
        flow="\n".join([
            f"FLOW ({'cold start' if route == 'COLD_START' else 'graph backed up by SEC'} — SEC XBRL facts):",
            f"  Question: {question}",
            f"  ├─ Issuer: {name} ({ticker}), CIK {record.cik}",
            f"  └─ Answer citing: {', '.join(f'[{t}]' for t in used) or 'none'}",
        ]),
        answered_by="market-data" if kind else "sec-xbrl",
        rag_backend="market-data" if kind else "sec-xbrl",
        rag_model="deterministic",
        gap=graded.gap or answer.gap,
        verdict=REFUSED if answer.gap else graded.verdict,
        graph_metrics=graph_metrics(max_hop_depth=2, node_count=len(answer.nodes),
                                    edge_count=len(answer.edges)),
        latency_ms=round(elapsed_ms, 2),
        elapsed_sec=round(elapsed_ms / 1000.0, 3),
        background_task_scheduled=ingest,
    )
