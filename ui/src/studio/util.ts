/* Shared helpers: DOM building, escaping, markdown, colours, formatting.
 *
 * Two rules hold everywhere below, and they are the reason this file exists
 * rather than a `$` helper inline in each module:
 *
 *   1. Model output is escaped exactly once, at the edge. `md()` escapes the
 *      whole string before it looks for any markup, so a sentence can never
 *      bring its own tag along. Nothing downstream concatenates prose into HTML.
 *   2. Values that are not markup are set with `textContent`. The one function
 *      that returns markup (`md`) is the only one whose result goes to innerHTML.
 */

export const $ = (id: string): any => document.getElementById(id);

export function el(tag: string, props: Record<string, any> = {}, children: any = []): any {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key === "style") node.setAttribute("style", value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, value);
  }
  for (const child of ([] as any[]).concat(children)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export const clear = (node) => { while (node.firstChild) node.removeChild(node.firstChild); return node; };

export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

const SVG_NS = "http://www.w3.org/2000/svg";

export function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined) continue;
    node.setAttribute(key, value);
  }
  return node;
}

/* ── type colours ───────────────────────────────────────────────────────────
 * One colour per node type, keyed by the table names the server actually sends
 * (`Metric`, `Event`, `Chunk` …, see sandbox_engine/buffer.py NODE_TABLES).
 * The palette is the market's: black canvas, green, red and greys. Companies
 * own the accent green, documents are white/grey, numbers are green, risk and
 * events are red, the business graph and time are grey.
 */
const KNOWN_COLORS = {
  company: "#F36712",

  // documents — whites and greys
  filing: "#EDEDEF",
  section: "#B8B8C0",
  chunk: "#5A5A62",
  footnote: "#8E8E96",
  managementcommentary: "#D4D4D8",

  // numbers — greens
  metric: "#FFAB72",
  rawfact: "#FF8A3D",
  standardizedconcept: "#FFD7B8",
  segment: "#C94A06",
  discontinuedopssegment: "#8F3504",

  // time — greys
  fiscalperiod: "#A1A1AA",
  fiscalyear: "#A1A1AA",
  fiscalquarter: "#C4C4CC",

  // events & risk — reds
  event: "#EA3943",
  restatementevent: "#F28B91",
  riskfactor: "#B4232A",
  risk: "#B4232A",
  causalrelation: "#F5636C",

  // business graph — greys
  product: "#E4E4E7",
  productfamily: "#E4E4E7",
  component: "#B4B4BB",
  supplier: "#8A8A8E",
  manufacturing: "#71717A",
  customer: "#D4D4D8",
  competitor: "#F8B4B8",
  geographicmarket: "#A8A8B0",
  regulatorybody: "#9C9C9C",
  macrovariable: "#BCBCC4",
  insider: "#CFCFD6",
  insidertransaction: "#96969E",

  // older names some payloads still carry
  financialmetric: "#FFAB72",
  disclosureevent: "#EA3943",
  documentchunk: "#5A5A62",
};

/* Fallback for a type the table above has not met yet (cold-start extraction
 * can invent one). Hashed, so it is stable across reloads. */
const FALLBACK = ["#D4D4D8", "#B4B4BB", "#A1A1AA", "#8A8A8E", "#C4C4CC"];

/* One colour per entity type, stable across reloads: a type that hashes to a
 * different colour on each load makes the legend a lie. */
export function typeColor(type) {
  const key = String(type || "unspecified").toLowerCase();
  if (KNOWN_COLORS[key]) return KNOWN_COLORS[key];
  let hash = 0;
  for (const ch of key) hash = (hash * 31 + ch.codePointAt(0)) >>> 0;
  return FALLBACK[hash % FALLBACK.length];
}

export function prettyType(type) {
  const key = String(type || "");
  return key ? key.replace(/([a-z])([A-Z])/g, "$1 $2") : "Unspecified";
}

/** The two node shapes the server sends: `/api/graph` says `entity_type`, the
 *  payload from `/api/ask` says `type`. Every reader normalises through this. */
export function typeOf(node) {
  if (!node) return "Unspecified";
  return node.type || node.entity_type || "Unspecified";
}

/* ── markdown ─────────────────────────────────────────────────────────────── */

