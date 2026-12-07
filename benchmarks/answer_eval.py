#!/usr/bin/env python3
"""Answering + extraction strategy evaluation, in-process, no server, no model.

Why in-process
--------------
``sandbox_engine.qa_eval`` asks a running server, and a run with no reachable
model scores nothing. This harness calls the same code paths directly against
the LadybugDB file, so the parts of the system that do not need a model are
measured on every run, and the part that does is measured by its ceiling:

* **resolver**   -- ``fact_resolver.resolve_fact_answer``: deterministic answers,
  graded by ``qa_eval.grade`` (ground truth) and by the provenance grader.
* **llm-path retrieval** -- ``retrieve_financial_context`` + ``build_evidence``:
  is the ground-truth token in the evidence block at all? That is the ceiling
  for any model on the model path, and it is what the period-date fix moved.
* **isolation** -- evidence lines filed by an issuer other than the one the
  question is routed to. Target zero.
* **hybrid**     -- the shipped default: the resolver where it answers, the
  model path elsewhere. Without a model, the model-path questions are reported
  as "needs model" rather than guessed.

Extraction strategies are run on each issuer's own 10-K narrative (Chunk
nodes): the old no-client default (the Apple fixture), the deterministic rule
extractor, and the rule extractor behind verbatim-quote verification.

Usage::

    python -m benchmarks.answer_eval            # writes benchmarks/results/answer_eval.{json,md}
"""

from __future__ import annotations

import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sandbox_engine import answering
from sandbox_engine import graph_store
from sandbox_engine.coldstart_extract import ColdStartExtractor, _norm_text  # noqa: E402
from sandbox_engine.fact_resolver import resolve_fact_answer  # noqa: E402
from sandbox_engine.provenance import CITATION_RE, EvidenceRef, build_evidence, citation_tags, serialise_evidence_refs  # noqa: E402
from sandbox_engine.qa_eval import QUESTIONS, grade, norm  # noqa: E402
from sandbox_engine.router import EntityRoute, route_query  # noqa: E402

#: Machinery that must never leak into answer prose (ADR-0010).
_PROSE_DEFECTS = (
    ("provenance label", re.compile(r"\b(?:STATED|DERIVED|INFERRED|EXTERNAL)\s*[\u00b7|:]\s")),
    ("code fence", re.compile(r"```")),
    ("evidence header", re.compile(r"EVIDENCE\s+[\u2014-]\s+every line")),
    ("json fragment", re.compile(r"\{\s*\"[^\"]+\"\s*:")),
    ("placeholder", re.compile(r"(?<![\w'])(?:None|null|nan|undefined|NaN)(?![\w'])")),
    ("template marker", re.compile(r"<DOT>|\{\{|\}\}|<\w+>")),
)


def prose_defects(text: str) -> tuple[str, ...]:
    """Names of the machinery leaks in *text*, ignoring citation brackets."""
    body = CITATION_RE.sub(" ", text or "")
    return tuple(name for name, rx in _PROSE_DEFECTS if rx.search(body))

OUT = ROOT / "benchmarks" / "results"

#: Terms that must never appear in a non-AAPL extraction (AGENTS.md anti-leak).
APPLE_TERMS = re.compile(r"\b(?:apple|iphone|ipad|tsmc|taiwan semiconductor|foxconn|a16 bionic|tim cook)\b", re.I)


def _pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round(p / 100 * len(xs) + 0.5)) - 1))
    return round(xs[k], 1)


# ---------------------------------------------------------------------------
# Answering
# ---------------------------------------------------------------------------

