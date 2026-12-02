"""Financial synthesis and streaming prompt generation for Cold-Start JIT Graph RAG.

Injects multi-hop hybrid graph paths, evidence quotes, and primary SEC text
into a structured 5-section investment analysis and streams tokens via generators.
"""

from __future__ import annotations

import re
from typing import Any, Generator, Optional
from .traversal import format_provenance_ledger
from .provenance import (
    EvidenceRef,
    SECGradingAdapter,
    serialise_evidence_refs,
    grade_answer_with_refs,
    GradedAnswer,
)

SYNTHESIS_SYSTEM_PROMPT = """You are a senior financial analyst and investigative research director.
You synthesize investment insights by traversing financial knowledge graphs and analyzing primary SEC filings.

Your analysis must strictly follow this exact 5-section structure:
1. Executive Summary & Thesis
2. Direct Dependencies (1-hop)
3. Second-Order Contagion (Supply Chain / Competitors / Key Talent)
4. Capital Allocation & Margin Outlook
5. Verifiable Evidence Chain (Listing exact graph paths)

Rules:
- Be rigorous, dense, and factual.
- Ground all claims in the provided graph paths and SEC filing excerpts.
- In Section 5, quote the exact graph traversal chains from the Provenance Ledger.
- You may ONLY cite tags that appear in the evidence block. Do not invent a tag.
- Cite every factual claim using bracketed tags like [E1] or [E2].
- If you compute a value from cited facts, show the arithmetic so the derivation is visible.
- Never state a number that is not in the evidence and not derived from it.
- Do not use outside knowledge. If a fact is not in the evidence, treat it as unknown rather than supplying it.
"""


#: The live answer path: answer the reader's question from the tagged lines of
#: the filing that was just fetched. The five-section report above stays the
#: default for the benchmark runner and its tests.
ANSWER_SYSTEM_PROMPT = """You answer a question about a company using only a tagged evidence block taken from its latest SEC filing.

Every evidence line carries a bracketed tag like [E1]. Lines marked "Business overview" or "Filing excerpt" are verbatim text from the filing.

Rules:
- Use only the supplied evidence. If it does not contain the answer, say so plainly and say what is missing.
- You may ONLY cite tags that appear in the evidence. Cite every factual claim with its tag(s), e.g. [E3].
- Never state a number that is not in the evidence you cite, and show any arithmetic you do.
- Do not use outside knowledge, and do not mention any other company's figures.

Format (each sentence is checked against the tags it cites):
- Open with a one- or two-sentence direct answer, with citations. No preamble.
- If more detail helps, follow with "-" bullet points; each bullet is one complete sentence ending with its citation and a period.
- No headings, tables, or uncited closing summaries.
"""

_LEGAL_SUFFIX = re.compile(
    # "& Co" is part of a name ("JPMorgan Chase & Co"), not a legal suffix.
    r"(?<!&)[\s,]+(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|pbc|llc|lp|n\.?v|s\.?a|ag|se|holdings?)\.?$",
    re.I,
)


def display_name(sec_name: str) -> str:
    """A filer's name as a reader writes it: "COSTCO WHOLESALE CORP /NEW" -> "Costco Wholesale".

    SEC's conformed names carry state tags ("/DE", "/NEW") and legal suffixes,
    and many are in capitals. Presentation only: citations keep the ticker and
    the filing's own identifiers.
    """
    name = re.sub(r"\s*/\s*[A-Z]{2,4}\s*/?\s*$", "", (sec_name or "").strip())
    name = re.split(r"\s*\(", name)[0].strip()
    for _ in range(3):
        trimmed = _LEGAL_SUFFIX.sub("", name).strip(" ,")
        if trimmed == name or not trimmed:
            break
        name = trimmed
    if name.isupper() and len(name) > 4:
        name = " ".join(w.capitalize() if w.isalpha() else w for w in name.split())
    return name


