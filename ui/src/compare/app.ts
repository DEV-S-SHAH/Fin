/* FinGraph Multi-Issuer Compare — side-by-side company comparison.
 *
 * Reuses the same collaborators: api.js, graph.js, store.js, util.js
 * Fetches data for multiple companies and renders comparison tables.
 */

import {
  fetchCompanies, fetchEntities, fetchGraph,
  fetchStats, askJson,
} from "/static/api.js";
import { GraphView } from "/static/graph.js";

import { set, setCollection, state, subscribe } from "/static/store.js";
import {
  $, announce, clear, debounce, el, fmtNumber, loadPref, prettyType,
  savePref, toast, typeColor, stampLogos, md,
} from "/static/util.js";

// Default comparison tickers
const DEFAULT_TICKERS = ["AAPL", "MSFT", "NVDA"];

// The engine answers about one issuer per question (company isolation), so the
// comparison is one question per company per metric, laid out side by side.
const METRICS = [
  ["Total revenue", "total revenue"],
  ["Gross margin", "gross margin"],
  ["Operating income", "operating income"],
  ["Net income", "net income"],
  ["Total assets", "total assets"],
];

class CompareApp {
  results: any[];
  run: number;
  entityTerm: any;
  graph: any;
  selectedTickers: any;
  constructor() {
    this.graph = new GraphView($("graph-canvas"), {
      onSelect: (node) => {
        set({ selected: node?.id || null });
        this.#renderEntities();
      },
      tooltip: $("graph-tooltip"),
      tooltipHost: $("graph-panel"),
      inspector: $("graph-inspector"),
      sidePanel: $("graph-side-panel"),
    });
    this.entityTerm = "";
    this.selectedTickers = [...DEFAULT_TICKERS];
    this.results = [];
    this.run = 0;
  }

  async start() {
    stampLogos();
    this.#restorePreferences();
    this.#wireChrome();
    this.#wireStore();

    this.#renderGraphState();

    const [stats, companies] = await Promise.allSettled([fetchStats(), fetchCompanies()]);
    if (stats.status === "fulfilled") this.#applyStats(stats.value);
    else this.#statsFailed(stats.reason);
    if (companies.status === "fulfilled") {
      set({ companies: companies.value.companies || [] });
      this.#renderIssuers();
      this.#renderSelector(companies.value.companies || []);
    }

    await this.showWholeGraph();
    await this.#runComparison();
  }