/* ── maths ────────────────────────────────────────────────────────────────
 * Models write calculations as LaTeX: \frac{a}{b}, \times, x^{2}, \text{...}.
 * Shown raw that reads as noise, so the common subset financial answers use is
 * typeset here with plain HTML -- no math library, nothing fetched. Every text
 * run is escaped, so a formula cannot emit markup either. Anything unknown is
 * shown as its command name rather than dropped.
 */

const TEX_SYMBOLS = {
  times: "×", div: "÷", cdot: "·", pm: "±", mp: "∓", approx: "≈", neq: "≠", ne: "≠",
  leq: "≤", le: "≤", geq: "≥", ge: "≥", to: "→", rightarrow: "→", leftarrow: "←",
  Rightarrow: "⇒", infty: "∞", sum: "Σ", prod: "Π", Delta: "Δ", delta: "δ", alpha: "α",
  beta: "β", gamma: "γ", mu: "μ", sigma: "σ", pi: "π", ldots: "…", dots: "…", cdots: "⋯",
  "%": "%", "$": "$", "&": "&", "#": "#", "_": "_", "{": "{", "}": "}",
  ",": " ", ";": " ", ":": " ", "!": "", quad: " ", qquad: "  ",
  left: "", right: "", displaystyle: "", textstyle: "", big: "", Big: "", bigg: "", Bigg: "",
};
const TEX_TEXT = new Set(["text", "mathrm", "textrm", "mathbf", "textbf", "mathit", "textit", "operatorname", "mbox"]);

function texToHtml(src) {
  let i = 0;
  const read = () => {
    let out = "";
    while (i < src.length) {
      const c = src[i];
      if (c === "}") return out;
      if (c === "{") { i += 1; out += read(); i += 1; continue; }
      if (c === "^" || c === "_") {
        i += 1;
        const arg = group();
        out += c === "^" ? `<sup>${arg}</sup>` : `<sub>${arg}</sub>`;
        continue;
      }
      if (c === "\\") {
        i += 1;
        const name = /[A-Za-z]/.test(src[i] || "") ? src.slice(i).match(/^[A-Za-z]+/)[0] : (src[i] || "");
        i += name.length;
        if (name === "frac" || name === "dfrac" || name === "tfrac") {
          const num = group();
          const den = group();
          out += `<span class="frac"><span class="frac__num">${num}</span><span class="frac__den">${den}</span></span>`;
        } else if (name === "sqrt") {
          out += `√<span class="sqrt">${group()}</span>`;
        } else if (TEX_TEXT.has(name)) {
          const arg = rawGroup();
          out += name.includes("bf") ? `<strong>${escapeHtml(arg)}</strong>` : `<span class="math__text">${escapeHtml(arg)}</span>`;
        } else if (name in TEX_SYMBOLS) {
          out += escapeHtml(TEX_SYMBOLS[name]);
        } else if (name === "\\") {
          out += "<br>";
        } else {
          out += escapeHtml(name);
        }
        continue;
      }
      out += escapeHtml(c);
      i += 1;
    }
    return out;
  };
  // One argument: a {group}, a \command, or a single character.
  const group = () => {
    while (src[i] === " ") i += 1;
    if (src[i] === "{") { i += 1; const g = read(); i += 1; return g; }
    if (src[i] === "\\") {
      const save = src;
      const m = save.slice(i + 1).match(/^[A-Za-z]+/);
      const name = m ? m[0] : save[i + 1] || "";
      i += 1 + name.length;
      return escapeHtml(TEX_SYMBOLS[name] ?? name);
    }
    const ch = src[i] ?? "";
    i += 1;
    return escapeHtml(ch);
  };
  const rawGroup = () => {
    while (src[i] === " ") i += 1;
    if (src[i] !== "{") return "";
    let depth = 0;
    const from = i + 1;
    for (; i < src.length; i += 1) {
      if (src[i] === "{") depth += 1;
      else if (src[i] === "}") { depth -= 1; if (depth === 0) break; }
    }
    const text = src.slice(from, i);
    i += 1;
    return text;
  };
  let html = "";
  while (i < src.length) {
    html += read();
    if (src[i] === "}") { html += "}"; i += 1; } // stray brace: show it, keep going
  }
  return html;
}

export function mathHtml(src, display = false) {
  const body = texToHtml(String(src ?? "").trim());
  return display
    ? `<div class="math math--display" role="math">${body}</div>`
    : `<span class="math" role="math">${body}</span>`;
}

