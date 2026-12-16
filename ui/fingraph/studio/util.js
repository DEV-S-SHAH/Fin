// GENERATED from ui/src/studio/util.ts - edit the .ts, then run `npm run build` in ui/.
const $ = (id) => document.getElementById(id);
function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === void 0 || value === false) continue;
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
  for (const child of [].concat(children)) {
    if (child === null || child === void 0 || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
const clear = (node) => {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
};
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
const SVG_NS = "http://www.w3.org/2000/svg";
function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === void 0) continue;
    node.setAttribute(key, value);
  }
  return node;
}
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
  documentchunk: "#5A5A62"
};
const FALLBACK = ["#D4D4D8", "#B4B4BB", "#A1A1AA", "#8A8A8E", "#C4C4CC"];
function typeColor(type) {
  const key = String(type || "unspecified").toLowerCase();
  if (KNOWN_COLORS[key]) return KNOWN_COLORS[key];
  let hash = 0;
  for (const ch of key) hash = hash * 31 + ch.codePointAt(0) >>> 0;
  return FALLBACK[hash % FALLBACK.length];
}
function prettyType(type) {
  const key = String(type || "");
  return key ? key.replace(/([a-z])([A-Z])/g, "$1 $2") : "Unspecified";
}
function typeOf(node) {
  if (!node) return "Unspecified";
  return node.type || node.entity_type || "Unspecified";
}
const TEX_SYMBOLS = {
  times: "\xD7",
  div: "\xF7",
  cdot: "\xB7",
  pm: "\xB1",
  mp: "\u2213",
  approx: "\u2248",
  neq: "\u2260",
  ne: "\u2260",
  leq: "\u2264",
  le: "\u2264",
  geq: "\u2265",
  ge: "\u2265",
  to: "\u2192",
  rightarrow: "\u2192",
  leftarrow: "\u2190",
  Rightarrow: "\u21D2",
  infty: "\u221E",
  sum: "\u03A3",
  prod: "\u03A0",
  Delta: "\u0394",
  delta: "\u03B4",
  alpha: "\u03B1",
  beta: "\u03B2",
  gamma: "\u03B3",
  mu: "\u03BC",
  sigma: "\u03C3",
  pi: "\u03C0",
  ldots: "\u2026",
  dots: "\u2026",
  cdots: "\u22EF",
  "%": "%",
  "$": "$",
  "&": "&",
  "#": "#",
  "_": "_",
  "{": "{",
  "}": "}",
  ",": "\u2009",
  ";": "\u2005",
  ":": "\u2005",
  "!": "",
  quad: "\u2003",
  qquad: "\u2003\u2003",
  left: "",
  right: "",
  displaystyle: "",
  textstyle: "",
  big: "",
  Big: "",
  bigg: "",
  Bigg: ""
};
const TEX_TEXT = /* @__PURE__ */ new Set(["text", "mathrm", "textrm", "mathbf", "textbf", "mathit", "textit", "operatorname", "mbox"]);
function texToHtml(src) {
  let i = 0;
  const read = () => {
    let out = "";
    while (i < src.length) {
      const c = src[i];
      if (c === "}") return out;
      if (c === "{") {
        i += 1;
        out += read();
        i += 1;
        continue;
      }
      if (c === "^" || c === "_") {
        i += 1;
        const arg = group();
        out += c === "^" ? `<sup>${arg}</sup>` : `<sub>${arg}</sub>`;
        continue;
      }
      if (c === "\\") {
        i += 1;
        const name = /[A-Za-z]/.test(src[i] || "") ? src.slice(i).match(/^[A-Za-z]+/)[0] : src[i] || "";
        i += name.length;
        if (name === "frac" || name === "dfrac" || name === "tfrac") {
          const num = group();
          const den = group();
          out += `<span class="frac"><span class="frac__num">${num}</span><span class="frac__den">${den}</span></span>`;
        } else if (name === "sqrt") {
          out += `\u221A<span class="sqrt">${group()}</span>`;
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
  const group = () => {
    while (src[i] === " ") i += 1;
    if (src[i] === "{") {
      i += 1;
      const g = read();
      i += 1;
      return g;
    }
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
      else if (src[i] === "}") {
        depth -= 1;
        if (depth === 0) break;
      }
    }
    const text = src.slice(from, i);
    i += 1;
    return text;
  };
  let html = "";
  while (i < src.length) {
    html += read();
    if (src[i] === "}") {
      html += "}";
      i += 1;
    }
  }
  return html;
}
function mathHtml(src, display = false) {
  const body = texToHtml(String(src ?? "").trim());
  return display ? `<div class="math math--display" role="math">${body}</div>` : `<span class="math" role="math">${body}</span>`;
}
const INLINE_MATH = /\\\((.+?)\\\)|\$([^$\n]*\\[A-Za-z][^$\n]*)\$/g;
function inline(text) {
  const stash = [];
  const keep = (html) => `\0${stash.push(html) - 1}\0`;
  const raw = String(text ?? "").replace(/`([^`]+)`/g, (_, code) => keep(`<code>${escapeHtml(code)}</code>`)).replace(INLINE_MATH, (_, a, b) => keep(mathHtml(a ?? b)));
  return escapeHtml(raw).replace(/\[((?:E\d+\s*,\s*)+E\d+)\]/g, (_, list) => list.split(/\s*,\s*/).map((t) => `<button class="cite" data-tag="${t}" title="Focus ${t} in the graph">${t}</button>`).join(" ")).replace(/\[(E\d+)\]/g, '<button class="cite" data-tag="$1" title="Focus $1 in the graph">$1</button>').replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[\s(])_([^_]+)_(?=[\s.,;:)]|$)/g, "$1<em>$2</em>").replace(/(^|[\s(])\*([^*\s](?:[^*]*[^*\s])?)\*(?=[\s.,;:)?!]|$)/g, "$1<em>$2</em>").replace(/(^|\s)(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>').replace(/\u0000(\d+)\u0000/g, (_, n) => stash[+n]);
}
const NUMERIC_CELL = /^[\s(−-]*[$€£₹]?\s*[−-]?[\d,.]+\s*(%|[KMBT]|bn|mn|million|billion|thousand)?\)?\s*(\[E\d+\])?\s*$/i;
function splitRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}
function md(source) {
  const out = [];
  let list = null;
  const lines = String(source ?? "").split(/\r?\n/);
  const closeList = () => {
    if (list) {
      out.push(`</${list}>`);
      list = null;
    }
  };
  for (let n = 0; n < lines.length; n += 1) {
    const line = lines[n].trimEnd();
    const fence = line.match(/^\s*```/);
    if (fence) {
      closeList();
      const body = [];
      for (n += 1; n < lines.length && !/^\s*```/.test(lines[n]); n += 1) body.push(lines[n]);
      out.push(`<pre class="codeblock"><code>${escapeHtml(body.join("\n"))}</code></pre>`);
      continue;
    }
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
    if (line.includes("|") && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(lines[n + 1] || "")) {
      closeList();
      const head = splitRow(line);
      const align = splitRow(lines[n + 1]).map((c) => c.endsWith(":") ? c.startsWith(":") ? "center" : "right" : "");
      const rows = [];
      for (n += 2; n < lines.length && lines[n].includes("|") && lines[n].trim(); n += 1) rows.push(splitRow(lines[n]));
      n -= 1;
      const numericCol = head.map((_, i) => {
        const filled = rows.map((r) => r[i] ?? "").filter((t) => t.trim());
        return filled.length > 0 && filled.every((t) => NUMERIC_CELL.test(t));
      });
      const cell = (tag, text, i) => {
        const a = align[i] || (numericCol[i] ? "right" : "");
        return `<${tag}${a ? ` style="text-align:${a}"` : ""}>${inline(text)}</${tag}>`;
      };
      out.push(`<div class="table-wrap"><table><thead><tr>${head.map((h, i) => cell("th", h, i)).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${head.map((_, i) => cell("td", r[i] ?? "", i)).join("")}</tr>`).join("")}</tbody></table></div>`);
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
    const quote = line.match(/^\s*>\s?(.*)$/);
    if (quote) {
      closeList();
      out.push(`<blockquote>${inline(quote[1])}</blockquote>`);
      continue;
    }
    const bullet = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)$/);
    if (bullet) {
      const kind = /^\s*\d/.test(line) ? "ol" : "ul";
      if (list !== kind) {
        closeList();
        out.push(`<${kind}>`);
        list = kind;
      }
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
function highlight(text, term) {
  const safe = escapeHtml(text ?? "");
  if (!term) return safe;
  const needle = escapeHtml(term).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return safe.replace(new RegExp(needle, "gi"), (hit) => `<mark class="hit">${hit}</mark>`);
}
const NUM = new Intl.NumberFormat(void 0, { maximumFractionDigits: 2 });
function fmtNumber(value) {
  if (value === null || value === void 0 || value === "") return "n/a";
  if (typeof value === "number") return NUM.format(value);
  return String(value);
}
const SCALE_WORDS = { 0: "units", 3: "thousands", 6: "millions", 9: "billions" };
function fmtScale(value) {
  if (value === null || value === void 0 || value === "") return "";
  return SCALE_WORDS[value] ?? String(value);
}
function fmtDuration(ms) {
  if (!Number.isFinite(ms)) return "";
  return ms < 1e3 ? `${Math.round(ms)}ms` : `${(ms / 1e3).toFixed(1)}s`;
}
function plural(n, one, many = `${one}s`) {
  return `${NUM.format(n)} ${n === 1 ? one : many}`;
}
function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}
const PREFIX = "ui2.";
function loadPref(key, fallback) {
  try {
    const raw = localStorage.getItem(PREFIX + key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}
function savePref(key, value) {
  try {
    localStorage.setItem(PREFIX + key, JSON.stringify(value));
  } catch {
  }
}
const ICON_CLOSE = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>`;
function toast(message, kind = "", action = null) {
  const host = $("toasts");
  if (!host) return;
  const node = el("div", { class: `toast${kind ? ` toast--${kind}` : ""}`, text: message });
  const leave = () => {
    node.classList.add("is-leaving");
    setTimeout(() => node.remove(), 220);
  };
  if (kind === "bad") {
    [...host.children].find((other) => other.dataset.message === message)?.remove();
    node.dataset.message = message;
    node.append(el("button", { type: "button", class: "toast__close", "aria-label": "Dismiss", html: ICON_CLOSE, onclick: leave }));
  } else {
    setTimeout(leave, action ? 8e3 : 3600);
  }
  if (action) {
    let used = false;
    node.append(el("button", { type: "button", class: "btn btn--sm toast__action", text: action.label, onclick: () => {
      if (used) return;
      used = true;
      action.run();
      leave();
    } }));
  }
  host.append(node);
}
function isolate(dialog) {
  const others = [...document.body.children].filter((node) => node !== dialog && !node.inert && !node.matches("script, .scrim, #toasts, #announcer"));
  for (const node of others) node.inert = true;
  return () => {
    for (const node of others) node.inert = false;
  };
}
function comboKeys(event, input, options) {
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
function rovingKeys(items) {
  const attr = items[0]?.getAttribute("role") === "radio" ? "aria-checked" : "aria-selected";
  const sync = () => items.forEach((item) => {
    item.tabIndex = item.getAttribute(attr) === "true" ? 0 : -1;
  });
  sync();
  for (const item of items) {
    item.addEventListener("click", sync);
    item.addEventListener("keydown", (event) => {
      const at = items.indexOf(item);
      const to = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key];
      if (to === void 0) return;
      event.preventDefault();
      const next = items[(to + items.length) % items.length];
      next.focus();
      next.click();
    });
  }
}
function announce(text) {
  const box = $("announcer");
  if (box) box.textContent = text;
}
function titleOf(node) {
  return node?.getAttribute("title") || node?.textContent?.trim() || "";
}
function FinGraphLogo() {
  const size = 32;
  const nodes = [
    [16, 20, 7.5, "main"],
    [7, 9, 3.6, "sat"],
    [26, 8, 3.2, "sat"],
    [25.5, 22, 2.6, "sat"]
  ];
  const links = [
    [16, 20, 7, 9],
    [16, 20, 26, 8],
    [16, 20, 25.5, 22]
  ];
  const linkLines = links.map(
    ([x1, y1, x2, y2]) => `<line class="logo__link" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" vector-effect="non-scaling-stroke"/>`
  ).join("");
  const nodeEls = nodes.map(
    ([x, y, r, kind]) => `<circle class="logo__node--${kind}" cx="${x}" cy="${y}" r="${r}"/>`
  ).join("");
  const dots = [
    [11.5, 23.5, 1.7],
    [21, 12.5, 1.5]
  ].map(([x, y, r]) => `<circle class="logo__node--dot" cx="${x}" cy="${y}" r="${r}"/>`).join("");
  return `<svg class="logo__svg" viewBox="0 0 ${size} ${size}" fill="none" aria-hidden="true" focusable="false">${linkLines}${nodeEls}${dots}</svg>`;
}
function stampLogos(root = document) {
  root.querySelectorAll("[data-logo]").forEach((el2) => {
    el2.innerHTML = FinGraphLogo();
  });
}
export {
  $,
  FinGraphLogo,
  announce,
  clear,
  comboKeys,
  debounce,
  el,
  escapeHtml,
  fmtDuration,
  fmtNumber,
  fmtScale,
  highlight,
  isolate,
  loadPref,
  mathHtml,
  md,
  plural,
  prettyType,
  rovingKeys,
  savePref,
  stampLogos,
  svgEl,
  titleOf,
  toast,
  typeColor,
  typeOf
};
