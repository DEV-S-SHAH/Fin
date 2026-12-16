/* Rendering for an answer and everything the grader said about it.
 *
 * Two decisions here are inherited deliberately from the old page, because they
 * are about honesty rather than looks:
 *
 *   1. The violations block sits *above* the answer, not in a tab, not behind a
 *      disclosure. It is the one thing a reader must not miss, and it is capped
 *      at three plain-English lines by the server precisely so it can sit in the
 *      reading path.
 *   2. The verdict chip is the grader's verdict. Not `grounded`, which only
 *      asks whether the model cited something: a model that invents a figure and
 *      cites a real tag satisfies that and still fails, and colouring it green
 *      would be a lie the interface tells on purpose.
 */

import { groupSources, isReported, provenanceSummary, chipName, relatedCard } from "./sources.js";
import { followupList } from "./followups.js";
import { fetchRelated } from "./api.js";
import { announce, clear, el, md, prettyType, typeOf } from "./util.js";

/* The logo on a source card: the cited site's own favicon, a FinGraph mark for
 * its own answers, and a lettered badge when the icon will not load. */
function sourceLogo(card) {
  const badge = () => el("span", {
    class: "srccard__logo srccard__logo--letter", "aria-hidden": "true",
    // sec.gov often refuses its favicon; "S" alone would read as any other site.
    text: card.host === "sec.gov" ? "SEC" : (card.host || card.title || "?").charAt(0).toUpperCase(),
  });
  const src = card.internal ? "/static/fingraph-logo.png" : card.icon;
  if (!src) return badge();
  const img = el("img", {
    class: "srccard__logo", src, alt: "", width: "20", height: "20",
    loading: "lazy", referrerpolicy: "no-referrer", "aria-hidden": "true",
  });
  img.addEventListener("error", () => img.replaceWith(badge()), { once: true });
  return img;
}

/* Hovering or keyboard-focusing a citation opens the filing it points at, with
 * the quoted line. One card exists at a time. Everything in it comes from the
 * records retrieval issued; the same links are in the Sources list for touch. */
let citeCard = null;
let citeTimer = 0;

function hideCiteCard() {
  clearTimeout(citeTimer);
  citeCard?.remove();
  citeCard = null;
}

function leaveCiteCard() {
  clearTimeout(citeTimer);
  citeTimer = window.setTimeout(hideCiteCard, 160);
}

function showCiteCard(chip, card) {
  hideCiteCard();
  const quote = card.quotes.find((q) => q.tag === chip.dataset.tag);
  const facts = card.kind === "filing"
    ? [card.formLabel, card.period, card.filed ? `Filed ${card.filed}` : ""]
    : [card.subtitle, card.host];
  citeCard = el("div", { class: "citecard", role: "group", "aria-label": `Source ${chip.dataset.tag}` }, [
    el("div", { class: "citecard__head" }, [
      sourceLogo(card),
      el("span", { class: "citecard__title", text: card.title }),
      quote?.provenance
        ? el("span", { class: `source__prov source__prov--${quote.provenance.toLowerCase()}`, text: quote.provenance })
        : null,
    ].filter(Boolean)),
    el("div", { class: "citecard__meta", text: facts.filter(Boolean).join(" · ") }),
    quote ? el("div", { class: "citecard__quote", text: quote.text }) : null,
    card.url ? el("a", {
      class: "citecard__link", href: card.url, target: "_blank", rel: "noopener noreferrer",
      text: `Open on ${card.host} ↗`,
    }) : null,
  ].filter(Boolean));
  citeCard.addEventListener("pointerenter", () => clearTimeout(citeTimer));
  citeCard.addEventListener("pointerleave", leaveCiteCard);
  document.body.append(citeCard);

  const at = chip.getBoundingClientRect();
  const width = citeCard.offsetWidth;
  const height = citeCard.offsetHeight;
  const left = Math.max(8, Math.min(window.innerWidth - width - 8, at.left + at.width / 2 - width / 2));
  const above = at.top - height - 8;
  citeCard.style.left = `${left}px`;
  citeCard.style.top = `${above >= 8 ? above : at.bottom + 8}px`;
}

function attachCiteCard(chip, card) {
  chip.addEventListener("pointerenter", (event) => {
    if (event.pointerType !== "mouse") return;
    clearTimeout(citeTimer);
    citeTimer = window.setTimeout(() => showCiteCard(chip, card), 120);
  });
  chip.addEventListener("pointerleave", leaveCiteCard);
  chip.addEventListener("focus", () => { if (chip.matches(":focus-visible")) showCiteCard(chip, card); });
  chip.addEventListener("blur", () => { if (!citeCard?.matches(":hover")) leaveCiteCard(); });
}

if (typeof document !== "undefined") {
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") hideCiteCard(); });
  document.addEventListener("pointerdown", (event) => { if (!citeCard?.contains(event.target as Node)) hideCiteCard(); });
  document.addEventListener("scroll", (event) => { if (!citeCard?.contains(event.target as Node)) hideCiteCard(); }, true);
}

/* Each word's first appearance is remembered, so a block that is rebuilt resumes
 * its words' fades (a negative delay) instead of starting them again. */
const WORD_FADE_MS = 300;
const wordTimes = new WeakMap<Element, number[]>();

function fadeNewWords(block, born, index) {
  const now = performance.now();
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const parts = node.textContent.split(/(\s+)/).filter(Boolean);
    const out = parts.map((part) => {
      if (!part.trim()) return part;
      const at = born[index] ?? (born[index] = now);
      index += 1;
      if (now - at >= WORD_FADE_MS) return part;
      return el("span", { class: "word-in", style: `animation-delay:${Math.round(at - now)}ms`, text: part });
    });
    if (out.some((part) => typeof part !== "string")) node.replaceWith(...out);
  }
  return index;
}

/* What each streamed block was built from, and how many words it holds. */
const blockSource = new WeakMap<Node, { html: string; words: number }>();

/** Bring `body` up to date with the text so far. Leading blocks that have not
 *  changed stay in the DOM, so a step costs layout for the growing end only. */
export function renderStream(body, text) {
  const next = document.createElement("template");
  next.innerHTML = md(text);
  tightenCitations(next.content);
  const blocks = Array.from(next.content.children);
  const born = wordTimes.get(body) || [];
  wordTimes.set(body, born);

  let kept = 0;
  let index = 0;
  for (; kept < blocks.length; kept += 1) {
    const source = body.childNodes[kept] && blockSource.get(body.childNodes[kept]);
    if (!source || source.html !== blocks[kept].outerHTML) break;
    index += source.words;
  }
  while (body.childNodes.length > kept) body.lastChild.remove();
  for (const block of blocks.slice(kept)) {
    const html = block.outerHTML;
    const first = index;
    index = fadeNewWords(block, born, index);
    blockSource.set(block, { html, words: index - first });
    body.append(block);
  }
}

