/* Real data for the landing illustrations.
 *
 * One request to /api/landing/snapshot (graph size, plus revenue, net income and
 * gross margin per issuer, each value STATED or DERIVED from a 10-K). Every
 * illustration is filled from it; if the request fails the skeletons stay and no
 * number is shown. Nothing here is typed in by hand.
 *
 * Also owns the in-view animations: elements marked [data-inview] get
 * `.in-view` once, when they first scroll into view. */

type Point = { fiscal_year: number; value: number | null; provenance: string; filing_id?: string; filed?: string };
type Series = { unit: string; label: string; points: Point[] } | null;
type Issuer = {
  ticker: string; name: string; fiscal_year_end_month: number | null; filings: number;
  latest_10k: { fiscal_year: number; period_end: string } | null;
  series: { revenue?: Series; net_income?: Series; gross_margin?: Series };
};
type Snapshot = { graph: { nodes: number; edges: number; tables: Record<string, number> }; issuers: Issuer[] };

const INT = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const DEC1 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const MONTHS = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const $$ = (sel: string, root: ParentNode = document) => Array.from(root.querySelectorAll<HTMLElement>(sel));
const fill = (name: string) => $$(`[data-fill="${name}"]`);
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

function esc(s: string) { return s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function tidyName(n: string) {
  return n === n.toUpperCase() ? n.toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase()) : n;
}
const val = (s: Series | undefined, i: number): Point | null => (s && s.points[i] && s.points[i].value != null ? s.points[i] : null);

/* The issuer the examples use: the first with two years of revenue and gross margin. */
function pick(snap: Snapshot): Issuer | null {
  return snap.issuers.find((i) => val(i.series.revenue, 1) && val(i.series.gross_margin, 1) && val(i.series.revenue, 0)) || null;
}

type Sentence = { text: string; how: string; tag: string; verdict: "ok" | "warn"; label: string; cite: number };
function sentences(i: Issuer): Sentence[] {
  const r0 = val(i.series.revenue, 0)!, r1 = val(i.series.revenue, 1)!;
  const g0 = val(i.series.gross_margin, 0)!, g1 = val(i.series.gross_margin, 1)!;
  const name = tidyName(i.name);
  const dg = g0.value! - g1.value!;
  const dir = Math.abs(dg) < 0.05 ? "unchanged at" : dg > 0 ? "up to" : "down to";
  const growth = ((r0.value! - r1.value!) / r1.value!) * 100;
  return [
    { text: `${name} gross margin was ${DEC1.format(g0.value!)}% in FY${g0.fiscal_year}, ${dir === "unchanged at" ? "unchanged from" : `${dir.split(" ")[0] === "up" ? "up from" : "down from"}`} ${DEC1.format(g1.value!)}% in FY${g1.fiscal_year}.`,
      how: "Gross profit ÷ Revenue", tag: "DERIVED", verdict: "ok", label: "Supported", cite: 1 },
    { text: `Net sales were ${INT.format(r0.value!)} in FY${r0.fiscal_year}, ${growth >= 0 ? "+" : "−"}${DEC1.format(Math.abs(growth))}% on FY${r1.fiscal_year}.`,
      how: `(${INT.format(r0.value!)} − ${INT.format(r1.value!)}) ÷ ${INT.format(r1.value!)}`, tag: "DERIVED", verdict: "ok", label: "Supported", cite: 2 },
    { text: "The cited filings do not state a cause, so anything beyond these figures is inference.",
      how: "Hedged, leans on the figures above", tag: "INFERRED", verdict: "warn", label: "Qualified", cite: 1 },
  ];
}

function sentRow(s: Sentence, cls: string) {
  return `<div class="${cls} ${cls}--${s.verdict} has-text"><span class="sent__body"><span class="sent__text">${esc(s.text)}</span>`
    + `<span class="sent__how"><b class="prov--${s.tag.toLowerCase()}">${s.tag}</b> ${esc(s.how)}</span></span>`
    + `<span class="${cls === "sent" ? "sent__meta" : "demo__meta"}"><span class="chip chip--${s.verdict}">${s.label}</span><span class="cite">S${s.cite}</span></span></div>`;
}

