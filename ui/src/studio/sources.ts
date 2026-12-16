/* The sources under an answer, grouped the way a reader thinks of them.
 *
 * The server sends one record per cited tag, so five quotes from one 10-K are
 * five records. A reader wants "Palantir's 10-K, filed Feb 2026", once, with the
 * quotes behind it. This folds the records by the document they came from and
 * works out what to show for each (title, where, which site's logo). Kept free
 * of the DOM so it can be tested in Node.
 *
 * Nothing here decides provenance or invents a source: it only regroups records
 * the retriever issued. The logo is the cited site's own favicon, requested from
 * that site by the reader's browser -- never from a third-party icon service.
 */

/** The host of an http(s) URL without "www.", or "" for anything else. */
export function hostOf(url) {
  try {
    const u = new URL(String(url || ""));
    return u.protocol === "https:" || u.protocol === "http:" ? u.hostname.replace(/^www\./, "") : "";
  } catch {
    return "";
  }
}

function safeUrl(url) {
  return hostOf(url) ? String(url) : "";
}

function iconFor(url) {
  const safe = safeUrl(url);
  return safe ? `${new URL(safe).origin}/favicon.ico` : "";
}

/** "ITEM 1A. RISK FACTORS" -> "Item 1A. Risk Factors". */
function prettySection(section) {
  const s = String(section || "").trim();
  if (!s) return "";
  return s.toLowerCase().replace(/\b([a-z])/g, (m) => m.toUpperCase()).replace(/\bItem (\d+[a-z]?)\b/i,
    (_, n) => `Item ${n.toUpperCase()}`);
}

const FORM_LABELS = {
  "10-K": "Annual report", "10-K/A": "Annual report (amended)", "10-Q": "Quarterly report",
  "10-Q/A": "Quarterly report (amended)", "8-K": "Current report", "20-F": "Annual report (foreign issuer)",
  "40-F": "Annual report (foreign issuer)", "6-K": "Current report (foreign issuer)",
  "DEF 14A": "Proxy statement", "S-1": "Registration statement", "10-KT": "Transition report",
};

/** "Annual report" for a 10-K; the bare form for one this page has no name for. */
export function formLabel(form) {
  const f = String(form || "").trim().toUpperCase();
  return FORM_LABELS[f] || f;
}

/** The reporting period a filing covers: "FY2025", "Q3 FY2025", or the period-end date. */
function periodOf(src) {
  const fy = String(src.fiscal_year || "").trim();
  const fp = String(src.fiscal_period || "").trim().toUpperCase();
  if (fy) return fp && fp !== "FY" ? `${fp} FY${fy}` : `FY${fy}`;
  return src.period_end ? `Period ended ${src.period_end}` : "";
}

/** The short name on a source chip: "AAPL 10-K FY25". The card it opens has the rest. */
export function chipName(card) {
  const period = String(card.period || "").replace(/FY\d{2}(\d{2})/, "FY$1").replace("Period ended ", "");
  return [card.title, period].filter(Boolean).join(" ");
}

/* Yahoo hosts other publishers' stories, so their logo comes from their own
 * site. A publisher not listed here gets its initial. */
const PUBLISHER_SITES = {
  "associated press": "apnews.com", afp: "www.afp.com", barchart: "www.barchart.com",
  "barrons.com": "www.barrons.com", benzinga: "www.benzinga.com", bloomberg: "www.bloomberg.com",
  cnbc: "www.cnbc.com", fortune: "fortune.com", gurufocus: "www.gurufocus.com",
  "insider monkey": "www.insidermonkey.com", "investor's business daily": "www.investors.com",
  marketbeat: "www.marketbeat.com", marketwatch: "www.marketwatch.com", "motley fool": "www.fool.com",
  reuters: "www.reuters.com", stocktwits: "stocktwits.com", "the wall street journal": "www.wsj.com",
  zacks: "www.zacks.com",
};

/** What to draw for one `/api/related` link: the logo is the publisher's, not
 * the site hosting the story, so several publishers do not all look like Yahoo. */
export function relatedCard(link) {
  const url = safeUrl(link?.url);
  const hosted = link?.kind === "news" && hostOf(url) === "finance.yahoo.com";
  const site = hosted ? PUBLISHER_SITES[String(link?.publisher || "").trim().toLowerCase()] : "";
  const home = site ? `https://${site}/` : "";
  return {
    url, title: String(link?.title || ""), publisher: String(link?.publisher || ""),
    meta: [link?.publisher, link?.date].filter(Boolean).join(" · "),
    host: hosted ? hostOf(home) : hostOf(url), icon: hosted ? iconFor(home) : iconFor(url),
  };
}

/** Reported figures are STATED; everything else the retriever tagged is worked out. */
export function isReported(tag) {
  return !tag || String(tag).toUpperCase() === "STATED";
}

function filingTitle(src) {
  const label = [src.ticker, src.form].filter(Boolean).join(" ");
  return label || src.cite || "SEC filing";
}

