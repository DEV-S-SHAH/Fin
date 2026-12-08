/* The financial-summary drawer (the chart button, top right).
 *
 * One company at a time: its key income-statement, balance-sheet and cash-flow
 * lines by fiscal year, read from its 10-K filings in the graph with no model
 * (`/api/financial-summary`, built in ui/fingraph/financial_summary.py).
 *
 * What each cell means is shown, not implied:
 *   plain number  STATED  — printed in a 10-K; hover for which one
 *   ⚑             STATED, but other 10-Ks print a different number; hover lists them
 *   ƒ / italic    DERIVED — calculated here; hover shows the arithmetic
 *   —             GAP     — the graph holds no such figure; nothing is filled in
 *
 * This replaced five canned Cypher dumps: hundreds of raw rows across every
 * company, each figure repeated under several period labels, no units, and two
 * of the five returned nothing at all against the live schema.
 */

import { fetchCompanies, fetchFinancialSummary } from "./api.js";
import { $, clear, el, loadPref, savePref, toast } from "./util.js";

const MONTHS = ["January", "February", "March", "April", "May", "June", "July",
  "August", "September", "October", "November", "December"];

const INT = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const DEC2 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const DEC1 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

function fmtValue(value, unit) {
  if (value === null || value === undefined) return "n/a";
  if (unit === "percent") return `${DEC1.format(value)}%`;
  if (unit === "per_share") return DEC2.format(value);
  return INT.format(value);
}

function sourceText(source) {
  if (!source) return "";
  const fy = source.fiscal_year ? ` FY${source.fiscal_year}` : "";
  return `${source.form || "10-K"}${fy}${source.filed ? `, filed ${source.filed}` : ""}`;
}

/** Change from the prior year: % for amounts, percentage points for margins.
 *  Shown without good/bad colours: lower liabilities or higher spending is
 *  neither, and red/green would imply a judgement the figures do not make. */
function change(cells, unit) {
  const [now, prev] = cells;
  if (now?.value == null || prev?.value == null) return null;
  if (unit === "percent") {
    const pp = now.value - prev.value;
    return { text: `${pp >= 0 ? "+" : "−"}${DEC1.format(Math.abs(pp))} pp` };
  }
  if (prev.value === 0 || Math.sign(prev.value) !== Math.sign(now.value)) return null;
  // Lines printed as negatives (capital expenditures) compare by size, so
  // spending more reads as "+", not as a fall.
  const pct = ((Math.abs(now.value) - Math.abs(prev.value)) / Math.abs(prev.value)) * 100;
  return { text: `${pct >= 0 ? "+" : "−"}${DEC1.format(Math.abs(pct))}%` };
}

export class ReportsPanel {
  body: any;
  companies: any;
  data: any;
  drawer: any;
  lastFocus: any;
  scrim: any;
  select: any;
  ticker: any;
  constructor() {
    this.drawer = $("drawer");
    this.scrim = $("scrim");
    this.body = $("report-body");
    this.select = $("summary-company");
    this.companies = [];
    this.ticker = null;
    this.data = null;
    this.lastFocus = null;
    this.#wire();
  }

