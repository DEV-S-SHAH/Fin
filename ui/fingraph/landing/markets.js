// GENERATED from ui/src/landing/markets.ts - edit the .ts, then run `npm run build` in ui/.
import { h } from "./components.js";
const REFRESH_MS = 6e4;
const FEATURED = ["AAPL", "MSFT", "NVDA"];
const ARROW_UP = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 5l7 9H5z"/></svg>';
const ARROW_DOWN = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 19l-7-9h14z"/></svg>';
const ARROW_FLAT = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M5 11h14v2H5z"/></svg>';
function direction(row) {
  if (row.pct == null || row.pct === 0) return "flat";
  return row.pct > 0 ? "up" : "down";
}
function arrow(dir) {
  return dir === "up" ? ARROW_UP : dir === "down" ? ARROW_DOWN : ARROW_FLAT;
}
function arrowNode(dir) {
  const tpl = document.createElement("template");
  tpl.innerHTML = arrow(dir);
  return tpl.content.firstElementChild;
}
function fmt(value, digits = 2) {
  return value == null ? "\u2014" : Number(value).toFixed(digits);
}
function signed(value, digits = 2) {
  if (value == null) return "\u2014";
  return (value > 0 ? "+" : "") + Number(value).toFixed(digits);
}
function tickItem(row) {
  const dir = direction(row);
  return h(
    "span",
    { class: "tick" },
    h("span", { class: "tick__sym" }, row.ticker),
    h("span", { class: "tick__price" }, fmt(row.price)),
    h("span", { class: `tick__chg is-${dir}` }, arrowNode(dir), signed(row.pct) + "%")
  );
}
function renderTicker(track, rows) {
  track.replaceChildren();
  for (const pass of [0, 1]) {
    for (const row of rows) track.append(tickItem(row));
  }
}
function card(row) {
  const dir = direction(row);
  return h(
    "article",
    { class: "mkt-card" },
    h(
      "div",
      { class: "mkt-card__head" },
      h("span", { class: "mkt-card__sym" }, row.ticker),
      h("span", { class: "mkt-card__price" }, fmt(row.price))
    ),
    h(
      "span",
      { class: `mkt-card__chg is-${dir}` },
      arrowNode(dir),
      h("span", {}, `${signed(row.change)} (${signed(row.pct)}%)`),
      h("small", {}, "today")
    )
  );
}
function renderGrid(grid, rows) {
  grid.replaceChildren();
  const byTicker = new Map(rows.map((r) => [r.ticker, r]));
  const featured = FEATURED.map((t) => byTicker.get(t)).filter(Boolean);
  const rest = rows.filter((r) => !FEATURED.includes(r.ticker)).slice(0, 3);
  for (const row of [...featured, ...rest]) grid.append(card(row));
}
function setStatus(text, isError = false) {
  const el = document.getElementById("markets-status");
  if (!el) return;
  el.textContent = text;
  el.classList.toggle("is-error", isError);
}
async function fetchMarkets() {
  const res = await fetch("/api/markets", { headers: { accept: "application/json" } });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  return data.markets || [];
}
async function refresh() {
  const track = document.getElementById("ticker-track");
  const grid = document.getElementById("markets-grid");
  if (!track || !grid) return;
  try {
    const rows = await fetchMarkets();
    if (!rows.length) throw new Error("empty");
    renderTicker(track, rows);
    renderGrid(grid, rows);
    setStatus("");
  } catch (err) {
    setStatus(`Live quotes unavailable \u2014 retrying (${err.message || "error"})`, true);
  }
}
function initMarkets() {
  const ticker = document.getElementById("ticker");
  if (!ticker) return;
  setStatus("Loading live quotes\u2026");
  refresh();
  setInterval(refresh, REFRESH_MS);
  ticker.addEventListener("focusin", () => ticker.classList.add("is-paused"));
  ticker.addEventListener("focusout", () => ticker.classList.remove("is-paused"));
}
export {
  initMarkets
};