/* A citation sits against its word, and the sentence's punctuation comes before
 * it ("years.[E35]"). Only spacing and order change, never a word or a tag. */
function tightenCitations(body) {
  for (const cite of body.querySelectorAll(".cite")) {
    const before = cite.previousSibling;
    // A chip following another chip: the run was handled from its first one.
    if (before?.nodeType === 3 && !before.textContent.trim() && before.previousSibling?.classList?.contains("cite")) {
      before.remove();
      continue;
    }
    if (before?.nodeType !== 3) continue;
    before.textContent = before.textContent.trimEnd();
    let last = cite;
    while (last.nextSibling) {
      const next = last.nextSibling;
      if (next.classList?.contains("cite")) last = next;
      else if (next.nodeType === 3 && !next.textContent.trim() && next.nextSibling?.classList?.contains("cite")) last = next.nextSibling;
      else break;
    }
    const after = last.nextSibling;
    const mark = after?.nodeType === 3 ? /^\s*([.,;:])/.exec(after.textContent) : null;
    if (!mark) continue;
    after.textContent = after.textContent.slice(mark[0].length);
    if (!/[.,;:…]$/.test(before.textContent)) before.textContent += mark[1];
  }
}

/* Under each quoted passage, the filing and item it was quoted from. */
function labelQuotes(body, res) {
  const byTag = new Map<string, any>((res.sources || []).map((s) => [s.tag, s]));
  for (const quote of body.querySelectorAll("blockquote")) {
    const src = byTag.get(quote.querySelector(".cite")?.dataset.tag);
    if (!src || src.kind !== "filing") continue;
    const period = src.fiscal_year ? `FY${src.fiscal_year}` : "";
    const item = String(src.section || "").split(".")[0];
    const where = [[src.form, period].filter(Boolean).join(" "), item].filter(Boolean).join(" · ");
    if (where) quote.append(el("span", { class: "quote-where", text: where }));
  }
}

function comparisonView(c) {
  const cites = (tags) => tags.map((tag) => el("button", { class: "cite", type: "button", "data-tag": tag, text: tag }));
  const row = (name, value, tags, className = "") => el("tr", { class: className }, [
    el("th", { scope: "row", text: name }),
    el("td", {}, [value, ...cites(tags)]),
  ]);
  return el("div", { class: "prose compare" }, [
    el("p", {}, [el("strong", { text: c.headline })]),
    el("table", {}, [
      el("thead", {}, [el("tr", {}, [el("th", { scope: "col", text: "Period" }), el("th", { scope: "col", text: c.label })])]),
      el("tbody", {}, [
        ...c.rows.map((r) => row(r.period.charAt(0).toUpperCase() + r.period.slice(1), r.value, r.tags)),
        row("Change", c.change.value, c.change.tags, "compare__change"),
      ]),
    ]),
    el("p", { class: "compare__calc", text: c.calculation }),
  ]);
}

/* Related links per answer, fetched once for the button and the panel. */
const relatedCache = new WeakMap<object, Promise<any[]>>();

/* An evidence line as the server serialises it: "[E3] STATED · text  ⟵ AAPL · 10-K ...".
 * Display only: the tag and provenance were assigned by retrieval, and this
 * reads them back; it never decides one. */
function parseEvidenceLine(line) {
  const m = /^\[(E\d+)\]\s+(STATED|DERIVED|INFERRED|EXTERNAL|GAP)\s+·\s+([\s\S]*?)(?:\s+⟵\s+([\s\S]*))?$/.exec(String(line || ""));
  return m ? { tag: m[1], provenance: m[2], text: m[3].trim(), cite: (m[4] || "").trim() } : null;
}

const VERDICTS = {
  SUPPORTED: {
    label: "Supported",
    desc: "Every sentence in this answer rests on a fact in the evidence it cites.",
  },
  QUALIFIED: {
    label: "Qualified",
    desc: "Nothing failed, but part of the answer is hedged or reaches past the filings.",
  },
  PARTIAL: {
    label: "Partial",
    desc: "Everything stated is backed by cited filings, but the answer is incomplete: something the question asked for is flagged as a gap, or was left out and is listed below.",
  },
  REFUSED: {
    label: "Refused",
    desc: "At least one sentence is not supported by the evidence it cites.",
  },
  /* The live-fetch path synthesises an answer from a filing that was not in the
   * graph when the session started, so there is no stored evidence to grade it
   * against. Saying "supported" there would be a claim nobody checked, and the
   * grader genuinely never ran. */
  SYNTHESISED: {
    label: "Live retrieval",
    desc: "This answer was written from a filing fetched just now and has not been graded. An ingest of that filing is queued, and the next answer about it will be checked against stored evidence.",
  },
};

/* A direct answer (route GENERAL) is general knowledge with every sentence
 * tagged EXTERNAL by the server. It reduces to QUALIFIED like any answer that
 * reaches past the filings, but "hedged or reaches past the filings" undersells
 * what happened: no filing was consulted at all, on purpose. */
const GENERAL_VERDICT = {
  QUALIFIED: {
    label: "General knowledge",
    desc: "Answered directly, without searching the filings: this explains a concept and makes no claim about any company. Ask about a named company to get figures cited from its SEC filings.",
  },
  REFUSED: {
    label: "Not answered",
    desc: "FinGraph could not explain this from its glossary, and no language model was available.",
  },
};

/* What each retrieval tag means to a reader, in the units they count in. */
const TAG_WORD = {
  STATED: "reported", DERIVED: "calculated", INFERRED: "inferred", EXTERNAL: "outside the filings", GAP: "not found",
};
const TAG_MEANING = {
  STATED: "taken directly from the filing", DERIVED: "worked out from reported figures, arithmetic shown",
  INFERRED: "a hedged reading that leans on a reported figure", EXTERNAL: "from outside the filings",
  GAP: "the filings do not answer this",
};

const MIX_COLORS = {
  STATED: "var(--green)",
  DERIVED: "var(--derived)",
  INFERRED: "var(--caution)",
  EXTERNAL: "var(--external)",
  GAP: "var(--red)",
};

/* The figures an investor looks for first. Matched against a whole label
 * ("Free cash flow", "Net income (loss)"), never inside a sentence. */
const METRIC = /^(total\s+)?(net\s+)?(revenues?|sales|net\s+income|net\s+earnings|operating\s+income|gross\s+(profit|margin)|ebitda|adjusted\s+ebitda|free\s+cash\s+flow|operating\s+cash\s+flow|eps|diluted\s+eps|earnings\s+per\s+share)\b/i;