class ColdStartSynthesizer:
    """Generates structured synthesis prompts and streams investment reports."""

    def __init__(
        self,
        system_prompt: str = SYNTHESIS_SYSTEM_PROMPT,
        grader: Optional[SECGradingAdapter] = None,
        report: bool = True,
    ) -> None:
        self.system_prompt = system_prompt
        self._grader = grader or SECGradingAdapter()
        #: ``True``: the five-section report. ``False``: answer the question.
        self.report = report

    def generate_prompts(
        self,
        target_ticker: str,
        query: str,
        paths: list[list[dict[str, Any]]],
        evidence_refs: list[EvidenceRef] | None = None,
        filing_text: str = "",
    ) -> tuple[str, str]:
        """Generate system and user prompts injecting hybrid paths and SEC text."""
        ledger = format_provenance_ledger(paths)
        evidence_block = ""
        if evidence_refs:
            evidence_block = f"\n=== EVIDENCE BLOCK ===\n{serialise_evidence_refs(evidence_refs)}\n"

        if not self.report:
            # The filing's text is already in the evidence block as tagged,
            # citable excerpts, so it is not repeated here untagged: a fact the
            # model can only read untagged is a fact it cannot cite.
            return self.system_prompt, (
                f"COMPANY: {target_ticker}\n"
                f"{evidence_block}\n"
                f"QUESTION: {query}\n\n"
                f"Answer using only the evidence above, citing tags like [E1] that appear in it."
            )

        user_content = (
            f"TARGET ENTITY: {target_ticker}\n"
            f"INVESTOR QUERY: {query}\n\n"
            f"=== MULTI-HOP GRAPH PROVENANCE LEDGER ===\n"
            f"{ledger}\n"
            f"{evidence_block}"
            f"=== PRIMARY SEC NARRATIVE EXCERPTS ===\n"
            f"{filing_text[:12000]}\n\n"
            f"Synthesize your investment report addressing the investor query using the required 5-section structure:\n"
            f"1. Executive Summary & Thesis\n"
            f"2. Direct Dependencies (1-hop)\n"
            f"3. Second-Order Contagion (Supply Chain / Competitors / Key Talent)\n"
            f"4. Capital Allocation & Margin Outlook\n"
            f"5. Verifiable Evidence Chain (Listing exact graph paths)"
        )
        return self.system_prompt, user_content

    def stream_synthesis(
        self,
        context_dict: dict[str, Any],
        client: Any = None,
        model: Optional[str] = None,
        extra_body: Optional[dict[str, Any]] = None,
    ) -> Generator[str, None, None]:
        """Stream incremental answer tokens via generator."""
        target_ticker = context_dict.get("target_ticker", "")
        query = context_dict.get("query", "")
        paths = context_dict.get("paths", [])
        filing_text = context_dict.get("filing_text", "")
        evidence_refs = context_dict.get("evidence_refs", [])

        system_msg, user_msg = self.generate_prompts(
            target_ticker=target_ticker,
            query=query,
            paths=paths,
            evidence_refs=evidence_refs,
            filing_text=filing_text,
        )

        if client is not None and hasattr(client, "chat"):
            model_name = model or "gpt-4o-mini"
            request: dict[str, Any] = dict(
                model=model_name,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": user_msg},
                ],
                stream=True,
                temperature=0.2,
            )
            if extra_body:
                request["extra_body"] = extra_body
            stream_resp = client.chat.completions.create(**request)
            for chunk in stream_resp:
                if chunk.choices and chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
            return

        if callable(client):
            res = client(system_msg, user_msg)
            if hasattr(res, "__iter__") and not isinstance(res, (str, bytes, dict)):
                for token in res:
                    yield str(token)
            else:
                yield str(res)
            return

        # No model configured: an evidence-only listing. This used to be a
        # canned five-section report ("Capital expenditure intensity reflects
        # ongoing commitments to resilient sourcing") that no evidence
        # supported, which the grader can only refuse. Every sentence here
        # cites a tag retrieval issued and states nothing beyond that line.
        # The filing's own description of the business leads: quoted verbatim,
        # it answers "what does the company do" without a model writing a word.
        evs = [ref.to_evidence() if hasattr(ref, "to_evidence") else ref for ref in evidence_refs]
        overview = [ev for ev in evs if getattr(ev, "kind", "") == "Business overview"]
        # Raw excerpts are there for a model to cite; listed, they are noise.
        others = [ev for ev in evs if getattr(ev, "kind", "") not in ("Business overview", "Filing excerpt")]
        name = display_name(str(context_dict.get("company_name") or "")) or target_ticker

        parts: list[str] = []
        if overview:
            src = overview[0].source
            where = " ".join(b for b in (src.form_type, f"filed {src.filing_date}" if src.filing_date else "") if b)
            label = name if name.upper() == target_ticker.upper() else f"{name} ({target_ticker})"
            parts.append(f"**What {label} does**, in its own words from its {where or 'filing'}:")
            parts.append("")
            for ev in overview:
                quote = re.sub(r"\s+", " ", str(ev.text or "")).strip()
                parts.append(f"> “{quote}” [{ev.tag}]")
                parts.append("")
        if overview:
            # Beside the filing's own words, a bare name with no filing behind
            # it ("Risk: Competition", shown "untraced") tells a reader nothing.
            others = [ev for ev in others if getattr(ev.source, "accession", "") or getattr(ev.source, "form_type", "")]
        lines: list[str] = []
        for ev in others[:8]:
            text = re.sub(r"\s+", " ", str(getattr(ev, "text", "") or "")).strip()
            # "Company: ANT" restates the question's own subject; it informs no one.
            if not text or (getattr(ev, "kind", "") == "Company" and text.upper() == target_ticker.upper()):
                continue
            kind = getattr(ev, "kind", "") or "Entity"
            lines.append(f"- {kind}: {text[:220]} [{ev.tag}].")
        if lines:
            parts.append("Also extracted from the filing:" if overview else
                         f"Evidence extracted from {target_ticker}'s filing (no language model "
                         f"configured, so no analysis is offered beyond the cited lines):")
            parts.extend(lines)
        if not parts:
            body = (
                f"No language model is configured and retrieval produced no citable "
                f"evidence for {target_ticker}, so there is nothing to report."
            )
        else:
            body = "\n".join(parts).strip()
        words = body.split(" ")
        for i, word in enumerate(words):
            yield word + (" " if i < len(words) - 1 else "")

    def grade_synthesis(
        self,
        answer: str,
        evidence_refs: list[EvidenceRef],
        question: str = "",
    ) -> GradedAnswer:
        """Grade a synthesized answer against evidence refs using SEC provenance rules.

        This enforces the provenance contract: provenance assigned by retrieval,
        never by model. Returns a GradedAnswer with per-sentence verdicts.
        """
        return self._grader.grade(answer, evidence_refs, question)