/* Inline maths is \( ... \), or $...$ only when it holds a LaTeX command --
 * "$394.3 billion and $100" is money, not a formula. */
const INLINE_MATH = /\\\((.+?)\\\)|\$([^$\n]*\\[A-Za-z][^$\n]*)\$/g;

function inline(text) {
  const stash = [];
  const keep = (html) => `\u0000${stash.push(html) - 1}\u0000`;
  const raw = String(text ?? "")
    .replace(/`([^`]+)`/g, (_, code) => keep(`<code>${escapeHtml(code)}</code>`))
    .replace(INLINE_MATH, (_, a, b) => keep(mathHtml(a ?? b)));
  return escapeHtml(raw)
    /* A citation is only a citation if the tag was actually issued; the caller
     * checks that against tag_map, and a tag with no node is left as plain text
     * rather than rendered as a button that goes nowhere. */
    /* The list form "[E1, E3]" is several citations, one chip each. */
    .replace(/\[((?:E\d+\s*,\s*)+E\d+)\]/g, (_, list) => list.split(/\s*,\s*/)
      .map((t) => `<button class="cite" data-tag="${t}" title="Focus ${t} in the graph">${t}</button>`).join(" "))
    .replace(/\[(E\d+)\]/g, '<button class="cite" data-tag="$1" title="Focus $1 in the graph">$1</button>')
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])_([^_]+)_(?=[\s.,;:)]|$)/g, "$1<em>$2</em>")
    /* The gap answer wraps the user's question in single asterisks; without this
     * they showed as literal characters. Bold was replaced above, so a lone pair
     * here is emphasis, and it must hug its text so "5 * 3 * 2" stays arithmetic. */
    .replace(/(^|[\s(])\*([^*\s](?:[^*]*[^*\s])?)\*(?=[\s.,;:)?!]|$)/g, "$1<em>$2</em>")
    .replace(/(^|\s)(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>')
    .replace(/\u0000(\d+)\u0000/g, (_, n) => stash[+n]);
}

/* A table cell that is a figure is right-aligned so the digits line up. */
const NUMERIC_CELL = /^[\s(−-]*[$€£₹]?\s*[−-]?[\d,.]+\s*(%|[KMBT]|bn|mn|million|billion|thousand)?\)?\s*(\[E\d+\])?\s*$/i;

function splitRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

/** Minimal, safe markdown → HTML. Headings, bold, italic, code (inline and
 *  fenced), quotes, rules, bullet and ordered lists, pipe tables, LaTeX maths
 *  (inline and display) and `[E1]` citations. Everything is escaped first, so
 *  no branch below can emit a tag the model wrote. */
export function md(source) {
  const out = [];
  let list = null;
  const lines = String(source ?? "").split(/\r?\n/);

  const closeList = () => {
    if (list) { out.push(`</${list}>`); list = null; }
  };

  for (let n = 0; n < lines.length; n += 1) {
    const line = lines[n].trimEnd();

    /* fenced code */
    const fence = line.match(/^\s*```/);
    if (fence) {
      closeList();
      const body = [];
      for (n += 1; n < lines.length && !/^\s*```/.test(lines[n]); n += 1) body.push(lines[n]);
      out.push(`<pre class="codeblock"><code>${escapeHtml(body.join("\n"))}</code></pre>`);
      continue;
    }

    /* display maths: $$ ... $$ or \[ ... \], on one line or several */
    const open = line.match(/^\s*(\$\$|\\\[)(.*)$/);
    if (open) {
      closeList();
      const closer = open[1] === "$$" ? "$$" : "\\]";
      let rest = open[2];
      const parts = [];
      let at = rest.indexOf(closer);
      while (at < 0 && n + 1 < lines.length) {
        parts.push(rest);
        n += 1;
        rest = lines[n];
        at = rest.indexOf(closer);
      }
      parts.push(at >= 0 ? rest.slice(0, at) : rest);
      out.push(mathHtml(parts.join(" "), true));
      const tail = at >= 0 ? rest.slice(at + closer.length).trim() : "";
      if (tail) out.push(`<p>${inline(tail)}</p>`);
      continue;
    }

    /* pipe table: a header row, then a |---|:---:| separator */
    if (line.includes("|") && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(lines[n + 1] || "")) {
      closeList();
      const head = splitRow(line);
      const align = splitRow(lines[n + 1]).map((c) => (c.endsWith(":") ? (c.startsWith(":") ? "center" : "right") : ""));
      const rows = [];
      for (n += 2; n < lines.length && lines[n].includes("|") && lines[n].trim(); n += 1) rows.push(splitRow(lines[n]));
      n -= 1;
      // A column whose filled cells are all figures is right-aligned, header
      // included, so the header sits over its digits.
      const numericCol = head.map((_, i) => {
        const filled = rows.map((r) => r[i] ?? "").filter((t) => t.trim());
        return filled.length > 0 && filled.every((t) => NUMERIC_CELL.test(t));
      });
      const cell = (tag, text, i) => {
        const a = align[i] || (numericCol[i] ? "right" : "");
        return `<${tag}${a ? ` style="text-align:${a}"` : ""}>${inline(text)}</${tag}>`;
      };
      out.push(`<div class="table-wrap"><table><thead><tr>${head.map((h, i) => cell("th", h, i)).join("")}</tr></thead>`
        + `<tbody>${rows.map((r) => `<tr>${head.map((_, i) => cell("td", r[i] ?? "", i)).join("")}</tr>`).join("")}</tbody></table></div>`);
      continue;
    }

    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      closeList();
      const level = Math.min(6, Math.max(3, heading[1].length + 2));
      out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      continue;
    }

    if (/^\s*(?:[-*_]\s*){3,}$/.test(line) && line.trim()) {
      closeList();
      out.push("<hr>");
      continue;
    }

    /* The line is raw here (inline() escapes later), so the marker is ">". */
    const quote = line.match(/^\s*>\s?(.*)$/);
    if (quote) {
      closeList();
      out.push(`<blockquote>${inline(quote[1])}</blockquote>`);
      continue;
    }

    const bullet = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)$/);
    if (bullet) {
      const kind = /^\s*\d/.test(line) ? "ol" : "ul";
      if (list !== kind) { closeList(); out.push(`<${kind}>`); list = kind; }
      out.push(`<li>${inline(bullet[1])}</li>`);
      continue;
    }

    closeList();
    if (!line.trim()) continue;
    out.push(`<p>${inline(line)}</p>`);
  }
  closeList();
  return out.join("\n");
}

/** Highlight every occurrence of `term` inside already-escaped text. */
export function highlight(text, term) {
  const safe = escapeHtml(text ?? "");
  if (!term) return safe;
  const needle = escapeHtml(term).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return safe.replace(new RegExp(needle, "gi"), (hit) => `<mark class="hit">${hit}</mark>`);
}

/* ── formatting ───────────────────────────────────────────────────────────── */

const NUM = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

export function fmtNumber(value) {
  if (value === null || value === undefined || value === "") return "n/a";
  if (typeof value === "number") return NUM.format(value);
  return String(value);
}

const SCALE_WORDS = { 0: "units", 3: "thousands", 6: "millions", 9: "billions" };

export function fmtScale(value) {
  if (value === null || value === undefined || value === "") return "";
  return SCALE_WORDS[value] ?? String(value);
}

export function fmtDuration(ms) {
  if (!Number.isFinite(ms)) return "";
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`;
}

export function plural(n, one, many = `${one}s`) {
  return `${NUM.format(n)} ${n === 1 ? one : many}`;
}

export function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

/* ── persisted preferences ────────────────────────────────────────────────── */

const PREFIX = "ui2.";

export function loadPref(key, fallback) {
  try {
    const raw = localStorage.getItem(PREFIX + key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}

export function savePref(key, value) {
  try {
    localStorage.setItem(PREFIX + key, JSON.stringify(value));
  } catch {
    /* private mode: preferences are a convenience, not a requirement */
  }
}

/* ── feedback ─────────────────────────────────────────────────────────────── */

const ICON_CLOSE = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>`;

export function toast(message, kind = "", action: { label: string; run: () => void } | null = null) {
  const host = $("toasts");
  if (!host) return;
  const node = el("div", { class: `toast${kind ? ` toast--${kind}` : ""}`, text: message });
  const leave = () => {
    node.classList.add("is-leaving");
    setTimeout(() => node.remove(), 220);
  };
  if (kind === "bad") {
    // An error stays until dismissed: a timer can remove it before it is read.
    [...host.children].find((other: any) => other.dataset.message === message)?.remove();
    node.dataset.message = message;
    node.append(el("button", { type: "button", class: "toast__close", "aria-label": "Dismiss", html: ICON_CLOSE, onclick: leave }));
  } else {
    // One that offers an action stays long enough to use it.
    setTimeout(leave, action ? 8000 : 3600);
  }
  if (action) {
    let used = false; // the button stays clickable while the toast leaves
    node.append(el("button", { type: "button", class: "btn btn--sm toast__action", text: action.label, onclick: () => {
      if (used) return;
      used = true;
      action.run();
      leave();
    } }));
  }
  host.append(node);
}

/* ── keyboard patterns ────────────────────────────────────────────────────── */

/** Make everything beside `dialog` inert; call the result to undo it. The
 *  scrim stays live so a click on it still closes, and so do the live regions. */
export function isolate(dialog: HTMLElement) {
  const others = [...document.body.children].filter((node: any) => node !== dialog && !node.inert
    && !node.matches("script, .scrim, #toasts, #announcer")) as any[];
  for (const node of others) node.inert = true;
  return () => { for (const node of others) node.inert = false; };
}

/** Combobox keys: focus stays in the input, arrows move the highlighted option
 *  and Enter takes it (or the first one). */
export function comboKeys(event: any, input: HTMLElement, options: any[]) {
  if (!options.length) return;
  const at = options.findIndex((option) => option.id === input.getAttribute("aria-activedescendant"));
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const next = Math.max(0, Math.min(options.length - 1, at + (event.key === "ArrowDown" ? 1 : -1)));
    options.forEach((option, i) => option.classList.toggle("is-active", i === next));
    input.setAttribute("aria-activedescendant", options[next].id);
    options[next].scrollIntoView({ block: "nearest" });
  } else if (event.key === "Enter") {
    event.preventDefault();
    options[Math.max(0, at)].click();
  }
}

/** One Tab stop for a set of tabs or radios; arrows, Home and End move and select. */
export function rovingKeys(items: any[]) {
  const attr = items[0]?.getAttribute("role") === "radio" ? "aria-checked" : "aria-selected";
  const sync = () => items.forEach((item) => { item.tabIndex = item.getAttribute(attr) === "true" ? 0 : -1; });
  sync();
  for (const item of items) {
    item.addEventListener("click", sync);
    item.addEventListener("keydown", (event: any) => {
      const at = items.indexOf(item);
      const to = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key as string];
      if (to === undefined) return;
      event.preventDefault();
      const next = items[(to + items.length) % items.length];
      next.focus();
      next.click();
    });
  }
}

export function announce(text) {
  const box = $("announcer");
  if (box) box.textContent = text;
}

/** Screen-reader text for a decorative icon button that already has a title. */
export function titleOf(node) {
  return node?.getAttribute("title") || node?.textContent?.trim() || "";
}

/* ── FinGraph logo (shared with landing page) ──────────────────────────────── */

export function FinGraphLogo() {
  const size = 32;
  const nodes = [
    [16, 20, 7.5, "main"],
    [7, 9, 3.6, "sat"],
    [26, 8, 3.2, "sat"],
    [25.5, 22, 2.6, "sat"],
  ];
  const links = [
    [16, 20, 7, 9],
    [16, 20, 26, 8],
    [16, 20, 25.5, 22],
  ];
  const linkLines = links
    .map(([x1, y1, x2, y2]) =>
      `<line class="logo__link" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" vector-effect="non-scaling-stroke"/>`
    )
    .join("");
  const nodeEls = nodes
    .map(([x, y, r, kind]) =>
      `<circle class="logo__node--${kind}" cx="${x}" cy="${y}" r="${r}"/>`
    )
    .join("");
  const dots = [
    [11.5, 23.5, 1.7],
    [21, 12.5, 1.5],
  ].map(([x, y, r]) => `<circle class="logo__node--dot" cx="${x}" cy="${y}" r="${r}"/>`).join("");

  return `<svg class="logo__svg" viewBox="0 0 ${size} ${size}" fill="none" aria-hidden="true" focusable="false">${linkLines}${nodeEls}${dots}</svg>`;
}

export function stampLogos(root = document) {
  root.querySelectorAll("[data-logo]").forEach((el) => { el.innerHTML = FinGraphLogo(); });
}