export class AnswerView {
  counts: any;
  handlers: any;
  panels: any;
  pipelineEl: any;
  /**
   * @param {{onCite: (id: string) => void, onTab: (name: string) => void}} handlers
   */
  constructor(handlers: any = {}) {
    this.handlers = handlers;
    /* The studio's chat hands in a fresh set of hosts per message; the answer
     * and provenance pages use the fixed tab panels in their HTML. */
    this.panels = handlers.panels || {
      answer: document.getElementById("tab-answer"),
      sources: document.getElementById("tab-sources"),
      trace: document.getElementById("tab-trace"),
      provenance: document.getElementById("tab-provenance"),
    };
    this.counts = handlers.counts || {
      sources: document.getElementById("tab-n-sources"),
      provenance: document.getElementById("tab-n-provenance"),
    };
    // Pipeline strip lives inside tab-answer; preserve it across renders
    this.pipelineEl = document.getElementById("pipeline");
  }

  /* ── states ──────────────────────────────────────────────────────────── */

  empty(message = "Ask a question and the answer lands here, with every source it leaned on.") {
    this.#hidePipeline();
    clear(this.panels.answer).append(
      el("div", { class: "empty" }, [
        el("span", { class: "empty__icon", html: ICON_SEARCH }),
        el("strong", { text: "No question yet" }),
        el("span", { text: message }),
      ]),
    );
    clear(this.panels.sources).append(el("div", { class: "empty", text: "The entities the answer cites show up here." }));
    clear(this.panels.trace).append(el("div", { class: "empty", text: "The retrieval path shows up here after a question." }));
    clear(this.panels.provenance).append(
      el("div", { class: "empty", text: "Every sentence in the answer, with the rule that judged it." }),
    );
    this.counts.sources.textContent = "";
    this.counts.provenance.textContent = "";
  }

  /** The loading state. `streamed` is the partial text, if any has arrived. */
  pending(question, streamed = "") {
    this.#hidePipeline();
    const body = el("div", { class: "prose", html: streamed ? md(streamed) : "" });
    if (streamed) body.append(el("span", { class: "caret", text: "▍" }));
    clear(this.panels.answer).append(body);
  }

  error(message) {
    this.#hidePipeline();
    clear(this.panels.answer).append(
      el("p", { class: "notice notice--bad" }, [el("span", { html: ICON_ALERT }), el("span", { text: message })]),
    );
    this.emptyProvenance("No answer to grade: the last question failed.");
    clear(this.panels.trace);
  }

  emptyProvenance(message) {
    clear(this.panels.provenance).append(el("div", { class: "empty", text: message }));
    this.counts.provenance.textContent = "";
    this.counts.sources.textContent = "";
  }

  /** Append streamed text without rebuilding the panel — called per token. */
  appendStream(text) {
    const body = this.panels.answer.querySelector(".prose");
    if (!body) return;
    renderStream(body, text);
    body.append(el("span", { class: "caret", text: "▍" }));
    // Pipeline should be hidden once streaming starts (answer is composing)
    this.#hidePipeline();
  }