function filingSubtitle(src, sections) {
  const shown = sections.slice(0, 2).join(" · ");
  const more = sections.length > 2 ? ` +${sections.length - 2}` : "";
  return [src.filing_date ? `Filed ${src.filing_date}` : "", shown + more].filter(Boolean).join(" · ");
}

/** Split "Yahoo Finance — company profile" into the site and what it supplied. */
function splitLabel(label) {
  const [site, ...rest] = String(label || "").split(/\s+[—–-]\s+/);
  return { site: (site || "").trim(), what: rest.join(" — ").replace(/\s*\(.*\)\s*$/, "").trim() };
}

/**
 * @param {Array<object>} sources  `res.sources` from the server
 * @returns {Array<{id:string, kind:string, internal:boolean, title:string, subtitle:string,
 *   url:string, host:string, icon:string, tags:string[], quotes:{tag:string,text:string}[]}>}
 */
export function groupSources(sources) {
  if (!Array.isArray(sources)) return [];
  const cards = new Map();
  const sections = new Map();
  for (const src of sources) {
    if (!src || typeof src !== "object") continue;
    const url = safeUrl(src.url);
    const filed = src.kind === "filing";
    const key = url || (filed ? `filing:${src.cite || filingTitle(src)}` : `${src.kind}:${src.label || ""}`);
    let card = cards.get(key);
    if (!card) {
      const internal = !filed && !url;
      let title;
      let subtitle;
      if (filed) {
        title = filingTitle(src);
        subtitle = "";
      } else if (internal) {
        title = src.label || "FinGraph";
        subtitle = src.detail || "";
      } else {
        const { site, what } = splitLabel(src.label);
        title = site || hostOf(url);
        subtitle = [what, src.detail].filter(Boolean).join(" · ");
      }
      card = {
        id: key, kind: src.kind || "", internal, title, subtitle, url,
        host: hostOf(url), icon: iconFor(url), tags: [], quotes: [],
        form: filed ? String(src.form || "") : "", formLabel: filed ? formLabel(src.form) : "",
        period: filed ? periodOf(src) : "", filed: filed ? String(src.filing_date || "") : "",
      };
      cards.set(key, card);
      sections.set(key, []);
    }
    if (src.tag && !card.tags.includes(src.tag)) card.tags.push(src.tag);
    if (filed) {
      if (src.quote) {
        card.quotes.push({ tag: src.tag || "", text: src.quote, provenance: src.provenance || "", cite: src.cite || "" });
      }
      const section = prettySection(src.section);
      const seen = sections.get(key);
      if (section && !seen.includes(section)) seen.push(section);
      card.subtitle = filingSubtitle(src, seen);
    }
  }
  return [...cards.values()];
}

/* What kind of answer this is, in words an investor uses. Presentation only:
 * it reads what retrieval already issued (route, the provenance mix, the
 * sources) and never decides a provenance tag or a verdict. */
export const KINDS = {
  general: { label: "General knowledge", detail: "No company-specific filing evidence used" },
  filing: { label: "SEC filing", detail: "Figures and statements quoted from the filing" },
  multi: { label: "Multiple documents", detail: "Drawn from more than one filing" },
  calculated: { label: "Calculated metrics", detail: "Includes figures worked out from reported numbers" },
};

/**
 * @param {object} res    the server response
 * @param {Array}  cards  `groupSources(res.sources)`
 * @returns {{kind:string, label:string, detail:string, docs:number, filings:number,
 *   reported:number, calculated:number, note:string}}
 */
export function provenanceSummary(res, cards) {
  const list = Array.isArray(cards) ? cards : [];
  const filings = list.filter((c) => c.kind === "filing");
  /* What the answer *cited*, as the server summed it from the cited sources
   * themselves. The sentence mix says how each sentence was judged, and a
   * sentence that shows arithmetic is DERIVED even when every line it cites is
   * STATED; reading "calculated" off the mix labelled such an answer as
   * calculated. The summary is the exact tags on the sources, so an answer
   * whose sources are all STATED can never be reported as DERIVED. */
  const tags = (res && res.provenance_summary && res.provenance_summary.tags) || null;
  const mix = (res && res.provenance_mix) || {};
  const calculated = tags ? (tags.DERIVED || 0) : (mix.DERIVED || 0) + (mix.INFERRED || 0);
  const reported = tags ? (tags.STATED || 0) : (mix.STATED || 0);
  const docs = list.length;
  let kind;
  if (res && res.route === "GENERAL") kind = "general";
  else if (!filings.length) kind = "general";
  else if (calculated > 0) kind = "calculated";
  else if (filings.length > 1) kind = "multi";
  else kind = "filing";
  const base = KINDS[kind];
  let note = "";
  if (kind === "general") {
    note = res && res.route === "GENERAL"
      ? "This explanation was generated from general financial knowledge and was not verified against the selected company's SEC filings."
      : "No filing evidence was cited, so nothing here is verified against the company's SEC filings.";
  }
  return { kind, label: base.label, detail: base.detail, docs, filings: filings.length, reported, calculated, note };
}
