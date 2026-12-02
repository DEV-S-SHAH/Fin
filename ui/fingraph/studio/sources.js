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
      };
      cards.set(key, card);
      sections.set(key, []);
    }
    if (src.tag && !card.tags.includes(src.tag)) card.tags.push(src.tag);
    if (filed) {
      if (src.quote) card.quotes.push({ tag: src.tag || "", text: src.quote });
      const section = prettySection(src.section);
      const seen = sections.get(key);
      if (section && !seen.includes(section)) seen.push(section);
      card.subtitle = filingSubtitle(src, seen);
    }
  }
  return [...cards.values()];
}
