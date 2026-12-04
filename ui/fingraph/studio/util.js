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
  company: "#FF3C00",
  // documents — whites and greys
  filing: "#F5F5F7",
  section: "#B8B8C0",
  chunk: "#5A5A62",
  footnote: "#8E8E96",
  managementcommentary: "#D6D3D1",
  // numbers — the orange ramp
  metric: "#FF8A5C",
  rawfact: "#FF6B35",
  standardizedconcept: "#FFB089",
  segment: "#FFB020",
  discontinuedopssegment: "#C98A2E",
  // time — warm greys
  fiscalperiod: "#A8A29E",
  fiscalyear: "#A8A29E",
  fiscalquarter: "#C7C2BE",
  // events & risk — deep reds
  event: "#E5484D",
  restatementevent: "#FF6F91",
  riskfactor: "#B4232A",
  risk: "#B4232A",
  causalrelation: "#F87171",
  // business graph — amber, gold, copper
  product: "#FFC46B",
  productfamily: "#FFC46B",
  component: "#E0A96D",
  supplier: "#C97C4A",
  manufacturing: "#A86B45",
  customer: "#F2C9A0",
  competitor: "#FF9E80",
  geographicmarket: "#E8B04B",
  regulatorybody: "#9C9C9C",
  macrovariable: "#C2B8A3",
  insider: "#FFD3C2",
  insidertransaction: "#F0A58C",
  // older names some payloads still carry
  financialmetric: "#FF8A5C",
  disclosureevent: "#E5484D",
  documentchunk: "#5A5A62"
};
const FALLBACK = ["#D4A27F", "#B8A99A", "#E0B48A", "#C9A9A6", "#A9A29C"];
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
function toast(message, kind = "") {
  const host = $("toasts");
  if (!host) return;
  const node = el("div", { class: `toast${kind ? ` toast--${kind}` : ""}`, text: message });
  host.append(node);
  setTimeout(() => {
    node.classList.add("is-leaving");
    setTimeout(() => node.remove(), 220);
  }, kind === "bad" ? 7e3 : 3600);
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
  debounce,
  el,
  escapeHtml,
  fmtDuration,
  fmtNumber,
  fmtScale,
  highlight,
  loadPref,
  mathHtml,
  md,
  plural,
  prettyType,
  savePref,
  stampLogos,
  svgEl,
  titleOf,
  toast,
  typeColor,
  typeOf
};