def eval_answering(kg) -> dict:
    rows = []
    for cat, question, expect, negative in QUESTIONS:
        r = route_query(question, kg)
        row = {"category": cat, "question": question, "expect": expect,
               "negative": negative, "route": r.route.name, "ticker": r.ticker}
        known = r.route == EntityRoute.KNOWN

        # Resolver
        t0 = time.perf_counter()
        res = resolve_fact_answer(kg, question, r.ticker) if known else None
        row["resolver_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if res is not None:
            verdict, note = grade(expect, negative, res.text, True)
            cited = citation_tags(res.text)
            row.update(resolver="answered", resolver_verdict=verdict, resolver_note=note,
                       resolver_grade=res.graded.verdict, resolver_text=res.text,
                       cites_total=len(cited),
                       cites_traced=sum(1 for c in cited if c in res.tag_map),
                       prose_defects=list(prose_defects(res.text)))
        else:
            row.update(resolver="declined")

        # Model-path retrieval ceiling and isolation
        if known:
            t0 = time.perf_counter()
            fy = r.fiscal_year
            try:
                from sandbox_engine.fact_resolver import fiscal_year_for_question
                fy = fiscal_year_for_question(kg, question, r.ticker) or fy
            except Exception:
                pass
            nodes, edges, tag_map, _ = answering.retrieve_financial_context(
                kg, question, ticker=r.ticker, fiscal_year=fy,
                fiscal_quarter=r.fiscal_quarter, form_type=r.form_type)
            ev = build_evidence(nodes, kg, tag_map, edges, scope_ticker=r.ticker)
            block = serialise_evidence_refs([EvidenceRef.from_evidence(e) for e in ev])
            row["retrieval_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            row["evidence_lines"] = len(ev)
            row["evidence_chars"] = len(block)
            row["foreign_lines"] = sum(
                1 for e in ev if e.kind != "Company" and e.source.ticker
                and e.source.ticker.upper() != (r.ticker or "").upper())
            row["recall_hit"] = bool(expect) and norm(expect) in norm(block)
        rows.append(row)

    pos = [x for x in rows if not x["negative"]]
    neg = [x for x in rows if x["negative"]]
    answered = [x for x in rows if x["resolver"] == "answered"]
    correct = [x for x in answered if x["resolver_verdict"] == "PASS"]
    known_rows = [x for x in rows if x["route"] == "KNOWN"]
    pos_known = [x for x in pos if x["route"] == "KNOWN"]

    # Hybrid: resolver answer where it answered; model path elsewhere.
    hybrid_pass_without_model = sum(1 for x in pos if x.get("resolver_verdict") == "PASS")
    needs_model = [x for x in pos if x["resolver"] != "answered" and x["route"] == "KNOWN"]
    needs_model_reachable = sum(1 for x in needs_model if x.get("recall_hit"))
    not_routable = [x for x in pos if x["route"] != "KNOWN"]

    summary = {
        "questions": len(rows),
        "positives": len(pos),
        "negatives": len(neg),
        "resolver": {
            "answered": len(answered),
            "correct": len(correct),
            "wrong": len(answered) - len(correct),
            "precision": round(len(correct) / len(answered), 3) if answered else None,
            "coverage_of_positives": round(sum(1 for x in pos if x["resolver"] == "answered") / len(pos), 3),
            "supported_verdicts": sum(1 for x in answered if x.get("resolver_grade") == "SUPPORTED"),
            "citations_total": sum(x.get("cites_total", 0) for x in answered),
            "citations_traced": sum(x.get("cites_traced", 0) for x in answered),
            "prose_defect_answers": sum(1 for x in answered if x.get("prose_defects")),
            "negatives_answered": [x["question"] for x in neg if x["resolver"] == "answered"],
            "p50_ms": _pct([x["resolver_ms"] for x in answered], 50),
            "p95_ms": _pct([x["resolver_ms"] for x in answered], 95),
        },
        "model_path_retrieval": {
            "known_route_positives": len(pos_known),
            "recall_hits": sum(1 for x in pos_known if x.get("recall_hit")),
            "recall": round(sum(1 for x in pos_known if x.get("recall_hit")) / len(pos_known), 3) if pos_known else None,
            "mean_evidence_chars": round(statistics.mean(x["evidence_chars"] for x in known_rows)) if known_rows else 0,
            "p50_ms": _pct([x["retrieval_ms"] for x in known_rows], 50),
            "p95_ms": _pct([x["retrieval_ms"] for x in known_rows], 95),
        },
        "isolation": {
            "questions_with_foreign_evidence": sum(1 for x in known_rows if x["foreign_lines"]),
            "foreign_evidence_lines": sum(x["foreign_lines"] for x in known_rows),
        },
        "hybrid": {
            "correct_without_model": hybrid_pass_without_model,
            "needs_model": len(needs_model),
            "needs_model_with_answer_in_evidence": needs_model_reachable,
            "not_routable_positives": len(not_routable),
            "upper_bound_correct": hybrid_pass_without_model + needs_model_reachable,
        },
    }
    return {"summary": summary, "rows": rows}


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _narrative(kg, ticker: str, max_chars: int = 24000) -> str:
    """The issuer's own 10-K narrative, risk-factor and business text first."""
    rows = kg.execute(
        "MATCH (c:Company {ticker: $t})-[:SUBMITTED]->(f:Filing {form_type: '10-K'})"
        "-[:HAS_CHUNK]->(ch:NarrativeChunk) RETURN f.period_end_date, ch.id, ch.text",
        {"t": ticker},
    )
    rows = sorted(rows, key=lambda r: (str(r[0]), r[1]), reverse=True)
    latest = rows[0][0] if rows else None
    texts = [r[2] or "" for r in rows if r[0] == latest]
    scored = sorted(texts, key=lambda t: -len(re.findall(
        r"compet|supplier|risk|currency|interest rate|manufactur|customer|regulat", t, re.I)))
    out, n = [], 0
    for t in scored:
        if n + len(t) > max_chars:
            continue
        out.append(t)
        n += len(t)
    return "\n".join(out)


def eval_extraction(kg, tickers=("AAPL", "MSFT", "NVDA", "TSLA")) -> dict:
    strategies = {
        "fixture (old no-client default)": lambda: ColdStartExtractor(provider="mock"),
        "rules": lambda: ColdStartExtractor(provider="rules"),
        "rules + verify_quotes": lambda: ColdStartExtractor(provider="rules", verify_quotes=True),
    }
    results: dict[str, dict] = {}
    for name, make in strategies.items():
        per = {}
        for t in tickers:
            text = _narrative(kg, t)
            src = _norm_text(text)
            t0 = time.perf_counter()
            payload = make().extract_triples(text, target_ticker=t)
            ms = (time.perf_counter() - t0) * 1000
            rels = payload.relationships
            ents = {e.id: e for e in payload.entities}
            verbatim = sum(1 for r in rels if _norm_text(r.evidence_quote) in src)
            names_in_text = sum(
                1 for r in rels
                if (ents.get(r.target_id) and (
                    _norm_text(ents[r.target_id].name) in src
                    or ents[r.target_id].entity_type in ("Risk", "MacroVariable", "Manufacturing"))))
            leak = 0
            if t != "AAPL":
                blob = " ".join([e.name for e in payload.entities] + [r.evidence_quote for r in rels])
                leak = len(APPLE_TERMS.findall(blob))
            per[t] = {
                "relationships": len(rels),
                "verbatim_quotes": verbatim,
                "quote_faithfulness": round(verbatim / len(rels), 3) if rels else None,
                "target_named_in_text_or_topic": names_in_text,
                "apple_term_leaks": leak,
                "ms": round(ms, 1),
                "relations": sorted({r.relation for r in rels}),
                "sample": [
                    f"{r.relation} -> {ents[r.target_id].name if r.target_id in ents else r.target_id}: "
                    f"\"{r.evidence_quote[:120]}\""
                    for r in rels[:4]
                ],
            }
        rels_total = sum(v["relationships"] for v in per.values())
        results[name] = {
            "per_ticker": per,
            "relationships": rels_total,
            "quote_faithfulness": round(sum(v["verbatim_quotes"] for v in per.values()) / rels_total, 3)
            if rels_total else None,
            "apple_term_leaks_non_aapl": sum(v["apple_term_leaks"] for v in per.values()),
            "llm_calls": 0,
        }
    results["llm (configured provider)"] = {
        "status": "not measured",
        "reason": "no reachable model: the NVIDIA key is refused (403) on every hosted model and no local server is running",
    }
    return results


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def render(answer: dict, extraction: dict) -> str:
    s = answer["summary"]
    r, m, i, h = s["resolver"], s["model_path_retrieval"], s["isolation"], s["hybrid"]
    md = [
        "# Answering & Extraction Strategy Evaluation",
        "",
        f"- Questions: **{s['questions']}** ({s['positives']} with ground truth, {s['negatives']} negative controls), "
        "from `sandbox_engine/qa_eval.QUESTIONS`, run in-process against `data/sandbox.lbug`.",
        "- No model was reachable for this run, so model-path *answers* are not scored; their ceiling (is the "
        "answer in the evidence the model would see?) is.",
        "",
        "## Answering",
        "",
        "| Strategy | Answered | Correct | Wrong | Precision | Latency P50 / P95 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
        f"| Fact resolver (deterministic) | {r['answered']} | {r['correct']} | {r['wrong']} | "
        f"{r['precision']:.1%} | {r['p50_ms']} / {r['p95_ms']} ms |",
        "",
        f"- Resolver answers graded SUPPORTED by the provenance grader: **{r['supported_verdicts']} / {r['answered']}**.",
        f"- Citation traceability (every cited tag resolves to an issued ledger entry): "
        f"**{r['citations_traced']} / {r['citations_total']}** (target 100%).",
        f"- Answers whose prose carries pipeline machinery: **{r['prose_defect_answers']}** (target 0).",
        f"- Negative controls the resolver answered: {len(r['negatives_answered'])} "
        f"({'; '.join(r['negatives_answered']) or 'none'}). See *Eval-set defects* below.",
        "",
        "| Model path (retrieval ceiling) | Value |",
        "| --- | ---: |",
        f"| KNOWN-route positives | {m['known_route_positives']} |",
        f"| Ground truth present in evidence block | {m['recall_hits']} ({m['recall']:.1%}) |",
        f"| Mean evidence block size | {m['mean_evidence_chars']:,} chars |",
        f"| Retrieval latency P50 / P95 | {m['p50_ms']} / {m['p95_ms']} ms |",
        "",
        "| Company isolation | Value |",
        "| --- | ---: |",
        f"| KNOWN questions carrying another issuer's evidence | {i['questions_with_foreign_evidence']} |",
        f"| Foreign-issuer evidence lines | {i['foreign_evidence_lines']} |",
        "",
        "| Hybrid (shipped default) | Value |",
        "| --- | ---: |",
        f"| Correct with no model at all | {h['correct_without_model']} / {s['positives']} |",
        f"| Left to the model path | {h['needs_model']} (answer present in evidence for {h['needs_model_with_answer_in_evidence']}) |",
        f"| Not routable (no issuer named, or out of corpus) | {h['not_routable_positives']} |",
        f"| Upper bound with a perfect model | {h['upper_bound_correct']} / {s['positives']} |",
        "",
        "## Extraction",
        "",
        "| Strategy | Relationships (4 issuers) | Verbatim quote rate | Apple-term leaks in non-AAPL | LLM calls |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for name, v in extraction.items():
        if "status" in v:
            md.append(f"| {name} | — | — | — | {v['status']} |")
            continue
        qf = "n/a" if v["quote_faithfulness"] is None else f"{v['quote_faithfulness']:.1%}"
        md.append(f"| {name} | {v['relationships']} | {qf} | {v['apple_term_leaks_non_aapl']} | 0 |")
    md += ["", "Per issuer (rules + verify_quotes):", ""]
    best = extraction.get("rules + verify_quotes", {}).get("per_ticker", {})
    for t, v in best.items():
        md.append(f"- **{t}**: {v['relationships']} relationships, {v['ms']} ms, relations {', '.join(v['relations'])}")
        for smp in v["sample"][:2]:
            md.append(f"  - {smp}")
    md += ["", "## Per-question (resolver)", "", "| Q | Route | Resolver | Verdict | Grader |", "| --- | --- | --- | --- | --- |"]
    for x in answer["rows"]:
        md.append(
            f"| {x['question'][:80]} | {x['route']} | {x['resolver']} | {x.get('resolver_verdict', '')} | "
            f"{x.get('resolver_grade', '')} |")
    return "\n".join(md) + "\n"


def main() -> None:
    kg = graph_store.KnowledgeGraph(graph_store.resolve_db_path())
    t0 = time.perf_counter()
    answer = eval_answering(kg)
    extraction = eval_extraction(kg)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "answer_eval.json").write_text(
        json.dumps({"answering": answer, "extraction": extraction,
                    "wall_seconds": round(time.perf_counter() - t0, 1)}, indent=2, default=str),
        encoding="utf-8")
    (OUT / "answer_eval.md").write_text(render(answer, extraction), encoding="utf-8")
    print(json.dumps({"answering": answer["summary"],
                      "extraction": {k: {kk: vv for kk, vv in v.items() if kk != "per_ticker"}
                                     for k, v in extraction.items()}}, indent=2))


if __name__ == "__main__":
    main()