  #renderIssuers() {
    const count = state.companies?.length || state.stats?.companies || 0;
    $("stat-issuers").textContent = count ? fmtNumber(count) : "—";
  }

  #applyStats(stats) {
    set({ stats, rag: stats });
    this.#renderIssuers();
    $("stat-nodes").textContent = fmtNumber(stats.nodes ?? 0);
    $("stat-edges").textContent = fmtNumber(stats.edges ?? 0);
    const chip = $("schema-chip");
    if (stats.schema) {
      chip.hidden = false;
      chip.textContent = stats.schema;
      chip.title = `LadybugDB schema: ${stats.schema}`;
    }
    this.#renderLegend();
  }

  #statsFailed(error) {
    $("stat-nodes").textContent = "—";
    $("stat-edges").textContent = "—";
    toast(`could not read the graph stats: ${error.message}`, "bad");
  }

  toggleType(key) {
    const hidden = new Set(state.hiddenTypes);
    if (hidden.has(key)) hidden.delete(key);
    else hidden.add(key);
    setCollection("hiddenTypes", hidden);
    this.graph.setHiddenTypes(hidden);
    this.#syncTypeControls();
  }

  #syncTypeControls() {
    for (const row of $("legend").querySelectorAll(".legend-row")) {
      row.setAttribute("aria-pressed", state.hiddenTypes.has(row.dataset.type) ? "false" : "true");
    }
  }

  async loadEntities() {
    const term = this.entityTerm || "";
    try {
      const data = await fetchEntities(term, 60);
      set({ entities: data.entities || [] });
      this.#renderEntities();
    } catch (error) {
      toast(`entity search failed: ${error.message}`, "bad");
    }
  }

  openSearch() {
    this.graph?.openSidePanel?.();
    const results = $("entity-results");
    if (results) results.hidden = false;
    $("entity-search")?.setAttribute("aria-expanded", "true");
    $("side-panel-search")?.classList.add("is-expanded");
    this.#renderEntities();
  }

  closeSearch({ keepTerm = true } = {}) {
    const results = $("entity-results");
    if (results) results.hidden = true;
    $("entity-search")?.setAttribute("aria-expanded", "false");
    $("side-panel-search")?.classList.remove("is-expanded");
    if (!keepTerm) this.#clearFilter();
  }

  #renderEntities() {
    const host = clear($("entity-list"));
    const term = (this.entityTerm || "").toLowerCase();
    const rows = state.entities.filter((entity) => {
      if (!term) return true;
      return [entity.name, entity.entity_type, entity.description]
        .some((value) => String(value ?? "").toLowerCase().includes(term));
    });

    $("entity-count").textContent = term
      ? `${fmtNumber(rows.length)} ${rows.length === 1 ? "match" : "matches"}`
      : `Type to search ${fmtNumber(state.stats?.nodes ?? 0)} entities`;

    if (!rows.length) {
      host.append(el("li", {}, el("div", { class: "empty", text: term
        ? "No matching entities — try a different term"
        : `Type to search ${fmtNumber(state.stats?.nodes ?? 0)} entities (companies, filings, segments, metrics, events)` })));
      return;
    }

    const fragment = document.createDocumentFragment();
    for (const entity of rows) {
      const type = entity.entity_type || "";
      const isSelected = state.selected === entity.id;
      const labelHint = entity.label_hint ? ` · ${entity.label_hint}` : "";
      const item = el("li", {}, el("button", {
        class: "entity",
        type: "button",
        role: "option",
        tabindex: -1,
        "aria-selected": isSelected ? "true" : "false",
        "aria-current": isSelected ? "true" : "false",
        title: entity.description || entity.name,
        onclick: () => this.#chooseEntity(entity.id),
      }, [
        el("span", { class: "entity__dot", style: `background:${typeColor(type)}` }),
        el("span", { class: "entity__name", html: highlightTerm(entity.name, term) }),
        el("span", { class: "entity__type", text: prettyType(type) + labelHint }),
      ]));
      fragment.append(item);
    }
    host.append(fragment);
  }

  async showWholeGraph() {
    set({ graphLoading: true });
    try {
      const payload = await fetchGraph({ hops: state.hops, limit: Number(state.graphLimit) });
      set({ graph: payload, selected: null });
      const counts = this.graph.setData(payload, { fresh: true });
      $("graph-count").textContent = `${fmtNumber(counts.nodes)} nodes · ${fmtNumber(counts.links)} links`;
    } catch (error) {
      toast(`graph query failed: ${error.message}`, "bad");
    } finally {
      set({ graphLoading: false });
    }
  }

  async focusEntity(id) {
    set({ selected: id });
    this.#renderEntities();
    try {
      const payload = await fetchGraph({ seed: id, hops: state.hops, limit: Number(state.graphLimit) });
      set({ graph: payload });
      const counts = this.graph.setData(payload, { fresh: true });
      $("graph-count").textContent = `${fmtNumber(counts.nodes)} nodes · ${fmtNumber(counts.links)} links`;
    } catch (error) {
      toast(`graph query failed: ${error.message}`, "bad");
    }
  }

  #chooseEntity(id) {
    this.closeSearch();
    if (!this.graph.focus(id)) {
      this.focusEntity(id);
    } else {
      set({ selected: id });
      this.#renderEntities();
    }
  }

  #renderGraphState() {
    const count = state.graph?.nodes?.length ?? 0;
    $("graph-count").textContent = count
      ? `${fmtNumber(count)} nodes · ${fmtNumber(state.graph?.edges?.length ?? 0)} links`
      : "0 nodes";
  }

  #wireStore() {
    subscribe((_, keys) => {
      if (keys.includes("graph")) this.#renderGraphState();
    });
  }

  #renderLegend() {
    const host = clear($("legend"));
    const types = state.stats?.entity_types || [];
    for (const [type] of types) {
      const key = String(type).toLowerCase();
      host.append(el("button", {
        class: "legend-row",
        type: "button",
        style: `color:${typeColor(type)}`,
        dataset: { type: key },
        "aria-pressed": state.hiddenTypes.has(key) ? "false" : "true",
        title: `Show or hide ${prettyType(type)}`,
        onclick: () => this.toggleType(key),
      }, [
        el("span", { class: "legend-row__dot" }),
        el("span", { text: prettyType(type) }),
        el("span", { class: "legend-row__n", text: fmtNumber(state.stats.table_counts?.[type] ?? "") }),
      ]));
    }
  }

  #renderSelector(companies) {
    const host = clear($("compare-selectors"));
    const tickers = companies.map(c => c.ticker).sort();
    const defaultTickers = DEFAULT_TICKERS.filter(t => tickers.includes(t));

    for (let i = 0; i < 3; i++) {
      const select = el("select", {
        class: "compare-select",
        "data-slot": String(i),
        "aria-label": `Company ${i + 1}`,
      }, [
        el("option", { value: "", text: `Select company ${i + 1}` }),
        ...tickers.map(t => el("option", { value: t, text: t, selected: defaultTickers[i] === t })),
      ]);
      select.addEventListener("change", () => this.#onSelectorChange());
      host.append(select);
    }
  }

  #onSelectorChange() {
    const selects = [...document.querySelectorAll<HTMLSelectElement>(".compare-select")];
    this.selectedTickers = [...new Set(selects.map(s => s.value).filter(Boolean))];
  }

  async #runComparison() {
    const tickers = [...this.selectedTickers];
    if (tickers.length === 0) return;
    const run = ++this.run;
    this.results = [];
    const cells = this.#renderGrid(tickers);
    this.#updateGraphForComparison();

    // Companies run in parallel; each company's questions run one at a time.
    await Promise.all(tickers.map(async (ticker) => {
      for (const [label, metric] of METRICS) {
        let result = null;
        let failure = "";
        try {
          result = await askJson(`What was ${ticker}'s ${metric} in the latest fiscal year?`);
          // Never show one issuer's answer in another issuer's column.
          if (result.ticker && result.ticker !== ticker) {
            failure = `The answer was about ${result.ticker}, so it is not shown.`;
          }
        } catch (error) {
          failure = `Could not get an answer: ${error.message}`;
        }
        if (run !== this.run) return; // a newer comparison replaced this one
        const cell = cells.get(`${ticker} ${metric}`);
        if (failure) cell.replaceChildren(el("p", { class: "compare-error", text: failure }));
        else {
          this.results.push({ ticker, label, result });
          this.#renderCell(cell, result);
        }
      }
    }));
    if (run === this.run) announce("Comparison ready");
  }

  #renderGrid(tickers) {
    clear($("metrics-head")).append(el("tr", {}, [
      el("th", { scope: "col", text: "Metric" }),
      ...tickers.map((ticker) => el("th", { scope: "col", text: ticker })),
    ]));
    const cells = new Map();
    const body = clear($("metrics-body"));
    for (const [label, metric] of METRICS) {
      const row = el("tr", {}, el("th", { scope: "row", class: "compare-table__metric", text: label }));
      for (const ticker of tickers) {
        const cell = el("td", { class: "compare-table__value" }, el("p", { class: "compare-pending", text: "Asking…" }));
        cells.set(`${ticker} ${metric}`, cell);
        row.append(cell);
      }
      body.append(row);
    }
    return cells;
  }

  /** Answer, verdict, tags and sources, all as retrieval and the grader issued them. */
  #renderCell(cell, result) {
    const answer = el("div", { class: "compare-answer" });
    answer.innerHTML = md(result.text || result.answer || ""); // md() escapes its input
    const used = new Set(result.used_tags || []);
    const sources = (result.sources || []).filter((s) => used.has(s.tag));
    const tag = (name, text = name) => el("span", { class: "compare-tag", "data-provenance": name, text });

    cell.replaceChildren(answer, el("p", { class: "compare-tags" }, [
      result.verdict ? el("span", { class: `verdict verdict--${result.verdict} compare-verdict` },
        el("span", { class: "verdict__label", text: result.verdict })) : null,
      ...Object.keys(result.provenance_mix || {}).map((name) => tag(name)),
    ].filter(Boolean)));
    if (sources.length) {
      cell.append(el("details", { class: "compare-sources" }, [
        el("summary", { text: `Sources: ${sources.map((s) => s.tag).join(", ")}` }),
        ...sources.map((s) => el("p", {}, [
          tag(s.provenance, `${s.tag} ${s.provenance}`),
          ` ${s.quote} (${s.ticker} ${s.form} FY${s.fiscal_year}, filed ${s.filing_date})`,
        ])),
      ]));
    }
  }

  #exportCsv() {
    if (!this.results.length) return toast("nothing to export yet", "bad");
    const cell = (value) => `"${String(value ?? "").replace(/^[=+@-]/, "'$&").replace(/"/g, '""')}"`;
    const rows = [["ticker", "metric", "verdict", "answer", "sources"], ...this.results.map(({ ticker, label, result }) => [
      ticker, label, result.verdict, result.text || result.answer,
      (result.sources || []).filter((s) => result.used_tags?.includes(s.tag))
        .map((s) => `${s.tag} ${s.provenance}: ${s.quote} (${s.form} filed ${s.filing_date})`).join("; "),
    ])];
    const url = URL.createObjectURL(new Blob([rows.map((r) => r.map(cell).join(",")).join("\n")], { type: "text/csv" }));
    el("a", { href: url, download: `compare_${this.selectedTickers.join("_")}.csv` }).click();
    URL.revokeObjectURL(url);
  }

  async #updateGraphForComparison() {
    // Focus the graph on the selected companies
    if (this.selectedTickers.length > 0) {
      try {
        // Fetch graph with multiple seeds
        const payload = await fetchGraph({ 
          seed: this.selectedTickers[0], 
          hops: state.hops, 
          limit: Number(state.graphLimit) 
        });
        set({ graph: payload });
        const counts = this.graph.setData(payload, { fresh: true });
        $("graph-count").textContent = `${fmtNumber(counts.nodes)} nodes · ${fmtNumber(counts.links)} links`;
      } catch (error) {
        console.warn("Could not update graph for comparison:", error);
      }
    }
  }

  #restorePreferences() {
    const hops = $("hops");
    if (hops) hops.value = String(state.hops);
    this.graph.setLabels(state.showLabels);
  }

  #wireChrome() {
    const input = $("entity-search");
    const loadingEl = $("entity-search-loading");

    const search = debounce(async (term) => {
      this.entityTerm = term;
      loadingEl.hidden = false;
      await this.loadEntities();
      loadingEl.hidden = true;
    }, 180);

    input.addEventListener("focus", () => this.openSearch());
    input.addEventListener("input", () => {
      this.openSearch();
      search(input.value.trim().toLowerCase());
    });

    input.addEventListener("keydown", (event) => {
      const rows = [...$("entity-list").querySelectorAll(".entity")];

      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (!rows.length) return;
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : -1;
        const activeIdx = rows.indexOf(document.activeElement);
        const next = Math.max(0, Math.min(rows.length - 1, (activeIdx === -1 ? -1 : activeIdx) + step));
        rows[next]?.focus();
      } else if (event.key === "Enter" && rows.length) {
        event.preventDefault();
        const activeIdx = rows.indexOf(document.activeElement);
        (activeIdx === -1 ? rows[0] : rows[activeIdx]).click();
      } else if (event.key === "Escape") {
        event.preventDefault();
        this.closeSearch();
        input.blur();
      }
    });

    document.addEventListener("pointerdown", (event) => {
      const results = $("entity-results");
      if (!results || results.hidden) return;
      const searchBox = $("side-panel-search") || $("graph-side-panel");
      if (searchBox && !searchBox.contains(event.target)) this.closeSearch();
    });

    $("show-all").addEventListener("click", () => {
      this.closeSearch();
      this.showWholeGraph();
    });
    $("graph-limit").addEventListener("change", (event) => {
      const value = Number(event.target.value);
      set({ graphLimit: value });
      savePref("graphLimit", value);
      this.showWholeGraph();
    });
    $("hops")?.addEventListener("change", (event) => {
      const value = Number(event.target.value);
      set({ hops: value });
      savePref("hops", value);
      this.graph.setMaxHops(value);
      if (state.selected) this.focusEntity(state.selected);
      else this.showWholeGraph();
    });

    $("g-relayout")?.addEventListener("click", () => this.graph.relayout());
    $("g-fit")?.addEventListener("click", () => this.graph.fit());
    $("g-zoom-in")?.addEventListener("click", () => this.graph.zoomBy(1.25));
    $("g-zoom-out")?.addEventListener("click", () => this.graph.zoomBy(1 / 1.25));
    $("g-labels")?.addEventListener("click", (event) => {
      const on = event.currentTarget.getAttribute("aria-pressed") !== "true";
      event.currentTarget.setAttribute("aria-pressed", on ? "true" : "false");
      set({ showLabels: on });
      savePref("labels", on);
      this.graph.setLabels(on);
    });
    $("g-filter-btn")?.addEventListener("click", () => {
      this.graph.toggleSidePanel();
    });
    $("g-legend-toggle")?.addEventListener("click", (event) => {
      const on = event.currentTarget.getAttribute("aria-pressed") !== "true";
      event.currentTarget.setAttribute("aria-pressed", on ? "true" : "false");
      if ($("legend")) $("legend").hidden = !on;
      set({ legendOpen: on });
      savePref("legend", on);
    });
    $("graph-canvas").addEventListener("click", (event) => {
      if (event.target === $("graph-canvas")) {
        setCollection("cited", new Set());
        this.graph.setCited([]);
      }
    });

    $("theme-btn").addEventListener("click", () => this.toggleTheme());

    // Compare run button
    $("compare-run")?.addEventListener("click", () => this.#runComparison());
    $("compare-export")?.addEventListener("click", () => this.#exportCsv());

    // Tab switching
    for (const tab of document.querySelectorAll(".tab--compare[data-tab]") as any) {
      tab.addEventListener("click", () => this.#showCompareTab(tab.dataset.tab));
    }

    document.addEventListener("keydown", (event: any) => {
      if (event.key === "/" && event.target.tagName !== "INPUT" && event.target.tagName !== "TEXTAREA" && !event.metaKey && !event.ctrlKey) {
        event.preventDefault();
        input.focus();
        this.openSearch();
      }
    });
  }

  #showCompareTab(name) {
    for (const tab of document.querySelectorAll(".tab--compare[data-tab]") as any) {
      const on = tab.dataset.tab === name;
      tab.setAttribute("aria-selected", on ? "true" : "false");
    }
    for (const panel of document.querySelectorAll(".tabpanel--compare") as any) {
      panel.hidden = panel.id !== `tab-${name}`;
    }
  }

  #clearFilter() {
    $("entity-search").value = "";
    this.entityTerm = "";
    $("entity-search-loading").hidden = true;
    this.loadEntities();
  }

  toggleTheme() {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    savePref("theme", next);
    $("theme-icon").innerHTML = next === "light"
      ? `<circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M4.2 4.2l1.6 1.6M18.2 18.2l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.2 19.8l1.6-1.6M18.2 5.8l1.6-1.6"/>`
      : `<path d="M20 13.5A8 8 0 0 1 10.5 4a8.2 8.2 0 1 0 9.5 9.5Z" stroke-linejoin="round"/>`;
  }
}

function highlightTerm(text, term) {
  if (!term) return escapeHtml(text);
  const parts = text.split(new RegExp(`(${escapeHtml(term)})`, "gi"));
  return parts.map((p, i) => i % 2 ? `<mark>${p}</mark>` : escapeHtml(p)).join("");
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function formatCurrency(num) {
  if (num === null || num === undefined || isNaN(num)) return "—";
  return new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', minimumFractionDigits: 0, maximumFractionDigits: 0 }).format(num);
}

function formatPct(num) {
  if (num === null || num === undefined || isNaN(num)) return "—";
  const sign = num >= 0 ? "+" : "";
  return `${sign}${num.toFixed(2)}%`;
}

const app = new CompareApp();
app.start();