function fillAnswer(i: Issuer) {
  const ss = sentences(i);
  for (const box of fill("answer")) box.innerHTML = ss.map((s) => sentRow(s, "sent")).join("");
  $$(".demo__sent").forEach((row, n) => {
    if (!ss[n]) return;
    const s = ss[n];
    row.classList.add("has-text");
    row.innerHTML = `<span class="sent__body"><span class="sent__text">${esc(s.text)}</span><span class="sent__how"><b class="prov--${s.tag.toLowerCase()}">${s.tag}</b> ${esc(s.how)}</span></span>`
      + `<span class="demo__meta"><span class="chip chip--${s.verdict}">${s.label}</span><span class="cite">S${s.cite}</span></span>`;
  });
  const r0 = val(i.series.revenue, 0)!, r1 = val(i.series.revenue, 1)!;
  const doc = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h5M10 16h5"/></svg>`;
  const src = (p: Point, n: number) => `<span class="src">${doc}<span><b>Form 10-K · FY${p.fiscal_year}</b>${p.filed ? ` · filed ${p.filed}` : ""}</span><em class="cite">S${n}</em></span>`;
  for (const box of fill("sources")) box.innerHTML = src(r0, 1) + src(r1, 2);
  fill("studio-tag").forEach((e) => (e.textContent = i.ticker));
  fill("insp-title").forEach((e) => (e.textContent = `Form 10-K · FY${r0.fiscal_year}`));
  fill("insp-sub").forEach((e) => (e.textContent = `${tidyName(i.name)}${i.latest_10k ? ` · period ending ${i.latest_10k.period_end}` : ""}`));
  $$(".g-center").forEach((e) => (e.textContent = i.ticker));
}

function fillGraph(snap: Snapshot) {
  const t = snap.graph.tables || {};
  const items: [string, string][] = [["filing", "Filing"], ["metric", "FinancialMetric"], ["segment", "Segment"], ["event", "DisclosureEvent"], ["chunk", "DocumentChunk"]];
  const labels: Record<string, string> = { filing: "filings", metric: "metrics", segment: "segments", event: "events", chunk: "chunks" };
  for (const box of fill("legend")) {
    box.innerHTML = items.filter(([, k]) => t[k] != null).map(([icon, k]) =>
      `<span class="leg"><svg viewBox="-8 -8 16 16" width="12" height="12" aria-hidden="true"><use href="#ic-${icon}" x="-8" y="-8" width="16" height="16"/></svg><b>${INT.format(t[k])}</b> ${labels[icon]}</span>`).join("");
  }
  if (snap.graph.nodes) fill("graph-tag").forEach((e) => (e.textContent = `${INT.format(snap.graph.nodes)} nodes · ${INT.format(snap.graph.edges)} edges`));
}

function fillProvenance(i: Issuer) {
  const r0 = val(i.series.revenue, 0), g0 = val(i.series.gross_margin, 0);
  const set = (tag: string, text: string) => $$(`[data-ptag="${tag}"]`).forEach((e) => (e.textContent = text));
  if (r0) set("STATED", `Net sales ${INT.format(r0.value!)}, as printed in the FY${r0.fiscal_year} 10-K`);
  if (g0) set("DERIVED", `Gross margin ${DEC1.format(g0.value!)}% = gross profit ÷ revenue`);
}

function fillCompany(snap: Snapshot, i: Issuer) {
  const rev = i.series.revenue;
  const pts = (rev?.points || []).filter((p) => p.value != null).slice(0, 4).reverse();
  fill("company-tag").forEach((e) => (e.textContent = i.ticker));
  if (pts.length) {
    const max = Math.max(...pts.map((p) => p.value!));
    for (const box of fill("bars")) {
      box.innerHTML = pts.map((p, n) => `<div class="bar" style="--h:${Math.max(8, Math.round((p.value! / max) * 100))};--i:${n}"><b>${INT.format(p.value!)}</b><i></i><span>FY${String(p.fiscal_year).slice(-2)}</span></div>`).join("");
    }
    fill("bars-cap").forEach((e) => (e.textContent = `Net sales by fiscal year · USD, as stated in the 10-K`));
  }
  for (const box of fill("fiscal")) {
    const axis = box.querySelector(".fyrow--axis")?.outerHTML || "";
    box.innerHTML = axis + snap.issuers.filter((x) => x.fiscal_year_end_month).map((x) =>
      `<div class="fyrow"><b class="mono">${esc(x.ticker)}</b><span class="fyrow__m">${Array.from({ length: 12 }, (_, m) => `<i class="${m + 1 === x.fiscal_year_end_month ? "is-end" : ""}"></i>`).join("")}</span><span class="mono fyrow__e">${MONTHS[x.fiscal_year_end_month!]}</span></div>`).join("");
  }
}