  #wire() {
    $("reports-btn")?.addEventListener("click", () => this.open());
    $("drawer-close").addEventListener("click", () => this.close());
    this.scrim.addEventListener("click", () => this.close());
    $("csv-btn").addEventListener("click", () => this.#downloadCsv());
    this.select.addEventListener("change", () => this.#load(this.select.value));

    this.drawer.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        this.close();
        return;
      }
      // Keep Tab inside the dialog; focus returns to the opener on close.
      if (event.key !== "Tab") return;
      const focusable = this.drawer.querySelectorAll('button:not([disabled]), select, [tabindex]:not([tabindex="-1"])');
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });
  }

  async open() {
    this.lastFocus = document.activeElement;
    this.drawer.hidden = false;
    this.scrim.hidden = false;
    requestAnimationFrame(() => {
      this.drawer.classList.add("is-open");
      this.scrim.classList.add("is-open");
      // The drawer is visibility:hidden until now, and hidden elements cannot
      // take focus; without it Escape never reaches the drawer.
      this.select.focus();
    });

    if (!this.companies.length) await this.#loadCompanies();
    if (!this.companies.length) return;
    if (!this.data) {
      const saved = loadPref("summaryTicker", null);
      const ticker = this.companies.some((c) => c.ticker === saved) ? saved : this.companies[0].ticker;
      await this.#load(ticker);
    }
  }

  close() {
    this.drawer.classList.remove("is-open");
    this.scrim.classList.remove("is-open");
    setTimeout(() => {
      this.drawer.hidden = true;
      this.scrim.hidden = true;
    }, 220);
    this.lastFocus?.focus?.();
  }

  get isOpen() {
    return this.drawer.classList.contains("is-open");
  }

  async #loadCompanies() {
    clear(this.body).append(el("div", { class: "spinner", html: `<span class="spinner__dot"></span> Loading companies…` }));
    try {
      const data = await fetchCompanies();
      this.companies = (data.companies || []).filter((c) => (c.forms || []).includes("10-K"));
    } catch (error) {
      clear(this.body).append(el("p", { class: "notice notice--bad", text: `Could not load companies: ${error.message}` }));
      return;
    }
    clear(this.select);
    for (const c of this.companies) {
      this.select.append(el("option", { value: c.ticker, text: `${c.ticker} · ${c.name || ""}` }));
    }
    if (!this.companies.length) {
      clear(this.body).append(this.#empty("No annual reports yet",
        "Ingest a company's 10-K filings and its figures will appear here."));
    }
  }

  async #load(ticker) {
    this.ticker = ticker;
    this.select.value = ticker;
    savePref("summaryTicker", ticker);
    clear(this.body).append(el("div", { class: "spinner", html: `<span class="spinner__dot"></span> Reading ${ticker}'s 10-K filings…` }));
    try {
      const data = await fetchFinancialSummary(ticker);
      if (ticker !== this.ticker) return; // a newer choice won the race
      this.data = data;
      this.#render();
    } catch (error) {
      if (ticker !== this.ticker) return;
      this.data = null;
      clear(this.body).append(el("p", { class: "notice notice--bad", text: `Could not build the summary: ${error.message}` }));
    }
  }

  #empty(title, text) {
    return el("div", { class: "empty" }, [el("strong", { text: title }), el("span", { text })]);
  }

  #render() {
    const d = this.data;
    const host = clear(this.body);
    if (!d.years?.length) {
      host.append(this.#empty(`No annual figures for ${d.ticker}`,
        "The graph has no income-statement, balance-sheet or cash-flow lines from this company's 10-Ks."));
      return;
    }

    const fye = d.fiscal_year_end_month ? MONTHS[d.fiscal_year_end_month - 1] : null;
    const facts = [
      fye ? `Fiscal year ends in ${fye}` : null,
      `${d.sources.length} annual report${d.sources.length === 1 ? "" : "s"} (10-K)`,
      d.currency ? `${d.currency}, as printed in the filings` : "As printed in the filings",
    ].filter(Boolean);
    host.append(el("div", { class: "fs-head" }, [
      el("h3", { text: d.company || d.ticker }),
      el("p", { text: facts.join(" · ") }),
    ]));

    const years = d.years;
    const table = el("table", { class: "fs-table" });
    table.append(el("thead", {}, el("tr", {}, [
      el("th", { scope: "col", text: "" }),
      ...years.map((y) => el("th", { scope: "col", class: "num", text: `FY${y}` })),
      el("th", { scope: "col", class: "num fs-chg", text: years.length > 1 ? `vs FY${years[1]}` : "" }),
      el("th", { scope: "col", class: "fs-act", html: `<span class="sr-only">Ask</span>` }),
    ])));

    for (const section of d.sections) {
      const tbody = el("tbody");
      tbody.append(el("tr", { class: "fs-section" }, el("th", { scope: "rowgroup", colspan: String(years.length + 3), text: section.title })));
      for (const row of section.rows) tbody.append(this.#row(row, years));
      table.append(tbody);
    }
    const detail = el("p", { class: "fs-detail", role: "status" });
    this.#wireCells(table, detail);
    host.append(el("div", { class: "fs-wrap" }, table), detail);

    host.append(el("ul", { class: "fs-legend" }, [
      el("li", {}, [el("span", { class: "fs-key", text: "1,234" }), document.createTextNode(" printed in a 10-K, select a number for which one")]),
      el("li", {}, [el("span", { class: "fs-key fs-key--derived", text: "12.3%" }), document.createTextNode(" calculated from the printed figures, select it for the math")]),
      el("li", {}, [el("span", { class: "fs-key fs-flag", text: "⚑" }), document.createTextNode(" another 10-K prints a different number")]),
      el("li", {}, [el("span", { class: "fs-key", text: "n/a" }), document.createTextNode(" not in the graph")]),
    ]));

    host.append(el("details", { class: "fs-sources" }, [
      el("summary", { text: `Source filings (${d.sources.length})` }),
      el("ul", {}, d.sources.map((s) => el("li", { text: sourceText(s) }))),
    ]));
  }

  #row(row, years) {
    const tr = el("tr");
    tr.append(el("th", { scope: "row", class: "fs-label", title: row.formula || null }, [
      document.createTextNode(row.label),
      row.unit === "per_share" ? el("span", { class: "fs-unit", text: " $/share" }) : null,
    ]));
    row.cells.forEach((cell, i) => {
      const derived = cell.provenance === "DERIVED";
      let title;
      if (cell.provenance === "GAP") title = `FY${years[i]}: not in the graph's 10-K data`;
      else if (derived) title = `Calculated: ${row.formula}\n${cell.formula}`;
      else {
        title = `Stated in ${sourceText(cell.source)}`;
        if (cell.conflicts?.length) {
          title += `\nOther 10-Ks print: ${cell.conflicts.map((c) => `${fmtValue(c.value, row.unit)} (${sourceText(c.source)})`).join("; ")}`;
        }
      }
      tr.append(el("td", {
        class: ["num", derived ? "fs-derived" : "", cell.provenance === "GAP" ? "fs-gap" : ""].filter(Boolean).join(" "),
        title,
      }, el("button", { type: "button", class: "fs-cell", tabindex: "-1" }, [
        document.createTextNode(fmtValue(cell.value, row.unit)),
        cell.conflicts?.length ? el("span", { class: "fs-flag", role: "img", "aria-label": "filings disagree", text: "⚑" }) : null,
      ])));
    });
    const delta = change(row.cells, row.unit);
    tr.append(el("td", { class: "num fs-chg", text: delta ? delta.text : "" }));
    tr.append(el("td", { class: "fs-act" }, this.#askButton(row, years)));
    return tr;
  }

  /** One Tab stop for the figures: arrows move between them, and the focused or
   *  clicked one states its source in `detail`, as hovering does. */
  #wireCells(table, detail) {
    const rows = [...table.querySelectorAll("tbody tr")]
      .map((tr: any) => [...tr.querySelectorAll(".fs-cell")]).filter((cells) => cells.length) as any[][];
    if (!rows.length) return;
    let current = rows[0][0];
    current.tabIndex = 0;
    const show = (button) => {
      current.tabIndex = -1;
      current = button;
      current.tabIndex = 0;
      detail.textContent = button.parentElement.title;
    };
    table.addEventListener("focusin", (event) => { if (event.target.matches(".fs-cell")) show(event.target); });
    table.addEventListener("click", (event) => { if (event.target.closest(".fs-cell")) show(event.target.closest(".fs-cell")); });
    table.addEventListener("keydown", (event) => {
      const y = rows.findIndex((cells) => cells.includes(event.target));
      if (y < 0) return;
      const x = rows[y].indexOf(event.target);
      const move = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] }[event.key];
      if (!move) return;
      event.preventDefault();
      rows[y + move[0]]?.[x + move[1]]?.focus();
    });
  }

  /** "Ask": put a question about this line into the chat box. */
  #askButton(row, years) {
    const d = this.data;
    const stated = row.cells.map((c, i) => (c.value != null ? years[i] : null)).filter(Boolean);
    if (!stated.length) return null;
    const label = row.label.toLowerCase().replace(/^diluted eps$/, "diluted EPS");
    const question = stated.length > 1
      ? `How did ${d.company}'s ${label} change from fiscal ${stated[1]} to fiscal ${stated[0]}, and what drove it?`
      : `What was ${d.company}'s ${label} in fiscal ${stated[0]}?`;
    return el("button", {
      class: "fs-ask",
      type: "button",
      title: `Ask: ${question}`,
      text: "Ask",
      onclick: () => {
        const input = $("qa-input");
        input.value = question;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        this.close();
        input.focus();
      },
    });
  }

  #downloadCsv() {
    const d = this.data;
    if (!d?.years?.length) {
      toast("nothing to download yet", "bad");
      return;
    }
    const cell = (value) => `"${String(value ?? "").replace(/"/g, '""')}"`;
    const lines = [["Section", "Line", ...d.years.map((y) => `FY${y}`), "Basis"].map(cell).join(",")];
    for (const section of d.sections) {
      for (const row of section.rows) {
        const basis = row.formula ? `Calculated: ${row.formula}` : "Stated in 10-K";
        lines.push([section.title, row.label, ...row.cells.map((c) => c.value ?? ""), basis].map(cell).join(","));
      }
    }
    const url = URL.createObjectURL(new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8" }));
    const link = el("a", { href: url, download: `${d.ticker}_financial_summary.csv` });
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    toast("summary downloaded as CSV", "ok");
  }
}