  #showPipeline() {
    if (this.pipelineEl) this.pipelineEl.hidden = false;
  }

  #hidePipeline() {
    if (this.pipelineEl) this.pipelineEl.hidden = true;
  }

  /* ── the real thing ──────────────────────────────────────────────────── */

  render(res) {
    this.#hidePipeline();
    this.#renderAnswer(res);
    this.#renderSources(res);
    this.#renderTrace(res);
    this.#renderProvenance(res);
  }

  #renderAnswer(res) {
    const tagMap = res.tag_map || {};
    const nodesById = new Map(((res.graph || {}).nodes || []).map((n) => [n.id, n]));
    const meta = el("div", { class: "meta-row" });

    const chip = (text, className = "", title = "") =>
      el("span", { class: `chip ${className}`.trim(), text, title });

    meta.append(chip(`asked: ${(res.question || "").slice(0, 64)}`, "", "the question that produced this answer"));
    if (res.context_entities) {
      meta.append(chip(`${res.context_entities} entities · ${res.context_edges ?? 0} rels`, "",
        "the size of the subgraph handed to the model"));
    }
    if (res.route) meta.append(chip(res.route.toLowerCase(), "chip--accent", "which retrieval route answered this"));
    if (res.latency_ms || res.elapsed_sec) {
      const seconds = res.elapsed_sec ?? (res.latency_ms ? res.latency_ms / 1000 : null);
      meta.append(chip(seconds ? `${seconds.toFixed(1)}s` : "", "", "retrieval + generation time"));
    }

    const fragments = this.handlers.compact ? [] : [meta];

    /* A model call that never came back. It is rendered before anything else
     * and, critically, without a verdict -- #verdictCard falls back to REFUSED
     * for any response that carries no verdict of its own, so a 503 with the
     * verdict omitted would have put "At least one sentence is not supported by
     * the evidence it cites" back on the screen. That sentence is a claim about
     * an answer, and here there is no answer and no grading; showing it tells
     * the reader their question failed on evidence grounds when in fact the
     * model was overloaded and never wrote anything. */
    if (res.status === "error") {
      fragments.push(el("div", { class: "violations" }, [
        el("div", { class: "violations__title" }, [
          el("span", { html: ICON_ALERT }),
          el("span", { text: "the model did not answer" }),
        ]),
        el("p", { class: "violations__note", text: res.error || res.text || "the model call failed" }),
        el("p", {
          class: "violations__note",
          text: "Nothing was graded and nothing was refused: the retrieval above ran, and the "
            + "generation step did not. This is a failure of the model service, not of the evidence.",
        }),
      ]));
      this.panels.answer.classList.add("is-failed");
    } else {
      this.panels.answer.classList.remove("is-failed");
    }

    /* violations — first, unmissable, in the reading path */
    const violations = res.violations || [];
    if (violations.length) {
      fragments.push(el("div", { class: "violations" }, [
        el("div", { class: "violations__title" }, [
          el("span", { html: ICON_ALERT }),
          el("span", { text: "the grader refused part of this answer" }),
        ]),
        el("ul", {}, violations.map((v) => el("li", { text: v }))),
      ]));
    }

    /* No verdict card on a failed call. #verdictCard substitutes REFUSED for
     * any response without a verdict of its own, so rendering it here would
     * replace the honest failure notice above with a grading judgement that was
     * never made. The violations block above is likewise the grader's, and stays
     * empty because the grader never ran. */
    /* Conversation, the catalogue and a "which company?" prompt make no claim,
     * so the grader never ran. #verdictCard would substitute REFUSED for the
     * missing verdict, which is the false "refused" this guard prevents. */
    const noVerdictToShow = !res.verdict
      && (res.route === "AMBIGUOUS" || res.status === "retry");
    const status = res.status !== "error" && !noVerdictToShow ? this.#provenanceLine(res) : null;
    if (status) fragments.push(status);

    /* The table replaces the sentences only on a clean answer: with anything
     * refused or flagged, the graded sentences themselves are what is shown. */
    const tabled = res.comparison && res.verdict === "SUPPORTED" && !violations.length;
    const body = tabled
      ? comparisonView(res.comparison)
      : el("div", { class: "prose", html: md(res.text || res.answer || "") });
    body.addEventListener("click", (event) => {
      const button = event.target.closest(".cite");
      if (!button) return;
      const tag = button.dataset.tag;
      if (proof && (res.sources || []).some((s) => s.tag === tag && s.quote)) {
        this.handlers.onProof.show(() => this.#proofViews(res), proof, "sources", tag);
        return;
      }
      const id = tagMap[button.dataset.tag];
      // A tag the retriever never issued cannot be focused, and a citation chip
      // that goes nowhere teaches the reader that citations are decorative.
      if (id) this.handlers.onCite?.(id);
      else toastInline(button, "that tag was never issued by the retriever");
    });
    this.#decorateProse(body, res);
    fragments.push(body);

    if (this.handlers.onProof && status && !status.hasAttribute("open")) {
      const head = status.querySelector("summary");
      head.addEventListener("click", (event) => {
        event.preventDefault();
        this.handlers.onProof.toggle(() => this.#proofViews(res), head, "provenance");
      });
    }

    /* The studio shows sources and proof beside the chat; the answer and
     * provenance pages have no side panel and keep the list under the answer. */
    const proof = this.handlers.onProof ? this.#proofButton(res, body) : null;
    const sourceList = proof ? null : this.#sourceFooter(res);
    if (proof) fragments.push(proof);
    if (sourceList) fragments.push(sourceList);

    /* A clean answer has nothing to warn about, so its status line joins the
     * Sources row: one place for where the answer came from. A verdict short of
     * supported, an omission or a flagged figure stays on its own line. */
    const clean = status?.classList.contains("provline--ok")
      && !status.querySelector(".provline__chip--status, .provline__chip--bad");
    if (proof && clean) {
      // The dot and "includes calculations" join the button; the note opens in the panel.
      proof.querySelector(".proofbtn__text").before(status.querySelector(".provline__dot"));
      const calculated = status.querySelector(".provline__head .provline__chip");
      if (calculated) proof.append(calculated);
      proof.classList.add("proofbtn--ok");
      fragments.splice(fragments.indexOf(status), 1);
    }
    if (sourceList && clean) {
      const head = sourceList.querySelector("summary");
      head.querySelector(".srcfoot__count").after(status.querySelector(".provline__dot"));
      const calculated = status.querySelector(".provline__head .provline__chip");
      if (calculated) head.querySelector(".srcfoot__chev").before(calculated);
      sourceList.append(status.querySelector(".provline__body"));
      sourceList.classList.add("srcfoot--ok");
      fragments.splice(fragments.indexOf(status), 1);
    }

    if (sourceList) this.#addRelated(res, sourceList);

    const followups = this.#followups(res);
    if (followups) fragments.push(followups);

    if (res.reasoning && !this.handlers.compact) {
      const details = el("details", { class: "reasoning" }, [
        el("summary", { text: `Model reasoning (${res.rag_model || "model"})` }),
        el("div", { class: "reasoning__body", text: res.reasoning }),
      ]);
      fragments.push(details);
    }

    if (res.gap) {
      fragments.push(el("p", { class: "notice notice--note" }, [
        el("span", { html: ICON_INFO }),
        el("span", { text: "The corpus does not support an answer to this question, so the text above is a rendered gap rather than an answer. The Provenance tab shows the rules applied to what the model wrote before the replacement." }),
      ]));
    }

    clear(this.panels.answer).append(...fragments);
  }

  /* Display-only passes over the rendered answer. No word or figure changes:
   * key metrics get a class, and each citation chip gets a card naming the
   * document it points at, so a reader can see that without clicking. */
  #decorateProse(body, res) {
    hideCiteCard();
    tightenCitations(body);
    labelQuotes(body, res);
    const byTag = new Map();
    for (const card of groupSources(res.sources)) {
      for (const tag of card.tags) byTag.set(tag, card);
    }
    for (const chip of body.querySelectorAll(".cite")) {
      const card = byTag.get(chip.dataset.tag);
      if (!card) continue;
      chip.removeAttribute("title");
      chip.setAttribute("aria-label", [chip.dataset.tag, card.title, card.period].filter(Boolean).join(", "));
      attachCiteCard(chip, card);
    }
    for (const node of body.classList.contains("compare") ? [] : body.querySelectorAll("strong, th, td:first-child")) {
      if (METRIC.test(node.textContent.trim()) && node.textContent.trim().length <= 48) node.classList.add("metric");
    }
  }

  /* Yahoo Finance and news about the cited companies. They are not evidence, so
   * every list says so and no figure, tag or verdict depends on them. */
  #relatedLinks(res): Promise<any[]> {
    let links = relatedCache.get(res);
    if (!links) {
      const tickers = [...new Set<string>((res.sources || []).map((s) => s.ticker).filter(Boolean))].slice(0, 3);
      links = Promise.all(tickers.map((t) => fetchRelated(t)))
        .then((replies) => replies.flatMap((r: any) => r.links || []).map(relatedCard).filter((c) => c.url))
        .catch(() => []); // an optional extra: the cited sources are complete without it
      relatedCache.set(res, links);
    }
    return links;
  }

  #relatedList(links) {
    return [
      el("p", { class: "srcrelated", text: "Related, not used in this answer" }),
      el("ol", { class: "srcrows" }, links.map((c) => el("li", { class: "srcrow" }, [
        el("a", { class: "srcrow__main", href: c.url, target: "_blank", rel: "noopener noreferrer" }, [
          sourceLogo({ ...c, title: c.publisher }),
          el("span", { class: "srcrow__text" }, [
            el("span", { class: "srcrow__title", text: c.title }),
            el("span", { class: "srcrow__meta", text: c.meta }),
          ]),
        ]),
      ]))),
    ];
  }

  /* One logo per site or publisher, cited ones first, overlapping. */
  #fillStack(stack, cards, links) {
    const faces = new Map();
    for (const card of cards) faces.set(card.host || card.title, card);
    for (const c of links) {
      const key = c.host || c.publisher;
      if (!faces.has(key)) faces.set(key, { ...c, title: c.publisher });
    }
    const all = [...faces.values()];
    clear(stack).append(...all.slice(0, 4).map(sourceLogo));
    if (all.length > 4) stack.append(el("span", { class: "srccard__logo srccard__logo--letter", text: `+${all.length - 4}` }));
  }

  async #addRelated(res, sourceList) {
    const links = await this.#relatedLinks(res);
    if (!links.length) return;
    sourceList.append(...this.#relatedList(links));
    this.#fillStack(sourceList.querySelector(".srcfoot__logos"), groupSources(res.sources), links);
    sourceList.querySelector(".srcfoot__count").append(` · ${links.length} related`);
  }

  /* The row under a studio answer: the source logos, and what is behind them. */
  #proofButton(res, body) {
    const cards = groupSources(res.sources);
    if (!cards.length) return null;
    const lines = cards.reduce((n, c) => n + c.quotes.length, 0);
    const docs = cards.length === 1 ? chipName(cards[0]) : `${cards.length} documents`;
    const stack = el("span", { class: "srcfoot__logos", "aria-hidden": "true" });
    const count = el("span", {
      class: "srcfoot__count",
      text: lines ? `${docs} · ${lines} cited ${lines === 1 ? "line" : "lines"}` : docs,
    });
    const button = el("button", { type: "button", class: "proofbtn", "aria-expanded": "false" }, [
      stack,
      el("span", { class: "proofbtn__text" }, [el("span", { class: "proofbtn__title", text: "Sources and proof" }), count]),
    ]);
    button.addEventListener("click", () => this.handlers.onProof.toggle(() => this.#proofViews(res), button));
    this.#fillStack(stack, cards, []);
    this.#relatedLinks(res).then((links) => {
      if (!links.length) return;
      this.#fillStack(stack, cards, links);
      count.append(` · ${links.length} related`);
    });
    return button;
  }

  /** Open this answer's details in the side panel, from a button under it. */
  openDetails(res, tab, trigger) {
    this.handlers.onProof.toggle(() => this.#proofViews(res), trigger, tab);
  }

  /* Everything behind one answer, by tab: the documents and quoted lines, the
   * verdict and how each sentence was judged, and how it was retrieved. */
  #proofViews(res) {
    const cards = groupSources(res.sources);
    const tagMap = res.tag_map || {};
    const section = (title, children) => el("section", { class: "proof__section" }, [
      el("h3", { class: "proof__heading", text: title }), ...children,
    ]);

    const sources: Node[] = [];
    if (cards.length) {
      const documents = el("ol", { class: "srcrows" }, cards.map((card) => el("li", { class: "srcrow" }, [this.#sourceRow(card)])));
      const list = section("Documents", [documents]);
      this.#relatedLinks(res).then((links) => { if (links.length) list.append(...this.#relatedList(links)); });
      sources.push(list);
    } else {
      sources.push(el("div", { class: "empty", text: "This answer cites no documents." }));
    }
    const quotes = cards.flatMap((card) => card.quotes);
    if (quotes.length) {
      sources.push(section("Evidence quoted", quotes.map((q) => el("div", {
        class: `proofev proofev--${String(q.provenance || "stated").toLowerCase()}`, "data-evidence": q.tag, tabindex: "-1",
      }, [
        el("div", { class: "proofev__head" }, [
          el("button", {
            class: "cite", type: "button", text: q.tag, title: "Show this fact in the graph",
            "aria-label": `Show ${q.tag} in the graph`,
            onclick: () => { const id = tagMap[q.tag]; if (id) this.handlers.onCite?.(id); },
          }),
          q.provenance
            ? el("span", { class: `source__prov source__prov--${q.provenance.toLowerCase()}`, text: q.provenance, title: TAG_MEANING[q.provenance] || "" })
            : null,
        ].filter(Boolean)),
        el("q", { class: "proofev__quote", text: q.text }),
        q.cite ? el("div", { class: "proofev__cite", text: q.cite }) : null,
      ].filter(Boolean)))));
    }

    const cited = new Set(res.used_tags || []);
    const rest = (res.evidence_refs || []).map(parseEvidenceLine).filter((e) => e && !cited.has(e.tag));
    if (rest.length) sources.push(this.#retrievedNotCited(rest));

    const provenance: Node[] = [this.#provenanceLine(res).querySelector(".provline__body")];
    if (Array.isArray(res.provenance) ? res.provenance.length : res.provenance) {
      const checks = el("div", { class: "proof__checks" });
      this.#renderProvenance(res, checks, el("span"));
      // A citation here goes to its quoted line, not away to the graph.
      checks.addEventListener("click", (event) => {
        const cite = (event.target as HTMLElement).closest(".cite");
        if (cite && this.handlers.onProof.jump(cite.textContent)) event.stopPropagation();
      }, true);
      provenance.push(section("How each sentence was checked", [checks]));
    }

    const trace = [...this.panels.trace.childNodes].map((node) => node.cloneNode(true));
    return { sources, provenance, trace };
  }

  #retrievedNotCited(rest) {
    return el("details", { class: "retrieved" }, [
      el("summary", { text: `Retrieved but not cited (${rest.length})` }),
      el("div", { class: "stack" }, rest.map((e) => el("div", { class: "source source--retrieved" }, [
        el("span", { class: "source__tag", text: e.tag }),
        el("span", { class: `source__prov source__prov--${e.provenance.toLowerCase()}`, text: e.provenance, title: TAG_MEANING[e.provenance] || "" }),
        el("span", { class: "source__name", text: e.text }),
        e.cite ? el("span", { class: "source__type", text: e.cite }) : null,
      ]))),
    ]);
  }

  /* One document: logo, name, kind of filing, period and when it was filed. */
  #sourceRow(card) {
    const facts = card.kind === "filing"
      ? [card.formLabel, card.period, card.filed ? `Filed ${card.filed}` : ""]
      : [card.subtitle, card.host];
    const where = card.kind === "filing" && card.subtitle
      ? card.subtitle.replace(/^Filed [^·]+(·\s*)?/, "").trim() : "";
    const body = [
      sourceLogo(card),
      el("span", { class: "srcrow__text" }, [
        el("span", { class: "srcrow__title", text: card.title }),
        el("span", { class: "srcrow__meta" }, facts.filter(Boolean).map((f) => el("span", { class: "srcrow__fact", text: f }))),
        where ? el("span", { class: "srcrow__where", text: where }) : null,
      ]),
    ];
    return card.url
      ? el("a", {
        class: "srcrow__main", href: card.url, target: "_blank", rel: "noopener noreferrer",
        title: `Open ${card.title} on ${card.host}`,
      }, body)
      : el("div", { class: "srcrow__main", title: card.title }, body);
  }

  /* The sources an answer cites, under it: one card per document, with the
   * site's own logo, and the quoted evidence behind a disclosure. Built from
   * `res.sources`, which the server derives from the evidence retrieval
   * issued -- never from the model's text. */
  #sourceFooter(res) {
    const cards = groupSources(res.sources);
    if (!cards.length) return null;
    const tagMap = res.tag_map || {};
    const focus = (tag) => { const id = tagMap[tag]; if (id) this.handlers.onCite?.(id); };
    const list = el("ol", { class: "srcrows" });
    for (const card of cards) {
      const main = this.#sourceRow(card);
      const item = el("li", { class: "srcrow" }, [main]);
      if (card.quotes.length) item.append(this.#evidenceChain(card, focus));
      list.append(item);
    }
    const docs = cards.length === 1 ? "1 document" : `${cards.length} documents`;
    const lines = cards.reduce((n, c) => n + c.quotes.length, 0);
    return el("details", { class: "srcfoot", "aria-label": "Sources" }, [
      el("summary", { class: "srcfoot__head" }, [
        el("span", { class: "srcfoot__logos", "aria-hidden": "true" }, cards.slice(0, 3).map(sourceLogo)),
        el("span", { class: "srcfoot__title", text: "Sources" }),
        el("span", {
          class: "srcfoot__count",
          text: cards.length === 1 ? chipName(cards[0]) : lines ? `${docs} · ${lines} cited ${lines === 1 ? "line" : "lines"}` : docs,
        }),
        el("span", { class: "srcfoot__chev", html: ICON_CHEV, "aria-hidden": "true" }),
      ]),
      list,
    ]);
  }

  /* The quoted lines behind one document, reported figures apart from the ones
   * FinGraph worked out. The split is the retriever's own tag, not a guess. */
  #evidenceChain(card, focus) {
    const reported = card.quotes.filter((q) => isReported(q.provenance));
    const worked = card.quotes.filter((q) => !isReported(q.provenance));
    const group = (title, hint, quotes) => (quotes.length ? el("div", { class: "chain__group" }, [
      el("div", { class: "chain__label" }, [
        el("span", { text: title }), el("span", { class: "chain__hint", text: hint }),
      ]),
      el("ol", { class: "srcfoot__list" }, quotes.map((q) => el("li", { class: "srcfoot__item" }, [
        el("button", {
          class: "cite srcfoot__tag", type: "button", text: q.tag, title: "show this fact in the graph",
          onclick: () => focus(q.tag),
        }),
        el("span", { class: "srcfoot__body" }, [
          el("q", { class: "srcfoot__quote", text: q.text }),
          q.provenance && !isReported(q.provenance) ? el("span", { class: "chain__tag", text: q.provenance.toLowerCase() }) : null,
        ]),
      ]))),
    ]) : null);
    const n = card.quotes.length;
    return el("details", { class: "srcfoot__quotes chain" }, [
      el("summary", { text: `Evidence chain · ${n} ${n === 1 ? "line" : "lines"}` }),
      group("Reported in the filing", "quoted as filed", reported),
      group("Calculated by FinGraph", "worked out from reported figures", worked),
    ]);
  }

  /** Suggestions that arrived after the answer was rendered. */
  showFollowups(res) {
    this.panels.answer.querySelector(".followups")?.remove();
    const section = this.#followups(res);
    if (section) this.panels.answer.append(section);
  }

  /* Suggested next questions. Clicking one asks it, as a fresh question. */
  #followups(res) {
    const items = followupList(res);
    if (!items.length || !this.handlers.onPick) return null;
    return el("section", { class: "followups", "aria-label": "Suggested questions" }, [
      el("h3", { class: "followups__title", text: "Ask next" }),
      el("div", { class: "followups__list" }, items.map((q) => el("button", {
        class: "followup",
        type: "button",
        title: "Ask this question",
        onclick: () => this.handlers.onPick(q),
      }, [el("span", { html: ICON_NEXT, "aria-hidden": "true", class: "followup__icon" }), el("span", { text: q })]))),
    ]);
  }

  /* One line under (or above) the answer saying where it came from, instead of
   * a card that reads as an alert. The grader's verdict is still here, unchanged
   * and unsoftened; it just no longer takes the room of the answer. */
  #provenanceLine(res) {
    const cards = groupSources(res.sources);
    const sum = provenanceSummary(res, cards);
    const ungraded = !res.verdict && res.route === "COLD_START";
    const verdict = res.verdict || (ungraded ? "SYNTHESISED" : res.route === "GENERAL" ? "" : "REFUSED");
    const spec = verdict
      ? ((res.route === "GENERAL" && GENERAL_VERDICT[verdict]) || VERDICTS[verdict]
        || { label: verdict, desc: "the grader returned a verdict this page does not know" })
      : null;
    const mix = res.provenance_mix || {};
    const mixKeys = Object.keys(mix).sort();
    const omissions = Array.isArray(res.omissions) ? res.omissions : [];
    /* Colour is for what needs a second look: an answer the filings do not back,
     * or one a grader rejected. A plain filing answer stays neutral. */
    const tone = verdict === "REFUSED" ? "bad"
      : sum.kind === "general" || verdict === "QUALIFIED" || verdict === "PARTIAL" ? "warn" : "ok";

    const head = [
      el("span", { class: "provline__dot", "aria-hidden": "true" }),
      el("span", { class: "sr-only", text: "Answer provenance: " }),
      el("span", { class: "provline__label", text: sum.label }),
      !spec || verdict === "SUPPORTED" || spec.label === sum.label ? null
        : el("span", { class: "provline__chip provline__chip--status", text: spec.label, title: spec.desc }),
      sum.kind === "calculated" ? el("span", { class: "provline__chip", text: "includes calculations" }) : null,
      omissions.length ? el("span", {
        class: "provline__chip provline__chip--bad", text: `${omissions.length} not answered`,
        title: `The question asked for these and the answer neither gave them nor disclosed a gap: ${omissions.join(", ")}`,
      }) : null,
      ...["invented_tags", "ungrounded_figures", "misattributed"].map((key) => {
        const values = res[key] || [];
        if (!values.length) return null;
        const what = key === "invented_tags" ? "invented tag" : key === "ungrounded_figures" ? "loose figure" : "misattributed";
        const title = {
          invented_tags: "cited tags the retriever never issued",
          ungrounded_figures: "figures that appear in no cited source",
          misattributed: "issuers no cited source was filed by",
        }[key];
        return el("span", { class: "provline__chip provline__chip--bad", text: `${values.length} ${what}`, title: `${title}: ${values.join(", ")}` });
      }),
      el("span", { class: "provline__chev", html: ICON_CHEV, "aria-hidden": "true" }),
    ].filter(Boolean);

    const body = el("div", { class: "provline__body" });
    body.append(el("p", { class: "provline__note", text: sum.note || sum.detail }));
    if (sum.kind === "general") {
      body.append(el("p", { class: "provline__fact", text: "No company-specific filing evidence used" }));
    }
    if (spec && verdict && !(sum.kind === "general" && res.route === "GENERAL" && verdict === "QUALIFIED")) {
      body.append(el("p", { class: "provline__verdict" }, [
        el("strong", { text: `${spec.label}. ` }), el("span", { text: spec.desc }),
      ]));
    }
    if (omissions.length) {
      body.append(el("p", { class: "provline__omitted" }, [
        el("strong", { text: "Not answered: " }),
        el("span", { text: `${omissions.join("; ")}. The question asked for ${omissions.length === 1 ? "this" : "these"}; the answer neither gave ${omissions.length === 1 ? "it" : "them"} nor disclosed a gap.` }),
      ]));
    }
    if (mixKeys.length) {
      const total = mixKeys.reduce((sum2, key) => sum2 + (mix[key] || 0), 0) || 1;
      const bar = mixKeys.length < 2 ? null : el("div", { class: "mixbar", role: "img", "aria-label": mixKeys.map((k) => `${k}: ${mix[k]}`).join(", ") });
      for (const key of mixKeys) {
        bar?.append(el("span", { style: `flex:${mix[key] / total};background:${MIX_COLORS[key] || "var(--text-faint)"}` }));
      }
      const legend = el("div", { class: "mix-legend" }, mixKeys.map((key) => el("span", { class: "mix-legend__item", title: TAG_MEANING[key] || "" }, [
        el("span", { class: "mix-legend__dot", style: `background:${MIX_COLORS[key] || "var(--text-faint)"}` }),
        el("span", { text: `${mix[key]} ${TAG_WORD[key] || key.toLowerCase()}` }),
      ])));
      body.append(...(bar ? [bar, legend] : [legend]));
    }
    return el("details", {
      class: `provline provline--${tone} provline--${sum.kind} provline--${verdict || "NONE"}`,
      ...(verdict === "REFUSED" ? { open: "" } : {}),
    }, [el("summary", { class: "provline__head" }, head), body]);
  }

  #renderSources(res) {
    const host = clear(this.panels.sources);
    const tagMap = res.tag_map || {};
    const nodesById = new Map(((res.graph || {}).nodes || []).map((n) => [n.id, n]));
    const tags = res.used_tags || [];

    this.counts.sources.textContent = tags.length ? String(tags.length) : "";
    if (!tags.length) {
      host.append(el("div", {
        class: "empty",
        text: res.route === "GENERAL"
          ? "Answered directly, without searching the filings, so nothing in the graph is cited."
          : "The model cited no entities in this answer.",
      }));
      return;
    }

    const list = el("div", { class: "stack" });
    const filed: any = new Map((res.sources || []).map((src) => [src.tag, src]));
    for (const tag of tags) {
      const id = tagMap[tag];
      const node: any = nodesById.get(id);
      const description = node?.description || "";
      const value = /value=[^ ]+/.exec(description)?.[0]?.slice(6) || "";
      const where = filed.get(tag)?.cite || "";

      const row = el("button", {
        class: "source",
        type: "button",
        title: description || node?.name || "",
        onclick: () => { if (id) this.handlers.onCite?.(id); },
      }, [
        el("span", { class: "source__tag", text: tag }),
        filed.get(tag)?.provenance
          ? el("span", { class: `source__prov source__prov--${String(filed.get(tag).provenance).toLowerCase()}`, text: filed.get(tag).provenance, title: TAG_MEANING[filed.get(tag).provenance] || "" })
          : null,
        el("span", { class: "source__name", text: node?.name || "(not in this view)" }),
        value ? el("span", { class: "source__val", text: value }) : null,
        el("span", { class: "source__type", text: where || (node ? prettyType(typeOf(node)) : "") }),
      ]);
      list.append(row);
    }
    host.append(list);

    /* Everything retrieval put in front of the model and the answer did not cite:
     * the fact lines and narrative excerpts a reader needs to judge what was left out. */
    const cited = new Set(tags);
    const rest = (res.evidence_refs || []).map(parseEvidenceLine).filter((e) => e && !cited.has(e.tag));
    if (rest.length) {
      host.append(this.#retrievedNotCited(rest));
    }
  }

  #renderTrace(res) {
    const host = clear(this.panels.trace);
    if (res.flow) {
      host.append(el("pre", { class: "trace", text: res.flow }));
      return;
    }
    const lines = [
      res.route ? `route: ${res.route}` : null,
      res.context_entities ? `retrieved: ${res.context_entities} entities, ${res.context_edges ?? 0} relationships` : null,
      /* Spelled out, because `grounded: false` on its own reads as a failed
       * grade. The retrieval genuinely did run; the generation did not. */
      res.status === "error" ? "synthesis: failed (the model call never completed)" : null,
      res.grounded !== undefined ? `grounded: ${res.grounded}` : null,
      (res.used_tags || []).length ? `cited: ${res.used_tags.join(", ")}` : "cited: none",
      res.background_task_scheduled ? "background ingestion: scheduled" : null,
    ].filter(Boolean);
    if (lines.length) {
      host.append(el("pre", { class: "trace", text: lines.join("\n") }));
      return;
    }
    host.append(el("div", { class: "empty", text: "No retrieval trace for this answer." }));
  }

  #renderProvenance(res, into = this.panels.provenance, count = this.counts.provenance) {
    const host = clear(into);
    /* The server sends a list of per-sentence verdicts. A live-fetch answer saved
     * in this browser's history before it did still holds one pre-rendered
     * ledger string; iterating that would produce a card per character. */
    const raw = res.provenance;
    if (typeof raw === "string" && raw.trim()) {
      count.textContent = "";
      host.append(el("pre", { class: "prov-ledger", text: raw }));
      return;
    }
    const verdicts = Array.isArray(raw) ? raw : [];
    count.textContent = verdicts.length ? String(verdicts.length) : "";
    if (verdicts.length) {
      const word = verdicts.length === 1 ? "sentence" : "sentences";
      count.title = `${verdicts.length} ${word} in the answer, each judged against the evidence it cites`;
    }

    if (!verdicts.length) {
      host.append(el("div", {
        class: "empty",
        /* A failed call has no verdict and no sentences. Without this it fell
         * through to "Every sentence in the answer, with the rule that judged
         * it" -- a tab promising per-sentence grading of an answer that was
         * never written. */
        text: res.status === "error"
          ? "The model did not answer, so there are no sentences to grade."
          : res.verdict
            ? "The grader judged no sentences in this answer."
            : "Every sentence in the answer, with the rule that judged it.",
      }));
      return;
    }

    const tagMap = res.tag_map || {};

    /* When every sentence failed, the server replaced the answer text with a
     * rendered gap. These verdicts still describe what the model wrote, so
     * without this the tab shows sentences the answer above does not contain and
     * a reader concludes nothing was checked. */
    if (res.gap && res.rag_model && res.rag_model !== "deterministic") {
      host.append(el("p", { class: "notice" }, [
        el("span", { html: ICON_INFO }),
        el("span", { text: "The answer above was replaced because every sentence failed. These are the rules applied to what the model wrote before the replacement." }),
      ]));
    }

    const mix = res.provenance_mix || {};
    const mixKeys = Object.keys(mix).sort();
    host.append(el("p", { class: "prov-explain" }, [
      el("strong", { text: `${verdicts.length} ${verdicts.length === 1 ? "sentence" : "sentences"} checked. ` }),
      el("span", { text: "Each sentence in the answer is judged against the evidence it cites. The badge on the left is the rule that applied." }),
    ]));
    if (mixKeys.length) {
      const head = el("div", { class: "meta-row" }, [
        ...mixKeys.map((key) => el("span", { class: "chip", text: `${mix[key]} ${TAG_WORD[key] || key.toLowerCase()}`, title: TAG_MEANING[key] || "" })),
      ]);
      const invented = res.invented_tags || [];
      if (invented.length) {
        head.append(el("span", { class: "chip chip--bad", text: `invented tags: ${invented.join(", ")}`, title: "cited tags the retriever never issued" }));
      }
      const loose = res.ungrounded_figures || [];
      if (loose.length) {
        head.append(el("span", { class: "chip chip--bad", text: `figures not in any cited source: ${loose.join(", ")}` }));
      }
      const wrong = res.misattributed || [];
      if (wrong.length) {
        head.append(el("span", { class: "chip chip--bad", text: `attributed to: ${wrong.join(", ")}`, title: "issuers no cited source was filed by" }));
      }
      host.append(head);
    }

    for (const verdict of verdicts) {
      const tag = verdict.provenance || "";
      const row = el("div", { class: `prov-row prov-row--${tag}` });
      row.append(el("span", { class: "prov-badge", text: tag || "n/a", title: "the rule that judged this sentence" }));

      const body = el("div", { class: "prov-row__body" });
      /* A graded "sentence" can be a whole table of figures: draw it as one.
       * md() escapes its input, so this stays safe for model text. */
      const tabled = /^\s*\|?\s*:?-{2,}:?\s*\|/m.test(verdict.text || "");
      const text = tabled
        ? el("div", { class: "prov-row__text prov-row__text--table", html: md(verdict.text) })
        : el("div", { class: "prov-row__text", text: plainSentence(verdict.text) });
      /* One 400-word sentence would otherwise turn this tab into a wall and
       * hide every row under it. */
      // A table is not clamped: three lines of it would be a header and no figures.
      if (!tabled && (verdict.text || "").length > 240) {
        text.classList.add("is-clamped");
      }
      body.append(text);
      if (text.classList.contains("is-clamped")) {
        const more = el("button", { type: "button", class: "prov-row__more", "aria-expanded": "false", text: "Show full sentence" });
        const toggle = () => {
          const open = !text.classList.toggle("is-clamped");
          more.setAttribute("aria-expanded", String(open));
          more.textContent = open ? "Show less" : "Show full sentence";
        };
        more.addEventListener("click", toggle);
        text.addEventListener("click", toggle);
        body.append(more);
      }

      const flags = [];
      for (const cite of verdict.unknown_cites || []) flags.push(["", `cited a tag never issued: ${cite}`]);
      for (const figure of verdict.ungrounded || []) flags.push(["", `figure not in any cited source: ${figure}`]);
      for (const filer of verdict.misattributed || []) flags.push(["", `attributed to ${filer}, which no cited source was filed by`]);
      for (const cite of verdict.cites || []) flags.push(["flag--cite", cite]);

      if (flags.length) {
        body.append(el("div", { class: "prov-row__flags" }, flags.map(([className, label]) => {
          if (className === "flag--cite") {
            return el("button", {
              class: "cite",
              type: "button",
              text: label,
              title: `Focus ${label} in the graph`,
              onclick: () => { const id = tagMap[label]; if (id) this.handlers.onCite?.(id); },
            });
          }
          return el("span", { class: "flag", text: label });
        })));
      }

      if (verdict.reason) body.append(el("div", { class: "prov-row__reason", text: verdict.reason }));
      row.append(body);
      host.append(row);
    }
  }
}