function fillFacts(snap: Snapshot) {
  const n = snap.issuers.length;
  const filings = snap.issuers.reduce((a, x) => a + (x.filings || 0), 0);
  const t = snap.graph.tables || {};
  const facts: Record<string, [number | string, string][]> = {
    answers: [[n, n === 1 ? "issuer loaded" : "issuers loaded"], [filings, "filings"]],
    graph: [[snap.graph.nodes, "nodes"], [snap.graph.edges, "edges"]],
    grading: [[5, "provenance tags"], [3, "verdicts"]],
    issuers: [[snap.issuers.map((x) => x.ticker).join(" · "), "loaded now"]],
  };
  if (t.FinancialMetric) facts.answers.push([t.FinancialMetric, "metrics"]);
  for (const ul of $$("[data-facts]")) {
    const rows = (facts[ul.dataset.facts || ""] || []).filter(([v]) => v !== undefined && v !== null && v !== "");
    if (!rows.length) continue;
    ul.innerHTML = rows.map(([v, l]) => typeof v === "number"
      ? `<li><b data-count="${v}">${INT.format(v)}</b><span>${l}</span></li>` : `<li><b>${esc(String(v))}</b><span>${l}</span></li>`).join("");
    ul.hidden = false;
  }
}

function fillJourney(i: Issuer) {
  const r0 = val(i.series.revenue, 0)!;
  const name = tidyName(i.name);
  const ask = fill("j-ask")[0], ret = fill("j-retrieve")[0], ver = fill("j-verify")[0];
  const q = `What were ${name}'s net sales in FY${r0.fiscal_year}?`;
  if (ask) ask.innerHTML = `<div class="jq">${esc(q)}<span class="jq__caret"></span></div><div class="jroute"><span class="chip chip--ok">Known issuer</span><span class="mono">${esc(i.ticker)}</span></div>`;
  if (ret) ret.innerHTML = `<ol class="jpath"><li><span class="jpath__k">Company</span><b>${esc(i.ticker)}</b></li><li><span class="jpath__k">Filing</span><b>10-K FY${r0.fiscal_year}</b></li><li><span class="jpath__k">Metric</span><b>Net Sales</b></li><li class="is-val"><span class="jpath__k">Value</span><b>${INT.format(r0.value!)}</b></li></ol>`;
  if (ver) ver.innerHTML = `<div class="jver"><p>Net sales were ${INT.format(r0.value!)} in FY${r0.fiscal_year}.</p><div class="jver__row"><span class="mono">STATED</span><span class="chip chip--ok">Supported</span><span class="cite">S1</span></div></div>`;
  [ask, ret, ver].forEach((c) => c && (c.hidden = false));
}

/* ── in-view animations ───────────────────────────────────────────────────── */
function countUp(el: HTMLElement) {
  const to = Number(el.dataset.count);
  if (!Number.isFinite(to) || reduced()) return;
  const t0 = performance.now(), dur = 900;
  const step = (t: number) => {
    const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
    el.textContent = INT.format(Math.round(to * e));
    if (k < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}
export function initInView() {
  const targets = $$("[data-inview]");
  if (!("IntersectionObserver" in window) || reduced()) { targets.forEach((t) => t.classList.add("in-view")); return; }
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      const t = e.target as HTMLElement;
      t.classList.add("in-view");
      $$("[data-count]", t).forEach(countUp);
      io.unobserve(t);
    }
  }, { threshold: 0.3 });
  targets.forEach((t) => io.observe(t));
}

export async function initLiveData() {
  let snap: Snapshot;
  try {
    const res = await fetch("/api/landing/snapshot", { headers: { accept: "application/json" } });
    if (!res.ok) return;
    snap = await res.json();
  } catch { return; }
  if (!snap || !Array.isArray(snap.issuers)) return;
  fillGraph(snap);
  fillFacts(snap);
  const issuer = pick(snap);
  if (!issuer) return;
  fillAnswer(issuer);
  fillProvenance(issuer);
  fillCompany(snap, issuer);
  fillJourney(issuer);
  document.documentElement.classList.add("has-live-data");
  initInView(); // facts and bars now exist; observe again for the new nodes
}