/* The grader stores a sentence the way the model wrote it, markdown and all
 * ("**What the filings say** > Our most..."). The Provenance panel shows it as
 * readable lines: only the markup characters go, never a word. */
function plainSentence(text) {
  return String(text || "")
    .replace(/^\s*>\s?/gm, "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/(^|[\s(])[_*]([^_*\n]+)[_*](?=[\s.,;:)?!]|$)/g, "$1$2")
    .replace(/[ \t]*\n+[ \t]*/g, "\n")
    .trim();
}

/* Small in-place note next to a citation that cannot be followed. */
function toastInline(anchor, message) {
  const tip = el("span", {
    text: ` (${message})`,
    style: "font-size:var(--text-xs);color:var(--caution)",
  });
  anchor.after(tip);
  announce(message);
  setTimeout(() => tip.remove(), 4000);
}

/* Icons, inlined so there is no sprite request and no icon-font dependency. */const ICON_CHECK = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="m5 13 4.5 4.5L19 7"/></svg>`;
const ICON_QUALIFIED = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M8.5 12h7"/></svg>`;
const ICON_ALERT = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 8v5"/><circle cx="12" cy="16.5" r="1.1" fill="currentColor" stroke="none"/></svg>`;
const ICON_INFO = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><circle cx="12" cy="7.8" r="1.05" fill="currentColor" stroke="none"/></svg>`;
const ICON_NEXT = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M5 5v6a3 3 0 0 0 3 3h11M15 10l4 4-4 4"/></svg>`;

const ICON_CHEV = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>`;
const ICON_SEARCH = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>`;